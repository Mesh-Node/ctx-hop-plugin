"""Deterministic token-threshold, anomaly-guard, and message-size helpers."""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Optional

RATIO_NUM, RATIO_DEN = 4, 5
TRUNC_NUM, TRUNC_DEN = 1, 2
GROWTH_MIN_CHARS = 8000
CHARS_PER_TOKEN_MAX = 8
# An image travels as a data URL, which is the file encoded. Providers bill that part as a
# bounded cost: a 48,633-byte PNG added about 66,000 characters here and about 1,300 billed
# tokens. Count 1,600 tokens (above those readings, so the overlap budget stays conservative)
# and the 6,400 characters that estimate implies, which is under the 8,000-character growth
# floor, so one image is not a truncation flag.
IMAGE_PART_TYPES = frozenset({"image", "image_url", "input_image"})
IMAGE_STANDIN_TOKENS = 1600
IMAGE_STANDIN_CHARS = IMAGE_STANDIN_TOKENS * 4
SPIKE_MIN_TOKENS = 10_000
SPIKE_RATIO_NUM, SPIKE_RATIO_DEN = 3, 2
CONFIRM_NUM, CONFIRM_DEN = 9, 10


def as_int(value: Any) -> Optional[int]:
    """Return a non-negative int, or None for anything missing or malformed."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = int(value)
    except (TypeError, ValueError):
        return None
    return out if out >= 0 else None


def prompt_tokens_of(usage: Any) -> Optional[int]:
    """Total model input for the call: normalized ``usage['prompt_tokens']`` (0 => None)."""
    if not isinstance(usage, Mapping):
        return None
    value = as_int(usage.get("prompt_tokens"))
    return value or None


def decide(
    peak: Optional[int],
    context_length: Optional[int],
    ratio_num: int = RATIO_NUM,
    ratio_den: int = RATIO_DEN,
) -> str:
    """``over`` when peak is strictly above ratio_num/ratio_den of window; ``under`` at or below."""
    if not peak or not context_length or ratio_num <= 0 or ratio_den <= 0:
        return "unknown"
    return "over" if peak * ratio_den > context_length * ratio_num else "under"


def threshold_tokens_for(
    context_length: Optional[int],
    ratio_num: int = RATIO_NUM,
    ratio_den: int = RATIO_DEN,
) -> int:
    """Floor of context_length * ratio_num / ratio_den (counts above this trigger a slide)."""
    if not context_length or context_length <= 0 or ratio_num <= 0 or ratio_den <= 0:
        return 0
    return (context_length * ratio_num) // ratio_den


def is_truncation(previous: Optional[int], current: Optional[int]) -> bool:
    """True when current is strictly below half of previous."""
    if not previous or not current:
        return False
    return current * TRUNC_DEN < previous * TRUNC_NUM


def truncation_reason(
    prev_tokens: Optional[int],
    prev_chars: Optional[int],
    tokens: Optional[int],
    chars: Optional[int],
) -> Optional[str]:
    """Detect likely provider silent truncation (e.g. Ollama cutting an over-window prompt)."""
    if not prev_tokens or not tokens:
        return None
    if prev_chars is not None and chars is not None:
        grew = chars - prev_chars
        delta = tokens - prev_tokens
        if grew >= 0 and delta < 0 and -delta > max(1000, prev_tokens // 50):
            return "tokens_fell_while_request_grew"
        if grew > GROWTH_MIN_CHARS and delta * CHARS_PER_TOKEN_MAX < grew:
            return "tokens_flat_while_request_grew"
        return None
    return "below_half" if is_truncation(prev_tokens, tokens) else None


def is_usage_spike(
    prev_tokens: Optional[int],
    prev_chars: Optional[int],
    tokens: Optional[int],
    chars: Optional[int],
) -> bool:
    """True when tokens jumped implausibly relative to request character growth."""
    if not prev_tokens or not tokens or not prev_chars or not chars:
        return False
    rise = tokens - prev_tokens
    return (
        rise > SPIKE_MIN_TOKENS
        and rise > chars - prev_chars
        and tokens * prev_chars * SPIKE_RATIO_DEN > prev_tokens * chars * SPIKE_RATIO_NUM
    )


def confirms_suspect(suspect: Any, tokens: Optional[int], chars: Optional[int]) -> bool:
    """True when the next reading confirms a previously held suspect spike."""
    if not isinstance(suspect, Mapping) or not tokens:
        return False
    s_tokens, s_chars = as_int(suspect.get("tokens")), as_int(suspect.get("chars"))
    if not s_tokens:
        return False
    return tokens * CONFIRM_DEN >= s_tokens * CONFIRM_NUM and not is_usage_spike(
        s_tokens, s_chars, tokens, chars
    )


def _image_part_count(content: Any) -> int:
    if not isinstance(content, list):
        return 0
    return sum(
        1 for item in content if isinstance(item, Mapping) and item.get("type") in IMAGE_PART_TYPES
    )


def extract_text_for_sizing(content: Any, *, images: str = "marker") -> str:
    """Flatten string or structured list-of-parts message content into text for sizing.

    ``images="marker"`` keeps a short ``[image]`` where a part was (headers, ``slide_fetch``).
    ``images="omit"`` drops it, so the caller can add IMAGE_STANDIN_CHARS instead of the data URL.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                if item.get("type") in IMAGE_PART_TYPES:
                    if images == "marker":
                        parts.append("[image]")
                    continue
                itype = item.get("type")
                if itype in {"text", "input_text", "output_text"} and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif "text" in item and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                else:
                    try:
                        parts.append(json.dumps(item, ensure_ascii=False, sort_keys=True))
                    except Exception:
                        parts.append(str(item))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    try:
        return json.dumps(content, ensure_ascii=False, sort_keys=True)
    except Exception:
        return str(content)


def estimate_text_tokens(text: str) -> int:
    """Fast deterministic token estimate (~4 chars/token, conservative for code/JSON)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def estimate_message_tokens(msg: Mapping[str, Any]) -> int:
    """Deterministic per-message token estimate including content and tool_calls."""
    total = 8  # role / framing overhead
    content = msg.get("content")
    total += estimate_text_tokens(extract_text_for_sizing(content, images="omit"))
    total += _image_part_count(content) * IMAGE_STANDIN_TOKENS
    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list) and tool_calls:
        try:
            tc_text = json.dumps(tool_calls, ensure_ascii=False, sort_keys=True)
        except Exception:
            tc_text = str(tool_calls)
        total += estimate_text_tokens(tc_text)
    reasoning = msg.get("reasoning_content") or msg.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        total += estimate_text_tokens(reasoning)
    return total


def estimate_messages_tokens(messages: Iterable[Mapping[str, Any]]) -> int:
    """Sum of estimated tokens across a sequence of message dicts."""
    return sum(estimate_message_tokens(m) for m in messages if isinstance(m, Mapping))


def estimate_request_chars(messages: Iterable[Mapping[str, Any]]) -> int:
    """Rough serialized character count of outbound messages for spike/truncation tracking."""
    total = 0
    for msg in messages:
        if not isinstance(msg, Mapping):
            continue
        content = msg.get("content")
        total += len(str(msg.get("role", ""))) + len(extract_text_for_sizing(content, images="omit"))
        total += _image_part_count(content) * IMAGE_STANDIN_CHARS
        tool_calls = msg.get("tool_calls")
        if tool_calls:
            try:
                total += len(json.dumps(tool_calls, ensure_ascii=False, sort_keys=True))
            except Exception:
                total += len(str(tool_calls))
    return total
