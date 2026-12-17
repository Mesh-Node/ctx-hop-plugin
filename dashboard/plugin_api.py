"""Dashboard / Desktop backend API routes (/api/plugins/local-attention-layer/)."""

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
# An alias of its own: with an older copy of the plugin installed under another folder name, a shared
# alias would hand this API that copy's modules.
_PKG_ALIAS = "_local_attention_layer_plugin_pkg"


def _ensure_plugin_pkg() -> str:
    """Import the parent plugin package safely even when plugin_api.py is loaded standalone."""
    if _PKG_ALIAS not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            _PKG_ALIAS,
            _PLUGIN_ROOT / "__init__.py",
            submodule_search_locations=[str(_PLUGIN_ROOT)],
        )
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to locate the plugin package at {_PLUGIN_ROOT}")
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[_PKG_ALIAS] = pkg
    return _PKG_ALIAS


_pkg = _ensure_plugin_pkg()
_config_mod = importlib.import_module(f"{_pkg}.config")
_metrics_mod = importlib.import_module(f"{_pkg}.metrics")
_state_mod = importlib.import_module(f"{_pkg}.state")
_legacy_mod = importlib.import_module(f"{_pkg}.legacy")

load_slide_config = _config_mod.load_slide_config
normalize_mode = _config_mod.normalize_mode
profile_name_from_home = _config_mod.profile_name_from_home
resolve_hermes_home = _config_mod.resolve_hermes_home
VALID_MODES = _config_mod.VALID_MODES
threshold_tokens_for = _metrics_mod.threshold_tokens_for
FrameLogger = _state_mod.FrameLogger
SlideStateStore = _state_mod.SlideStateStore
arm_slide = _state_mod.arm_slide
UI_SLIDE_SOURCES = importlib.import_module(f"{_pkg}.protocol").UI_SLIDE_SOURCES
normalize_frame_record = _legacy_mod.normalize_frame_record

router = APIRouter()

_PROFILE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _bound_home(*requested: Optional[str]) -> Path:
    """The Hermes home this request is bound to. A profile the request names must be that one.

    Hermes binds every ``/api/plugins/<name>/`` request to one profile (its ``?profile=``, or the profile
    of a native ticket), checks that this plugin is enabled there, and serves it from that profile's
    plugin host. These routes use that home and no other: a request naming a different profile is
    refused, so it cannot read or change a profile Hermes did not bind, or one that disabled the plugin.
    """
    home = resolve_hermes_home()
    bound = profile_name_from_home(home)
    for name in requested:
        cleaned = (name or "").strip()
        if not cleaned or cleaned.lower() == "current":
            continue
        if not _PROFILE_RE.match(cleaned):
            raise HTTPException(status_code=400, detail="Invalid profile name")
        if cleaned != bound:
            raise HTTPException(
                status_code=403,
                detail=f"This request is bound to profile '{bound}'; it cannot reach profile '{cleaned}'",
            )
    return home


def _serialize_session(state: Any, cfg: Any) -> dict[str, Any]:
    mode = state.mode_override or cfg.mode
    window = state.context_length
    thresh = threshold_tokens_for(window, cfg.ratio_num, cfg.ratio_den)
    return {
        **state.to_dict(),
        "effective_mode": mode,
        "threshold_tokens": thresh,
        "ratio": round(state.peak_prompt_tokens / window, 4) if window > 0 else 0.0,
    }


class ModeBody(BaseModel):
    # Optional; when given it must name the profile Hermes bound this request to (_bound_home).
    profile: Optional[str] = None
    session_id: str
    mode: str


class SessionActionBody(BaseModel):
    profile: Optional[str] = None
    session_id: str
    # /slide only: what armed it. The Slide Window sends "window", the command palette "palette".
    source: Optional[str] = None


@router.get("/status")
async def get_status(
    profile: Optional[str] = Query(None),
    session_id: Optional[str] = Query(None),
) -> dict[str, Any]:
    home = _bound_home(profile)
    cfg = load_slide_config(home)
    store = SlideStateStore(home)
    session_data = None
    if session_id:
        row = store.get(session_id.strip())
        if row is not None:
            session_data = _serialize_session(row, cfg)
    sessions = [_serialize_session(s, cfg) for s in store.list_sessions(limit=25)]
    return {
        "profile": profile_name_from_home(home),
        "config": {
            "mode": cfg.mode,
            "ratio_num": cfg.ratio_num,
            "ratio_den": cfg.ratio_den,
            "overlap_max_tokens": cfg.overlap_max_tokens,
            "overlap_max_fraction": cfg.overlap_max_fraction,
            "tool_stub_threshold_tokens": cfg.tool_stub_threshold_tokens,
        },
        "session": session_data,
        "sessions": sessions,
    }


@router.get("/frames")
async def get_frames(
    profile: Optional[str] = Query(None),
    session_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    home = _bound_home(profile)
    cfg = load_slide_config(home)
    flog = FrameLogger(home, max_bytes=cfg.log_max_bytes)
    sid = session_id.strip() if session_id else None
    return {
        "profile": profile_name_from_home(home),
        "frames": [normalize_frame_record(r) for r in flog.read_recent(limit=limit, session_id=sid)],
    }


@router.post("/mode")
async def set_mode(body: ModeBody, profile: Optional[str] = Query(None)) -> dict[str, Any]:
    sid = body.session_id.strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session_id is required")
    raw_norm = body.mode.strip().lower().replace("-", "_")
    if raw_norm not in VALID_MODES:
        raise HTTPException(status_code=400, detail="mode must be 'dry_run' or 'active'")
    home = _bound_home(profile, body.profile)
    cfg = load_slide_config(home)
    store = SlideStateStore(home)
    updated = store.set_mode_override(sid, normalize_mode(raw_norm))
    return {"ok": True, "session": _serialize_session(updated, cfg)}


@router.post("/slide")
async def trigger_slide(body: SessionActionBody, profile: Optional[str] = Query(None)) -> dict[str, Any]:
    sid = body.session_id.strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session_id is required")
    source = (body.source or "window").strip().lower()
    if source not in UI_SLIDE_SOURCES:
        raise HTTPException(status_code=400, detail="source must be 'window' or 'palette'")
    home = _bound_home(profile, body.profile)
    cfg = load_slide_config(home)
    current = SlideStateStore(home).get_or_create(sid)
    mode = current.mode_override or cfg.mode
    updated = arm_slide(home, sid, shadow=(mode == "dry_run"), source=source, max_bytes=cfg.log_max_bytes)
    return {"ok": True, "session": _serialize_session(updated, cfg)}


@router.post("/reset")
async def reset_session(body: SessionActionBody, profile: Optional[str] = Query(None)) -> dict[str, Any]:
    sid = body.session_id.strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session_id is required")
    home = _bound_home(profile, body.profile)
    cfg = load_slide_config(home)
    store = SlideStateStore(home)
    updated = store.reset_session(sid)
    return {"ok": True, "session": _serialize_session(updated, cfg)}
