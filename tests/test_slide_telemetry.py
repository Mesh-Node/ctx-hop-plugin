"""What frames.jsonl and /slide say, and when the truncation guard speaks.

The guard compares billed prompt tokens with the size of the request that produced them. Providers
bill reasoning the request text does not show: Opus 4.5 and later keep earlier turns' thinking, other
models drop it at a turn boundary, and an agent rebuilt after a gateway restart replays none. So:

* the first reading of a new engine instance is a baseline, not a comparison;
* the first call of a new user turn is compared with the previous turn's first call;
* every other call is compared with the call before it, so a real cut still flags;
* a flag records its time and clears after three clean readings.

Every slide also names what armed it, every armed slide writes one line, and every line carries the
plugin's version.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

from local_attention_layer.commands import handle_slide_command
from local_attention_layer.state import SlideStateStore

REPO_ROOT = Path(__file__).resolve().parent.parent
FELL = "tokens_fell_while_request_grew"


def _turn_start(kit, stored):
    """The request that opens a new user turn: it ends on the person's message."""
    return stored + [kit.row("user", "next ask: please look into the next item " + "q " * 100)]


def _mid_turn(kit, stored, tag):
    """A request inside a turn: it ends on a tool result."""
    return stored + kit.tool_step(tag)


def _call(kit, engine, stored, tokens):
    kit.send(engine, stored)
    kit.respond(engine, tokens)
    return stored


def _last_flag(kit):
    return kit.events("usage")[-1]["truncation_reason"]


# ---- the truncation guard ---------------------------------------------------------------------------

def test_the_first_reading_of_a_new_engine_is_a_baseline_not_a_comparison(kit):
    first = kit.engine()
    s = _call(kit, first, _turn_start(kit, kit.history(4)), 40_000)
    s = _call(kit, first, _mid_turn(kit, s, "a"), 48_000)      # the turn's reasoning is billed too
    rebuilt = kit.engine(mode=None)                            # a gateway restart builds a new engine
    _call(kit, rebuilt, _turn_start(kit, s), 30_000)           # and replays no earlier reasoning
    assert _last_flag(kit) is None
    assert kit.state().last_truncation_reason is None


def test_a_drop_inside_a_turn_still_flags(kit):
    engine = kit.engine()
    s = _call(kit, engine, _turn_start(kit, kit.history(4)), 40_000)
    s = _call(kit, engine, _mid_turn(kit, s, "a"), 44_000)
    _call(kit, engine, _mid_turn(kit, s, "b"), 30_000)         # the provider cut the prompt
    assert _last_flag(kit) == FELL
    state = kit.state()
    assert state.last_truncation_reason == FELL and state.last_truncation_at


def test_a_new_turn_is_compared_with_the_last_turn_start(kit):
    engine = kit.engine()
    s = _call(kit, engine, _turn_start(kit, kit.history(4)), 30_000)
    s = _call(kit, engine, _mid_turn(kit, s, "a"), 38_000)     # reasoning inside the turn is billed
    s = _call(kit, engine, _mid_turn(kit, s, "b"), 45_000)
    s = s + [kit.row("assistant", "done " + "a " * 100)]
    _call(kit, engine, _turn_start(kit, s), 36_000)            # and dropped once the next turn starts
    assert _last_flag(kit) is None


def test_a_drop_at_a_turn_start_still_flags(kit):
    engine = kit.engine()
    s = _call(kit, engine, _turn_start(kit, kit.history(4)), 40_000)
    s = _call(kit, engine, _mid_turn(kit, s, "a"), 46_000)
    s = s + [kit.row("assistant", "done")]
    _call(kit, engine, _turn_start(kit, s), 25_000)            # below the last turn's start: a cut
    assert _last_flag(kit) == FELL


def test_a_rebuild_inside_a_turn_starts_a_fresh_turn_baseline(kit):
    first = kit.engine()
    s = _call(kit, first, _turn_start(kit, kit.history(4)), 40_000)
    rebuilt = kit.engine(mode=None)
    s = _call(kit, rebuilt, _mid_turn(kit, s, "a"), 30_000)    # baseline, taken inside a turn
    s = s + [kit.row("assistant", "done")]
    _call(kit, rebuilt, _turn_start(kit, s), 33_000)           # not compared with the old process's turn
    assert _last_flag(kit) is None


