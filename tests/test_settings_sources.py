"""Where settings are read from.

Hermes keeps a plugin's settings under ``plugins.entries.<plugin>.settings``: that is where the Desktop
plugin settings and ``hermes plugins config`` write. Through 0.2.0 this plugin read only a top-level
section of its own, so a mode chosen in that editor changed nothing. These tests write settings with
Hermes's own writer and read them back through the plugin.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

from local_attention_layer.config import (
    PLUGIN_NAME,
    SlideConfig,
    effective_settings,
    load_slide_config,
    parse_slide_config,
    settings_sources,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EDITOR_PATH = f"plugins.entries.{PLUGIN_NAME}.settings"
SCHEMA_KEYS = {"mode", "ratio_num", "ratio_den", "overlap_max_tokens", "overlap_max_fraction",
               "tool_stub_threshold_tokens"}


def _editor(**settings):
    return {"plugins": {"entries": {PLUGIN_NAME: {"settings": settings}}}}


def test_the_settings_editor_location_is_read():
    cfg = parse_slide_config(_editor(mode="active", overlap_max_tokens=9000))
    assert cfg.mode == "active" and cfg.overlap_max_tokens == 9000


def test_each_setting_comes_from_the_first_place_that_sets_it():
    raw = {
        **_editor(overlap_max_tokens=9000, mode=None),
        "local_attention_layer": {"tool_stub_threshold_tokens": 300},
        "ctx_hop": {"mode": "active", "overlap_max_tokens": 12_000, "tool_stub_threshold_tokens": 700},
    }
    assert [path for path, _mapping in settings_sources(raw)] == [EDITOR_PATH, "local_attention_layer", "ctx_hop"]
    cfg = parse_slide_config(raw)
    assert cfg.mode == "active", "a null in the editor sets nothing; ctx_hop still supplies the mode"
    assert cfg.overlap_max_tokens == 9000, "the editor is read first"
    assert cfg.tool_stub_threshold_tokens == 300, "the new section is read before the old one"
    assert effective_settings(raw) == {"mode": "active", "overlap_max_tokens": 9000, "tool_stub_threshold_tokens": 300}

    everywhere = {**_editor(mode="dry_run"), "local_attention_layer": {"mode": "active"}, "ctx_hop": {"mode": "active"}}
    assert parse_slide_config(everywhere).mode == "dry_run"


def test_changing_one_setting_in_the_editor_keeps_an_upgraded_profile_active():
    upgraded = {"ctx_hop": {"mode": "active"}}
    assert parse_slide_config(upgraded).mode == "active"
    after = parse_slide_config({**upgraded, **_editor(overlap_max_tokens=15_000)})
    assert after.mode == "active" and after.overlap_max_tokens == 15_000


def test_malformed_settings_fall_back_to_defaults():
    for raw in (None, {}, [], "x", {"plugins": None}, {"plugins": {"entries": []}},
                {"plugins": {"entries": {PLUGIN_NAME: "x"}}}, {"plugins": {"entries": {PLUGIN_NAME: {"settings": [1]}}}},
                {"local_attention_layer": "active"}, {"ctx_hop": 3}):
        assert parse_slide_config(raw) == SlideConfig(), raw


def test_the_manifest_declares_the_settings_the_engine_reads():
    from hermes_cli.plugins_state import _plugin_relative_segments

    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == PLUGIN_NAME
    schema = manifest["config_schema"]
    assert set(schema) == SCHEMA_KEYS
    defaults = SlideConfig()
    for key, spec in schema.items():
        assert _plugin_relative_segments(key) == (key,), "a key Hermes's settings editor can store"
        assert spec["default"] == getattr(defaults, key), key
    # The two top-level sections the engine also reads are declared, so Hermes knows the keys are in use.
    declared = set(manifest["config_keys"])
    assert declared == {f"{section}.{key}" for section in ("local_attention_layer", "ctx_hop") for key in SCHEMA_KEYS}


def test_a_setting_saved_by_hermes_reaches_the_engine_hermes_loads(kit):
    from hermes_cli.plugins_settings.fields import plugin_settings_fields, save_plugin_settings

    kit.write_config("dry_run")  # a scratch home with local_attention_layer.mode: dry_run
    plugin_dir = kit.home / "plugins" / PLUGIN_NAME
    assert load_slide_config(kit.home).mode == "dry_run"
    before = {f["key"]: f.get("value") for f in plugin_settings_fields(PLUGIN_NAME, plugin_dir)}
    assert set(before) == SCHEMA_KEYS

    # What the Desktop plugin settings and `hermes plugins config` call.
    written = save_plugin_settings(PLUGIN_NAME, plugin_dir, {"mode": "active", "overlap_max_tokens": 9000})
    assert set(written) == {"mode", "overlap_max_tokens"}

    stored = yaml.safe_load((kit.home / "config.yaml").read_text(encoding="utf-8"))
    assert stored["plugins"]["entries"][PLUGIN_NAME]["settings"] == {"mode": "active", "overlap_max_tokens": 9000}
    shown = {f["key"]: f.get("value") for f in plugin_settings_fields(PLUGIN_NAME, plugin_dir)}
    assert shown["mode"] == "active" and shown["overlap_max_tokens"] == 9000

    cfg = load_slide_config(kit.home)
    assert cfg.mode == "active" and cfg.overlap_max_tokens == 9000

    # The engine Hermes loads from that home is active: it cuts.
    engine = kit.engine(mode=None)
    request, framed = kit.slide(engine, kit.history(200))
    assert len(framed) < len(request) / 2 and kit.state().slide_count == 1


def test_settings_are_read_on_a_runtime_without_pyyaml(tmp_path, monkeypatch):
    import sys

    (tmp_path / "config.yaml").write_text(
        f"plugins:\n  entries:\n    {PLUGIN_NAME}:\n      settings:\n        overlap_max_tokens: 9000\n"
        "ctx_hop:\n  mode: active\n  overlap_max_fraction: 0.2\n",
        encoding="utf-8",
    )
    with_pyyaml = load_slide_config(tmp_path)

    monkeypatch.setitem(sys.modules, "yaml", None)  # `import yaml` now raises ImportError
    without_pyyaml = load_slide_config(tmp_path)

    assert without_pyyaml == with_pyyaml
    assert (without_pyyaml.mode, without_pyyaml.overlap_max_tokens, without_pyyaml.overlap_max_fraction) == ("active", 9000, 0.2)

    (tmp_path / "config.yaml").write_text("ctx_hop: [unclosed\n", encoding="utf-8")
    assert load_slide_config(tmp_path) == SlideConfig(), "a file neither reader can parse gives the defaults"


def test_install_sh_mode_lands_where_it_will_be_read(tmp_path, hermes_standin):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(
        f"plugins:\n  entries:\n    {PLUGIN_NAME}:\n      settings:\n        mode: dry_run\n", encoding="utf-8")
    env = {**os.environ, "HERMES_HOME": str(home), **hermes_standin.env}

    res = subprocess.run(["bash", str(REPO_ROOT / "install.sh"), "--apply-config", "--mode", "active"],
                         env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert load_slide_config(home).mode == "active", "--mode active must not be overridden by the editor's dry_run"

    status = subprocess.run(["bash", str(REPO_ROOT / "install.sh"), "--status"], env=env, capture_output=True, text=True)
    assert f"mode='active' (from {EDITOR_PATH})" in status.stdout
