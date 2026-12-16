"""Deterministic attention-frame construction for the slide engine.

Vocabulary used throughout:

* **request rows** - the message list Hermes is about to send. Hermes strips every persistence field
  (``message_uid``, ``_row_id`` ...) from these before ``select_context()`` runs.
* **stored rows** - ``conversation_messages``: the same conversation as Hermes holds it, ids included.
* **cursor** - the first stored row the frame keeps. Everything before it is left on disk.
* **boundary** - the last row that existed when the frame was cut. Rows from the cursor to the boundary
  are the *carried tail*; a large tool result there is replaced by a stub. Rows after the boundary are
  *live work* and are always sent verbatim.
* **header** - the overlap message (Task, Continue, pointer) rendered once at the cut and replayed
  byte-for-byte until the next cut.

Between two cuts the frame only ever grows at its end, so the provider's prompt cache keeps its prefix.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from .config import SlideConfig
from .legacy import is_frame_header, is_stub
from .metrics import estimate_message_tokens, estimate_messages_tokens, extract_text_for_sizing
from .protocol import FETCH_TOOL, HEADER_PREFIX, STUB_PREFIX

# Tokens held back from the carried-tail budget for the header itself.
HEADER_RESERVE_TOKENS = 300
# How far alignment looks back through stored rows for a match before calling a request row unmapped.
ALIGN_LOOKBACK = 64
CLIP_CHARS = 400
MAX_DROPPED_TOOL_REFS = 12

# A user message that only says "keep going" is not a task.
_CONTINUATIONS = frozenset(
    {
        "continue", "go on", "go ahead", "keep going", "proceed", "carry on", "next", "more",
        "ok", "okay", "yes", "yep", "y", "sure", "do it", "please continue", "continue please", "resume",
    }
)
# Rows Hermes writes on the assistant's behalf; they are not where the work left off.
_HARNESS_ROW_PREFIXES = ("This turn did not complete",)


class FrameError(RuntimeError):
    """The frame cannot be built from this request; the engine falls back to a plain tail cut."""


@dataclass(frozen=True)
class Row:
    """One request row with the identity of the stored row it was matched to."""

    msg: dict[str, Any]
    uid: Optional[str]
    row_id: Optional[int]
    src: Optional[Mapping[str, Any]]

    @property
    def has_id(self) -> bool:
        return self.uid is not None or self.row_id is not None


@dataclass(frozen=True)
class SlidePlan:
    """Where a cut puts the frame. Indexes point into the aligned row list."""

    cursor_idx: int
    boundary_idx: Optional[int]
    carried_tokens: int


@dataclass(frozen=True)
class DroppedToolRef:
    """Compact index entry for a tool result left behind the cursor on disk."""

    tool_name: str
    uid: Optional[str]
    row_id: Optional[int]
    chars: int


@dataclass(frozen=True)
class FrameBuildResult:
    """The message list for one request plus the numbers the frame log records."""

    messages: list[dict[str, Any]]
    full_msg_count: int
    frame_msg_count: int
    dropped_msg_count: int
    stubbed_tool_count: int
    est_full_tokens: int
    est_frame_tokens: int


def _msg_uid(msg: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not isinstance(msg, Mapping):
        return None
    uid = msg.get("message_uid")
    return uid if isinstance(uid, str) and uid else None


def _msg_row_id(msg: Optional[Mapping[str, Any]]) -> Optional[int]:
    if not isinstance(msg, Mapping):
        return None
    for key in ("_row_id", "row_id"):
        val = msg.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    return None


def split_system_and_body(
    messages: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Leading system rows, then everything else. The dicts are the caller's own, not copies."""
    system_msgs: list[dict[str, Any]] = []
    body_msgs: list[dict[str, Any]] = []
    in_head = True
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if in_head and msg.get("role") == "system":
            system_msgs.append(msg)
        else:
            in_head = False
            body_msgs.append(msg)
    return system_msgs, body_msgs


def _signature(msg: Mapping[str, Any]) -> tuple[Any, ...]:
    """What a request row and its stored row must share: role, and the tool-call ids that tie them."""
    role = msg.get("role")
    if role == "tool":
        return ("tool", str(msg.get("tool_call_id") or ""))
    if role == "assistant":
        calls = msg.get("tool_calls")
        ids = tuple(str(c.get("id") or "") for c in calls if isinstance(c, Mapping)) if isinstance(calls, list) else ()
        return ("assistant", ids)
    return (role,)


