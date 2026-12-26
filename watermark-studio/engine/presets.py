"""One-click presets: what to look for, how to mask it, and how to repaint it."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

# Dates, times and camcorder-style stamps.
DATE_PATTERN = r"(\d{1,4}\s*[-/.:'’]\s*\d{1,2})|(\d{1,2}\s*(am|pm)\b)|\b(19|20)\d{2}\b"
ANY_TEXT = r"\S{2,}"


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    hint: str
    phrases: list[str] = field(default_factory=list)
    ocr_pattern: str | None = None
    refine: str = "box"  # box | strokes | sam
    corners_only: bool = False
    tile: int | None = None
    engine: str = "lama"
    dilation: int = 6
    feather: int = 6
    interactive: bool = False  # Starts click-to-segment instead of auto-detection.

    def as_dict(self) -> dict:
        return asdict(self)


PRESETS: dict[str, Preset] = {
    preset.key: preset
    for preset in [
        Preset(
            key="corner-logo",
            label="Corner logo",
            hint="A logo or handle near an edge",
            phrases=["watermark", "logo"],
            ocr_pattern=ANY_TEXT,
            corners_only=True,
            dilation=8,
            feather=6,
        ),
        Preset(
            key="text-grid",
            label="Diagonal text grid",
            hint="Repeated see-through text across the image",
            # Text recognition only: phrase grounding returns loose boxes that swallow the subject.
            ocr_pattern=ANY_TEXT,
            tile=640,
            dilation=3,
            feather=4,
        ),
        Preset(
            key="timestamp",
            label="Timestamp / date",
            hint="Camera date stamps and clock overlays",
            ocr_pattern=DATE_PATTERN,
            dilation=5,
            feather=4,
        ),
        Preset(
            key="object",
            label="Complex object",
            hint="Click an object, then rebuild what is behind it",
            engine="sdxl",
            dilation=12,
            feather=10,
            interactive=True,
        ),
    ]
}
