"""Request bodies. Limits here are the single source of truth for accepted values."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from engine.detection import DetectSettings
from engine.diffusion import DEFAULT_NEGATIVE, DEFAULT_PROMPT, DiffusionSettings
from engine.pipeline import InpaintSettings
from engine.video import VideoSettings


class InpaintBody(BaseModel):
    engine: Literal["auto", "lama", "sdxl", "flux"] = "auto"
    dilation: int = Field(6, ge=0, le=64)
    feather: int = Field(6, ge=0, le=64)
    blend: Literal["auto", "feather", "poisson"] = "auto"
    context: int = Field(256, ge=64, le=768)
    prefill: bool = True
    prompt: str = Field("", max_length=1000)
    negative_prompt: str = Field("", max_length=1000)
    steps: int = Field(28, ge=4, le=60)
    guidance: float | None = Field(None, ge=0, le=60)
    strength: float = Field(0.75, ge=0.3, le=1.0)
    seed: int = Field(42, ge=0, le=2**31 - 1)

    def settings(self) -> InpaintSettings:
        # The two models use unrelated guidance scales: 30 is BFL's default for Fill [dev].
        guidance = self.guidance if self.guidance is not None else (30.0 if self.engine == "flux" else 6.0)
        return InpaintSettings(
            engine=self.engine,
            dilation=self.dilation,
            feather=self.feather,
            blend=self.blend,
            context=self.context,
            prefill=self.prefill,
            diffusion=DiffusionSettings(
                prompt=self.prompt.strip() or DEFAULT_PROMPT,
                negative_prompt=self.negative_prompt.strip() or DEFAULT_NEGATIVE,
                steps=self.steps,
                guidance=guidance,
                strength=self.strength,
                seed=self.seed,
            ),
        )


class DetectBody(BaseModel):
    version: int = Field(0, ge=0)
    phrases: list[str] = Field(default_factory=lambda: ["watermark"], max_length=8)
    ocr_pattern: str | None = Field(None, max_length=300)
    refine: Literal["box", "strokes", "sam"] = "box"
    corners_only: bool = False
    tile: int | None = Field(None, ge=512, le=2048)
    model: Literal["florence-base", "florence-large"] = "florence-large"

    @field_validator("ocr_pattern")
    @classmethod
    def _valid_pattern(cls, value: str | None) -> str | None:
        if value:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"Invalid text pattern: {exc}") from exc
        return value or None

    def settings(self) -> DetectSettings:
        return DetectSettings(
            phrases=tuple(p.strip() for p in self.phrases if p.strip()),
            ocr_pattern=self.ocr_pattern,
            refine=self.refine,
            corners_only=self.corners_only,
            tile=self.tile,
            model=self.model,
        )


class Point(BaseModel):
    x: float
    y: float
    label: Literal[0, 1] = 1


class SegmentBody(BaseModel):
    version: int = Field(0, ge=0)
    points: list[Point] = Field(min_length=1, max_length=64)
    view: tuple[int, int, int, int] | None = None


class VideoBody(BaseModel):
    dilation: int = Field(6, ge=0, le=64)
    feather: int = Field(6, ge=0, le=64)
    stabilize: float = Field(0.7, ge=0, le=0.95)
    crf: int = Field(16, ge=0, le=30)

    def settings(self) -> VideoSettings:
        return VideoSettings(
            dilation=self.dilation, feather=self.feather, stabilize=self.stabilize, crf=self.crf
        )


class BatchBody(BaseModel):
    source: Literal["detect", "mask"] = "detect"
    # How a drawn mask maps onto images of other sizes: scaled with the image, or kept at the
    # same pixel size and distance from its nearest corner.
    placement: Literal["scale", "corner"] = "scale"
    detect: DetectBody = Field(default_factory=DetectBody)
    inpaint: InpaintBody = Field(default_factory=InpaintBody)
    format: Literal["png", "webp", "jpg"] = "png"
    quality: int = Field(95, ge=50, le=100)