def align_rows(
    body: Sequence[dict[str, Any]],
    conversation_messages: Optional[Sequence[Mapping[str, Any]]],
) -> tuple[list[Row], dict[str, int]]:
    """Match each request row to its stored row so the frame can be cut by stored id.

    Hermes builds the request from the stored rows in order, so the two lists line up from the end.
    They differ in three known ways: the request may start with prefill rows that were never stored,
    Hermes may drop an interrupted tool block from the replayed history, and request content may carry
    injected context. The walk runs newest to oldest, compares role and tool-call ids only, skips
    stored rows that have no request row, and leaves a request row unmapped when nothing within
    ``ALIGN_LOOKBACK`` stored rows matches.
    """
    stored = [m for m in (conversation_messages or ()) if isinstance(m, Mapping)]
    first = 0
    while first < len(stored) and stored[first].get("role") == "system":
        first += 1
    stored = stored[first:]

    matched: list[Optional[Mapping[str, Any]]] = [None] * len(body)
    j = len(stored) - 1
    skipped = 0
    for i in range(len(body) - 1, -1, -1):
        if j < 0:
            break
        want = _signature(body[i])
        k = j
        floor = max(-1, j - ALIGN_LOOKBACK)
        while k > floor and _signature(stored[k]) != want:
            k -= 1
        if k > floor:
            matched[i] = stored[k]
            skipped += j - k
            j = k - 1

    rows: list[Row] = []
    mapped = 0
    for msg, src in zip(body, matched):
        # A caller that still has ids on the request rows (unit tests) is taken at its word.
        uid = _msg_uid(msg) or _msg_uid(src)
        row_id = _msg_row_id(msg) or _msg_row_id(src)
        if uid is not None or row_id is not None:
            mapped += 1
        rows.append(Row(msg=msg, uid=uid, row_id=row_id, src=src))
    stats = {
        "request_rows": len(body),
        "stored_rows": len(stored),
        "mapped": mapped,
        "unmapped": len(body) - mapped,
        "stored_skipped": skipped,
    }
    return rows, stats


def leading_unmapped(rows: Sequence[Row]) -> int:
    """How many rows at the start have no stored identity (prefill). They are always kept."""
    head = 0
    while head < len(rows) and not rows[head].has_id:
        head += 1
    return head


def group_ranges(rows: Sequence[Row], start: int = 0) -> list[tuple[int, int]]:
    """Half-open index ranges that a cut may not split: an assistant tool call with its results."""
    groups: list[tuple[int, int]] = []
    n = len(rows)
    idx = start
    while idx < n:
        msg = rows[idx].msg
        end = idx + 1
        calls = msg.get("tool_calls")
        if msg.get("role") == "assistant" and isinstance(calls, list) and calls:
            while end < n and rows[end].msg.get("role") == "tool":
                end += 1
        groups.append((idx, end))
        idx = end
    return groups


def overlap_budget_tokens(context_length: int, cfg: SlideConfig) -> int:
    """Carried-tail budget: ``overlap_max_fraction`` of the window, capped at ``overlap_max_tokens``."""
    if context_length and context_length > 0:
        scaled = int(context_length * cfg.overlap_max_fraction)
        return max(512, min(cfg.overlap_max_tokens, scaled))
    return cfg.overlap_max_tokens


def _tool_name(row: Row) -> str:
    src = row.src or {}
    return str(row.msg.get("name") or src.get("name") or src.get("tool_name") or "tool")


def collect_dropped_tools(
    rows: Sequence[Row],
    *,
    head: int,
    cursor_idx: int,
    limit: int = MAX_DROPPED_TOOL_REFS,
) -> tuple[list[DroppedToolRef], int]:
    """Collect a bounded chronological list of dropped tool results behind ``cursor_idx``."""
    found: list[DroppedToolRef] = []
    for row in rows[head:cursor_idx]:
        if row.msg.get("role") != "tool" or not row.has_id:
            continue
        chars = len(_row_text(row))
        found.append(
            DroppedToolRef(
                tool_name=_tool_name(row),
                uid=row.uid,
                row_id=row.row_id,
                chars=chars,
            )
        )
    total = len(found)
    listed = found[-limit:] if limit > 0 and total > limit else found
    return listed, total


