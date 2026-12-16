"""install.sh --apply-config changes config.yaml only through hermes commands, and only the keys it owns.

A Hermes maintainer asked for this in review: no YAML round trip over the user's whole config, so
unrelated settings and comments survive. These tests run the real script. ``hermes config get/set`` run
Hermes's own config code through the stand-in in tests/hermes_cli_standin.py; ``hermes plugins enable``
is recorded there unless LAL_HERMES_REAL_ENABLE=1.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
NAME = "local-attention-layer"

ORIGINAL = """\
# Top comment: keep me.
model:
  default: hop64:latest   # trailing comment on model
  provider: custom
context:
  engine: compressor       # install.sh changes this value
compression:
  enabled: true            # install.sh changes this value
  threshold: 0.5           # unrelated compression key
plugins:
  enabled:
    - some-other-plugin
ctx_hop:
  mode: dry_run            # the old section, left alone
  overlap_max_tokens: 12000

# A comment between sections.
display:
  personality: kawaii      # unrelated section
"""
# The two lines whose values install.sh sets. Every other line must survive as written.
CHANGED = {
    "  engine: compressor       # install.sh changes this value",
    "  enabled: true            # install.sh changes this value",
}


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(ORIGINAL, encoding="utf-8")
    return home


def _apply(home: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(REPO_ROOT / "install.sh"), "--apply-config", "--mode", "active"],
        env={**os.environ, "HERMES_HOME": str(home), **env}, capture_output=True, text=True,
    )


def test_apply_config_changes_only_its_own_keys(tmp_path, hermes_standin):
    home = _home(tmp_path)
    res = _apply(home, hermes_standin.env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert hermes_standin.changes() == hermes_standin.expected("active"), "install.sh runs these hermes commands and no others"
    for call in hermes_standin.changes():
        assert f"hermes {call}" in res.stdout, "each command is printed as it runs"

    after = (home / "config.yaml").read_text(encoding="utf-8")
    kept = after.splitlines()
    for line in ORIGINAL.splitlines():
        if line.strip() and line not in CHANGED:
            assert line in kept, f"install.sh dropped or rewrote {line!r}"

    cfg = yaml.safe_load(after)
    assert cfg["context"]["engine"] == NAME
    assert cfg["compression"] == {"enabled": False, "threshold": 0.5}
    assert cfg["plugins"]["entries"][NAME]["settings"]["mode"] == "active"
    assert "some-other-plugin" in cfg["plugins"]["enabled"]
    assert cfg["ctx_hop"] == {"mode": "dry_run", "overlap_max_tokens": 12000}
    assert cfg["display"] == {"personality": "kawaii"}
    assert cfg["model"] == {"default": "hop64:latest", "provider": "custom"}

    backups = list(home.glob(f"config.yaml.bak-{NAME}-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == ORIGINAL


def test_a_second_apply_changes_nothing(tmp_path, hermes_standin):
    home = _home(tmp_path)
    assert _apply(home, hermes_standin.env).returncode == 0
    first = (home / "config.yaml").read_text(encoding="utf-8")
    assert _apply(home, hermes_standin.env).returncode == 0
    assert (home / "config.yaml").read_text(encoding="utf-8") == first


def test_without_hermes_nothing_changes(tmp_path):
    home = _home(tmp_path)
    no_hermes_path = os.pathsep.join(
        d for d in os.environ.get("PATH", "").split(os.pathsep) if d and not (Path(d) / "hermes").exists()
    )
    res = _apply(home, {"PATH": no_hermes_path or "/usr/bin:/bin", "HERMES_BIN": ""})
    assert res.returncode != 0
    assert "hermes command is not on PATH" in res.stderr
    assert (home / "config.yaml").read_text(encoding="utf-8") == ORIGINAL
    assert not (home / "plugins" / NAME).exists(), "the plugin link is not made when the config step cannot run"
    assert not list(home.glob("config.yaml.bak-*"))
