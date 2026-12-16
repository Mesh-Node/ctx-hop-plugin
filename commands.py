"""The ``/slide`` slash command: inspect and steer the Local Attention Layer for one session."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional

from .config import PLUGIN_NAME, data_dir_for, load_slide_config, profile_name_from_home, resolve_hermes_home
from .metrics import threshold_tokens_for
from .protocol import COMMAND_USAGE
from .state import SlideStateStore, arm_slide


def _line_percent(cfg) -> int:
    """The slide line as a percentage of the window (ratio_num / ratio_den)."""
    return round(100 * cfg.ratio_num / cfg.ratio_den) if cfg.ratio_den else 80


def _profile_homes(home: Path) -> list[Path]:
    """Every Hermes home that shares a root with ``home``: the root itself and each ``profiles/<name>``."""
    root = home.parent.parent if home.parent.name == "profiles" else home
    homes = [root]
    profiles = root / "profiles"
    if profiles.is_dir():
        homes.extend(sorted(p for p in profiles.iterdir() if p.is_dir()))
    return homes


def _resolve_store_for_command(
    hermes_home: Optional[Path | str] = None, session_id: str = ""
) -> tuple[SlideStateStore, Path]:
    """The store that holds this session's frame.

    A slash command can reach a handler without the chat's profile bound (one gateway serves every
    profile). The engine records each session in its own profile's store on the first provider call,
    so when the resolved home does not know the session, the home that does is used instead.
    """
    home = resolve_hermes_home(hermes_home)
    if session_id and not hermes_home:
        try:
            if SlideStateStore(home).get(session_id) is None:
                for other in _profile_homes(home):
                    if other == home or not (data_dir_for(other) / "state.sqlite3").is_file():
                        continue
                    if SlideStateStore(other).get(session_id) is not None:
                        home = other
                        break
        except Exception:
            pass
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
    store, home = _resolve_store_for_command(hermes_home, sid)
    cfg = load_slide_config(home)
    tokens = [part.strip().lower() for part in (raw_args or "").split() if part.strip()]
    sub = tokens[0] if tokens else "status"

    if not sid:
        sessions = store.list_sessions(limit=5)
        if not sessions:
            return f"{PLUGIN_NAME} ({profile_name_from_home(home)}): default mode={cfg.mode}; no sessions recorded yet."
        lines = [f"{PLUGIN_NAME} ({profile_name_from_home(home)}, default={cfg.mode}):"]
        for s in sessions:
            mode = s.mode_override or cfg.mode
            lines.append(
                f"  - {s.session_id}: mode={mode}, peak={s.peak_prompt_tokens}/{s.context_length}, "
                f"slides={s.slide_count} (shadow={s.shadow_slide_count})"
            )
        return "\n".join(lines)

    if sub in {"status", "info"}:
        state = store.get_or_create(sid, profile=profile_name_from_home(home))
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
        return f"{PLUGIN_NAME}: session {state.session_id} switched to dry_run (logs shadow frames, leaves requests unchanged)."

    if sub in {"active", "on"}:
        state = store.set_mode_override(sid, "active")
        return f"{PLUGIN_NAME}: session {state.session_id} switched to active (it slides when a request passes {_line_percent(cfg)}% of the window)."

    if sub == "now":
        state = store.get_or_create(sid, profile=profile_name_from_home(home))
        mode = state.mode_override or cfg.mode
        is_shadow = mode == "dry_run"
        arm_slide(home, sid, shadow=is_shadow, source="command", max_bytes=cfg.log_max_bytes)
        label = "dry-run slide" if is_shadow else "slide"
        return f"{PLUGIN_NAME}: armed one {label} on the next provider call for session {sid}."

    if sub == "reset":
        store.reset_session(sid)
        return f"{PLUGIN_NAME}: cleared cursor and peak counters for session {sid}."

    return f"Usage: {COMMAND_USAGE}"