def stub_for(row: Row, *, session_id: str, threshold_tokens: int) -> Optional[dict[str, Any]]:
    """The stub that replaces a large tool result in the carried tail, or None to send it verbatim.

    The text depends only on the row's own content and id, so the same row always yields the same
    bytes. A row with no stored id is never stubbed: the stub would point nowhere.
    """
    msg = row.msg
    if msg.get("role") != "tool" or not row.has_id:
        return None
    content = msg.get("content")
    if is_stub(content):
        return None
    est = estimate_message_tokens(msg)
    if est <= threshold_tokens:
        return None
    tool_name = _tool_name(row)
    ref = f'message_uid="{row.uid}"' if row.uid else f"row_id={row.row_id}"
    stub = {k: v for k, v in msg.items() if k != "content"}
    stub["content"] = (
        f"{STUB_PREFIX} '{tool_name}' result omitted from this frame (~{est} est. tokens). "
        f'Read the exact text with {FETCH_TOOL}(session_id="{session_id}", {ref}). '
        f"If truncated, call {FETCH_TOOL} again with offset=next_offset to read the next page.]"
    )
    return stub


def locate_cursor(
    rows: Sequence[Row], head: int, cursor_uid: Optional[str], cursor_row_id: Optional[int]
) -> Optional[int]:
    """Index of the first row the frame keeps, or None when the cursor row cannot be placed.

    By uid first. When the cursor row is not in the request (the gateway loaded only the newest rows,
    or Hermes dropped it from the replay), stored row ids still order the rows: the frame starts at the
    first row stored at or after the cursor.
    """
    if cursor_uid:
        for idx in range(head, len(rows)):
            if rows[idx].uid == cursor_uid:
                return idx
    if cursor_row_id is not None:
        for idx in range(head, len(rows)):
            row_id = rows[idx].row_id
            if row_id is not None and row_id >= cursor_row_id:
                # Never open a frame on a tool result whose call was left behind.
                while idx < len(rows) - 1 and rows[idx].msg.get("role") == "tool":
                    idx += 1
                return idx
    return None


def locate_boundary(
    rows: Sequence[Row], cursor_idx: int, boundary_uid: Optional[str], boundary_row_id: Optional[int]
) -> Optional[int]:
    """Index of the last carried-tail row, or None when nothing in the frame is carried tail."""
    if boundary_uid:
        for idx in range(len(rows) - 1, cursor_idx - 1, -1):
            if rows[idx].uid == boundary_uid:
                return idx
    if boundary_row_id is not None:
        for idx in range(len(rows) - 1, cursor_idx - 1, -1):
            row_id = rows[idx].row_id
            if row_id is not None and row_id <= boundary_row_id:
                return idx
    return None


def plan_slide(
    rows: Sequence[Row],
    *,
    head: int,
    prev_cursor_idx: Optional[int],
    context_length: int,
    cfg: SlideConfig,
    session_id: str,
) -> SlidePlan:
    """Choose the cursor and boundary for a cut made on this request.

    A request that ends on tool results is mid-turn: that last tool group is live work and stays
    verbatim. Everything before it is the carried tail. Walking back from the newest carried group,
    groups are kept (tool results priced as stubs) until the overlap budget is spent. The newest
    carried group is always kept, and the cursor never moves backward.
    """
    groups = group_ranges(rows, head)
    if not groups:
        raise FrameError("the request holds no stored conversation rows")

    in_flight = rows[-1].msg.get("role") == "tool"
    carried = groups[:-1] if in_flight else groups
    floor = prev_cursor_idx if prev_cursor_idx is not None else head
    budget = max(256, overlap_budget_tokens(context_length, cfg) - HEADER_RESERVE_TOKENS)

    start_group: Optional[int] = None
    used = 0
    for gi in range(len(carried) - 1, -1, -1):
        a, b = carried[gi]
        if a < floor:
            break
        cost = 0
        for idx in range(a, b):
            stub = stub_for(rows[idx], session_id=session_id, threshold_tokens=cfg.tool_stub_threshold_tokens)
            cost += estimate_message_tokens(stub if stub is not None else rows[idx].msg)
        if start_group is not None and used + cost > budget:
            break
        used += cost
        start_group = gi

    # The frame must open on a row with a stored id (so the cursor survives a restart) that is not a
    # tool result. Prefer the budgeted start; failing that the next newer group (a smaller frame),
    # then the nearest older one that is still at or after the previous cursor (a larger frame).
    newer = (carried[start_group:] if start_group is not None else []) + (groups[-1:] if in_flight else [])
    first_newer = newer[0][0] if newer else len(rows)
    older = [g for g in reversed(groups) if floor <= g[0] < first_newer]
    cursor_idx: Optional[int] = None
    for a, _b in newer + older:
        if rows[a].has_id and rows[a].msg.get("role") != "tool":
            cursor_idx = a
            break
    if cursor_idx is None:
        raise FrameError("no row with a stored id can open the frame")

    boundary_idx: Optional[int] = None
    if carried and carried[-1][1] > cursor_idx:
        idx = carried[-1][1] - 1
        while idx >= cursor_idx and not rows[idx].has_id:
            idx -= 1
        boundary_idx = idx if idx >= cursor_idx else None
    return SlidePlan(cursor_idx=cursor_idx, boundary_idx=boundary_idx, carried_tokens=used)


