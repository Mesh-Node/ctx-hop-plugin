"""The plugin was named ctx-hop through 0.2.0. These tests cover a home that began under that name.

What must hold after the rename: a new install uses the new names only, and an install that began as
ctx-hop keeps its settings and the cursor of every session it already cut. A lost setting drops an
active profile back to dry_run, and a lost cursor sends the whole transcript again, so both are checked
through the same Hermes loader and selection hook the other tests use.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

from ctx_hop_plugin.commands import handle_hop_command
from ctx_hop_plugin.config import HopConfig, data_dir_for, load_hop_config, parse_hop_config
from ctx_hop_plugin.state import FrameLogger, HopStateStore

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
    assert parse_hop_config(old).mode == "active"
    assert parse_hop_config(old).overlap_max_tokens == 12_000

    # An empty or null new section sets nothing, so it hides nothing.
    assert parse_hop_config({**old, "local_attention_layer": {}}).mode == "active"
    assert parse_hop_config({**old, "local_attention_layer": None}).mode == "active"

    # The new section wins for the keys it sets; the old one still supplies the rest.
    both = parse_hop_config({**old, "local_attention_layer": {"mode": "dry_run"}})
    assert both.mode == "dry_run" and both.overlap_max_tokens == 12_000

    assert parse_hop_config({}) == HopConfig()
    assert parse_hop_config(None) == HopConfig()
    assert parse_hop_config({"local_attention_layer": {"mode": "active"}}).mode == "active"


def test_data_folder_choice(tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert data_dir_for(fresh) == fresh / NEW_NAME

    upgraded = tmp_path / "upgraded"
    (upgraded / OLD_NAME).mkdir(parents=True)
    assert data_dir_for(upgraded) == upgraded / NEW_NAME, "an old folder with no state in it is not adopted"
    (upgraded / OLD_NAME / "state.sqlite3").write_bytes(b"")
    assert data_dir_for(upgraded) == upgraded / OLD_NAME
    assert HopStateStore(upgraded).data_dir == FrameLogger(upgraded).data_dir == upgraded / OLD_NAME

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
    assert load_hop_config(kit.home).mode == "active", "ctx_hop.mode must still switch the engine on"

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


def test_hop_status_reads_a_session_from_the_old_folder(kit):
    engine = kit.engine()
    kit.slide(engine, kit.history(200))
    (kit.home / NEW_NAME).rename(kit.home / OLD_NAME)
    _write_upgraded_config(kit.home)

    out = handle_hop_command("status", session_id="s1", hermes_home=kit.home)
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
    loaded = load_hop_config(home)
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
