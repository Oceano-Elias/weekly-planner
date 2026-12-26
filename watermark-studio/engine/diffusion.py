"""Settings shared by the Studio Pro engines."""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_PROMPT = "clean photograph, continuous natural background, seamless texture, sharp detail"
DEFAULT_NEGATIVE = (
    "watermark, text, letters, logo, signature, caption, timestamp, stamp, border, frame, "
    "blurry, smudge, distorted, artifacts"
)


@dataclass(frozen=True)
class DiffusionSettings:
    prompt: str = DEFAULT_PROMPT
    negative_prompt: str = DEFAULT_NEGATIVE
    steps: int = 28
    guidance: float = 6.0
    strength: float = 0.75  # Rebuilds texture without inventing new objects
    seed: int = 42
