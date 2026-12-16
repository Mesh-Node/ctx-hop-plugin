"""Read-only compatibility with what earlier versions of this plugin stored.

Through 0.3.x the protocol was called ctx-hop: a stored frame header began ``[ctx-hop attention
frame``, a stub began ``[ctx-hop stub:`` and the fetch tool was ``hop_fetch``. Through 0.2.0 the plugin
itself was named ctx-hop, with its own settings section and data folder. 0.4.0 calls the protocol
"slide". Nothing here registers a command or a tool, and nothing is written in the old form: this
module only lets state, settings and logs from an earlier version keep working.
"""

from __future__ import annotations

from typing import Any, Mapping

from .protocol import FETCH_TOOL, HEADER_PREFIX, STUB_PREFIX

# The plugin's settings section and data folder when it was named ctx-hop (through 0.2.0).
LEGACY_CONFIG_SECTION = "ctx_hop"
LEGACY_DATA_DIR_NAME = "ctx-hop"

# Markers and tool name written through 0.3.x.
LEGACY_HEADER_PREFIX = "[ctx-hop attention frame"
LEGACY_STUB_PREFIX = "[ctx-hop stub:"
LEGACY_FETCH_TOOL = "hop_fetch"

_LEGACY_DROPPED_HEADING = f"Dropped tool results behind cursor (stored on disk; fetch with {LEGACY_FETCH_TOOL}):"
_DROPPED_HEADING = f"Dropped tool results behind cursor (stored on disk; fetch with {FETCH_TOOL}):"
_LEGACY_READ_LINE = f"Read exact text with {LEGACY_FETCH_TOOL}("


def is_frame_header(text: Any) -> bool:
    """True for a frame header in today's wording or the 0.3.x wording."""
    return isinstance(text, str) and text.startswith((HEADER_PREFIX, LEGACY_HEADER_PREFIX))


def is_stub(text: Any) -> bool:
    """True for a stub in today's wording or the 0.3.x wording."""
    return isinstance(text, str) and text.startswith((STUB_PREFIX, LEGACY_STUB_PREFIX))


def migrate_stored_header(text: Any) -> Any:
    """A header stored by 0.3.x or earlier, in today's wording; any other value unchanged.

    Only the lines the renderer wrote are rewritten: the opening marker, the History line, the
    dropped-tools heading and the read instruction. Task and Continue quote the conversation and stay
    as they are. The rewrite depends only on the stored text, so a replayed header is byte-stable from
    one request to the next, and it equals what today's renderer writes for the same cut.
    """
    if not isinstance(text, str) or not text.startswith(LEGACY_HEADER_PREFIX):
        return text
    lines = text.split("\n")
    lines[0] = HEADER_PREFIX + lines[0][len(LEGACY_HEADER_PREFIX):]
    for idx in range(1, len(lines)):
        line = lines[idx]
        if line.startswith("History: "):
            lines[idx] = line.replace(" shown as ctx-hop stubs", " shown as slide stubs")
        elif line == _LEGACY_DROPPED_HEADING:
            lines[idx] = _DROPPED_HEADING
        elif line.startswith(_LEGACY_READ_LINE):
            lines[idx] = line.replace(LEGACY_FETCH_TOOL, FETCH_TOOL)
    return "\n".join(lines)


def normalize_frame_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """A ``frames.jsonl`` record, with the 0.3.x fetch event name given today's name."""
    out = dict(record)
    if out.get("event") == LEGACY_FETCH_TOOL:
        out["event"] = FETCH_TOOL
    return out
