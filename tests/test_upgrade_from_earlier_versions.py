"""Upgrades from earlier versions.

Through 0.2.0 the plugin itself was named ctx-hop; through 0.3.x its protocol used the hop names
(``[ctx-hop attention frame``, ``[ctx-hop stub:``, ``hop_fetch``). What must hold: a new install uses the
new names only, an install that began as ctx-hop keeps its settings and the cursor of every session it
already cut, and a session cut under 0.3.x replays in the slide wording, byte-stable. A lost setting drops an
active profile back to dry_run, and a lost cursor sends the whole transcript again, so both are checked
through the same Hermes loader and selection hook the other tests use.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

import yaml

from local_attention_layer.commands import handle_slide_command
from local_attention_layer.config import SlideConfig, data_dir_for, load_slide_config, parse_slide_config
from local_attention_layer.frame import DroppedToolRef, Row, pick_task, render_header, stub_for
from local_attention_layer.legacy import is_frame_header, is_stub, migrate_stored_header, normalize_frame_record
from local_attention_layer.state import FrameLogger, SessionCursorState, SlideStateStore

REPO_ROOT = Path(__file__).resolve().parent.parent

NEW_NAME = "local-attention-layer"
OLD_NAME = "ctx-hop"


def _write_upgraded_config(home: Path, section: str = "ctx_hop:\n  mode: active\n") -> None:
    """The config of an install that switched context.engine and left its ctx_hop settings where they were."""
    (home / "config.yaml").write_text(
        f"context:\n  engine: {NEW_NAME}\ncompression:\n  enabled: false\n{section}", encoding="utf-8")


def test_a_new_install_uses_the_new_names_only(kit):
    engine = kit.engine()
    assert engine.name == NEW_NAME
    kit.slide(engine, kit.history(200))

    assert (kit.home / NEW_NAME / "state.sqlite3").is_file()
    assert (kit.home / NEW_NAME / "frames.jsonl").is_file()
    assert not (kit.home / OLD_NAME).exists(), "a new install never creates the old folder"


def test_ctx_hop_settings_are_still_read_key_by_key():
    old = {"ctx_hop": {"mode": "active", "overlap_max_tokens": 12_000}}
    assert parse_slide_config(old).mode == "active"
    assert parse_slide_config(old).overlap_max_tokens == 12_000

    # An empty or null new section sets nothing, so it hides nothing.
    assert parse_slide_config({**old, "local_attention_layer": {}}).mode == "active"
    assert parse_slide_config({**old, "local_attention_layer": None}).mode == "active"

    # The new section wins for the keys it sets; the old one still supplies the rest.
    both = parse_slide_config({**old, "local_attention_layer": {"mode": "dry_run"}})
    assert both.mode == "dry_run" and both.overlap_max_tokens == 12_000

    assert parse_slide_config({}) == SlideConfig()
    assert parse_slide_config(None) == SlideConfig()
    assert parse_slide_config({"local_attention_layer": {"mode": "active"}}).mode == "active"


def test_data_folder_choice(tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert data_dir_for(fresh) == fresh / NEW_NAME

    upgraded = tmp_path / "upgraded"
    (upgraded / OLD_NAME).mkdir(parents=True)
    assert data_dir_for(upgraded) == upgraded / NEW_NAME, "an old folder with no state in it is not adopted"
    (upgraded / OLD_NAME / "state.sqlite3").write_bytes(b"")
    assert data_dir_for(upgraded) == upgraded / OLD_NAME
    assert SlideStateStore(upgraded).data_dir == FrameLogger(upgraded).data_dir == upgraded / OLD_NAME

    # The new folder wins as soon as it exists (the owner moved the data over by hand).
    (upgraded / NEW_NAME).mkdir()
    assert data_dir_for(upgraded) == upgraded / NEW_NAME


def test_a_session_cut_under_the_old_name_keeps_its_cursor_and_its_settings(kit):
    engine = kit.engine()  # mode: active
    stored = kit.history(200)
    request, framed = kit.slide(engine, stored)
    assert len(framed) < len(request) / 2
    cursor = kit.state().cursor_uid
    assert cursor

    # Lay the home out the way 0.2.0 left it: data in ctx-hop/, settings under ctx_hop:. The owner has
    # installed the renamed plugin and pointed context.engine at it, and nothing else.
    (kit.home / NEW_NAME).rename(kit.home / OLD_NAME)
    _write_upgraded_config(kit.home)

    restarted = kit.engine(mode=None)
    assert restarted is not engine and restarted.name == NEW_NAME
    assert load_slide_config(kit.home).mode == "active", "ctx_hop.mode must still switch the engine on"

    _request, again = kit.send(restarted, stored)
    assert again == framed, "the request after the upgrade is the same frame, byte for byte"
    state = kit.state()
    assert state.cursor_uid == cursor and state.slide_count == 1, "the upgrade must not cut a second time"
    assert not (kit.home / NEW_NAME).exists(), "nothing is moved or created beside the old folder"

    # The next cut on that session lands in the same store.
    more = stored + kit.history(60)
    kit.respond(restarted, 60_000)
    _request, second = kit.send(restarted, more)
    assert kit.state().slide_count == 2
    assert kit.header_index(second) == 1
    assert not (kit.home / NEW_NAME).exists()


def test_slide_status_reads_a_session_from_the_old_folder(kit):
    engine = kit.engine()
    kit.slide(engine, kit.history(200))
    (kit.home / NEW_NAME).rename(kit.home / OLD_NAME)
    _write_upgraded_config(kit.home)

    out = handle_slide_command("status", session_id="s1", hermes_home=kit.home)
    assert out.startswith(f"{NEW_NAME} [") and "slides=1" in out and "mode=active" in out


def _install(home: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "HERMES_HOME": str(home), **(env or {})}
    return subprocess.run(["bash", str(REPO_ROOT / "install.sh"), *args], env=env, capture_output=True, text=True)


def test_install_sh_carries_an_old_symlink_install_over(tmp_path, hermes_standin):
    home = tmp_path / "home"
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / OLD_NAME).symlink_to(REPO_ROOT)  # what install.sh made before the rename
    (home / OLD_NAME).mkdir()
    (home / OLD_NAME / "state.sqlite3").write_bytes(b"")
    (home / "config.yaml").write_text(
        "context:\n  engine: ctx-hop\ncompression:\n  enabled: false\n"
        "ctx_hop:\n  mode: active\n  overlap_max_tokens: 12000\n"
        "plugins:\n  enabled:\n    - ctx-hop\n    - some-other-plugin\n",
        encoding="utf-8",
    )

    res = _install(home, "--apply-config", "--mode", "active", env=hermes_standin.env)
    assert res.returncode == 0, res.stderr
    assert hermes_standin.changes() == hermes_standin.expected("active")
    assert "Removed old symlink" in res.stdout and "Installed symlink" in res.stdout
    assert not (home / "plugins" / OLD_NAME).exists() and not (home / "plugins" / OLD_NAME).is_symlink()
    assert (home / "plugins" / NEW_NAME).is_symlink()

    cfg = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["context"]["engine"] == NEW_NAME
    assert cfg["ctx_hop"] == {"mode": "active", "overlap_max_tokens": 12000}, "the old section is left as it is"
    assert "local_attention_layer" not in cfg
    assert cfg["plugins"]["entries"][NEW_NAME]["settings"]["mode"] == "active"
    assert "some-other-plugin" in cfg["plugins"]["enabled"]
    loaded = load_slide_config(home)
    assert loaded.mode == "active" and loaded.overlap_max_tokens == 12_000, "ctx_hop still supplies what is not set elsewhere"

    status = _install(home, "--status", env=hermes_standin.env)
    assert f"Data folder : {home / OLD_NAME}" in status.stdout, "the existing data folder stays in use"
    assert f"mode='active' (from plugins.entries.{NEW_NAME}.settings)" in status.stdout
    assert (home / OLD_NAME / "state.sqlite3").is_file()


def test_install_sh_leaves_an_installed_copy_under_the_old_name_alone(tmp_path, hermes_standin):
    home = tmp_path / "home"
    old_copy = home / "plugins" / OLD_NAME
    old_copy.mkdir(parents=True)  # a real directory: what `hermes plugins install` leaves
    (old_copy / "plugin.yaml").write_text("name: ctx-hop\n", encoding="utf-8")

    res = _install(home, env=hermes_standin.env)
    assert res.returncode == 0, res.stderr
    assert "hermes plugins remove ctx-hop" in res.stdout
    assert hermes_standin.calls() == [], "without --apply-config the config is not touched"
    assert (old_copy / "plugin.yaml").is_file(), "an installed copy is never removed by this script"
    assert (home / "plugins" / NEW_NAME).is_symlink()

    status = _install(home, "--status", env=hermes_standin.env)
    assert "Old install" in status.stdout


# ---- 0.3.x -> 0.4.0: the protocol's names changed from hop to slide --------------------------------

# Written by 0.3.2's own render_header (commit f98f645). Its Task quotes an old name on purpose: the
# rewrite must leave quoted conversation alone.
HEADER_0_3 = (
    "[ctx-hop attention frame #2 | cut at 53,000 of 65,536 tokens]\n"
    "Task: Check why hop_fetch failed on the restart path.\n"
    "Continue: I mapped the restart path.\n"
    "History: the 30 message(s) before this frame, and the 2 tool result(s) shown as ctx-hop stubs, "
    "stay verbatim on disk at @session:work/s9.\n"
    "Dropped tool results behind cursor (stored on disk; fetch with hop_fetch):\n"
    '- terminal: message_uid="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" (behind cursor, 2,029 chars)\n'
    "- read_file: row_id=17 (behind cursor, 512 chars)\n"
    "(38 older dropped tool result(s) behind cursor omitted; showing latest 2 of 40)\n"
    'Read exact text with hop_fetch(session_id="s9", message_uid=..., offset=0). If truncated, call hop_fetch '
    "again with offset=next_offset to read the next page. Fetch omitted details; do not reconstruct them from memory."
)


def _header_today() -> str:
    return render_header(
        session_id="s9", profile="work", slide_count=2, peak_tokens=53_000, context_length=65_536,
        task="Check why hop_fetch failed on the restart path.", cont="I mapped the restart path.",
        dropped_count=30, stubbed_count=2,
        dropped_tools=[DroppedToolRef("terminal", "a" * 32, None, 2029), DroppedToolRef("read_file", None, 17, 512)],
        dropped_tools_total=40,
    )


def _in_0_3_wording(text: str) -> str:
    """Today's header as 0.3.x stored it (the inverse of the rewrite, for the engine-level test)."""
    lines = text.split("\n")
    lines[0] = "[ctx-hop attention frame" + lines[0][len("[slide frame"):]
    for idx, line in enumerate(lines):
        if line.startswith(("History: ", "Dropped tool results behind cursor", "Read exact text with slide_fetch(")):
            lines[idx] = line.replace(" shown as slide stubs", " shown as ctx-hop stubs").replace("slide_fetch", "hop_fetch")
    return "\n".join(lines)


