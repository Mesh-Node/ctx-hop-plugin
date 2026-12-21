"""Configuration and home-directory resolution for the local-attention-layer plugin."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from .legacy import LEGACY_CONFIG_SECTION, LEGACY_DATA_DIR_NAME

VALID_MODES = frozenset({"dry_run", "active"})
# What a profile runs when nobody saved a mode. Through 0.4.2 this was dry_run.
DEFAULT_MODE = "active"
DEFAULT_LOG_MAX_BYTES = 20 * 1024 * 1024

# The plugin's own name: its manifest name, its folder under plugins/, and the context.engine value.
PLUGIN_NAME = "local-attention-layer"
# The settings section in config.yaml, and the folder under the Hermes home that holds state and logs.
CONFIG_SECTION = "local_attention_layer"
DATA_DIR_NAME = "local-attention-layer"


def _read_plugin_version() -> str:
    """The version plugin.yaml declares, so frames.jsonl and the manifest never disagree."""
    try:
        text = (Path(__file__).resolve().parent / "plugin.yaml").read_text(encoding="utf-8")
    except OSError:
        return "unknown"
    match = re.search(r"^version:\s*[\"']?([^\"'\s#]+)", text, flags=re.M)
    return match.group(1) if match else "unknown"


PLUGIN_VERSION = _read_plugin_version()
# An install that began under the plugin's earlier name keeps working: its settings section
# (LEGACY_CONFIG_SECTION) is still read, and its data folder (LEGACY_DATA_DIR_NAME) stays in use.


@dataclass(frozen=True, slots=True)
class SlideConfig:
    """Immutable runtime configuration."""

    mode: str = DEFAULT_MODE
    ratio_num: int = 4
    ratio_den: int = 5
    overlap_max_tokens: int = 20_000
    overlap_max_fraction: float = 0.25
    tool_stub_threshold_tokens: int = 500
    log_max_bytes: int = DEFAULT_LOG_MAX_BYTES

    @property
    def threshold_fraction(self) -> float:
        return self.ratio_num / self.ratio_den if self.ratio_den > 0 else 0.80


def resolve_hermes_home(explicit_home: Optional[Path | str] = None) -> Path:
    """Resolve the active Hermes home: explicit, then Hermes's own answer, then $HERMES_HOME, then ~/.hermes.

    Hermes's ``get_hermes_home()`` is asked first because one gateway process serves every profile: the
    profile a turn belongs to is a context-local override there, and ``$HERMES_HOME`` only names the
    profile the gateway was launched under.
    """
    if explicit_home:
        return Path(explicit_home).expanduser().resolve()
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home()).expanduser().resolve()
    except Exception:
        pass
    env_home = os.environ.get("HERMES_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".hermes").resolve()


def profile_name_from_home(hermes_home: Path) -> str:
    """Infer profile name from a Hermes home directory path."""
    resolved = hermes_home.resolve()
    if resolved.parent.name == "profiles" and resolved.name:
        return resolved.name
    return "default"


def data_dir_for(hermes_home: Path) -> Path:
    """The folder this plugin keeps its state and frame log in, under one Hermes home.

    A home that already holds ``<LEGACY_DATA_DIR_NAME>/state.sqlite3`` (an install from before the rename)
    and has no ``local-attention-layer/`` folder keeps using the old one, so a session that was already cut keeps
    its cursor. Nothing is moved or copied.
    """
    current = hermes_home / DATA_DIR_NAME
    legacy = hermes_home / LEGACY_DATA_DIR_NAME
    if not current.exists() and (legacy / "state.sqlite3").is_file():
        return legacy
    return current


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    """Best-effort YAML mapping loader; never raises on missing or broken files."""
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    try:
        import yaml  # type: ignore[import-untyped]
        loaded = yaml.safe_load(raw)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        pass
    # PyYAML is not a declared Hermes dependency; ruamel.yaml is. Without this second reader, a Hermes
    # runtime that lacks PyYAML would read no settings and every profile would fall back to the defaults.
    try:
        from ruamel.yaml import YAML  # type: ignore[import-not-found]

        loaded = YAML(typ="safe", pure=True).load(raw)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _as_positive_int(value: Any, default: int, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def _as_fraction(value: Any, default: float) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if 0.01 <= parsed <= 0.90:
        return parsed
    return default


def normalize_mode(raw: Any, default: str = "dry_run") -> str:
    if isinstance(raw, str):
        norm = raw.strip().lower().replace("-", "_")
        if norm in VALID_MODES:
            return norm
    return default


def settings_sources(raw_config: Optional[Mapping[str, Any]]) -> list[tuple[str, Mapping[str, Any]]]:
    """Each place a setting can be written, strongest first, as ``(dotted path, mapping)``.

    1. ``plugins.entries.local-attention-layer.settings``: where Hermes keeps plugin settings. The Desktop
       plugin settings and ``hermes plugins config local-attention-layer`` write here.
    2. ``local_attention_layer``: a section of its own in config.yaml.
    3. ``LEGACY_CONFIG_SECTION``: the section's name through 0.2.0 (see legacy.py).
    """
    if not isinstance(raw_config, Mapping):
        return []
    managed: Any = raw_config
    for part in ("plugins", "entries", PLUGIN_NAME, "settings"):
        managed = managed.get(part) if isinstance(managed, Mapping) else None
    found = [
        (f"plugins.entries.{PLUGIN_NAME}.settings", managed),
        (CONFIG_SECTION, raw_config.get(CONFIG_SECTION)),
        (LEGACY_CONFIG_SECTION, raw_config.get(LEGACY_CONFIG_SECTION)),
    ]
    return [(path, mapping) for path, mapping in found if isinstance(mapping, Mapping)]


def effective_settings(raw_config: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Every setting, each read from the first source that sets it. A key set to null counts as unset.

    Read key by key, so a setting changed in one place never drops the others: a profile whose
    ``local_attention_layer.mode`` is ``active`` stays active when its overlap budget is changed in the
    settings editor.
    """
    merged: dict[str, Any] = {}
    for _path, mapping in reversed(settings_sources(raw_config)):
        merged.update({key: value for key, value in mapping.items() if value is not None})
    return merged


