"""Engine tests against the real Hermes v1.0.0 plugin loader, selection hook, replay cleanup, FastAPI and install.sh.

Each test that names a defect is the regression test for it; ``docs/FIX-REPORT.md`` lists them by number.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
THRESHOLD_64K = 52_428  # floor(65,536 * 4 / 5)


def test_real_hermes_loads_context_engine_from_symlink_and_clones(kit):
    from plugins.context_engine import load_context_engine

    kit.write_config("dry_run")
    engine = load_context_engine("local-attention-layer")
    assert engine is not None
    assert engine.name == "local-attention-layer"
    assert engine.should_compress() is False

    clone = engine.clone_for_agent()
    assert clone is not engine
    assert clone.name == "local-attention-layer"
    clone.update_model("work:latest", 65_536)
    assert clone.context_length == 65_536
    assert clone.threshold_tokens == THRESHOLD_64K


# --------------------------------------------------------------------------- defect 1: the slide was a no-op


def test_d1_slide_shortens_a_request_shaped_the_way_hermes_sends_it(kit):
    engine = kit.engine()
    stored = kit.history(200)

    request, out = kit.send(engine, stored)
    assert out is request, "below the threshold the request goes out untouched"

    kit.respond(engine, THRESHOLD_64K)  # exactly 80%: stays under
    assert kit.state().pending_slide is False
    request, out = kit.send(engine, stored)
    assert out is request and kit.state().slide_count == 0

    kit.respond(engine, THRESHOLD_64K + 1)  # strictly above 80%
    assert kit.state().pending_slide is True
    request, out = kit.send(engine, stored)

    state = kit.state()
    assert state.slide_count == 1 and state.pending_slide is False
    assert state.cursor_uid in {m["message_uid"] for m in stored}, "the cursor must name a stored row"
    assert len(out) < len(request) / 2
    assert out[0] == request[0] and kit.header_index(out) == 1
    assert out[-1] == request[-1], "the newest row is always sent"
    assert not any("message_uid" in m or "_row_id" in m for m in out)

    cut = kit.events("frame")[-1]
    assert cut["did_slide"] is True and cut["slide_reason"] == "threshold" and cut["persisted"] is True
    assert cut["align"]["mapped"] == cut["align"]["request_rows"] == len(stored)
    assert cut["dropped_msg_count"] > 0 and cut["frame_msg_count"] == len(out)
    assert cut["est_frame_tokens"] < cut["est_full_tokens"] / 2


def test_d1_frame_survives_a_new_engine_instance(kit):
    engine = kit.engine()
    stored = kit.history(200)
    request, framed = kit.slide(engine, stored)
    assert len(framed) < len(request) / 2

    restarted = kit.engine(mode=None)  # same home and config, fresh object: a gateway restart
    assert restarted is not engine
    _request, again = kit.send(restarted, stored)
    assert again == framed
    assert kit.state().slide_count == 1, "a restart must not cut a second time"


def test_slide_is_not_reported_as_a_compression(kit):
    """Desktop and /usage show compression_count as "Compressions: N"; a slide rewrites nothing."""
    engine = kit.engine()
    stored = kit.history(200)
    kit.slide(engine, stored)
    assert kit.state().slide_count == 1
    assert engine.compression_count == 0 and engine.get_status()["compression_count"] == 0

    restarted = kit.engine(mode=None)
    kit.send(restarted, stored)
    assert kit.state().slide_count == 1
    assert restarted.compression_count == 0 and restarted.get_status()["compression_count"] == 0


def test_d1_gateway_tail_only_history_keeps_the_frame(kit):
    """Past ``hygiene_hard_message_limit`` the gateway loads only the newest rows; the cursor row is gone."""
    engine = kit.engine()
    stored = kit.history(200)
    kit.slide(engine, stored)
    cursor_row = kit.state().cursor_row_id

    newer = stored[-40:]  # rows that are all stored after the cursor
    assert newer[0]["_row_id"] > cursor_row
    _request, out = kit.send(engine, newer)
    assert kit.state().slide_count == 1, "row order places the frame; no new cut is needed"
    assert kit.header_index(out) == 1 and len(out) == 1 + 1 + len(newer)


def test_d1_lost_cursor_cuts_a_new_frame_instead_of_sending_everything(kit):
    from local_attention_layer.state import SlideStateStore

    engine = kit.engine()
    stored = kit.history(200)
    kit.slide(engine, stored)
    state = kit.state()
    state.cursor_uid, state.cursor_row_id = "f" * 32, None  # a row this transcript no longer has
    SlideStateStore(kit.home).upsert(state)

    request, out = kit.send(engine, stored)
    assert len(out) < len(request) / 2
    assert kit.events("frame")[-1]["slide_reason"] == "cursor_lost"
    assert kit.state().cursor_uid in {m["message_uid"] for m in stored}


def test_d1_alignment_handles_prefill_and_rows_hermes_drops_from_the_replay(kit):
    from agent.replay_cleanup import canonicalize_replay_history

    prefill = ({"role": "user", "content": "example question"}, {"role": "assistant", "content": "example answer"})
    stored = kit.history(100)
    # An interrupted read-only tool block in the middle: Hermes strips it from the replayed history.
    interrupted = [
        kit.row("assistant", "", tool_calls=[
            {"id": "call_int", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]),
        kit.row("tool", "partial output\n[Command interrupted]", tool_call_id="call_int", name="read_file"),
    ]
    stored = stored + interrupted + kit.history(100)
    replayed = canonicalize_replay_history(stored, now=0.0)
    assert len(replayed) == len(stored) - 2, "this test needs Hermes to drop the interrupted block"

    engine = kit.engine()
    request = kit.request(replayed, prefill)
    kit.send(engine, stored, request=request)
    kit.respond(engine, 53_000)
    _request, out = kit.send(engine, stored, request=request)

    cut = kit.events("frame")[-1]
    assert cut["align"]["unmapped"] == 2 and cut["align"]["stored_skipped"] == 2
    assert cut["align"]["mapped"] == len(replayed)
    assert out[1:3] == list(prefill), "prefill rows stay directly after the system prompt"
    assert kit.header_index(out) == 3 and len(out) < len(request) / 2


# --------------------------------------------------------------------------- defects 2 and 3: cache and stubs


def test_d2_d3_prefix_is_byte_stable_between_cuts_and_live_results_stay_verbatim(kit):
    engine = kit.engine()
    stored = kit.history(200)
    _request, previous = kit.slide(engine, stored)
    header = previous[1]["content"]
    carried_stubs = len(kit.stubs(previous))
    assert carried_stubs > 0

    stored = stored + [kit.row("user", "ask live: now read three more files for me")]
    for step in range(3):
        stored = stored + kit.tool_step(f"live{step}")
        kit.respond(engine, 20_000 + step * 2_000)
        _request, current = kit.send(engine, stored)
        assert current[: len(previous)] == previous, f"step {step}: the request must only grow at its end"
        assert current[1]["content"] == header
        assert len(kit.stubs(current)) == carried_stubs, "nothing after the cut may turn into a stub"
        live = [m for m in current if m.get("role") == "tool" and m["content"].startswith("result live")]
        assert len(live) == step + 1 and all(len(m["content"]) > 6000 for m in live)
        previous = current
    assert kit.state().slide_count == 1


def test_d3_second_cut_stubs_what_was_live_and_moves_the_cursor_forward(kit):
    engine = kit.engine()
    stored = kit.history(200)
    kit.slide(engine, stored)
    first_cursor = kit.state().cursor_row_id

    stored = stored + kit.history(80)
    kit.send(engine, stored)
    kit.respond(engine, 53_500)
    _request, out = kit.send(engine, stored)
    state = kit.state()
    assert state.slide_count == 2 and state.cursor_row_id > first_cursor
    assert out[1]["content"].startswith("[slide frame #2 |")
    assert all(m["content"].startswith("[slide stub:") for m in out if m.get("role") == "tool")


# --------------------------------------------------------------------------- defect 4: fail-open


def test_d4_store_failure_after_a_cut_still_sends_the_frame(kit):
    engine = kit.engine()
    stored = kit.history(200)
    _request, framed = kit.slide(engine, stored)

    def locked(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    engine._store.get = locked
    engine._store.get_or_create = locked
    engine._store.upsert = locked
    request, out = kit.send(engine, stored)
    assert out == framed, "the last known frame is replayed when the store cannot be read"
    kit.respond(engine, 30_000)  # bookkeeping must not raise into the turn loop either
    assert len(kit.send(engine, stored)[1]) < len(request) / 2


def test_d4_unreadable_store_with_no_known_frame_sends_a_bounded_tail(kit):
    from local_attention_layer.metrics import estimate_messages_tokens

    stored = kit.history(200)
    kit.write_config("active")
    kit.respond(kit.engine(mode=None), 1)  # create the session row so active mode is the effective mode
    engine = kit.engine(mode=None)

    def locked(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    engine._store.get = locked
    engine._store.get_or_create = locked
    engine._cached_state = None  # nothing was read before the store went away
    request, out = kit.send(engine, stored)
    assert estimate_messages_tokens(request) > THRESHOLD_64K
    assert out is not request and out[1]["content"].startswith("[slide frame | emergency tail]")
    assert estimate_messages_tokens(out) < 17_000 and out[-1] == request[-1]
    error = kit.events("select_error")[-1]
    assert error["emergency_tail"] is True and "database is locked" in error["error"]

    # A request that fits and was never cut is left alone even when the store is down.
    small = kit.history(3)
    request, out = kit.send(engine, small)
    assert out is request


def test_d4_dry_run_never_alters_a_request_even_on_a_fault(kit):
    engine = kit.engine(mode="dry_run")
    stored = kit.history(200)
    kit.send(engine, stored)

    def locked(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    engine._store.get = locked
    engine._store.get_or_create = locked
    engine._cached_state = None
    request, out = kit.send(engine, stored)
    assert out is request


# --------------------------------------------------------------------------- defect 5: the usage guards


def test_d5_a_real_rise_is_trusted_and_arms_the_slide_on_that_call(kit):
    engine = kit.engine()
    stored = kit.history(20)
    kit.send(engine, stored)
    kit.respond(engine, 20_000)
    bigger = stored + [kit.row("user", "ask big: read the large file")] + kit.tool_step("big", tool_chars=60_000)
    kit.send(engine, bigger)  # the request grew by ~60,000 characters
    kit.respond(engine, 35_500)  # +15,500 tokens (1.8x): large, and fully explained by that growth

    usage = kit.events("usage")[-1]
    assert usage["trusted"] is True and usage["truncation_reason"] is None
    state = kit.state()
    assert state.peak_prompt_tokens == 35_500 and state.last_prompt_tokens == 35_500 and state.suspect_json is None

    biggest = bigger + kit.tool_step("bigger", tool_chars=100_000)
    kit.send(engine, biggest)  # ~100,000 characters more
    kit.respond(engine, 59_000)  # +23,500 tokens, above 80%: the slide is armed on this call, not the next
    assert kit.events("usage")[-1]["trusted"] is True
    state = kit.state()
    assert state.peak_prompt_tokens == 59_000 and state.pending_slide is True


def test_d5_a_jump_the_request_cannot_explain_is_held_until_confirmed(kit):
    engine = kit.engine()
    stored = kit.history(20)
    kit.send(engine, stored)
    kit.respond(engine, 20_000)
    stored = stored + [kit.row("user", "ask small: one short follow-up question")]
    kit.send(engine, stored)  # a few hundred characters more
    kit.respond(engine, 60_000)  # +40,000 tokens

    assert kit.events("usage")[-1]["trusted"] is False
    state = kit.state()
    assert state.peak_prompt_tokens == 20_000 and state.pending_slide is False and state.suspect_json

    kit.send(engine, stored)
    kit.respond(engine, 60_200)  # the next call reads the same: the jump was real
    state = kit.state()
    assert state.peak_prompt_tokens == 60_200 and state.pending_slide is True and state.suspect_json is None


def test_d5_the_drop_after_a_cut_is_not_reported_as_truncation(kit):
    engine = kit.engine()
    stored = kit.history(200)
    kit.slide(engine, stored)
    kit.respond(engine, 14_000)  # the framed request is billed far less than the last full one
    usage = kit.events("usage")[-1]
    assert usage["truncation_reason"] is None and usage["trusted"] is True
    assert kit.state().last_truncation_reason is None


def test_d5_flat_tokens_under_a_growing_request_are_reported_as_truncation(kit):
    engine = kit.engine()
    stored = kit.history(20)
    kit.send(engine, stored)
    kit.respond(engine, 50_000)
    bigger = stored + [kit.row("user", "ask big: read the large file")] + kit.tool_step("big", tool_chars=60_000)
    kit.send(engine, bigger)
    kit.respond(engine, 50_200)  # 60,000 more characters sent, 200 more tokens billed
    assert kit.events("usage")[-1]["truncation_reason"] == "tokens_flat_while_request_grew"
    assert kit.state().last_truncation_reason == "tokens_flat_while_request_grew"


# --------------------------------------------------------------------------- defect 6: compress()


def test_d6_compress_returns_the_transcript_unchanged_and_arms_a_slide(kit):
    engine = kit.engine()
    stored = kit.history(200)
    before = json.dumps(stored)
    out = engine.compress(stored, current_tokens=90_000, force=True)
    assert out is stored and json.dumps(stored) == before, "nothing with stubs or a header may reach the store"
    assert kit.state().pending_slide is True

    request, framed = kit.send(engine, stored)
    assert len(framed) < len(request) / 2 and kit.state().slide_count == 1

    # The manual /compress path asks first whether anything changed (gateway/session_mutation_compress.py).
    from gateway.session_mutation_compress import _engine_compress

    request_stub = SimpleNamespace(focus_topic=None)
    assert _engine_compress(engine, stored, [], stored, request_stub, "") is None


# --------------------------------------------------------------------------- defect 7: Task and Continue


def test_d7_header_names_the_last_real_request_and_where_the_work_left_off(kit):
    engine = kit.engine()
    stored = kit.history(200) + [
        kit.row("user", "Refactor the gateway restart path so the receipt is written first."),
        kit.row("assistant", "I mapped the restart path; the receipt write is next."),
        kit.row("user", "continue"),
    ]
    _request, out = kit.slide(engine, stored)
    header = out[1]["content"]
    assert "Task: Refactor the gateway restart path so the receipt is written first." in header
    assert "Continue: I mapped the restart path; the receipt write is next." in header
    assert "ask 0:" not in header, "the session's first message is not the task"
    assert f"@session:default/s1" in header
    assert kit.state().header_text == header


# --------------------------------------------------------------------------- forks and resets


def test_a_detached_fork_reads_the_parent_frame_and_writes_nothing(kit):
    engine = kit.engine()
    stored = kit.history(200)
    _request, framed = kit.slide(engine, stored)
    kit.respond(engine, 14_000)
    parent_before = kit.state().to_dict()

    fork = kit.engine(mode=None)  # agent init binds the fork to the parent's session id ...
    fork.bind_session_state(session_db=None, session_id="")  # ... then background review detaches it
    assert fork.get_status()["detached"] is True
    _request, fork_out = kit.send(fork, stored)
    assert fork_out == framed
    kit.respond(fork, 64_000)  # the fork's own usage must not arm a slide on the parent
    after = kit.state().to_dict()
    assert {k: v for k, v in after.items() if k != "updated_at"} == {k: v for k, v in parent_before.items() if k != "updated_at"}
    assert engine.compress(stored) is stored and fork.compress(stored) is stored


def test_session_reset_keeps_the_stored_frame(kit):
    engine = kit.engine()
    stored = kit.history(200)
    kit.slide(engine, stored)
    cursor = kit.state().cursor_uid
    assert cursor is not None
    engine.on_session_reset()
    assert kit.state().cursor_uid == cursor, "an ended session can be resumed and needs its cursor"
    assert engine.last_prompt_tokens == 0


# --------------------------------------------------------------------------- dry run


def test_dry_run_leaves_requests_alone_and_cuts_the_shadow_frame_once(kit):
    engine = kit.engine(mode="dry_run")
    stored = kit.history(200)
    request, out = kit.send(engine, stored)
    assert out is request
    kit.respond(engine, 53_000)
    request, out = kit.send(engine, stored)
    assert out is request, "dry run never changes what is sent"

    state = kit.state()
    assert state.shadow_slide_count == 1 and state.shadow_cursor_uid and state.shadow_header_text
    assert state.slide_count == 0 and state.cursor_uid is None
    cut = kit.events("frame")[-1]
    assert cut["mode"] == "dry_run" and cut["did_slide"] is True and cut["dropped_msg_count"] > 0

    # The real request keeps growing, but the shadow frame is what decides the next shadow cut.
    for step in range(4):
        stored = stored + kit.tool_step(f"dry{step}")
        kit.respond(engine, 54_000 + step * 1_500)
        request, out = kit.send(engine, stored)
        assert out is request
    assert kit.state().shadow_slide_count == 1
    usage = kit.events("usage")[-1]
    assert usage["prompt_tokens"] == 58_500 and usage["frame_prompt_tokens"] < usage["prompt_tokens"] / 2

    # /slide active switches this session; the live frame starts clean.
    from local_attention_layer.commands import handle_slide_command

    assert "active" in handle_slide_command("active", session_id="s1", hermes_home=kit.home)
    request, out = kit.send(engine, stored)
    assert out is request
    kit.respond(engine, 60_000)
    request, out = kit.send(engine, stored)
    assert len(out) < len(request) / 2 and kit.state().slide_count == 1


# --------------------------------------------------------------------------- tool, commands, dashboard, installer


def test_slide_fetch_tool_and_slash_commands(tmp_path):
    from local_attention_layer.commands import handle_slide_command
    from local_attention_layer.engine import SlideEngine

    @dataclass
    class FakeRow:
        id: int
        message_uid: str
        role: str
        tool_name: str | None
        content: str

    def _uid(n: int) -> str:
        return f"{n:032x}"

    rows = (
        FakeRow(1, _uid(1), "user", None, "first prompt"),
        FakeRow(2, _uid(2), "tool", "grep", "SECRET_LINE_FROM_ROW_2"),
        FakeRow(3, _uid(3), "assistant", None, "done"),
    )
    persistence = SimpleNamespace(
        scope=SimpleNamespace(profile_dir=str(tmp_path)),
        messages=SimpleNamespace(read_transcript=lambda sid, req: rows),
    )

    engine = SlideEngine(hermes_home=tmp_path)
    engine.bind_session_state(None, "sess-fetch", persistence=persistence)
    res_uid = json.loads(engine.handle_tool_call("slide_fetch", {"message_uid": _uid(2), "around": 1}))
    assert res_uid["success"] is True
    assert len(res_uid["rows"]) == 3
    assert res_uid["rows"][1]["content"] == "SECRET_LINE_FROM_ROW_2"
    assert res_uid["rows"][1]["is_target"] is True

    res_row = json.loads(engine.handle_tool_call("slide_fetch", {"row_id": 2}))
    assert res_row["success"] is True
    assert res_row["rows"][0]["row_id"] == 2

    bad = json.loads(engine.handle_tool_call("slide_fetch", {"row_id": "not-a-number"}))
    assert bad["success"] is False

    # Paginate a 29k-char result with the default max_chars=12000 and verify frames.jsonl slide_fetch logs.
    big_content = ("A" * 13_500) + "SECRET-MARKER-PAGE-2" + ("Z" * 15_500)
    paged_rows = (
        FakeRow(10, _uid(10), "user", None, "read big file"),
        FakeRow(11, _uid(11), "tool", "read_file", big_content),
    )
    paged_persistence = SimpleNamespace(
        scope=SimpleNamespace(profile_dir=str(tmp_path)),
        messages=SimpleNamespace(read_transcript=lambda sid, req: paged_rows),
    )
    engine.bind_session_state(None, "sess-page", persistence=paged_persistence)
    p1 = json.loads(engine.handle_tool_call("slide_fetch", {"message_uid": _uid(11)}))
    assert p1["success"] is True and p1["offset"] == 0 and p1["max_chars"] == 12_000
    assert p1["truncated"] is True and p1["next_offset"] == 12_000
    assert "offset=12000" in p1["rows"][0]["content"]
    assert "SECRET-MARKER-PAGE-2" not in p1["rows"][0]["content"]

    p2 = json.loads(engine.handle_tool_call("slide_fetch", {"message_uid": _uid(11), "offset": p1["next_offset"]}))
    assert p2["success"] is True and p2["offset"] == 12_000 and p2["next_offset"] == 24_000
    assert p2["truncated"] is True and "SECRET-MARKER-PAGE-2" in p2["rows"][0]["content"]

    p3 = json.loads(engine.handle_tool_call("slide_fetch", {"message_uid": _uid(11), "offset": p2["next_offset"]}))
    assert p3["success"] is True and p3["offset"] == 24_000
    assert p3["truncated"] is False and p3["next_offset"] is None

    eof = json.loads(engine.handle_tool_call("slide_fetch", {"message_uid": _uid(11), "offset": 999_999}))
    assert eof["success"] is True and eof["offset"] == len(big_content)
    assert eof["rows"][0]["returned_chars"] == 0 and eof["truncated"] is False

    neg = json.loads(engine.handle_tool_call("slide_fetch", {"message_uid": _uid(11), "offset": -5}))
    assert neg["success"] is False
    bad_bool = json.loads(engine.handle_tool_call("slide_fetch", {"message_uid": _uid(11), "offset": True}))
    assert bad_bool["success"] is False

    fetch_logs = [
        e for e in engine._frame_log.read_recent(limit=50, session_id="sess-page")
        if e.get("event") == "slide_fetch"
    ]
    assert len(fetch_logs) == 6
    ok_offsets = sorted(e["offset"] for e in fetch_logs if e.get("success"))
    assert ok_offsets == [0, 12_000, 24_000, len(big_content)]

    # /slide now + status + reset. This home saved no mode, so the session starts active.
    assert "armed one slide" in handle_slide_command("now", session_id="sess-fetch", hermes_home=tmp_path)
    assert "mode=active" in handle_slide_command("status", session_id="sess-fetch", hermes_home=tmp_path)
    assert "switched to dry_run" in handle_slide_command("dry-run", session_id="sess-fetch", hermes_home=tmp_path)
    assert "armed one dry-run slide" in handle_slide_command("now", session_id="sess-fetch", hermes_home=tmp_path)
    assert "mode=dry_run" in handle_slide_command("status", session_id="sess-fetch", hermes_home=tmp_path)
    assert "cleared cursor" in handle_slide_command("reset", session_id="sess-fetch", hermes_home=tmp_path)


def test_dropped_tool_uids_are_indexed_in_stored_header_and_prefix_stays_stable(kit):
    engine = kit.engine()
    stored = kit.history(200)
    _request, first_frame = kit.slide(engine, stored)
    header = first_frame[1]["content"]
    assert "Dropped tool results behind cursor" in header
    assert "behind cursor," in header
    assert "session_search" not in header

    slide_ev = [e for e in kit.events("frame") if e.get("did_slide")][-1]
    assert slide_ev["header_text"] == header
    assert len(slide_ev["dropped_tools"]) > 0
    assert slide_ev["dropped_tools_total"] >= len(slide_ev["dropped_tools"])
    sha = slide_ev["header_sha256"]
    first_dropped = slide_ev["dropped_tools"][-1]
    assert f'{first_dropped["tool_name"]}: message_uid="{first_dropped["message_uid"]}"' in header

    # Adding more live tool steps must NOT mutate the stored header or change header_sha256.
    for step in range(3):
        stored = stored + kit.tool_step(f"after{step}")
        kit.respond(engine, 25_000 + step * 2_000)
        _req, next_frame = kit.send(engine, stored)
        assert next_frame[1]["content"] == header
        last_ev = kit.events("frame")[-1]
        assert last_ev["did_slide"] is False
        assert last_ev["header_sha256"] == sha
        assert "header_text" not in last_ev


def test_slide_command_is_registered_by_hermes_once_the_plugin_is_enabled(kit):
    from hermes_cli import plugins as hermes_plugins

    kit.write_config("dry_run")
    hermes_plugins.discover_plugins(force=True)
    assert "slide" not in hermes_plugins.get_plugin_commands(), "context.engine alone does not register /slide"

    with (kit.home / "config.yaml").open("a", encoding="utf-8") as fh:
        fh.write("plugins:\n  enabled:\n    - local-attention-layer\n")
    hermes_plugins.discover_plugins(force=True)
    assert "slide" in hermes_plugins.get_plugin_commands()
    assert hermes_plugins.get_plugin_context_engine().name == "local-attention-layer"


def test_slide_is_registered_once_when_the_engine_loads_too(kit, caplog):
    """Hermes runs register() for plugins.enabled and again for context.engine. /slide comes from the first."""
    import logging

    from hermes_cli import plugins as hermes_plugins
    from plugins.context_engine import load_context_engine

    kit.write_config("dry_run")
    with (kit.home / "config.yaml").open("a", encoding="utf-8") as fh:
        fh.write("plugins:\n  enabled:\n    - local-attention-layer\n")
    hermes_plugins.discover_plugins(force=True)
    with caplog.at_level(logging.WARNING):
        engine = load_context_engine("local-attention-layer")
    assert engine is not None and engine.name == "local-attention-layer"
    assert not [r for r in caplog.records if "tried to register command" in r.getMessage()], caplog.text
    entry = hermes_plugins.get_plugin_commands()["slide"]
    assert entry.get("plugin") == "local-attention-layer", entry


def test_home_resolution_follows_the_profile_hermes_has_bound(tmp_path, monkeypatch):
    import hermes_constants

    from local_attention_layer.commands import handle_slide_command
    from local_attention_layer.config import resolve_hermes_home
    from local_attention_layer.state import SlideStateStore

    root = tmp_path / "root"
    work = root / "profiles" / "work"
    work.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(root))  # the profile the gateway was launched under
    assert resolve_hermes_home() == root.resolve()

    # One gateway serves every profile; the turn's profile is a context-local override.
    monkeypatch.setattr(hermes_constants, "get_hermes_home_override", lambda: str(work))
    assert resolve_hermes_home() == work.resolve()
    monkeypatch.setattr(hermes_constants, "get_hermes_home_override", lambda: None)

    # A command uses the profile Hermes bound for it, and no other. A session another profile recorded is
    # reported as not recorded here; that profile's store is neither read for it nor written.
    SlideStateStore(work).get_or_create("sess-work", profile="work")
    status = handle_slide_command("status", session_id="sess-work")
    assert "[default]" in status and "not recorded in this profile" in status
    assert SlideStateStore(root).get("sess-work") is None, "status never creates a row"
    handle_slide_command("active", session_id="sess-work")
    assert SlideStateStore(work).get("sess-work").mode_override is None, "another profile's session is untouched"
    assert SlideStateStore(root).get("sess-work").mode_override == "active", "the bound profile's own row"

    # Bound to work, the same command reaches work's row.
    monkeypatch.setattr(hermes_constants, "get_hermes_home_override", lambda: str(work))
    assert "[work]" in handle_slide_command("active", session_id="sess-work")
    assert SlideStateStore(work).get("sess-work").mode_override == "active"


def test_plugin_routes_serve_only_the_bound_profile(tmp_path, monkeypatch):
    """Two profiles: a request Hermes bound to one can neither read nor change the other."""
    from local_attention_layer.state import FrameLogger, SlideStateStore

    root = tmp_path / "root"
    a = root / "profiles" / "a"
    b = root / "profiles" / "b"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    SlideStateStore(b).get_or_create("s-b", profile="b")
    FrameLogger(b).append({"event": "frame", "session_id": "s-b", "header_text": "b's request text"})
    b_db = (b / "local-attention-layer" / "state.sqlite3").read_bytes()
    monkeypatch.setenv("HERMES_HOME", str(a))  # the profile Hermes bound for every request below

    spec = importlib.util.spec_from_file_location("local_attention_layer_api_bound", REPO_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/local-attention-layer")
    client = TestClient(app)
    base = "/api/plugins/local-attention-layer"

    # Naming the other profile is refused, in the query or in the body, for reads and writes.
    for path in ("/status", "/frames"):
        assert client.get(base + path, params={"profile": "b", "session_id": "s-b"}).status_code == 403
    for path, body in (("/mode", {"session_id": "s-b", "mode": "active"}), ("/slide", {"session_id": "s-b"}),
                       ("/reset", {"session_id": "s-b"})):
        assert client.post(base + path, json={**body, "profile": "b"}).status_code == 403, path
        assert client.post(base + path, params={"profile": "b"}, json=body).status_code == 403, path
        assert client.post(base + path, params={"profile": "a"}, json={**body, "profile": "b"}).status_code == 403, path
    assert (b / "local-attention-layer" / "state.sqlite3").read_bytes() == b_db, "b's store is unchanged"
    assert SlideStateStore(b).get("s-b").mode_override is None

    # The bound profile, named or not, is served; what it writes lands in its own home.
    assert client.get(base + "/status", params={"profile": "a", "session_id": "s-a"}).json()["profile"] == "a"
    assert client.get(base + "/status", params={"profile": "current"}).status_code == 200
    assert client.post(base + "/mode", json={"session_id": "s-a", "mode": "active"}).status_code == 200
    assert SlideStateStore(a).get("s-a").mode_override == "active"
    frames = client.get(base + "/frames", params={"session_id": "s-b"}).json()["frames"]
    assert frames == [], "a's frame log has no line of b's"

    # The root home is the profile named default.
    monkeypatch.setenv("HERMES_HOME", str(root))
    assert client.get(base + "/status", params={"profile": "default"}).json()["profile"] == "default"
    assert client.get(base + "/status", params={"profile": "a"}).status_code == 403


def test_state_store_adds_new_columns_to_a_store_written_by_version_0_1(tmp_path):
    import sqlite3

    from local_attention_layer.state import SlideStateStore

    data_dir = tmp_path / "local-attention-layer"
    data_dir.mkdir()
    conn = sqlite3.connect(str(data_dir / "state.sqlite3"))
    conn.execute(
        "CREATE TABLE session_cursors (session_id TEXT PRIMARY KEY, profile TEXT NOT NULL DEFAULT 'default', "
        "cursor_uid TEXT, cursor_row_id INTEGER, slide_count INTEGER NOT NULL DEFAULT 0, "
        "pending_slide INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0)"
    )
    conn.execute("INSERT INTO session_cursors (session_id, cursor_uid, slide_count) VALUES ('old', 'abc', 3)")
    conn.commit()
    conn.close()

    store = SlideStateStore(tmp_path)
    old = store.get("old")
    assert old.cursor_uid == "abc" and old.slide_count == 3 and old.header_text is None and old.boundary_uid is None
    old.header_text, old.boundary_uid = "H", "b" * 32
    store.upsert(old)
    assert store.get("old").header_text == "H" and store.get("old").boundary_uid == "b" * 32


def test_desktop_reconcile_and_dashboard_plugin_api(tmp_path, monkeypatch):
    hermes_home = tmp_path / "home"
    (hermes_home / "plugins").mkdir(parents=True)
    (hermes_home / "plugins" / "local-attention-layer").symlink_to(REPO_ROOT)
    (hermes_home / "desktop-plugins").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    from hermes_cli.desktop_plugin_halves import reconcile_desktop_halves

    reconcile_desktop_halves(hermes_home, hermes_home / "desktop-plugins")
    published_js = hermes_home / "desktop-plugins" / "local-attention-layer" / "plugin.js"
    marker = hermes_home / "desktop-plugins" / "local-attention-layer" / ".hermes-package.json"
    assert published_js.is_file()
    assert marker.is_file()

    # Load dashboard/plugin_api.py exactly as Hermes does and test FastAPI routes
    spec = importlib.util.spec_from_file_location("local_attention_layer_api_test", REPO_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/local-attention-layer")
    client = TestClient(app)

    r_status = client.get("/api/plugins/local-attention-layer/status", params={"session_id": "s1"})
    assert r_status.status_code == 200
    assert r_status.json()["config"]["mode"] == "active", "no mode saved in this home: the default"

    r_mode = client.post("/api/plugins/local-attention-layer/mode", json={"session_id": "s1", "mode": "active"})
    assert r_mode.status_code == 200
    assert r_mode.json()["session"]["effective_mode"] == "active"

    r_slide = client.post("/api/plugins/local-attention-layer/slide", json={"session_id": "s1"})
    assert r_slide.status_code == 200
    assert r_slide.json()["session"]["pending_slide"] is True

    # A line 0.3.x logged keeps its old event name on disk; the route lists it by today's name.
    from local_attention_layer.state import FrameLogger

    FrameLogger(hermes_home).append({"event": "hop_fetch", "session_id": "s1", "success": True})
    r_frames = client.get("/api/plugins/local-attention-layer/frames", params={"session_id": "s1"})
    assert r_frames.status_code == 200
    events = [f["event"] for f in r_frames.json()["frames"]]
    assert "slide_fetch" in events and "hop_fetch" not in events

    r_reset = client.post("/api/plugins/local-attention-layer/reset", json={"session_id": "s1"})
    assert r_reset.status_code == 200
    assert r_reset.json()["session"]["pending_slide"] is False
    assert r_reset.json()["session"]["effective_mode"] == "active", "a reset clears the frame, not the mode"

    # Reject path traversal in profile query
    r_bad = client.get("/api/plugins/local-attention-layer/status", params={"profile": "../etc"})
    assert r_bad.status_code == 400


def test_install_sh_against_scratch_hermes_home(tmp_path, hermes_standin):
    scratch_home = tmp_path / "scratch-hermes"
    (scratch_home / "profiles" / "work").mkdir(parents=True)
    (scratch_home / "profiles" / "work" / "config.yaml").write_text(
        "model:\n  default: work:latest\ncompression:\n  enabled: true\n",
        encoding="utf-8",
    )
    env = {**os.environ, "HERMES_HOME": str(scratch_home), **hermes_standin.env}

    res_install = subprocess.run(
        ["bash", str(REPO_ROOT / "install.sh"), "--profile", "work", "--apply-config", "--mode", "dry_run"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Installed symlink" in res_install.stdout
    assert (scratch_home / "profiles" / "work" / "plugins" / "local-attention-layer").is_symlink()
    backups = list((scratch_home / "profiles" / "work").glob("config.yaml.bak-local-attention-layer-*"))
    assert len(backups) == 1

    import yaml

    cfg = yaml.safe_load((scratch_home / "profiles" / "work" / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["context"]["engine"] == "local-attention-layer"
    assert cfg["compression"]["enabled"] is False
    assert cfg["plugins"]["entries"]["local-attention-layer"]["settings"]["mode"] == "dry_run"
    assert cfg["model"]["default"] == "work:latest", "keys install.sh does not own are left as they were"
    assert hermes_standin.changes() == hermes_standin.expected("dry_run"), "/slide is only registered for an enabled plugin"

    res_status = subprocess.run(
        ["bash", str(REPO_ROOT / "install.sh"), "--profile", "work", "--status"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "context.engine='local-attention-layer'" in res_status.stdout

    res_uninst = subprocess.run(
        ["bash", str(REPO_ROOT / "install.sh"), "--profile", "work", "--uninstall"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Removed symlink" in res_uninst.stdout
    assert not (scratch_home / "profiles" / "work" / "plugins" / "local-attention-layer").exists()


# --------------------------------------------------------------------------- the real turn loop


def _run_wire(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    """tests/e2e_wire.py: a real AIAgent, the real store and tools, a local scripted model endpoint."""
    env = {k: v for k, v in os.environ.items() if k != "HERMES_HOME"}
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "tests" / "e2e_wire.py"), str(tmp_path), *args],
        env=env, capture_output=True, text=True, timeout=600,
    )


def test_e2e_active_mode_inside_a_real_agent_turn_loop(tmp_path):
    result = _run_wire(tmp_path, "active", "600")
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-3000:]
    assert "CHECKS FAILED" not in result.stdout and "ALL CHECKS PASSED" in result.stdout


def test_e2e_dry_run_inside_a_real_agent_turn_loop(tmp_path):
    result = _run_wire(tmp_path, "dry_run")
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-3000:]
    assert "CHECKS FAILED" not in result.stdout and "ALL CHECKS PASSED" in result.stdout
