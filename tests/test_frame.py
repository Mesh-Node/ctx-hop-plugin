"""Unit tests for the pure frame functions: alignment, grouping, cut planning, stubs, header, tail cut."""

from __future__ import annotations

from local_attention_layer.config import SlideConfig
from local_attention_layer.frame import (
    HEADER_PREFIX,
    MAX_DROPPED_TOOL_REFS,
    STUB_PREFIX,
    DroppedToolRef,
    Row,
    align_rows,
    build_frame,
    collect_dropped_tools,
    count_carried_stubs,
    emergency_tail,
    group_ranges,
    leading_unmapped,
    locate_boundary,
    locate_cursor,
    overlap_budget_tokens,
    pick_continue,
    pick_task,
    plan_slide,
    render_header,
    split_system_and_body,
    stub_for,
)
from local_attention_layer.metrics import estimate_messages_tokens


def _aligned(kit, stored, prefill=()):
    request = kit.request(stored, prefill)
    system, body = split_system_and_body(request)
    rows, stats = align_rows(body, stored)
    return system, rows, stats


def test_alignment_gives_request_rows_the_ids_hermes_stripped(kit):
    stored = kit.history(3)
    _system, rows, stats = _aligned(kit, stored)
    assert stats == {"request_rows": 12, "stored_rows": 12, "mapped": 12, "unmapped": 0, "stored_skipped": 0}
    assert [r.uid for r in rows] == [m["message_uid"] for m in stored]
    assert [r.row_id for r in rows] == [m["_row_id"] for m in stored]
    # The request rows themselves still carry no ids: nothing is written back onto them.
    assert not any("message_uid" in r.msg or "_row_id" in r.msg for r in rows)


def test_alignment_leaves_prefill_unmapped_and_keeps_it_out_of_the_cut(kit):
    stored = kit.history(2)
    prefill = ({"role": "user", "content": "example question"}, {"role": "assistant", "content": "example answer"})
    _system, rows, stats = _aligned(kit, stored, prefill)
    assert stats["unmapped"] == 2 and stats["mapped"] == len(stored)
    assert leading_unmapped(rows) == 2
    assert rows[2].uid == stored[0]["message_uid"]


def test_grouping_never_splits_a_tool_call_from_its_results(kit):
    stored = kit.history(2)
    _system, rows, _ = _aligned(kit, stored)
    groups = group_ranges(rows)
    assert groups == [(0, 1), (1, 3), (3, 4), (4, 5), (5, 7), (7, 8)]
    assert [rows[i].msg["role"] for i in range(*groups[1])] == ["assistant", "tool"]


def test_overlap_budget_scales_with_the_window():
    cfg = SlideConfig(overlap_max_tokens=20_000, overlap_max_fraction=0.25)
    assert overlap_budget_tokens(65_536, cfg) == 16_384
    assert overlap_budget_tokens(1_000_000, cfg) == 20_000
    assert overlap_budget_tokens(8_192, cfg) == 2_048


def test_cut_keeps_a_carried_tail_inside_the_budget_and_drops_the_rest(kit):
    stored = kit.history(120)
    _system, rows, _ = _aligned(kit, stored)
    cfg = SlideConfig(mode="active")
    plan = plan_slide(rows, head=0, prev_cursor_idx=None, context_length=65_536, cfg=cfg, session_id="s")
    assert plan.cursor_idx > 0, "a 120-turn history cannot fit a 16k carried tail"
    assert plan.carried_tokens <= overlap_budget_tokens(65_536, cfg)
    assert rows[plan.cursor_idx].msg["role"] != "tool"
    assert plan.boundary_idx == len(rows) - 1  # request ends on assistant text: nothing is in flight

    # A 1M window is capped at 20k, so it keeps more rows than a 64k window but still cuts.
    wide = plan_slide(rows, head=0, prev_cursor_idx=None, context_length=1_000_000, cfg=cfg, session_id="s")
    assert 0 < wide.cursor_idx < plan.cursor_idx


def test_cut_made_mid_turn_leaves_the_newest_tool_group_out_of_the_carried_tail(kit):
    stored = kit.history(4) + [kit.row("user", "ask now: read the next two files please")] + kit.tool_step("a") + kit.tool_step("b")
    _system, rows, _ = _aligned(kit, stored)
    cfg = SlideConfig(mode="active")
    plan = plan_slide(rows, head=0, prev_cursor_idx=None, context_length=65_536, cfg=cfg, session_id="s")
    assert rows[-1].msg["role"] == "tool"
    assert plan.boundary_idx == len(rows) - 3  # the result of step "a"; step "b" is live work
    frame = build_frame([], rows, head=0, cursor_idx=plan.cursor_idx, boundary_idx=plan.boundary_idx,
                        header_text="H", session_id="s", cfg=cfg)
    tools = [m for m in frame.messages if m.get("role") == "tool"]
    assert tools[-1]["content"].startswith("result b:"), "the in-flight result must be verbatim"
    assert tools[-2]["content"].startswith(STUB_PREFIX), "an older result in the carried tail is a stub"