def test_a_header_stored_by_0_3_reads_exactly_as_todays_renderer_writes_it():
    migrated = migrate_stored_header(HEADER_0_3)
    assert migrated == _header_today()
    assert migrated.startswith("[slide frame #2 | cut at 53,000 of 65,536 tokens]\n")
    assert "Task: Check why hop_fetch failed on the restart path." in migrated, "quoted conversation is not rewritten"
    assert migrate_stored_header(migrated) == migrated, "a header in today's wording is left alone"
    assert migrate_stored_header(None) is None


def test_stubs_and_headers_in_the_0_3_wording_are_still_recognized():
    old_stub = ("[ctx-hop stub: 'read_file' result omitted from this frame (~900 est. tokens). "
                'Read the exact text with hop_fetch(session_id="s9", row_id=5).]')
    assert is_stub(old_stub) and is_frame_header(HEADER_0_3)
    # A stub is never stubbed again, whichever wording it carries.
    tool_row = Row(msg={"role": "tool", "content": old_stub, "tool_call_id": "c1", "name": "read_file"},
                   uid="b" * 32, row_id=5, src=None)
    assert stub_for(tool_row, session_id="s9", threshold_tokens=1) is None
    # A replayed header (a fork's transcript holds one) is never picked as the task.
    header_row = Row(msg={"role": "user", "content": HEADER_0_3}, uid="c" * 32, row_id=6, src=None)
    assert pick_task([header_row]) is None


