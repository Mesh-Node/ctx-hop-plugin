"""0.4.3: a profile that never saved a mode runs Active. A mode somebody saved is always kept.

Through 0.4.2 an unset mode meant dry run, so turning the plugin on changed nothing until a second
setting was written. The default is the only thing that moved: no new setting, and no config written
on the user's behalf.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

from local_attention_layer.config import PLUGIN_NAME, SlideConfig, load_slide_config, parse_slide_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def _saved(mode):
    return {"plugins": {"entries": {PLUGIN_NAME: {"settings": {"mode": mode}}}}}


def test_a_profile_with_no_saved_mode_is_active():
    assert SlideConfig().mode == "active"
    for raw in (None, {}, {"plugins": {"entries": {PLUGIN_NAME: {"settings": {}}}}}, _saved(None), _saved("  ")):
        assert parse_slide_config(raw).mode == "active", raw


def test_a_saved_mode_is_kept():
    assert parse_slide_config(_saved("dry_run")).mode == "dry_run"
    assert parse_slide_config(_saved("dry-run")).mode == "dry_run"
    assert parse_slide_config(_saved("active")).mode == "active"
    assert parse_slide_config({"local_attention_layer": {"mode": "dry_run"}}).mode == "dry_run"
    assert parse_slide_config({"ctx_hop": {"mode": "dry_run"}}).mode == "dry_run"


def test_a_saved_mode_the_engine_cannot_read_leaves_requests_alone():
    # Somebody wrote a mode, so the default does not apply. An unreadable one must not rewrite requests.
    for bad in ("off", "activ", "disabled", 0, False, ["active"]):
        assert parse_slide_config(_saved(bad)).mode == "dry_run", bad


def test_the_manifest_and_the_engine_agree_on_the_default():
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["config_schema"]["mode"]["default"] == SlideConfig().mode == "active"


def test_install_sh_status_reports_the_same_default(tmp_path, hermes_standin):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text("context:\n  engine: local-attention-layer\n", encoding="utf-8")
    assert load_slide_config(home).mode == "active"
    env = {**os.environ, "HERMES_HOME": str(home), **hermes_standin.env}
    status = subprocess.run(["bash", str(REPO_ROOT / "install.sh"), "--status"], env=env, capture_output=True, text=True)
    assert status.returncode == 0, status.stderr
    assert "mode='active' (from default)" in status.stdout, status.stdout
