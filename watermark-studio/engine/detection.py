"""Automatic masking: Florence-2 finds candidates, then each box becomes a mask."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from utils import masks

from .florence import Detection, FlorenceEngine, drop_outliers
from .manager import ModelManager
from .progress import Progress


@dataclass(frozen=True)
class DetectSettings:
    phrases: tuple[str, ...] = ("watermark",)
    ocr_pattern: str | None = None
    refine: str = "box"  # box | strokes | sam
    corners_only: bool = False
    tile: int | None = None
    model: str = "florence-large"


def _near_edge(detection: Detection, width: int, height: int) -> bool:
    """True when the box centre lies in the outer band and the box is overlay-sized."""
    x0, y0, x1, y1 = detection.box
    cx, cy = (x0 + x1) / 2 / width, (y0 + y1) / 2 / height
    in_band = cy < 0.22 or cy > 0.78 or cx < 0.12 or cx > 0.88
    return in_band and (x1 - x0) * (y1 - y0) < 0.15 * width * height


def detect(
    manager: ModelManager, image: np.ndarray, cache_key: str, settings: DetectSettings, progress: Progress
) -> tuple[np.ndarray, list[Detection]]:
    """Return a bool mask and the detections behind it. Both are empty when nothing is found."""
    height, width = image.shape[:2]
    florence = manager.get(
        settings.model, lambda p: FlorenceEngine(settings.model, p), tier="standard", progress=progress.span(0.0, 0.4)
    )
    found = florence.detect(
        image, list(settings.phrases), settings.ocr_pattern, settings.tile, progress.span(0.4, 0.9)
    )
    if settings.corners_only:
        found = [item for item in found if _near_edge(item, width, height)]
    if settings.tile:  # Tiling is for repeating patterns.
        found = drop_outliers(found)

    mask = np.zeros((height, width), bool)
    sam = None
    if settings.refine == "sam" and found:
        from .sam2 import Sam2Engine

        sam = manager.get("sam2", Sam2Engine, tier="compact", progress=progress.span(0.9, 0.95))

    for index, item in enumerate(found):
        progress.update(0.95 + 0.05 * index / len(found), "Refining the mask")
        if sam is not None:
            mask |= sam.segment(cache_key, image, box=item.box)
            continue
        margin = max(min(item.box[3] - item.box[1], item.box[2] - item.box[0]) // 8, 2)
        x0, y0, x1, y1 = box = masks.pad_box(item.box, margin, (width, height))
        area = masks.polygon_mask(list(item.polygon), box, margin)
        strokes = masks.stroke_mask(image, box, area) if settings.refine == "strokes" else None
        mask[y0:y1, x0:x1] |= area if strokes is None else strokes
    progress.update(1.0, "Done")
    return mask, found
