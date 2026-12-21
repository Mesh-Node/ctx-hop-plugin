"""Local Attention Layer: a sliding attention window for Hermes.

One plugin: a ContextEngine, the ``/slide`` command and the ``slide_fetch`` tool.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from agent.context_engine import ContextEngine  # noqa: F401 - required for context_engine discovery

from .commands import handle_slide_command
from .engine import SlideEngine, _SLIDE_FETCH_TOOL_SCHEMA
from .protocol import COMMAND, COMMAND_ARGS, FETCH_TOOL

logger = logging.getLogger(__name__)

_REGISTERED_ENGINE: SlideEngine | None = None
_SETUP_SKILL = Path(__file__).resolve().parent / "skills" / "setup" / "SKILL.md"
# The same text as the description in the skill's own header (a test compares them).
_SETUP_SKILL_DESCRIPTION = (
    "Use when Local Attention Layer is installed, enabled or updated, or the user asks to turn it on, check it "
    "or undo it. Selects it as the context engine with the user's consent, then verifies."
)


def _handle_slide_fetch(args, **kwargs):
    """Public tool entry. The context engine still serves the same call."""
    engine = _REGISTERED_ENGINE
    if engine is None:
        return json.dumps({"success": False, "error": "local attention layer is not registered"})
    return engine.handle_tool_call(FETCH_TOOL, args or {}, **kwargs)


def register(ctx: Any) -> SlideEngine:
    """Register the ContextEngine, the ``/slide`` command and the ``slide_fetch`` tool.

    No general hooks are registered. The engine measures each request itself inside
    ``select_context()``; Hermes calls ``on_session_reset()`` on the agent's own engine instance.
    """
    global _REGISTERED_ENGINE
    engine = SlideEngine()
    _REGISTERED_ENGINE = engine

    # Hermes calls register() once for plugins.enabled (a PluginContext) and again for context.engine (the
    # engine loader's collector). /slide comes from the plugin context only: the collector would register
    # it a second time, and Hermes logs that as a conflict on every agent build. ``plugin_id`` is the
    # documented PluginContext property the collector does not have.
    if hasattr(ctx, "register_context_engine"):
        ctx.register_context_engine(engine)
    if hasattr(ctx, "register_command") and hasattr(ctx, "plugin_id"):
        ctx.register_command(
            COMMAND,
            handle_slide_command,
            description="Inspect or steer the Local Attention Layer sliding window",
            args_hint=COMMAND_ARGS,
        )
    if hasattr(ctx, "register_skill") and hasattr(ctx, "plugin_id"):
        try:
            ctx.register_skill("setup", _SETUP_SKILL, _SETUP_SKILL_DESCRIPTION)
        except Exception as exc:  # directions only: never cost the user the engine
            logger.warning("setup skill not registered: %s", exc)
    if hasattr(ctx, "register_tool"):
        ctx.register_tool(
            name=FETCH_TOOL,
            toolset="context_engine",
            schema=_SLIDE_FETCH_TOOL_SCHEMA,
            handler=_handle_slide_fetch,
            description="Fetch a stored row the attention frame omitted",
        )

    return engine


__all__ = ["SlideEngine", "register"]