def test_parallel_tool_calls_stay_one_group_through_alignment_and_the_cut(kit):
    calls = [{"id": f"p{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}} for i in range(3)]
    parallel = [kit.row("assistant", "", tool_calls=calls)] + [
        kit.row("tool", f"parallel result {i}: " + "x" * 6000, tool_call_id=f"p{i}", name="read_file") for i in range(3)
    ]
    stored = kit.history(3) + [kit.row("user", "ask now: read three files at once")] + parallel
    _system, rows, stats = _aligned(kit, stored)
    assert stats["mapped"] == len(stored) and stats["stored_skipped"] == 0
    assert group_ranges(rows)[-1] == (len(rows) - 4, len(rows))

    cfg = SlideConfig(mode="active")
    plan = plan_slide(rows, head=0, prev_cursor_idx=None, context_length=65_536, cfg=cfg, session_id="s")
    assert plan.boundary_idx == len(rows) - 5, "all three in-flight results are live work"
    frame = build_frame([], rows, head=0, cursor_idx=plan.cursor_idx, boundary_idx=plan.boundary_idx,
                        header_text="H", session_id="s", cfg=cfg)
    assert [m["content"][:18] for m in frame.messages[-3:]] == [f"parallel result {i}:" for i in range(3)]
    # A cut never separates a tool result from the call that produced it.
    for idx, msg in enumerate(frame.messages):
        if msg.get("role") == "tool":
            back = idx
            while frame.messages[back].get("role") == "tool":
                back -= 1
            assert msg["tool_call_id"] in {c["id"] for c in frame.messages[back]["tool_calls"]}


def test_cursor_never_moves_backward(kit):
    stored = kit.history(6)
    _system, rows, _ = _aligned(kit, stored)
    cfg = SlideConfig(mode="active")
    plan = plan_slide(rows, head=0, prev_cursor_idx=16, context_length=65_536, cfg=cfg, session_id="s")
    assert plan.cursor_idx >= 16


def test_stub_text_is_a_pure_function_of_the_row_and_points_at_its_uid(kit):
    row_msg = {"role": "tool", "tool_call_id": "c1", "name": "grep", "content": "y" * 4000}
    row = Row(msg=row_msg, uid=kit.uid(7), row_id=7, src=None)
    first = stub_for(row, session_id="sess", threshold_tokens=500)
    second = stub_for(row, session_id="sess", threshold_tokens=500)
    assert first == second and first is not second
    assert first["tool_call_id"] == "c1" and first["content"].startswith(STUB_PREFIX)
    assert f'message_uid="{kit.uid(7)}"' in first["content"] and 'session_id="sess"' in first["content"]
    assert row_msg["content"] == "y" * 4000, "the request row itself is never modified"
    # Small results, non-tool rows and rows with no stored id are sent as they are.
    assert stub_for(Row({"role": "tool", "content": "short"}, kit.uid(8), 8, None), session_id="s", threshold_tokens=500) is None
    assert stub_for(Row({"role": "assistant", "content": "y" * 4000}, kit.uid(9), 9, None), session_id="s", threshold_tokens=500) is None
    assert stub_for(Row(dict(row_msg), None, None, None), session_id="s", threshold_tokens=500) is None
    assert "offset=next_offset" in first["content"]


def test_collect_dropped_tools_bounds_and_renders_into_header(kit):
    stored = kit.history(20)
    _system, rows, _ = _aligned(kit, stored)
    # Cut past the first 16 tool steps so more than MAX_DROPPED_TOOL_REFS tool rows fall behind the cursor.
    cursor_idx = len(rows) - 4
    while rows[cursor_idx].msg.get("role") == "tool":
        cursor_idx -= 1
    listed, total = collect_dropped_tools(rows, head=0, cursor_idx=cursor_idx)
    expected_total = sum(1 for r in rows[:cursor_idx] if r.msg.get("role") == "tool" and r.has_id)
    assert total == expected_total and total > MAX_DROPPED_TOOL_REFS
    assert len(listed) == MAX_DROPPED_TOOL_REFS
    # Chronological order of the latest dropped tool results.
    assert listed[-1].uid == [r.uid for r in rows[:cursor_idx] if r.msg.get("role") == "tool"][-1]

    header = render_header(
        session_id="s-drop",
        profile="work",
        slide_count=1,
        peak_tokens=55_847,
        context_length=65_536,
        task="Recover dropped marker",
        cont="ACK B",
        dropped_count=cursor_idx,
        dropped_tools=listed,
        dropped_tools_total=total,
    )
    assert "Dropped tool results behind cursor" in header
    assert f'message_uid="{listed[-1].uid}"' in header
    assert "(behind cursor," in header
    assert f"showing latest {MAX_DROPPED_TOOL_REFS} of {total}" in header
    assert "offset=next_offset" in header
    assert "session_search" not in header
    assert f"the {cursor_idx} message(s) before this frame stay verbatim on disk" in header
    assert "slide stub" not in header and "stubs" not in header

    both = render_header(
        session_id="s-both", profile="work", slide_count=1, peak_tokens=55_000,
        context_length=65_536, task="Task", cont="Cont", dropped_count=5, stubbed_count=2,
    )
    assert "the 5 message(s) before this frame, and the 2 tool result(s) shown as slide stubs, stay verbatim on disk" in both

    only_stubs = render_header(
        session_id="s-stubs", profile="work", slide_count=1, peak_tokens=55_000,
        context_length=65_536, task="Task", cont="Cont", dropped_count=0, stubbed_count=2,
    )
    assert "History: the 2 tool result(s) shown as slide stubs stay verbatim on disk" in only_stubs
    assert count_carried_stubs(rows, cursor_idx=cursor_idx, boundary_idx=len(rows) - 1,
                               session_id="s-drop", threshold_tokens=500) >= 0

    tail = emergency_tail(kit.request(stored), context_length=65_536, cfg=SlideConfig(mode="active"),
                          session_id="s-drop", profile="work", reason="test")
    assert "session_search" not in tail[1]["content"]
    assert "offset=next_offset" in tail[1]["content"]


def test_cursor_is_found_by_uid_then_by_row_order(kit):
    stored = kit.history(3)
    _system, rows, _ = _aligned(kit, stored)
    assert locate_cursor(rows, 0, stored[4]["message_uid"], None) == 4
    # A cursor older than every loaded row (the gateway loaded only the newest rows): start at the first.
    kit._next = 5000
    tail = kit.history(2)
    _system, tail_rows, _ = _aligned(kit, tail)
    assert locate_cursor(tail_rows, 0, kit.uid(10), 10) == 0
    # A cursor that names nothing and has no row id cannot be placed.
    assert locate_cursor(tail_rows, 0, "f" * 32, None) is None
    assert locate_boundary(rows, 0, stored[6]["message_uid"], None) == 6
    assert locate_boundary(rows, 0, None, 7) == 6
    assert locate_boundary(rows, 0, None, None) is None


def test_task_is_the_last_real_request_and_continue_is_the_models_last_text(kit):
    stored = [
        kit.row("user", "hello"),
        kit.row("assistant", "Hi."),
        kit.row("user", "Refactor the gateway restart path so the receipt is written first."),
        kit.row("assistant", "I mapped the restart path; the receipt write is next."),
        kit.row("user", "continue"),
        kit.row("assistant", "This turn did not complete because the model stopped."),
    ]
    _system, rows, _ = _aligned(kit, stored)
    assert pick_task(rows) == "Refactor the gateway restart path so the receipt is written first."
    assert pick_continue(rows) == "I mapped the restart path; the receipt write is next."
    header = render_header(session_id="s9", profile="work", slide_count=2, peak_tokens=53_000,
                           context_length=65_536, task=pick_task(rows), cont=pick_continue(rows), dropped_count=40)
    assert header.startswith(HEADER_PREFIX + " #2 | cut at 53,000 of 65,536 tokens]")
    assert "@session:work/s9" in header and 'slide_fetch(session_id="s9"' in header
    assert "Task: Refactor the gateway" in header and "Continue: I mapped" in header


def test_emergency_tail_is_bounded_and_needs_no_ids(kit):
    stored = kit.history(60)
    request = kit.request(stored) + [{"role": "user", "content": "newest question"}]
    out = emergency_tail(request, context_length=65_536, cfg=SlideConfig(mode="active"),
                         session_id="s", profile="default", reason="RuntimeError: database is locked")
    assert out[0]["role"] == "system" and out[1]["content"].startswith(HEADER_PREFIX + " | emergency tail]")
    assert out[2]["role"] != "tool" and out[-1]["content"] == "newest question"
    assert estimate_messages_tokens(out) <= overlap_budget_tokens(65_536, SlideConfig())
    assert estimate_messages_tokens(out) < estimate_messages_tokens(request) / 4
    # A single oversized newest group is still sent whole: the newest message is never dropped.
    huge = [dict(Kit_SYSTEM), {"role": "user", "content": "z" * 400_000}]
    assert emergency_tail(huge, context_length=65_536, cfg=SlideConfig(), session_id="s", profile="p", reason="x")[-1] is huge[-1]


Kit_SYSTEM = {"role": "system", "content": "System prompt"}
