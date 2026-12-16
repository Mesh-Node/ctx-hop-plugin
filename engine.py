"""SlideEngine: a stepped sliding attention window implemented as a Hermes ContextEngine.

The transcript on disk is the memory. The request Hermes sends is the attention frame. This engine
never rewrites the transcript; it only chooses which stored rows each request carries.

Per provider call Hermes runs ``select_context()`` (before the call) and ``update_from_response()``
(after it). The second records billed prompt tokens and arms a slide when the peak passes the
threshold. The first performs an armed slide - it picks a new cursor and boundary and renders the
header - and otherwise replays the frame those three stored values describe.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from agent.context_engine import ContextEngine

from .config import PLUGIN_NAME, SlideConfig, load_slide_config, profile_name_from_home, resolve_hermes_home
from .frame import (
    FrameError,
    align_rows,
    build_frame,
    collect_dropped_tools,
    count_carried_stubs,
    emergency_tail,
    first_user_text_from_store,
    leading_unmapped,
    locate_boundary,
    locate_cursor,
    pick_continue,
    pick_task,
    plan_slide,
    render_header,
    split_system_and_body,
)
from .protocol import FETCH_TOOL, HEADER_PREFIX
from .metrics import (
    confirms_suspect,
    decide,
    estimate_messages_tokens,
    estimate_request_chars,
    extract_text_for_sizing,
    is_usage_spike,
    prompt_tokens_of,
    threshold_tokens_for,
    truncation_reason,
)
from .state import FrameLogger, SlideStateStore, SessionCursorState

logger = logging.getLogger("hermes.local_attention_layer")

DEFAULT_TASK = "Continue the active task."
# Clean readings after which a truncation flag is cleared.
TRUNCATION_CLEAR_AFTER = 3

_SLIDE_FETCH_TOOL_SCHEMA: dict[str, Any] = {
    "name": FETCH_TOOL,
    "description": (
        "Fetch verbatim messages from a session transcript on disk by message_uid or row_id "
        "when an earlier tool result or turn was omitted from the current attention frame "
        "(use a message_uid from a slide stub or the dropped-tool list in the slide frame header). "
        "If truncated is true, call again with offset=next_offset to read subsequent pages."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "session_id": {
                "type": "string",
                "description": "Session ID to inspect (defaults to the active session).",
            },
            "message_uid": {
                "type": "string",
                "description": "32-hex message_uid from a slide stub, cursor, or dropped-tool list in the header.",
            },
            "row_id": {
                "type": "integer",
                "description": "Numeric SQLite row_id from a slide stub or header.",
            },
            "around": {
                "type": "integer",
                "description": "Number of neighboring messages to include before and after the match (0-5).",
                "default": 0,
            },
            "offset": {
                "type": "integer",
                "description": (
                    "Character offset into the target message content to start reading from (default 0). "
                    "When truncated is true, pass next_offset to read the next page."
                ),
                "default": 0,
            },
            "max_chars": {
                "type": "integer",
                "description": "Maximum characters returned per message content (default 12000, max 32000).",
                "default": 12000,
            },
        },
        "required": [],
    },
}


def _opens_turn(messages: Any) -> bool:
    """True when the request ends on the person's message: the first call of a user turn."""
    for msg in reversed(messages or ()):
        if isinstance(msg, Mapping) and msg.get("role") != "system":
            return msg.get("role") == "user"
    return False


def _derive_home_from_persistence(persistence: Any, fallback_home: Optional[Path]) -> Path:
    scope = getattr(persistence, "scope", None)
    profile_dir = getattr(scope, "profile_dir", None)
    if profile_dir:
        return Path(profile_dir).expanduser().resolve()
    return resolve_hermes_home(fallback_home)


class _Side:
    """The live half or the dry-run (``shadow_``) half of one session's stored frame."""

    def __init__(self, state: SessionCursorState, shadow: bool):
        self._state = state
        self._prefix = "shadow_" if shadow else ""

    def get(self, name: str) -> Any:
        return getattr(self._state, self._prefix + name)

    def set(self, name: str, value: Any) -> None:
        setattr(self._state, self._prefix + name, value)

    @property
    def has_cursor(self) -> bool:
        return self.get("cursor_uid") is not None or self.get("cursor_row_id") is not None


