"""Configuration and home-directory resolution for the ctx-hop plugin."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

VALID_MODES = frozenset({"dry_run", "active"})
DEFAULT_LOG_MAX_BYTES = 20 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class HopConfig:
    """Immutable ctx-hop runtime configuration."""

    mode: str = "dry_run"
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
    try:
        import hermes_yaml as hyaml  # type: ignore[import-not-found]
        loaded = hyaml.safe_load(raw)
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


def parse_hop_config(raw_config: Optional[Mapping[str, Any]]) -> HopConfig:
    """Build a HopConfig from an already-loaded config mapping."""
    section = raw_config.get("ctx_hop") if isinstance(raw_config, Mapping) else None
    if not isinstance(section, Mapping):
        return HopConfig()
    mode = normalize_mode(section.get("mode"), default="dry_run")
    ratio_num = _as_positive_int(section.get("ratio_num"), 4, minimum=1)
    ratio_den = _as_positive_int(section.get("ratio_den"), 5, minimum=1)
    if ratio_num >= ratio_den:
        ratio_num, ratio_den = 4, 5
    overlap_max_tokens = _as_positive_int(section.get("overlap_max_tokens"), 20_000, minimum=256)
    overlap_max_fraction = _as_fraction(section.get("overlap_max_fraction"), 0.25)
    tool_stub_threshold_tokens = _as_positive_int(section.get("tool_stub_threshold_tokens"), 500, minimum=50)
    log_max_bytes = _as_positive_int(section.get("log_max_bytes"), DEFAULT_LOG_MAX_BYTES, minimum=64 * 1024)
    return HopConfig(
        mode=mode,
        ratio_num=ratio_num,
        ratio_den=ratio_den,
        overlap_max_tokens=overlap_max_tokens,
        overlap_max_fraction=overlap_max_fraction,
        tool_stub_threshold_tokens=tool_stub_threshold_tokens,
        log_max_bytes=log_max_bytes,
    )


def load_hop_config(hermes_home: Optional[Path | str] = None) -> HopConfig:
    """Load HopConfig from ``<hermes_home>/config.yaml``, falling back cleanly to defaults."""
    home = resolve_hermes_home(hermes_home)
    data = _load_yaml_dict(home / "config.yaml")
    return parse_hop_config(data)
