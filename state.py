"""Durable WAL-backed SQLite cursor store and rotating JSONL frame logger."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Optional

from .config import (
    DEFAULT_LOG_MAX_BYTES,
    PLUGIN_VERSION,
    data_dir_for,
    normalize_mode,
    profile_name_from_home,
    resolve_hermes_home,
)
from .legacy import migrate_stored_header

# Fields that exist once for the live frame and once, prefixed ``shadow_``, for the dry-run frame.
SIDE_FIELDS = (
    "cursor_uid",
    "cursor_row_id",
    "boundary_uid",
    "boundary_row_id",
    "header_text",
    "slide_count",
    "pending_slide",
    "pending_slide_source",
    "last_slide_at",
    "slide_peak_tokens",
)


@dataclass
class SessionCursorState:
    """Persisted attention-window state for a single Hermes session.

    ``cursor_*`` names the first stored row the frame keeps. ``boundary_*`` names the last row that
    existed when the frame was cut: rows up to it are the carried tail (large tool results stubbed),
    rows after it are live work (always verbatim). ``header_text`` is the overlap message rendered at
    the cut and replayed byte-for-byte until the next cut.
    """

    session_id: str
    profile: str = "default"
    cursor_uid: Optional[str] = None
    cursor_row_id: Optional[int] = None
    boundary_uid: Optional[str] = None
    boundary_row_id: Optional[int] = None
    header_text: Optional[str] = None
    slide_count: int = 0
    pending_slide: bool = False
    # What armed the pending slide (protocol.SLIDE_SOURCES); None for a slide 0.3.x armed.
    pending_slide_source: Optional[str] = None
    last_slide_at: Optional[float] = None
    slide_peak_tokens: int = 0
    shadow_cursor_uid: Optional[str] = None
    shadow_cursor_row_id: Optional[int] = None
    shadow_boundary_uid: Optional[str] = None
    shadow_boundary_row_id: Optional[int] = None
    shadow_header_text: Optional[str] = None
    shadow_slide_count: int = 0
    shadow_pending_slide: bool = False
    shadow_pending_slide_source: Optional[str] = None
    shadow_last_slide_at: Optional[float] = None
    shadow_slide_peak_tokens: int = 0
    peak_prompt_tokens: int = 0
    last_prompt_tokens: int = 0
    # Size of the request that produced ``last_prompt_tokens`` (the last trusted reading).
    last_request_chars: Optional[int] = None
    # The first reading of the current user turn: what the next turn start is compared with.
    turn_start_prompt_tokens: int = 0
    turn_start_request_chars: Optional[int] = None
    context_length: int = 0
    suspect_json: Optional[str] = None
    last_truncation_reason: Optional[str] = None
    last_truncation_at: Optional[float] = None
    # Clean readings since the last flag; the flag clears at engine.TRUNCATION_CLEAR_AFTER.
    truncation_clean_readings: int = 0
    task_anchor: Optional[str] = None
    mode_override: Optional[str] = None
    error_count: int = 0
    last_error: Optional[str] = None
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_SQL_TYPES = {"int": "INTEGER", "bool": "INTEGER", "float": "REAL", "str": "TEXT"}


def _column_defs() -> list[tuple[str, str]]:
    """(name, SQL declaration) per dataclass field, so the table always matches the dataclass."""
    out: list[tuple[str, str]] = []
    for f in fields(SessionCursorState):
        type_name = str(f.type)
        optional = "Optional" in type_name
        base = next((sql for key, sql in _SQL_TYPES.items() if key in type_name), "TEXT")
        if f.name == "session_id":
            decl = "TEXT PRIMARY KEY"
        elif optional:
            decl = base
        elif base == "TEXT":
            decl = "TEXT NOT NULL DEFAULT 'default'" if f.name == "profile" else "TEXT NOT NULL DEFAULT ''"
        else:
            decl = f"{base} NOT NULL DEFAULT 0"
        out.append((f.name, decl))
    return out


_COLUMNS = _column_defs()
_COLUMN_NAMES = [name for name, _ in _COLUMNS]
_BOOL_FIELDS = {f.name for f in fields(SessionCursorState) if str(f.type) == "bool"}
_INT_FIELDS = {f.name for f in fields(SessionCursorState) if str(f.type) == "int"}

_SCHEMA_SQL = "CREATE TABLE IF NOT EXISTS session_cursors (\n    " + ",\n    ".join(
    f"{name} {decl}" for name, decl in _COLUMNS
) + "\n);"

_UPSERT_SQL = (
    f"INSERT INTO session_cursors ({', '.join(_COLUMN_NAMES)}) "
    f"VALUES ({', '.join('?' for _ in _COLUMN_NAMES)}) "
    "ON CONFLICT(session_id) DO UPDATE SET "
    + ", ".join(f"{name} = excluded.{name}" for name in _COLUMN_NAMES if name != "session_id")
)


def _row_to_state(row: sqlite3.Row) -> SessionCursorState:
    keys = set(row.keys())
    values: dict[str, Any] = {}
    for name in _COLUMN_NAMES:
        if name not in keys:
            continue
        value = row[name]
        if name in _BOOL_FIELDS:
            value = bool(value)
        elif name in _INT_FIELDS:
            value = int(value or 0)
        elif name == "updated_at":
            value = float(value or 0.0)
        elif name in ("header_text", "shadow_header_text"):
            # A header stored by 0.3.x is read in today's wording, so every reader replays the same bytes.
            value = migrate_stored_header(value)
        values[name] = value
    return SessionCursorState(**values)


def _state_to_params(state: SessionCursorState) -> tuple[Any, ...]:
    out: list[Any] = []
    for name in _COLUMN_NAMES:
        value = getattr(state, name)
        if name in _BOOL_FIELDS:
            value = 1 if value else 0
        elif name in _INT_FIELDS:
            value = int(value or 0)
        out.append(value)
    return tuple(out)


class SlideStateStore:
    """Thread- and process-safe SQLite store: ``state.sqlite3`` in the plugin's data folder (``data_dir_for``)."""

    def __init__(self, hermes_home: Optional[Path | str] = None):
        self.hermes_home = resolve_hermes_home(hermes_home)
        self.profile = profile_name_from_home(self.hermes_home)
        self.data_dir = data_dir_for(self.hermes_home)
        self.db_path = self.data_dir / "state.sqlite3"
        self._lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        if not self._initialized:
            conn.executescript(_SCHEMA_SQL)
            # A store written by an older plugin version gains the columns it lacks.
            present = {r["name"] for r in conn.execute("PRAGMA table_info(session_cursors)").fetchall()}
            for name, decl in _COLUMNS:
                if name not in present:
                    conn.execute(f"ALTER TABLE session_cursors ADD COLUMN {name} {decl}")
            conn.commit()
            self._initialized = True
        return conn

    def get(self, session_id: str) -> Optional[SessionCursorState]:
        if not session_id:
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM session_cursors WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                return _row_to_state(row) if row is not None else None
            finally:
                conn.close()

    def get_or_create(self, session_id: str, *, profile: Optional[str] = None) -> SessionCursorState:
        existing = self.get(session_id)
        if existing is not None:
            if profile and existing.profile != profile:
                existing.profile = profile
            return existing
        state = SessionCursorState(
            session_id=session_id,
            profile=profile or self.profile,
            updated_at=time.time(),
        )
        self.upsert(state)
        return state

    def upsert(self, state: SessionCursorState) -> None:
        if not state.session_id:
            return
        state.updated_at = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(_UPSERT_SQL, _state_to_params(state))
                conn.commit()
            finally:
                conn.close()

    def set_mode_override(self, session_id: str, mode: Optional[str]) -> SessionCursorState:
        norm = None if mode is None else normalize_mode(mode)
        state = self.get_or_create(session_id)
        state.mode_override = norm
        self.upsert(state)
        return state

    def request_slide(self, session_id: str, *, shadow: bool = False, source: str = "command") -> SessionCursorState:
        """Arm one slide (or one dry-run slide) for the session's next provider call."""
        state = self.get_or_create(session_id)
        prefix = "shadow_" if shadow else ""
        setattr(state, f"{prefix}pending_slide", True)
        setattr(state, f"{prefix}pending_slide_source", source)
        self.upsert(state)
        return state

    def reset_session(self, session_id: str) -> SessionCursorState:
        """Clear the frame and the usage counters; the mode override and profile stay."""
        current = self.get_or_create(session_id)
        state = SessionCursorState(
            session_id=current.session_id,
            profile=current.profile,
            context_length=current.context_length,
            mode_override=current.mode_override,
        )
        self.upsert(state)
        return state

    def list_sessions(self, limit: int = 50) -> list[SessionCursorState]:
        capped = max(1, min(int(limit), 500))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM session_cursors ORDER BY updated_at DESC LIMIT ?",
                    (capped,),
                ).fetchall()
                return [_row_to_state(r) for r in rows]
            finally:
                conn.close()