class SlideEngine(ContextEngine):
    """Deterministic stepped sliding attention window over verbatim session transcripts."""

    emit_automatic_compaction_status: bool = False

    def __init__(self, *, hermes_home: Optional[Path | str] = None, config: Optional[SlideConfig] = None):
        self._hermes_home: Path = resolve_hermes_home(hermes_home)
        self._profile: str = profile_name_from_home(self._hermes_home)
        self._cfg: SlideConfig = config or load_slide_config(self._hermes_home)
        self._store: SlideStateStore = SlideStateStore(self._hermes_home)
        self._frame_log: FrameLogger = FrameLogger(self._hermes_home, max_bytes=self._cfg.log_max_bytes)

        self._session_id: str = ""
        # A fork that shares its parent's session (background review) is bound with an empty session
        # id. It reads the parent's frame and never writes to it.
        self._detached: bool = False
        self._parent_session_id: str = ""
        self._persistence: Any = None
        self._session_db: Any = None
        # Size of the request this engine last let through, as sent (the frame in active mode).
        self._sent_chars: Optional[int] = None
        # Dry run only: estimated frame tokens / estimated full tokens for the last request.
        self._shadow_ratio: float = 1.0
        # Last state read from or written to the store; used when the store cannot be read.
        self._cached_state: Optional[SessionCursorState] = None
        self._mode_hint: Optional[str] = None
        # Readings this instance has taken for its session. The first is a baseline: the reading before
        # it may come from an agent that replayed reasoning this one cannot (a gateway restart).
        self._readings: int = 0
        # Whether the request being sent opens a user turn.
        self._turn_start: bool = False

        self.last_prompt_tokens: int = 0
        self.last_completion_tokens: int = 0
        self.last_total_tokens: int = 0
        self.context_length: int = 0
        self.threshold_percent: float = self._cfg.threshold_fraction
        self.threshold_tokens: int = 0
        # A slide is not a compression: the transcript is never rewritten. Hermes shows
        # compression_count as "Compressions: N" in Desktop and /usage, so it stays 0.
        # The slide count lives in state.sqlite3, frames.jsonl and /slide status.
        self.compression_count: int = 0

    @property
    def name(self) -> str:
        return PLUGIN_NAME

    # ------------------------------------------------------------------ lifecycle

    def clone_for_agent(self) -> "SlideEngine":
        """Return a per-agent engine without deepcopying SQLite/threading locks."""
        clone = SlideEngine(hermes_home=self._hermes_home, config=self._cfg)
        clone.context_length = self.context_length
        clone.threshold_percent = self.threshold_percent
        clone.threshold_tokens = self.threshold_tokens
        return clone

    def _rebind_home(self, home: Path) -> None:
        resolved = home.resolve()
        if resolved == self._hermes_home:
            return
        self._hermes_home = resolved
        self._profile = profile_name_from_home(resolved)
        self._cfg = load_slide_config(resolved)
        self._store = SlideStateStore(resolved)
        self._frame_log = FrameLogger(resolved, max_bytes=self._cfg.log_max_bytes)
        self._cached_state = None
        self.threshold_percent = self._cfg.threshold_fraction
        self.threshold_tokens = threshold_tokens_for(
            self.context_length, self._cfg.ratio_num, self._cfg.ratio_den
        )

    def _attach(self, session_id: str) -> None:
        """Bind to a session this engine owns: it reads and writes that session's frame."""
        if str(session_id) != self._session_id or self._detached:
            self._sent_chars = None
            self._shadow_ratio = 1.0
            self._readings = 0
        self._session_id = str(session_id)
        self._detached = False
        self._parent_session_id = ""
        self._cached_state = None
        try:
            state = self._store.get(self._session_id)
        except Exception as exc:
            logger.warning("could not read frame state for session=%s: %s", self._session_id, exc)
            return
        if state is None:
            return
        self._cached_state = copy.copy(state)
        self._mode_hint = self._effective_mode(state)
        self.last_prompt_tokens = max(0, state.last_prompt_tokens)
        if self.context_length == 0 and state.context_length > 0:
            self.context_length = state.context_length
            self.threshold_tokens = threshold_tokens_for(
                self.context_length, self._cfg.ratio_num, self._cfg.ratio_den
            )

    def _detach(self) -> None:
        """Bound with no session id: a fork. Keep the parent's id for read-only use."""
        if self._session_id:
            self._parent_session_id = self._session_id
        self._session_id = ""
        self._detached = True
        self._cached_state = None
        self._sent_chars = None

    def bind_session_state(
        self, session_db: Any = None, session_id: str = "", *, persistence: Any = None, **_ignored: Any
    ) -> None:
        """Bind storage handles. An empty ``session_id`` detaches the engine (see ``_detach``)."""
        self._session_db = session_db
        if persistence is not None:
            self._persistence = persistence
            self._rebind_home(_derive_home_from_persistence(persistence, self._hermes_home))
        if session_id:
            self._attach(str(session_id))
        else:
            self._detach()

    def on_session_start(self, session_id: str, **kwargs: Any) -> None:
        home = kwargs.get("hermes_home")
        if home:
            self._rebind_home(Path(home))
        if session_id:
            self._attach(str(session_id))

    def on_session_reset(self) -> None:
        """/new or /reset: clear in-memory counters only.

        The stored frame belongs to the session id it was cut for. A session that is ended here can be
        resumed later, and it needs its cursor then. ``/slide reset`` is the explicit way to clear one.
        """
        super().on_session_reset()
        self._sent_chars = None
        self._shadow_ratio = 1.0

    def update_model(
        self,
        model: str,
        context_length: int,
        base_url: str = "",
        api_key: str = "",
        provider: str = "",
        api_mode: str = "",
    ) -> None:
        del model, base_url, api_key, provider, api_mode
        self.context_length = max(0, int(context_length or 0))
        self.threshold_percent = self._cfg.threshold_fraction
        self.threshold_tokens = threshold_tokens_for(
            self.context_length, self._cfg.ratio_num, self._cfg.ratio_den
        )

    # ------------------------------------------------------------------ state helpers

    def _effective_mode(self, state: Optional[SessionCursorState]) -> str:
        if state is not None and state.mode_override in {"dry_run", "active"}:
            return state.mode_override
        return self._cfg.mode

    def _read_state(self) -> SessionCursorState:
        """The session's stored state; the last known copy when the store cannot be read."""
        try:
            state = self._store.get_or_create(self._session_id, profile=self._profile)
        except Exception as exc:
            if self._cached_state is None or self._cached_state.session_id != self._session_id:
                raise
            logger.warning("state store unreadable (%s); using the last known frame", exc)
            return copy.copy(self._cached_state)
        self._cached_state = copy.copy(state)
        return state

    def _write_state(self, state: SessionCursorState) -> bool:
        """Persist the state. A failed write keeps the new state in memory so this process carries on."""
        self._cached_state = copy.copy(state)
        try:
            self._store.upsert(state)
            return True
        except Exception as exc:
            logger.warning("could not persist frame state for session=%s: %s", state.session_id, exc)
            return False

    def _log(self, record: dict[str, Any]) -> None:
        try:
            self._frame_log.append({"ts": round(time.time(), 3), **record})
        except Exception:
            pass

    def _window(self, state: Optional[SessionCursorState]) -> int:
        """The window of the model this engine is serving; the stored one only when that is unknown."""
        return self.context_length or (state.context_length if state is not None else 0)

    def _log_armed(self, state: SessionCursorState, shadow: bool, source: str) -> None:
        logger.info("slide armed on session=%s by %s%s", state.session_id, source, " (dry run)" if shadow else "")
        self._log({"event": "slide_armed", "session_id": state.session_id, "profile": state.profile,
                   "source": source, "shadow": shadow})

    def _truncation_check(
        self,
        state: SessionCursorState,
        first_reading: bool,
        turn_start: bool,
        prev_tokens: Optional[int],
        prev_chars: Optional[int],
        prompt: int,
        curr_chars: Optional[int],
    ) -> Optional[str]:
        """This reading's truncation verdict, and the life of the flag on the session.

        Providers bill reasoning the request text does not show: Opus 4.5 and later keep earlier turns'
        thinking, other models drop it when a new turn starts, and an agent rebuilt after a restart
        replays none. So the first reading of this engine instance is a baseline, the first call of a
        new user turn is compared with the previous turn's first call, and any other call with the call
        before it. A flag records its time and clears after TRUNCATION_CLEAR_AFTER clean readings.
        """
        base_tokens, base_chars = prev_tokens, prev_chars
        if first_reading:
            trunc = None
        elif turn_start:
            base_tokens, base_chars = state.turn_start_prompt_tokens or None, state.turn_start_request_chars
            trunc = truncation_reason(base_tokens, base_chars, prompt, curr_chars) if base_tokens else None
        else:
            trunc = truncation_reason(base_tokens, base_chars, prompt, curr_chars)
        if trunc:
            state.last_truncation_reason = trunc
            state.last_truncation_at = time.time()
            state.truncation_clean_readings = 0
            logger.warning(
                "detected likely silent truncation (%s) on session=%s: tokens %s->%s chars %s->%s",
                trunc, self._session_id, base_tokens, prompt, base_chars, curr_chars,
            )
        elif state.last_truncation_reason and not first_reading:
            state.truncation_clean_readings += 1
            if state.truncation_clean_readings >= TRUNCATION_CLEAR_AFTER:
                state.last_truncation_reason = None
                state.last_truncation_at = None
                state.truncation_clean_readings = 0
        return trunc

    # ------------------------------------------------------------------ usage

    def update_from_response(self, usage: dict[str, Any]) -> None:
        """Record billed tokens, run the spike and truncation guards, and arm a slide above the threshold."""
        if not isinstance(usage, dict):
            usage = {}
        prompt = prompt_tokens_of(usage) or 0
        try:
            completion = int(usage.get("completion_tokens") or 0)
            total = int(usage.get("total_tokens") or (prompt + completion))
        except (TypeError, ValueError):
            completion, total = 0, prompt

        self.last_prompt_tokens = prompt
        self.last_completion_tokens = completion
        self.last_total_tokens = total

        if self._detached or not self._session_id or prompt <= 0:
            return
        try:
            self._record_usage(prompt)
        except Exception as exc:
            # Hermes calls this inside the turn loop; a bookkeeping fault must not fail the turn.
            logger.warning("usage bookkeeping failed on session=%s: %s", self._session_id, exc)
            self._log({"event": "usage_error", "session_id": self._session_id, "error": f"{type(exc).__name__}: {exc}"})

    def _record_usage(self, prompt: int) -> None:
        state = self._read_state()
        mode = self._effective_mode(state)
        self._mode_hint = mode
        shadow = mode == "dry_run"
        window = self._window(state)
        if window > 0:
            state.context_length = window

        # Both pairs are (billed prompt tokens, size of the request that produced them): the last
        # trusted reading, and this one.
        prev_tokens = state.last_prompt_tokens or None
        prev_chars = state.last_request_chars
        curr_chars = self._sent_chars
        first_reading = self._readings == 0
        turn_start = self._turn_start
        self._readings += 1

        trunc = self._truncation_check(state, first_reading, turn_start, prev_tokens, prev_chars, prompt, curr_chars)

        suspect = None
        if state.suspect_json:
            try:
                suspect = json.loads(state.suspect_json)
            except ValueError:
                suspect = None
        trusted = True
        if is_usage_spike(prev_tokens, prev_chars, prompt, curr_chars):
            if suspect and confirms_suspect(suspect, prompt, curr_chars):
                state.suspect_json = None
            else:
                state.suspect_json = json.dumps({"tokens": prompt, "chars": curr_chars})
                trusted = False
        else:
            state.suspect_json = None

        # In a dry run the real request is never shortened, so billed tokens keep climbing after a
        # shadow slide. Scale them by the shadow frame's share of the request to estimate what the
        # frame would have been billed; that is what decides the next shadow slide.
        effective = int(prompt * self._shadow_ratio) if shadow else prompt
        verdict = "unknown"
        armed = False
        if trusted:
            state.last_prompt_tokens = prompt
            state.last_request_chars = curr_chars
            if turn_start:
                state.turn_start_prompt_tokens = prompt
                state.turn_start_request_chars = curr_chars
            elif first_reading:
                # A baseline taken inside a turn: the next turn start has no reading of this engine to
                # be compared with, so it starts its own.
                state.turn_start_prompt_tokens = 0
                state.turn_start_request_chars = None
            if effective > state.peak_prompt_tokens:
                state.peak_prompt_tokens = effective
            verdict = decide(state.peak_prompt_tokens, window, self._cfg.ratio_num, self._cfg.ratio_den)
            side = _Side(state, shadow)
            if verdict == "over" and not side.get("pending_slide"):
                side.set("pending_slide", True)
                side.set("pending_slide_source", "threshold")
                armed = True

        self._write_state(state)
        self._log(
            {
                "event": "usage",
                "session_id": self._session_id,
                "profile": state.profile,
                "mode": mode,
                "prompt_tokens": prompt,
                "frame_prompt_tokens": effective,
                "request_chars": curr_chars,
                "peak_prompt_tokens": state.peak_prompt_tokens,
                "context_length": window,
                "ratio": round(state.peak_prompt_tokens / window, 4) if window else None,
                "decision": verdict,
                "trusted": trusted,
                "truncation_reason": trunc,
                "pending_slide": bool(_Side(state, shadow).get("pending_slide")),
            }
        )
        if armed:
            self._log_armed(state, shadow, "threshold")

    # ------------------------------------------------------------------ selection

    def select_context(
        self,
        request_messages: list[dict[str, Any]],
        *,
        conversation_messages: list[dict[str, Any]] | None = None,
        incoming_message: dict[str, Any] | None = None,
        budget_tokens: int = 0,
    ) -> list[dict[str, Any]] | None:
        """The frame for this request, or None to send it unchanged.

        Hermes treats an exception here as "send the full request". After a slide the full request no
        longer fits the window, so every fault is caught and answered with a bounded request instead.
        """
        del incoming_message
        self._turn_start = _opens_turn(request_messages)
        try:
            if budget_tokens and budget_tokens > 0 and self.context_length == 0:
                self.context_length = int(budget_tokens)
                self.threshold_tokens = threshold_tokens_for(
                    self.context_length, self._cfg.ratio_num, self._cfg.ratio_den
                )
            if self._detached:
                return self._select_detached(request_messages, conversation_messages)
            if not self._session_id:
                self._sent_chars = estimate_request_chars(request_messages)
                return None
            return self._select(request_messages, conversation_messages)
        except Exception as exc:
            return self._select_failed(request_messages, exc)

    def _select(
        self,
        request_messages: list[dict[str, Any]],
        conversation_messages: Optional[list[dict[str, Any]]],
    ) -> list[dict[str, Any]] | None:
        state = self._read_state()
        mode = self._effective_mode(state)
        self._mode_hint = mode
        shadow = mode == "dry_run"
        side = _Side(state, shadow)
        pending = bool(side.get("pending_slide"))

        if not side.has_cursor and not pending:
            # Nothing has been cut and nothing is due: the request goes out as Hermes built it.
            self._sent_chars = estimate_request_chars(request_messages)
            self._shadow_ratio = 1.0
            return None

        window = self._window(state)
        system_msgs, body = split_system_and_body(request_messages)
        rows, align = align_rows(body, conversation_messages)
        if align["mapped"] == 0:
            raise FrameError("no request row could be matched to a stored row id")
        head = leading_unmapped(rows)

        cursor_idx = (
            locate_cursor(rows, head, side.get("cursor_uid"), side.get("cursor_row_id")) if side.has_cursor else None
        )
        reason: Optional[str] = None
        if pending:
            reason = side.get("pending_slide_source") or "armed"
        elif cursor_idx is None:
            # The stored cursor names a row this request no longer contains and no later row can be
            # ordered against it. Cut a new frame now instead of sending everything.
            reason = "cursor_lost"

        boundary_idx: Optional[int]
        dropped_tools = []
        dropped_tools_total = 0
        if reason is not None:
            plan = plan_slide(
                rows,
                head=head,
                prev_cursor_idx=cursor_idx,
                context_length=window,
                cfg=self._cfg,
                session_id=self._session_id,
            )
            cursor_idx, boundary_idx = plan.cursor_idx, plan.boundary_idx
            cursor_row = rows[cursor_idx]
            boundary_row = rows[boundary_idx] if boundary_idx is not None else None
            task = (
                pick_task(rows)
                or (state.task_anchor or "").strip()
                or first_user_text_from_store(self._persistence, self._session_id)
                or DEFAULT_TASK
            )
            slide_count = int(side.get("slide_count") or 0) + 1
            peak_at_cut = int(state.peak_prompt_tokens or 0)
            dropped_tools, dropped_tools_total = collect_dropped_tools(
                rows, head=head, cursor_idx=cursor_idx
            )
            stubbed_count = count_carried_stubs(
                rows,
                cursor_idx=cursor_idx,
                boundary_idx=boundary_idx,
                session_id=self._session_id,
                threshold_tokens=self._cfg.tool_stub_threshold_tokens,
            )
            side.set("cursor_uid", cursor_row.uid)
            side.set("cursor_row_id", cursor_row.row_id)
            side.set("boundary_uid", boundary_row.uid if boundary_row is not None else None)
            side.set("boundary_row_id", boundary_row.row_id if boundary_row is not None else None)
            side.set(
                "header_text",
                render_header(
                    session_id=self._session_id,
                    profile=state.profile,
                    slide_count=slide_count,
                    peak_tokens=peak_at_cut,
                    context_length=window,
                    task=task,
                    cont=pick_continue(rows),
                    dropped_count=max(0, cursor_idx - head),
                    stubbed_count=stubbed_count,
                    dropped_tools=dropped_tools,
                    dropped_tools_total=dropped_tools_total,
                ),
            )
            side.set("slide_count", slide_count)
            side.set("pending_slide", False)
            side.set("pending_slide_source", None)
            side.set("last_slide_at", time.time())
            side.set("slide_peak_tokens", peak_at_cut)
            state.task_anchor = task
            state.peak_prompt_tokens = 0
        else:
            assert cursor_idx is not None
            boundary_idx = locate_boundary(rows, cursor_idx, side.get("boundary_uid"), side.get("boundary_row_id"))

        header_text = side.get("header_text") or f"{HEADER_PREFIX} | session {self._session_id}]"
        header_sha256 = hashlib.sha256(header_text.encode("utf-8")).hexdigest()[:16]
        frame = build_frame(
            system_msgs,
            rows,
            head=head,
            cursor_idx=cursor_idx,
            boundary_idx=boundary_idx,
            header_text=header_text,
            session_id=self._session_id,
            cfg=self._cfg,
        )
        persisted = self._write_state(state) if reason is not None else True
        frame_record: dict[str, Any] = {
            "event": "frame",
            "session_id": self._session_id,
            "profile": state.profile,
            "mode": mode,
            "did_slide": reason is not None,
            "slide_reason": reason,
            "persisted": persisted,
            "cursor_uid": side.get("cursor_uid"),
            "cursor_row_id": side.get("cursor_row_id"),
            "boundary_uid": side.get("boundary_uid"),
            "boundary_row_id": side.get("boundary_row_id"),
            "slide_count": side.get("slide_count"),
            "full_msg_count": frame.full_msg_count,
            "frame_msg_count": frame.frame_msg_count,
            "dropped_msg_count": frame.dropped_msg_count,
            "stubbed_tool_count": frame.stubbed_tool_count,
            "est_full_tokens": frame.est_full_tokens,
            "est_frame_tokens": frame.est_frame_tokens,
            "context_length": window,
            "header_sha256": header_sha256,
            "align": align,
        }
        if reason is not None:
            frame_record["header_text"] = header_text
            frame_record["dropped_tools"] = [
                {
                    "tool_name": d.tool_name,
                    "message_uid": d.uid,
                    "row_id": d.row_id,
                    "chars": d.chars,
                }
                for d in dropped_tools
            ]
            frame_record["dropped_tools_total"] = dropped_tools_total
        self._log(frame_record)

        if shadow:
            self._sent_chars = estimate_request_chars(request_messages)
            self._shadow_ratio = frame.est_frame_tokens / frame.est_full_tokens if frame.est_full_tokens > 0 else 1.0
            return None
        self._sent_chars = estimate_request_chars(frame.messages)
        return frame.messages

    def _select_detached(
        self,
        request_messages: list[dict[str, Any]],
        conversation_messages: Optional[list[dict[str, Any]]],
    ) -> list[dict[str, Any]] | None:
        """A fork's request: apply the parent's frame read-only, or bound an oversized request.

        Nothing is written to the parent's state, and no slide is taken on its behalf.
        """
        parent = self._store.get(self._parent_session_id) if self._parent_session_id else None
        mode = self._effective_mode(parent)
        self._mode_hint = mode
        if mode != "active":
            return None
        window = self._window(parent)
        if parent is not None and (parent.cursor_uid is not None or parent.cursor_row_id is not None):
            system_msgs, body = split_system_and_body(request_messages)
            rows, align = align_rows(body, conversation_messages)
            head = leading_unmapped(rows)
            cursor_idx = locate_cursor(rows, head, parent.cursor_uid, parent.cursor_row_id) if align["mapped"] else None
            if cursor_idx is not None:
                frame = build_frame(
                    system_msgs,
                    rows,
                    head=head,
                    cursor_idx=cursor_idx,
                    boundary_idx=locate_boundary(rows, cursor_idx, parent.boundary_uid, parent.boundary_row_id),
                    header_text=parent.header_text or f"{HEADER_PREFIX} | session {parent.session_id}]",
                    session_id=parent.session_id,
                    cfg=self._cfg,
                )
                self._log(
                    {
                        "event": "frame_detached",
                        "session_id": parent.session_id,
                        "mode": mode,
                        "full_msg_count": frame.full_msg_count,
                        "frame_msg_count": frame.frame_msg_count,
                        "est_frame_tokens": frame.est_frame_tokens,
                    }
                )
                return frame.messages
        threshold = threshold_tokens_for(window, self._cfg.ratio_num, self._cfg.ratio_den)
        estimate = estimate_messages_tokens(request_messages)
        if threshold <= 0 or estimate <= threshold:
            return None
        bounded = emergency_tail(
            request_messages,
            context_length=window,
            cfg=self._cfg,
            session_id=self._parent_session_id,
            profile=self._profile,
            reason="a fork's request is larger than the window and its parent frame could not be applied",
        )
        self._log(
            {
                "event": "frame_detached",
                "session_id": self._parent_session_id,
                "mode": mode,
                "emergency": True,
                "est_full_tokens": estimate,
                "est_frame_tokens": estimate_messages_tokens(bounded),
            }
        )
        return bounded

    def _select_failed(self, request_messages: list[dict[str, Any]], exc: Exception) -> list[dict[str, Any]] | None:
        """Answer a fault in frame selection without ever handing Hermes an oversized request."""
        sid = self._session_id or self._parent_session_id
        error = f"{type(exc).__name__}: {exc}"
        logger.warning("frame selection failed on session=%s: %s", sid, error)
        mode = self._mode_hint or self._cfg.mode
        cached = self._cached_state
        if cached is not None and cached.session_id == self._session_id:
            cached.error_count += 1
            cached.last_error = error
            try:
                self._store.upsert(cached)
            except Exception:
                pass
        try:
            estimate = estimate_messages_tokens(request_messages)
        except Exception:
            estimate = 0
        was_framed = cached is not None and (cached.cursor_uid is not None or cached.cursor_row_id is not None)
        threshold = self.threshold_tokens
        bounded: Optional[list[dict[str, Any]]] = None
        # The full request is only safe when nothing was ever cut and it measures under the threshold.
        if mode == "active" and (was_framed or (threshold > 0 and estimate > threshold)):
            try:
                bounded = emergency_tail(
                    request_messages,
                    context_length=self.context_length,
                    cfg=self._cfg,
                    session_id=sid,
                    profile=self._profile,
                    reason=error,
                )
            except Exception as tail_exc:
                logger.error("emergency tail failed on session=%s: %s", sid, tail_exc)
        self._log(
            {
                "event": "select_error",
                "session_id": sid,
                "mode": mode,
                "error": error,
                "emergency_tail": bounded is not None,
                "est_full_tokens": estimate,
                "est_frame_tokens": estimate_messages_tokens(bounded) if bounded is not None else estimate,
            }
        )
        try:
            self._sent_chars = estimate_request_chars(bounded if bounded is not None else request_messages)
        except Exception:
            self._sent_chars = None
        return bounded

    # ------------------------------------------------------------------ compaction surface

    def should_compress(self, prompt_tokens: int | None = None) -> bool:
        """Never: nothing is summarized. The slide happens in ``select_context()``."""
        del prompt_tokens
        return False

    def compress(
        self,
        messages: list[dict[str, Any]],
        current_tokens: Optional[int] = None,
        focus_topic: Optional[str] = None,
        force: bool = False,
        memory_context: str = "",
    ) -> list[dict[str, Any]]:
        """Return the transcript unchanged and arm a slide for the next request.

        Hermes writes whatever this returns back to the session as its transcript (a manual
        ``/compress``, and the desktop's ``/new`` inside a Bot Chat, land here). Returning a frame
        would store stubs in place of tool results. The store stays verbatim; the request to shrink
        is honoured by sliding the frame instead.
        """
        del current_tokens, focus_topic, force, memory_context
        if self._session_id and not self._detached:
            try:
                state = self._read_state()
                shadow = self._effective_mode(state) == "dry_run"
                side = _Side(state, shadow)
                side.set("pending_slide", True)
                side.set("pending_slide_source", "compress")
                self._write_state(state)
                self._log_armed(state, shadow, "compress")
            except Exception as exc:
                logger.warning("could not arm a slide from compress() on session=%s: %s", self._session_id, exc)
        return messages

    # ------------------------------------------------------------------ status and tools

    def get_status(self) -> dict[str, Any]:
        base = super().get_status()
        state: Optional[SessionCursorState] = None
        if self._session_id:
            try:
                state = self._store.get(self._session_id)
            except Exception:
                state = self._cached_state
        mode = self._effective_mode(state)
        base.update(
            {
                "engine": self.name,
                "mode": mode,
                "detached": self._detached,
                "profile": state.profile if state else self._profile,
                "cursor_uid": state.cursor_uid if state else None,
                "boundary_uid": state.boundary_uid if state else None,
                "shadow_cursor_uid": state.shadow_cursor_uid if state else None,
                "shadow_boundary_uid": state.shadow_boundary_uid if state else None,
                "slide_count": state.slide_count if state else 0,
                "shadow_slide_count": state.shadow_slide_count if state else 0,
                "pending_slide": state.pending_slide if state else False,
                "shadow_pending_slide": state.shadow_pending_slide if state else False,
                "peak_prompt_tokens": state.peak_prompt_tokens if state else 0,
                "last_truncation_reason": state.last_truncation_reason if state else None,
                "error_count": state.error_count if state else 0,
                "last_error": state.last_error if state else None,
            }
        )
        return base

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return [_SLIDE_FETCH_TOOL_SCHEMA]

    def _read_rows_for_fetch(self, target_sid: str, fallback_messages: Any) -> list[dict[str, Any]]:
        if self._persistence is not None:
            try:
                from persistence.conversation.messages import TranscriptRead, TranscriptView

                # ALL also returns rows a compaction archived, so a stub keeps resolving after one.
                rows = self._persistence.messages.read_transcript(target_sid, TranscriptRead(view=TranscriptView.ALL))
                out: list[dict[str, Any]] = []
                for row in rows:
                    out.append(
                        {
                            "row_id": getattr(row, "id", None),
                            "message_uid": getattr(row, "message_uid", None),
                            "role": getattr(row, "role", None),
                            "tool_name": getattr(row, "tool_name", None),
                            "content": extract_text_for_sizing(getattr(row, "content", None)),
                        }
                    )
                if out:
                    return out
            except Exception as exc:
                logger.debug("%s persistence read failed for %s: %s", FETCH_TOOL, target_sid, exc)

        own_sid = self._session_id or self._parent_session_id
        if isinstance(fallback_messages, list) and (not own_sid or target_sid == own_sid):
            return [
                {
                    "row_id": m.get("_row_id") or m.get("row_id"),
                    "message_uid": m.get("message_uid"),
                    "role": m.get("role"),
                    "tool_name": m.get("name") or m.get("tool_name"),
                    "content": extract_text_for_sizing(m.get("content")),
                }
                for m in fallback_messages
                if isinstance(m, Mapping)
            ]
        return []

    def handle_tool_call(self, name: str, args: dict[str, Any], **kwargs: Any) -> str:
        if name != FETCH_TOOL:
            return json.dumps({"success": False, "error": f"Unknown context engine tool: {name}"})
        try:
            return self._slide_fetch(args, kwargs.get("messages"))
        except Exception as exc:
            return json.dumps({"success": False, "error": f"{FETCH_TOOL} failed: {type(exc).__name__}: {exc}"})

    def _slide_fetch(self, args: Any, live_messages: Any) -> str:
        if not isinstance(args, Mapping):
            return json.dumps({"success": False, "error": "Invalid tool arguments"})

        target_sid = str(args.get("session_id") or self._session_id or self._parent_session_id or "").strip()
        if not target_sid:
            return json.dumps({"success": False, "error": "session_id is required"})

        uid = args.get("message_uid")
        row_id = args.get("row_id")
        around = max(0, min(5, int(args.get("around") or 0)))
        max_chars = max(200, min(32_000, int(args.get("max_chars") or 12_000)))

        raw_offset = args.get("offset", 0)
        if isinstance(raw_offset, bool):
            err = "offset must be a non-negative integer"
            self._log(
                {
                    "event": FETCH_TOOL,
                    "session_id": target_sid,
                    "profile": self._profile,
                    "message_uid": uid,
                    "row_id": row_id,
                    "success": False,
                    "error": err,
                }
            )
            return json.dumps({"success": False, "error": err})
        try:
            offset = 0 if raw_offset is None else int(raw_offset)
        except (TypeError, ValueError):
            err = "offset must be a non-negative integer"
            self._log(
                {
                    "event": FETCH_TOOL,
                    "session_id": target_sid,
                    "profile": self._profile,
                    "message_uid": uid,
                    "row_id": row_id,
                    "success": False,
                    "error": err,
                }
            )
            return json.dumps({"success": False, "error": err})
        if offset < 0:
            err = "offset must be >= 0"
            self._log(
                {
                    "event": FETCH_TOOL,
                    "session_id": target_sid,
                    "profile": self._profile,
                    "message_uid": uid,
                    "row_id": row_id,
                    "offset": offset,
                    "success": False,
                    "error": err,
                }
            )
            return json.dumps({"success": False, "error": err})

        if not uid and row_id is None:
            err = "Specify message_uid or row_id"
            self._log(
                {
                    "event": FETCH_TOOL,
                    "session_id": target_sid,
                    "profile": self._profile,
                    "offset": offset,
                    "max_chars": max_chars,
                    "success": False,
                    "error": err,
                }
            )
            return json.dumps({"success": False, "error": err})

        rows = self._read_rows_for_fetch(target_sid, live_messages)
        if not rows:
            err = f"No transcript rows found for session {target_sid}"
            self._log(
                {
                    "event": FETCH_TOOL,
                    "session_id": target_sid,
                    "profile": self._profile,
                    "message_uid": uid,
                    "row_id": row_id,
                    "offset": offset,
                    "max_chars": max_chars,
                    "success": False,
                    "error": err,
                }
            )
            return json.dumps({"success": False, "error": err})

        match_idx: Optional[int] = None
        for idx, row in enumerate(rows):
            if uid and row.get("message_uid") == uid:
                match_idx = idx
                break
            if row_id is not None and row.get("row_id") == int(row_id):
                match_idx = idx
                break

        if match_idx is None:
            err = "Requested message_uid/row_id not found in transcript"
            self._log(
                {
                    "event": FETCH_TOOL,
                    "session_id": target_sid,
                    "profile": self._profile,
                    "message_uid": uid,
                    "row_id": row_id,
                    "offset": offset,
                    "max_chars": max_chars,
                    "success": False,
                    "error": err,
                }
            )
            return json.dumps(
                {
                    "success": False,
                    "session_id": target_sid,
                    "error": err,
                }
            )

        lo = max(0, match_idx - around)
        hi = min(len(rows), match_idx + around + 1)
        payload_rows: list[dict[str, Any]] = []
        for idx in range(lo, hi):
            item = dict(rows[idx])
            full_text = str(item.get("content") or "")
            total_chars = len(full_text)
            row_offset = min(offset, total_chars) if idx == match_idx else 0
            end = min(total_chars, row_offset + max_chars)
            page_text = full_text[row_offset:end]
            truncated = end < total_chars
            next_offset = end if truncated else None
            if truncated:
                page_text = (
                    page_text
                    + f"\n...[truncated at offset {end} of {total_chars} chars ({total_chars - end} remaining); "
                    f"call {FETCH_TOOL} again with offset={end} to read the next page]"
                )
            item["content"] = page_text
            item["offset"] = row_offset
            item["returned_chars"] = end - row_offset
            item["total_chars"] = total_chars
            item["truncated"] = truncated
            item["next_offset"] = next_offset
            item["is_target"] = idx == match_idx
            payload_rows.append(item)

        target_item = payload_rows[match_idx - lo]
        self._log(
            {
                "event": FETCH_TOOL,
                "session_id": target_sid,
                "profile": self._profile,
                "message_uid": target_item.get("message_uid"),
                "row_id": target_item.get("row_id"),
                "tool_name": target_item.get("tool_name"),
                "offset": target_item["offset"],
                "max_chars": max_chars,
                "returned_chars": target_item["returned_chars"],
                "total_chars": target_item["total_chars"],
                "truncated": target_item["truncated"],
                "next_offset": target_item["next_offset"],
                "around": around,
                "success": True,
            }
        )

        return json.dumps(
            {
                "success": True,
                "session_id": target_sid,
                "matched_index": match_idx,
                "offset": target_item["offset"],
                "max_chars": max_chars,
                "total_chars": target_item["total_chars"],
                "truncated": target_item["truncated"],
                "next_offset": target_item["next_offset"],
                "rows": payload_rows,
            },
            ensure_ascii=False,
        )


def approx_tokens_text(msg: Mapping[str, Any]) -> int:
    """Exported helper for diagnostics."""
    return estimate_messages_tokens([msg])
