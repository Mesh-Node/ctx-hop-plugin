"""Local Attention Layer: a Hermes plugin (ContextEngine + /hop command). Named ctx-hop through 0.2.0."""

from __future__ import annotations

from typing import Any

from agent.context_engine import ContextEngine  # noqa: F401 - required for context_engine discovery

from .commands import handle_hop_command
from .engine import CtxHopEngine, _HOP_FETCH_TOOL_SCHEMA

_REGISTERED_ENGINE: CtxHopEngine | None = None


def _handle_hop_fetch(args, **kwargs):
    """Public tool entry. The context engine still serves the same call."""
    engine = _REGISTERED_ENGINE
    if engine is None:
        import json
        return json.dumps({"success": False, "error": "local attention layer is not registered"})
    return engine.handle_tool_call("hop_fetch", args or {}, **kwargs)


def register(ctx: Any) -> CtxHopEngine:
    """Register the ContextEngine and the /hop command.

    No general hooks are registered. The engine measures each request itself inside
    ``select_context()``; Hermes calls ``on_session_reset()`` on the agent's own engine instance.
    """
    global _REGISTERED_ENGINE
    engine = CtxHopEngine()
    _REGISTERED_ENGINE = engine

    # Both _EngineCollector (context.engine) and PluginContext (plugins.enabled) expose these two.
    if hasattr(ctx, "register_context_engine"):
        ctx.register_context_engine(engine)
    if hasattr(ctx, "register_command"):
        ctx.register_command(
            "hop",
            handle_hop_command,
            description="Inspect or control the Local Attention Layer sliding window",
            args_hint="[status|dry-run|active|slide|reset]",
        )
    if hasattr(ctx, "register_tool"):
        ctx.register_tool(
            name="hop_fetch",
            toolset="context_engine",
            schema=_HOP_FETCH_TOOL_SCHEMA,
            handler=_handle_hop_fetch,
            description="Fetch a stored row the attention frame omitted",
        )

    return engine


__all__ = ["CtxHopEngine", "register"]