def arm_slide(
    hermes_home: Optional[Path | str],
    session_id: str,
    *,
    shadow: bool,
    source: str,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
) -> SessionCursorState:
    """Arm a slide from outside the engine (``/slide now``, the Slide Window, the palette) and log it."""
    state = SlideStateStore(hermes_home).request_slide(session_id, shadow=shadow, source=source)
    FrameLogger(hermes_home, max_bytes=max_bytes).append(
        {"event": "slide_armed", "session_id": session_id, "profile": state.profile, "source": source, "shadow": shadow}
    )
    return state


class FrameLogger:
    """Append-only rotating JSONL logger: ``frames.jsonl`` in the plugin's data folder (``data_dir_for``)."""

    def __init__(self, hermes_home: Optional[Path | str] = None, *, max_bytes: int = DEFAULT_LOG_MAX_BYTES):
        self.hermes_home = resolve_hermes_home(hermes_home)
        self.data_dir = data_dir_for(self.hermes_home)
        self.log_path = self.data_dir / "frames.jsonl"
        self.max_bytes = max(64 * 1024, int(max_bytes))
        self._lock = threading.Lock()

    def append(self, record: dict[str, Any]) -> None:
        # Every line carries its time and the version that wrote it.
        record = {"ts": round(time.time(), 3), **record, "version": PLUGIN_VERSION}
        try:
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        except (TypeError, ValueError):
            return
        with self._lock:
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
                if self.log_path.exists() and self.log_path.stat().st_size + len(line.encode("utf-8")) > self.max_bytes:
                    rotated = self.data_dir / "frames.jsonl.1"
                    os.replace(self.log_path, rotated)
            except OSError:
                pass
            try:
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                pass

    def read_recent(self, *, limit: int = 50, session_id: Optional[str] = None) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 500))
        if not self.log_path.is_file():
            return []
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        entries: list[dict[str, Any]] = []
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(parsed, dict):
                continue
            if session_id and parsed.get("session_id") != session_id:
                continue
            entries.append(parsed)
            if len(entries) >= capped:
                break
        return entries
