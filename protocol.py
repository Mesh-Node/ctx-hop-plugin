"""Names of the slide protocol this plugin implements.

A cut produces a frame that opens with a header message. Large tool results in the frame's carried
tail are sent as stubs. The model reads anything a frame omits with the fetch tool, and people steer
the engine with the slash command. Each name is defined once here so the words cannot drift apart.
"""

from __future__ import annotations

# The header message every framed request carries after a cut: "[slide frame #N | cut at ...]".
HEADER_PREFIX = "[slide frame"
# A large tool result in the carried tail, replaced by a pointer to the stored row.
STUB_PREFIX = "[slide stub:"
# The tool that reads a stored row by message_uid or row_id.
FETCH_TOOL = "slide_fetch"
# The slash command: /slide [status|now|active|dry-run|reset].
COMMAND = "slide"
COMMAND_ARGS = "[status|now|active|dry-run|reset]"
COMMAND_USAGE = f"/{COMMAND} {COMMAND_ARGS}"
# What can arm a slide. A frame line's slide_reason names one of these, or cursor_lost when the engine
# had to cut because the stored cursor no longer fits the request.
SLIDE_SOURCES = ("threshold", "command", "window", "palette", "compress")
# The sources the dashboard routes accept: the Slide Window and the command palette.
UI_SLIDE_SOURCES = ("window", "palette")