def parse_slide_config(raw_config: Optional[Mapping[str, Any]]) -> SlideConfig:
    """Build a SlideConfig from an already-loaded config mapping."""
    section = effective_settings(raw_config)
    saved_mode = section.get("mode")
    unset = saved_mode is None or (isinstance(saved_mode, str) and not saved_mode.strip())
    # Nothing saved: the default. Something saved that is not a mode: dry run, which leaves requests alone.
    mode = DEFAULT_MODE if unset else normalize_mode(saved_mode)
    ratio_num = _as_positive_int(section.get("ratio_num"), 4, minimum=1)
    ratio_den = _as_positive_int(section.get("ratio_den"), 5, minimum=1)
    if ratio_num >= ratio_den:
        ratio_num, ratio_den = 4, 5
    overlap_max_tokens = _as_positive_int(section.get("overlap_max_tokens"), 20_000, minimum=256)
    overlap_max_fraction = _as_fraction(section.get("overlap_max_fraction"), 0.25)
    tool_stub_threshold_tokens = _as_positive_int(section.get("tool_stub_threshold_tokens"), 500, minimum=50)
    log_max_bytes = _as_positive_int(section.get("log_max_bytes"), DEFAULT_LOG_MAX_BYTES, minimum=64 * 1024)
    return SlideConfig(
        mode=mode,
        ratio_num=ratio_num,
        ratio_den=ratio_den,
        overlap_max_tokens=overlap_max_tokens,
        overlap_max_fraction=overlap_max_fraction,
        tool_stub_threshold_tokens=tool_stub_threshold_tokens,
        log_max_bytes=log_max_bytes,
    )


def load_slide_config(hermes_home: Optional[Path | str] = None) -> SlideConfig:
    """Load SlideConfig from ``<hermes_home>/config.yaml``, falling back cleanly to defaults."""
    home = resolve_hermes_home(hermes_home)
    data = _load_yaml_dict(home / "config.yaml")
    return parse_slide_config(data)
