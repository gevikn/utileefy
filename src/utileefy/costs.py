"""Rough OpenAI cost estimates, shown to the user before a paid run."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float
    tokens_per_image: int  # at ~1024 px
    as_of: str


# Source: https://developers.openai.com/api/docs/pricing (rates) and
# https://developers.openai.com/api/docs/guides/images-vision (gpt-4.1-mini image
# tokens: ceil(1024/32)^2 patches * 1.62 = 1659). Checked 2026-11.
PRICES: dict[str, ModelPrice] = {
    "gpt-4.1-mini": ModelPrice(0.40, 1.60, 1659, "2026-11"),
}

DEFAULT_VISION_MODEL = "gpt-4.1-mini"

# Whisper API transcription, dollars per audio minute. whisper-1 is the model
# media/transcribe uses with engine=openai (its --openai-model default).
# Source: https://developers.openai.com/api/docs/pricing ("Whisper | Transcription |
# $0.006 / minute"). Checked 2026-11.
TRANSCRIBE_PER_MIN: dict[str, tuple[float, str]] = {"whisper-1": (0.006, "2026-11")}
TRANSCRIBE_MODEL = "whisper-1"

# Image edits (media image/translate), dollars per output image, as (1024x1024, largest
# size 1024x1536 / 1536x1024) so the estimate can span what "auto" size may pick.
# Source: https://developers.openai.com/api/docs/guides/image-generation ("Earlier GPT
# Image models" table); gpt-image-1 is listed there as shut down 2026-10-23, prices kept
# for history. dall-e-2 is shut down and has no published price, so it is left out and
# its estimate stays blank. Checked 2026-11.
IMAGE_PRICES_AS_OF = "2026-11"
IMAGE_PRICES: dict[tuple[str, str], tuple[float, float]] = {
    ("gpt-image-1.5", "low"): (0.009, 0.013),
    ("gpt-image-1.5", "medium"): (0.034, 0.05),
    ("gpt-image-1.5", "high"): (0.133, 0.20),
    ("gpt-image-1", "low"): (0.011, 0.016),
    ("gpt-image-1", "medium"): (0.042, 0.063),
    ("gpt-image-1", "high"): (0.167, 0.25),
    ("gpt-image-1-mini", "low"): (0.005, 0.006),
    ("gpt-image-1-mini", "medium"): (0.011, 0.015),
    ("gpt-image-1-mini", "high"): (0.036, 0.052),
}

LOW, HIGH = 0.6, 1.5


def estimate(model: str, images: int, input_tokens: int, output_tokens: int) -> tuple[float, float]:
    """(low, high) dollars; KeyError for a model with no known price."""
    p = PRICES[model]
    tokens_in = input_tokens + images * p.tokens_per_image
    point = (tokens_in * p.input_per_mtok + output_tokens * p.output_per_mtok) / 1_000_000
    return point * LOW, point * HIGH


def describe_estimate(low: float, high: float, as_of: str) -> str:
    tail = f"(rough; prices as of {as_of}, they change)"
    if high < 0.01:
        return f"under $0.01 {tail}"
    return f"about ${low:.2f}–${high:.2f} {tail}"
