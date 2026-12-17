"""The manifest's ``provides_tools`` against what ``register()`` registers.

The catalog checks that a declared tool is one ``register()`` registers. ``slide_fetch`` reaches the model
through the engine's ``get_tool_schemas()``; it is also registered through ``ctx.register_tool`` so the
declaration is true for a plugin context as well. An agent still routes the call to its own engine, which
holds the session.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

import local_attention_layer
from local_attention_layer.engine import _SLIDE_FETCH_TOOL_SCHEMA

REPO_ROOT = Path(__file__).resolve().parent.parent


class _RecordingContext:
    """Stands in for Hermes's PluginContext (plugins.enabled), which carries ``plugin_id``."""

    plugin_id = "local-attention-layer"

    def __init__(self):
        self.tools: dict[str, dict] = {}
        self.engines: list = []
        self.commands: list[str] = []

    def register_context_engine(self, engine):
        self.engines.append(engine)

    def register_command(self, name, handler, **kwargs):
        self.commands.append(name)

    def register_tool(self, name, toolset, schema, handler, **kwargs):
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler}


def test_register_registers_every_tool_the_manifest_declares():
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    ctx = _RecordingContext()
    engine = local_attention_layer.register(ctx)

    assert sorted(ctx.tools) == sorted(manifest["provides_tools"]) == ["slide_fetch"]
    tool = ctx.tools["slide_fetch"]
    assert tool["toolset"] == "context_engine"
    assert tool["schema"] is _SLIDE_FETCH_TOOL_SCHEMA, "the same schema the engine offers the model"
    assert engine.get_tool_schemas() == [tool["schema"]]
    assert ctx.engines == [engine] and ctx.commands == ["slide"]


def test_the_registered_handler_answers_with_an_error_when_no_session_is_bound(tmp_path, monkeypatch):
    # The handler logs each call to the plugin's frames.jsonl under the home; keep it out of the real one.
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ctx = _RecordingContext()
    local_attention_layer.register(ctx)
    handler = ctx.tools["slide_fetch"]["handler"]

    no_session = json.loads(handler({"message_uid": "a" * 32}))
    assert no_session == {"success": False, "error": "session_id is required"}
    unknown = json.loads(handler({"session_id": "no-such-session", "message_uid": "a" * 32}))
    assert unknown["success"] is False and "no-such-session" in unknown["error"]
    assert json.loads(handler(None))["success"] is False


def test_a_context_without_register_tool_still_gets_the_engine():
    class _EngineOnly:
        engine = None

        def register_context_engine(self, engine):
            self.engine = engine

    ctx = _EngineOnly()
    assert local_attention_layer.register(ctx) is ctx.engine


def test_the_engine_loaders_context_gets_the_engine_and_no_command():
    """The context.engine collector has register_command but no plugin_id: /slide is left to the plugin context."""

    class _EngineCollector:
        engine = None

        def __init__(self):
            self.commands: list[str] = []

        def register_context_engine(self, engine):
            self.engine = engine

        def register_command(self, name, handler, **kwargs):
            self.commands.append(name)

        def register_tool(self, *args, **kwargs):
            pass

    ctx = _EngineCollector()
    assert local_attention_layer.register(ctx) is ctx.engine
    assert ctx.commands == []