def _clip(text: str, limit: int = CLIP_CHARS) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 3] + "..."


def _row_text(row: Row) -> str:
    """The row's own text. The stored row is preferred: request content may carry injected context."""
    source = row.src if row.src is not None else row.msg
    return extract_text_for_sizing(source.get("content")).strip()


def _is_substantive_request(text: str) -> bool:
    if not text or is_frame_header(text):
        return False
    lowered = text.lower().strip(" .!?")
    if lowered in _CONTINUATIONS:
        return False
    return len(text) >= 12 and len(text.split()) >= 3


def pick_task(rows: Sequence[Row]) -> Optional[str]:
    """The newest user message that states a request, skipping bare continuations."""
    for row in reversed(rows):
        if row.msg.get("role") != "user":
            continue
        text = _row_text(row)
        if _is_substantive_request(text):
            return _clip(text)
    return None


def pick_continue(rows: Sequence[Row]) -> Optional[str]:
    """The model's own newest text: where the work left off."""
    for row in reversed(rows):
        if row.msg.get("role") != "assistant":
            continue
        text = _row_text(row)
        if text and not text.startswith(_HARNESS_ROW_PREFIXES):
            return _clip(text)
    return None


def first_user_text_from_store(persistence: Any, session_id: str) -> Optional[str]:
    """Fallback task: the session's first stored user message, read from disk."""
    if persistence is None or not session_id:
        return None
    try:
        from persistence.conversation.messages import TranscriptRead

        for row in persistence.messages.read_transcript(session_id, TranscriptRead(limit=10, offset=0)):
            if getattr(row, "role", None) == "user":
                text = extract_text_for_sizing(getattr(row, "content", None)).strip()
                if text and not is_frame_header(text):
                    return _clip(text)
    except Exception:
        return None
    return None


def count_carried_stubs(
    rows: Sequence[Row],
    *,
    cursor_idx: int,
    boundary_idx: Optional[int],
    session_id: str,
    threshold_tokens: int,
) -> int:
    """Count large tool results inside the carried tail that ``build_frame`` replaces with stubs."""
    if boundary_idx is None or boundary_idx < cursor_idx:
        return 0
    return sum(
        1
        for idx in range(cursor_idx, boundary_idx + 1)
        if stub_for(rows[idx], session_id=session_id, threshold_tokens=threshold_tokens) is not None
    )


def render_header(
    *,
    session_id: str,
    profile: str,
    slide_count: int,
    peak_tokens: int,
    context_length: int,
    task: str,
    cont: Optional[str],
    dropped_count: int,
    stubbed_count: int = 0,
    dropped_tools: Sequence[DroppedToolRef] = (),
    dropped_tools_total: Optional[int] = None,
) -> str:
    """The overlap message. Rendered once per cut and stored, so every later request replays it exactly."""
    pointer = f"@session:{profile or 'default'}/{session_id}"
    cut = f"{peak_tokens:,} of {context_length:,} tokens" if context_length > 0 else f"{peak_tokens:,} tokens"
    lines = [
        f"{HEADER_PREFIX} #{slide_count} | cut at {cut}]",
        f"Task: {task}",
    ]
    if cont:
        lines.append(f"Continue: {cont}")
    if stubbed_count > 0 and dropped_count > 0:
        history_line = (
            f"History: the {dropped_count} message(s) before this frame, and the {stubbed_count} "
            f"tool result(s) shown as slide stubs, stay verbatim on disk at {pointer}."
        )
    elif stubbed_count > 0:
        history_line = (
            f"History: the {stubbed_count} tool result(s) shown as slide stubs "
            f"stay verbatim on disk at {pointer}."
        )
    else:
        history_line = (
            f"History: the {dropped_count} message(s) before this frame stay verbatim on disk at {pointer}."
        )
    lines.append(history_line)
    if dropped_tools:
        lines.append(f"Dropped tool results behind cursor (stored on disk; fetch with {FETCH_TOOL}):")
        for ref in dropped_tools:
            id_part = f'message_uid="{ref.uid}"' if ref.uid else f"row_id={ref.row_id}"
            lines.append(f"- {ref.tool_name}: {id_part} (behind cursor, {ref.chars:,} chars)")
        if dropped_tools_total is not None and dropped_tools_total > len(dropped_tools):
            omitted = dropped_tools_total - len(dropped_tools)
            lines.append(
                f"({omitted} older dropped tool result(s) behind cursor omitted; "
                f"showing latest {len(dropped_tools)} of {dropped_tools_total})"
            )
    lines.append(
        f'Read exact text with {FETCH_TOOL}(session_id="{session_id}", message_uid=..., offset=0). '
        f"If truncated, call {FETCH_TOOL} again with offset=next_offset to read the next page. "
        "Fetch omitted details; do not reconstruct them from memory."
    )
    return "\n".join(lines)


