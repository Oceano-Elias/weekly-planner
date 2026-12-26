"""Folder processing: one bad file never stops the rest."""

from __future__ import annotations

import logging
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from utils import masks
from utils.media import encode_picture, load_picture

from .detection import DetectSettings, detect
from .errors import JobCancelled
from .manager import ModelManager
from .pipeline import InpaintSettings, clean
from .progress import Progress

log = logging.getLogger("studio.batch")


@dataclass
class BatchItem:
    path: Path
    name: str
    status: str = "queued"  # queued | running | cleaned | unchanged | error
    detail: str = ""
    output: Path | None = None

    def as_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "detail": self.detail}


def place_mask(mask: np.ndarray, size: tuple[int, int], placement: str) -> np.ndarray:
    """Transfer a mask drawn on one image to an image of ``size`` (width, height)."""
    width, height = size
    source_h, source_w = mask.shape
    if (source_w, source_h) == (width, height):
        return mask
    if placement == "corner":
        box = masks.bounding_box(mask)
        result = np.zeros((height, width), bool)
        if box is None:
            return result
        x0, y0, x1, y1 = box
        # Keep the pixel size and the distance to whichever edges the mark sits closest to.
        shift_x = width - source_w if (x0 + x1) / 2 > source_w / 2 else 0
        shift_y = height - source_h if (y0 + y1) / 2 > source_h / 2 else 0
        tx0, ty0 = max(x0 + shift_x, 0), max(y0 + shift_y, 0)
        tx1, ty1 = min(x1 + shift_x, width), min(y1 + shift_y, height)
        if tx1 > tx0 and ty1 > ty0:
            result[ty0:ty1, tx0:tx1] = mask[ty0 - shift_y:ty1 - shift_y, tx0 - shift_x:tx1 - shift_x]
        return result
    import cv2

    return cv2.resize(mask.astype(np.float32), (width, height), interpolation=cv2.INTER_LINEAR) >= 0.5


def _unique_name(name: str, used: set[str]) -> str:
    candidate, counter = name, 2
    while candidate.lower() in used:
        path = Path(name)
        candidate = str(path.with_name(f"{path.stem}-{counter}{path.suffix}"))
        counter += 1
    used.add(candidate.lower())
    return candidate


def process_batch(
    manager: ModelManager,
    items: list[BatchItem],
    output_dir: Path,
    make_mask: DetectSettings | tuple[np.ndarray, str],
    settings: InpaintSettings,
    fmt: str,
    quality: int,
    progress: Progress,
    publish: Callable[[], None],
) -> dict:
    """Clean every item, then bundle the results. Also bundles what is finished on cancellation."""
    archive = output_dir / "cleaned.zip"
    used: set[str] = set()

    def run_one(item: BatchItem, span: Progress) -> None:
        picture = load_picture(item.path)
        if isinstance(make_mask, DetectSettings):
            mask, _ = detect(manager, picture.rgb, item.path.name, make_mask, span.span(0.0, 0.4))
        else:
            mask = place_mask(make_mask[0], picture.size, make_mask[1])
        if mask.any():
            rgb, method = clean(manager, picture.rgb, mask, settings, span.span(0.4, 0.95))
            item.detail = "Original recovered" if method == "recovered" else "Repainted"
            picture, item.status = picture.with_pixels(rgb), "cleaned"
        else:
            item.status, item.detail = "unchanged", "Nothing detected"
        data, _ = encode_picture(picture, fmt, quality)
        name = _unique_name(str(Path(item.name).with_suffix(f".{fmt}")), used)
        item.output = output_dir / f"{len(used):05d}.{fmt}"
        item.output.write_bytes(data)
        item.name = name

    def bundle() -> None:
        # Images are already compressed, so storing them is as small and far faster.
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle_file:
            for item in items:
                if item.output is not None:
                    bundle_file.write(item.output, item.name)

    try:
        for index, item in enumerate(items):
            item.status = "running"
            publish()
            span = progress.span(index / len(items), (index + 1) / len(items), f"{index + 1} of {len(items)}: ")
            try:
                run_one(item, span)
            except JobCancelled:
                item.status = "queued"
                raise
            except Exception as exc:
                log.warning("Batch item %s failed: %s", item.name, exc)
                item.status, item.detail = "error", str(exc)
            publish()
    finally:
        if any(item.output for item in items):
            bundle()
        publish()

    counts = {status: sum(item.status == status for item in items) for status in ("cleaned", "unchanged", "error")}
    return {**counts, "total": len(items)}
