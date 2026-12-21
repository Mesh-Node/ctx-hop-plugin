"""The directions an agent follows to select the engine: after-install.md and the bundled setup skill."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

import local_attention_layer
from local_attention_layer.config import PLUGIN_NAME

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL = REPO_ROOT / "skills" / "setup" / "SKILL.md"
AFTER_INSTALL = REPO_ROOT / "after-install.md"
SELECT = ("hermes config set context.engine local-attention-layer", "hermes config set compression.enabled false")


class _EngineLoader:
    """What Hermes passes when it loads the plugin as the context engine: no plugin_id."""

    def __init__(self):
        self.skills = {}

    def register_context_engine(self, engine):
        self.engine = engine

    def register_skill(self, name, path, description="", frontmatter=None):
        if not Path(path).exists():  # as Hermes does
            raise FileNotFoundError(path)
        self.skills[name] = (Path(path), description)


class _PluginContext(_EngineLoader):
    plugin_id = PLUGIN_NAME


def test_the_enabled_plugin_registers_the_setup_skill_once():
    ctx = _PluginContext()
    local_attention_layer.register(ctx)
    path, description = ctx.skills["setup"]
    front = yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])
    assert path == SKILL and front["name"] == "setup"
    assert description == front["description"], "the listing and the file say the same"

    loader = _EngineLoader()
    local_attention_layer.register(loader)
    assert loader.skills == {}, "the engine load must not register it a second time"


def test_a_missing_skill_file_does_not_cost_the_engine(monkeypatch, tmp_path):
    monkeypatch.setattr(local_attention_layer, "_SETUP_SKILL", tmp_path / "gone.md")
    ctx = _PluginContext()
    assert local_attention_layer.register(ctx) is ctx.engine
    assert ctx.skills == {}


def test_both_files_give_the_same_commands_and_ask_first():
    for doc in (SKILL, AFTER_INSTALL):
        text = doc.read_text(encoding="utf-8")
        assert all(command in text for command in SELECT), doc.name
        assert re.search(r"\bask\b", text) and "/slide status" in text and "Undo" in text, doc.name
    assert f"{PLUGIN_NAME}:setup" in AFTER_INSTALL.read_text(encoding="utf-8")