def test_state_written_by_0_3_loads_in_todays_wording(tmp_path):
    SlideStateStore(tmp_path).upsert(
        SessionCursorState(session_id="s9", header_text=HEADER_0_3, shadow_header_text=HEADER_0_3, slide_count=2))
    loaded = SlideStateStore(tmp_path).get("s9")
    assert loaded.header_text == _header_today() and loaded.shadow_header_text == _header_today()
    assert loaded.slide_count == 2


def test_a_session_cut_by_0_3_replays_in_todays_wording_byte_stable(kit):
    engine = kit.engine()
    stored = kit.history(200)
    _request, framed = kit.slide(engine, stored)
    header_today = framed[kit.header_index(framed)]["content"]
    stored_0_3 = _in_0_3_wording(header_today)
    assert stored_0_3 != header_today and "hop_fetch" in stored_0_3

    db = sqlite3.connect(str(kit.home / NEW_NAME / "state.sqlite3"))
    db.execute("UPDATE session_cursors SET header_text = ? WHERE session_id = 's1'", (stored_0_3,))
    db.commit()
    db.close()

    restarted = kit.engine(mode=None)
    _r1, first = kit.send(restarted, stored)
    _r2, second = kit.send(restarted, stored)
    assert first == framed, "a 0.3.x header replays as the frame today's engine would have cut"
    assert second == first, "and stays byte-stable from one request to the next"


def test_fetch_events_logged_by_0_3_are_listed_by_todays_name(tmp_path):
    log = FrameLogger(tmp_path)
    log.append({"event": "hop_fetch", "session_id": "s9", "success": True})
    log.append({"event": "slide_fetch", "session_id": "s9", "success": True})
    events = [normalize_frame_record(r)["event"] for r in log.read_recent(session_id="s9")]
    assert events == ["slide_fetch", "slide_fetch"]