def build_frame(
    system_msgs: Sequence[dict[str, Any]],
    rows: Sequence[Row],
    *,
    head: int,
    cursor_idx: int,
    boundary_idx: Optional[int],
    header_text: str,
    session_id: str,
    cfg: SlideConfig,
) -> FrameBuildResult:
    """System rows, prefill rows, the stored header, then every row from the cursor on.

    Rows up to the boundary are carried tail (large tool results stubbed). Rows after it are sent as
    Hermes built them. No input is modified.
    """
    out: list[dict[str, Any]] = list(system_msgs)
    out.extend(row.msg for row in rows[:head])
    out.append({"role": "user", "content": header_text})
    stubbed = 0
    for idx in range(cursor_idx, len(rows)):
        row = rows[idx]
        stub = None
        if boundary_idx is not None and idx <= boundary_idx:
            stub = stub_for(row, session_id=session_id, threshold_tokens=cfg.tool_stub_threshold_tokens)
        if stub is not None:
            stubbed += 1
            out.append(stub)
        else:
            out.append(row.msg)
    full = list(system_msgs) + [row.msg for row in rows]
    return FrameBuildResult(
        messages=out,
        full_msg_count=len(full),
        frame_msg_count=len(out),
        dropped_msg_count=max(0, cursor_idx - head),
        stubbed_tool_count=stubbed,
        est_full_tokens=estimate_messages_tokens(full),
        est_frame_tokens=estimate_messages_tokens(out),
    )


def emergency_tail(
    request_messages: Sequence[Mapping[str, Any]],
    *,
    context_length: int,
    cfg: SlideConfig,
    session_id: str,
    profile: str,
    reason: str,
) -> list[dict[str, Any]]:
    """A bounded request built without the store and without ids.

    Used only when the normal frame cannot be built. It keeps the system rows and the newest whole
    groups that fit the overlap budget, so an engine fault can never send the whole transcript to a
    provider that would truncate it silently.
    """
    system_msgs, body = split_system_and_body(request_messages)
    rows = [Row(msg=m, uid=None, row_id=None, src=None) for m in body]
    groups = group_ranges(rows)
    budget = max(256, overlap_budget_tokens(context_length, cfg) - HEADER_RESERVE_TOKENS)
    start = len(rows)
    used = 0
    for a, b in reversed(groups):
        cost = sum(estimate_message_tokens(rows[idx].msg) for idx in range(a, b))
        if start < len(rows) and used + cost > budget:
            break
        used += cost
        start = a
    while start < len(rows) - 1 and rows[start].msg.get("role") == "tool":
        start += 1
    pointer = f"@session:{profile or 'default'}/{session_id}" if session_id else "the session transcript"
    header = (
        f"{HEADER_PREFIX} | emergency tail]\n"
        f"The Local Attention Layer could not build its normal frame ({_clip(reason, 160)}). This request carries only the "
        f"newest {len(rows) - start} message(s); {start} earlier message(s) stay verbatim on disk at {pointer}.\n"
        f"Read exact text with {FETCH_TOOL} (call again with offset=next_offset if truncated). Fetch omitted details; do not reconstruct them from memory."
    )
    return list(system_msgs) + [{"role": "user", "content": header}] + [row.msg for row in rows[start:]]
