"""Unit tests for deterministic 80% math, spike filter, and truncation detection."""

from __future__ import annotations

from local_attention_layer.metrics import (
    confirms_suspect,
    decide,
    estimate_message_tokens,
    is_usage_spike,
    prompt_tokens_of,
    threshold_tokens_for,
    truncation_reason,
)


def test_exact_80_percent_boundary():
    assert decide(800_000, 1_000_000) == "under"
    assert decide(800_001, 1_000_000) == "over"
    assert decide(52_428, 65_536) == "under"  # 52428 * 5 = 262140 <= 65536 * 4 = 262144
    assert decide(52_429, 65_536) == "over"   # 52429 * 5 = 262145 > 262144
    assert decide(0, 65_536) == "unknown"
    assert decide(50_000, 0) == "unknown"
    assert threshold_tokens_for(65_536) == 52_428


def test_usage_spike_and_confirmation():
    # Reproduces the observed xAI spike: 226,010 -> 491,248 with only ~8K char growth
    assert is_usage_spike(226_010, 727_008, 491_248, 735_000) is True
    suspect = {"tokens": 491_248, "chars": 735_000}
    # A normal next reading back around 255K does not confirm the 491K spike
    assert confirms_suspect(suspect, 255_183, 739_972) is False
    # A sustained high reading confirms it
    assert confirms_suspect(suspect, 480_000, 740_000) is True
    # Normal step growth is not treated as a spike
    assert is_usage_spike(226_010, 727_008, 255_183, 739_972) is False


def test_silent_truncation_detector():
    # Ollama dropping prompt tokens while outbound chars grew
    assert truncation_reason(52_000, 200_000, 32_000, 220_000) == "tokens_fell_while_request_grew"
    # Outbound request grew by >8K chars and reported tokens barely moved
    assert truncation_reason(50_000, 200_000, 50_100, 220_000) == "tokens_flat_while_request_grew"
    # Char counts unknown, tokens halved
    assert truncation_reason(60_000, None, 25_000, None) == "below_half"
    # Normal healthy growth
    assert truncation_reason(40_000, 160_000, 45_000, 180_000) is None


def test_prompt_tokens_and_message_estimation():
    assert prompt_tokens_of({"prompt_tokens": 1234}) == 1234
    assert prompt_tokens_of({"prompt_tokens": 0}) is None
    assert prompt_tokens_of(None) is None
    assert estimate_message_tokens({"role": "tool", "content": "x" * 4000}) >= 1000


def test_an_image_part_counts_as_a_stand_in_not_its_data_url():
    """A data URL is tens of thousands of characters; a provider bills the image as a bounded cost."""
    from local_attention_layer.metrics import (
        IMAGE_STANDIN_CHARS,
        IMAGE_STANDIN_TOKENS,
        estimate_request_chars,
        extract_text_for_sizing,
    )

    url = "data:image/png;base64," + "A" * 70_000
    content = [
        {"type": "text", "text": "Image loaded."},
        {"type": "image_url", "image_url": {"url": url}},
    ]
    msg = {"role": "tool", "content": content}
    chars = estimate_request_chars([msg])
    assert chars < len(url)
    assert abs(chars - (len("tool") + len("Image loaded.") + IMAGE_STANDIN_CHARS)) <= 2
    tokens = estimate_message_tokens(msg)
    assert IMAGE_STANDIN_TOKENS <= tokens <= IMAGE_STANDIN_TOKENS + 20
    text = extract_text_for_sizing(content)
    assert "AAAA" not in text and "[image]" in text
