"""Remove a static overlay from every frame of a video with LaMa."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from utils import blending, ffmpeg, masks

from .errors import StudioError
from .lama import LamaEngine
from .manager import ModelManager
from .pipeline import LAMA_MAX_CROP, lama_fill, load_lama
from .progress import Progress


@dataclass(frozen=True)
class VideoSettings:
    dilation: int = 6
    feather: int = 6
    context: int = 192
    stabilize: float = 0.7  # 0 = off. Higher holds fills longer while the surroundings stand still.
    crf: int = 16


class _Region:
    """One masked area. Only this crop is repainted; the rest of the frame is passed through."""

    # Mean absolute change (0..255) of the visible surroundings between frames.
    _IDENTICAL = 0.05
    _MOVING = 6.0

    def __init__(self, box: masks.Box, refined: masks.RefinedMask, settings: VideoSettings) -> None:
        self.box = box
        x0, y0, x1, y1 = box
        self.fill = refined.fill[y0:y1, x0:x1]
        self.alpha = refined.alpha[y0:y1, x0:x1]
        self.ring = masks.dilate(self.fill, 32) & ~self.fill
        self.settings = settings
        self._context: np.ndarray | None = None
        self._fill_pixels: np.ndarray | None = None

    def process(self, engine: LamaEngine, frame: np.ndarray, progress: Progress) -> None:
        """Repaint this region of ``frame`` in place."""
        x0, y0, x1, y1 = self.box
        crop = frame[y0:y1, x0:x1]
        context = crop[self.ring].astype(np.float32)
        motion = float("inf") if self._context is None else float(np.abs(context - self._context).mean())
        self._context = context

        if motion > self._IDENTICAL or self._fill_pixels is None:
            if max(crop.shape[:2]) <= LAMA_MAX_CROP:
                output = engine.inpaint(crop, self.fill)
            else:
                output = lama_fill(engine, crop, self.fill, self.settings.context, progress)
            pixels = output[self.fill].astype(np.float32)
            if self._fill_pixels is not None and motion < self._MOVING:
                # Independent per-frame fills shimmer. Hold the previous one while the scene is
                # still, and let go smoothly as soon as it moves.
                hold = self.settings.stabilize * (1 - motion / self._MOVING)
                pixels = hold * self._fill_pixels + (1 - hold) * pixels
            self._fill_pixels = pixels

        repainted = crop.copy()
        repainted[self.fill] = self._fill_pixels.round().astype(np.uint8)
        frame[y0:y1, x0:x1] = blending.composite(crop, repainted, self.alpha)


def process_video(
    manager: ModelManager, source: Path, target: Path, mask: np.ndarray, settings: VideoSettings, progress: Progress
) -> dict:
    """Write a cleaned copy of ``source`` to ``target``, keeping its audio."""
    info = ffmpeg.probe(source)
    if mask.shape != (info.height, info.width):
        raise StudioError("The mask does not match the video size.")
    if not mask.any():
        raise StudioError("The mask is empty. Paint over the watermark on the first frame.")

    engine = load_lama(manager, progress.span(0.0, 0.05))
    refined = masks.refine(mask, settings.dilation, settings.feather)
    size = (info.width, info.height)
    regions = [
        _Region(masks.expand_box(box, 256, 256, size), refined, settings)
        for box in masks.group_regions(refined.fill, settings.context // 2)
    ]

    silent = progress.silent()
    writer = ffmpeg.FrameWriter(target, source, info, settings.crf)
    count = 0
    try:
        for raw in ffmpeg.read_frames(source, info):
            frame = raw.copy()
            for region in regions:
                region.process(engine, frame, silent)
            writer.write(frame)
            count += 1
            progress.update(0.05 + 0.94 * min(count / info.frames, 1.0), f"Frame {count} of {info.frames}")
        if count == 0:
            raise StudioError("No frames could be decoded from this video.")
        writer.finish()
    except BaseException:
        writer.abort()
        target.unlink(missing_ok=True)
        raise
    progress.update(1.0, "Done")
    return {"frames": count, "hdr_reduced": info.is_hdr}

