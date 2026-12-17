"""The ``/slide`` slash command: inspect and steer the Local Attention Layer for one session."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional

from .config import PLUGIN_NAME, load_slide_config, profile_name_from_home, resolve_hermes_home
from .metrics import threshold_tokens_for
from .protocol import COMMAND_USAGE
from .state import SlideStateStore, arm_slide


def _line_percent(cfg) -> int:
    """The slide line as a percentage of the window (ratio_num / ratio_den)."""
    return round(100 * cfg.ratio_num / cfg.ratio_den) if cfg.ratio_den else 80


def _resolve_store_for_command(hermes_home: Optional[Path | str] = None) -> tuple[SlideStateStore, Path]:
    """The store of the profile Hermes bound for this command, and that profile's home.

    Hermes runs a plugin command inside the chat's own profile (Desktop and the TUI gateway enter that
    profile's home before calling the handler), so that home is the only one this command reads or
    writes. Other profiles are never searched: a session this profile has not recorded is reported as
    such by ``/slide status``.
    """
    home = resolve_hermes_home(hermes_home)
    return SlideStateStore(home), home


def handle_slide_command(
    raw_args: str = "",
    *,
    session_id: Optional[str] = None,
    session_key: Optional[str] = None,
    platform: Optional[str] = None,
    hermes_home: Optional[Path | str] = None,
    **kwargs: Any,
) -> str:
    """Handle ``/slide [status|now|active|dry-run|reset]`` across Desktop, Gateway, and CLI."""
    del session_key, platform, kwargs
    sid = (session_id or "").strip()
    store, home = _resolve_store_for_command(hermes_home)
    profile = profile_name_from_home(home)
    cfg = load_slide_config(home)
    tokens = [part.strip().lower() for part in (raw_args or "").split() if part.strip()]
    sub = tokens[0] if tokens else "status"

    if not sid:
        sessions = store.list_sessions(limit=5)
        if not sessions:
            return f"{PLUGIN_NAME} ({profile}): default mode={cfg.mode}; no sessions recorded yet."
        lines = [f"{PLUGIN_NAME} ({profile}, default={cfg.mode}):"]
        for s in sessions:
            mode = s.mode_override or cfg.mode
            lines.append(
                f"  - {s.session_id}: mode={mode}, peak={s.peak_prompt_tokens}/{s.context_length}, "
                f"slides={s.slide_count} (shadow={s.shadow_slide_count})"
            )
        return "\n".join(lines)

    if sub in {"status", "info"}:
        state = store.get(sid)
        if state is None:
            # Read-only: status never creates a row, and never looks in another profile.
            return (
                f"{PLUGIN_NAME} [{profile}] session={sid} | not recorded in this profile yet "
                f"(it is recorded on its first provider call here) | config default={cfg.mode}"
            )
        mode = state.mode_override or cfg.mode
        thresh = threshold_tokens_for(state.context_length, cfg.ratio_num, cfg.ratio_den)
        shadow = mode == "dry_run"
        cursor = state.shadow_cursor_uid if shadow else state.cursor_uid
        slides = state.shadow_slide_count if shadow else state.slide_count
        pending = state.shadow_pending_slide if shadow else state.pending_slide
        parts = [
            f"{PLUGIN_NAME} [{state.profile}] session={sid}",
            f"mode={mode} (config default={cfg.mode})",
            f"peak={state.peak_prompt_tokens:,} / {state.context_length:,} (slides past {thresh:,}, {_line_percent(cfg)}% of the window)",
            f"slides={slides}, cursor={cursor or 'none'}" + (", slide armed for the next call" if pending else ""),
        ]
        if state.last_truncation_reason:
            when = time.strftime("%H:%M", time.localtime(state.last_truncation_at)) if state.last_truncation_at else "earlier"
            parts.append(f"possible truncation at {when} ({state.last_truncation_reason}); clears after 3 clean requests")
        if state.error_count:
            parts.append(f"errors={state.error_count} ({state.last_error})")
        return " | ".join(parts)

    if sub in {"dry-run", "dry_run", "dry"}:
        state = store.set_mode_override(sid, "dry_run")
        return f"{PLUGIN_NAME} [{profile}]: session {state.session_id} switched to dry_run (logs shadow frames, leaves requests unchanged)."

    if sub in {"active", "on"}:
        state = store.set_mode_override(sid, "active")
        return f"{PLUGIN_NAME} [{profile}]: session {state.session_id} switched to active (it slides when a request passes {_line_percent(cfg)}% of the window)."

    if sub == "now":
        state = store.get_or_create(sid, profile=profile)
        mode = state.mode_override or cfg.mode
        is_shadow = mode == "dry_run"
        arm_slide(home, sid, shadow=is_shadow, source="command", max_bytes=cfg.log_max_bytes)
        label = "dry-run slide" if is_shadow else "slide"
        return f"{PLUGIN_NAME} [{profile}]: armed one {label} on the next provider call for session {sid}."

    if sub == "reset":
        store.reset_session(sid)
        return f"{PLUGIN_NAME} [{profile}]: cleared cursor and peak counters for session {sid}."

    return f"Usage: {COMMAND_USAGE}"