def test_a_flag_records_its_time_and_clears_after_three_clean_readings(kit):
    engine = kit.engine()
    s = _call(kit, engine, _turn_start(kit, kit.history(4)), 40_000)
    s = _call(kit, engine, _mid_turn(kit, s, "a"), 30_000)
    assert kit.state().last_truncation_reason == FELL
    for i, tokens in enumerate((32_000, 34_000)):
        s = _call(kit, engine, _mid_turn(kit, s, f"c{i}"), tokens)
        assert kit.state().last_truncation_reason == FELL, "still shown after one or two clean readings"
    _call(kit, engine, _mid_turn(kit, s, "c2"), 36_000)
    state = kit.state()
    assert state.last_truncation_reason is None and state.last_truncation_at is None


def test_an_image_added_mid_turn_is_not_a_truncation(kit):
    """A vision result carries its pixels as a data URL. That URL is not request growth."""
    engine = kit.engine()
    s = _call(kit, engine, _turn_start(kit, kit.history(4)), 40_000)
    image = {
        "role": "tool",
        "content": [
            {"type": "text", "text": "Image loaded into your context."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 70_000}},
        ],
    }
    _call(kit, engine, s + [kit.row("tool", image["content"])], 41_300)  # about what one image bills
    assert _last_flag(kit) is None


# ---- what armed a slide -----------------------------------------------------------------------------

def _armed(kit):
    return [line["source"] for line in kit.events("slide_armed")]


def test_the_line_arms_a_slide_and_says_so(kit):
    engine = kit.engine()
    kit.slide(engine, kit.history(200))
    cut = kit.events("frame")[-1]
    assert cut["did_slide"] is True and cut["slide_reason"] == "threshold"
    assert _armed(kit) == ["threshold"], "one line per armed slide"


def test_slide_now_names_the_command(kit):
    engine = kit.engine()
    stored = _call(kit, engine, kit.history(200), 30_000)
    assert "armed" in handle_slide_command("now", session_id="s1", hermes_home=kit.home)
    kit.send(engine, stored)
    assert kit.events("frame")[-1]["slide_reason"] == "command"
    assert _armed(kit) == ["command"]


def _plugin_api():
    spec = importlib.util.spec_from_file_location("local_attention_layer_api_sources", REPO_ROOT / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(module.router, prefix="/api/plugins/local-attention-layer")
    return TestClient(app)


def test_the_window_and_the_palette_name_themselves(kit):
    engine = kit.engine()
    stored = _call(kit, engine, kit.history(200), 30_000)
    client = _plugin_api()
    url = "/api/plugins/local-attention-layer/slide"

    assert client.post(url, json={"session_id": "s1", "source": "palette"}).status_code == 200
    kit.send(engine, stored)
    assert kit.events("frame")[-1]["slide_reason"] == "palette"

    assert client.post(url, json={"session_id": "s1"}).status_code == 200, "no source: the Slide Window"
    kit.send(engine, stored)
    assert kit.events("frame")[-1]["slide_reason"] == "window"

    assert client.post(url, json={"session_id": "s1", "source": "anything"}).status_code == 400
    assert _armed(kit) == ["palette", "window"]


def test_a_compress_request_arms_a_slide_and_names_it(kit):
    engine = kit.engine()
    stored = _call(kit, engine, kit.history(200), 30_000)
    engine.compress(kit.request(stored))
    kit.send(engine, stored)
    assert kit.events("frame")[-1]["slide_reason"] == "compress"
    assert _armed(kit) == ["compress"]


def test_a_slide_armed_before_0_4_reads_as_armed(kit):
    engine = kit.engine()
    stored = _call(kit, engine, kit.history(200), 30_000)
    store = SlideStateStore(kit.home)
    state = store.get("s1")
    state.pending_slide = True          # what 0.3.x stored: a pending slide with no source
    store.upsert(state)
    kit.send(engine, stored)
    assert kit.events("frame")[-1]["slide_reason"] == "armed"


# ---- the version, and the line in /slide -------------------------------------------------------------

def test_every_frames_line_carries_the_plugin_version(kit):
    version = str(yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))["version"])
    engine = kit.engine()
    kit.slide(engine, kit.history(200))
    handle_slide_command("now", session_id="s1", hermes_home=kit.home)
    lines = kit.events()
    assert {line["event"] for line in lines} >= {"usage", "frame", "slide_armed"}
    assert all(line.get("version") == version for line in lines)


def test_slide_status_and_active_name_the_configured_line(kit):
    engine = kit.engine(ratio_num=3, ratio_den=4)
    _call(kit, engine, kit.history(10), 20_000)
    status = handle_slide_command("status", session_id="s1", hermes_home=kit.home)
    active = handle_slide_command("active", session_id="s1", hermes_home=kit.home)
    assert "75%" in status and "80%" not in status, status
    assert "75%" in active and "80%" not in active, active
