"""Crop-and-stitch inpainting: only the surroundings of the mask ever reach a model."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal

import cv2
import numpy as np

from utils import blending, masks
from utils.masks import Box

from .device import release_memory
from .diffusion import DiffusionSettings
from .errors import StudioError
from .lama import LamaEngine
from .manager import ModelManager
from .progress import Progress
from .unblend import find_overlay, remove_overlay

EngineName = Literal["auto", "lama", "sdxl", "flux"]
Method = Literal["recovered", "repainted"]
BlendMode = Literal["auto", "feather", "poisson"]

# LaMa: largest crop processed in one pass, and the tile used beyond that.
LAMA_MAX_CROP = 1536
LAMA_TILE = 1280
# Diffusion models are trained around 1024 px.
DIFFUSION_SIZE = 1024
DIFFUSION_MAX_CROP = 1280  # Up to here one pass loses no visible detail.
DIFFUSION_MIN_CROP = 512
TILE_MARGIN = 128
# Masks thicker than this (radius, px) are solid objects. A tile inside one would see no
# surroundings, so they are repainted whole at reduced scale and then refined in tiles.
SOLID_RADIUS = 160


@dataclass(frozen=True)
class InpaintSettings:
    engine: EngineName = "auto"
    dilation: int = 6
    feather: int = 6
    blend: BlendMode = "auto"
    context: int = 256
    prefill: bool = True
    diffusion: DiffusionSettings = field(default_factory=DiffusionSettings)


def load_lama(manager: ModelManager, progress: Progress) -> LamaEngine:
    return manager.get("lama", LamaEngine, tier="compact", progress=progress)


def _load_diffusion(manager: ModelManager, name: str, progress: Progress):
    if name == "sdxl":
        from .sdxl import SDXLEngine

        return manager.get("sdxl", SDXLEngine, tier="heavy", progress=progress)
    if name == "flux":
        from .flux_fill import FluxFillEngine

        return manager.get("flux", FluxFillEngine, tier="heavy", progress=progress)
    raise StudioError(f"Unknown engine: {name}")


def _resize(image: np.ndarray, width: int, height: int) -> np.ndarray:
    if image.shape[:2] == (height, width):
        return image
    shrinking = width * height < image.shape[0] * image.shape[1]
    return cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_LANCZOS4)


def _resize_mask(mask: np.ndarray, width: int, height: int) -> np.ndarray:
    """Conservative: any touched pixel stays masked, so no watermark edge leaks through."""
    if mask.shape == (height, width):
        return mask
    shrinking = width * height < mask.size
    interpolation = cv2.INTER_AREA if shrinking else cv2.INTER_LINEAR
    return cv2.resize(mask.astype(np.float32), (width, height), interpolation=interpolation) > 0.01


def _tiles(region: Box, tile: int, fill: np.ndarray) -> list[tuple[Box, Box]]:
    """(cell, crop) pairs. Cells partition the region; crops add context around each cell."""
    height, width = fill.shape
    pairs = []
    for cell in masks.split_cells(region, tile - 2 * TILE_MARGIN):
        if fill[cell[1]:cell[3], cell[0]:cell[2]].any():
            pairs.append((cell, masks.pad_box(cell, TILE_MARGIN, (width, height))))
    return pairs


def _commit(canvas: np.ndarray, pending: np.ndarray, output: np.ndarray, cell: Box, crop: Box) -> None:
    """Accept a tile's pixels inside its cell only, and turn them into context for later tiles."""
    cx0, cy0, cx1, cy1 = cell
    local = output[cy0 - crop[1]:cy1 - crop[1], cx0 - crop[0]:cx1 - crop[0]]
    selected = pending[cy0:cy1, cx0:cx1]
    canvas[cy0:cy1, cx0:cx1][selected] = local[selected]
    selected[...] = False


def lama_fill(engine: LamaEngine, image: np.ndarray, fill: np.ndarray, context: int, progress: Progress) -> np.ndarray:
    """Fill the mask at native resolution, one region at a time."""
    canvas = image.copy()
    pending = fill.copy()
    height, width = fill.shape

    jobs: list[tuple[Box, Box, bool]] = []
    for region in masks.group_regions(fill, max(context // 2, 96)):
        region = masks.expand_box(region, 256, 256, (width, height))
        x0, y0, x1, y1 = region
        if max(x1 - x0, y1 - y0) <= LAMA_MAX_CROP:
            jobs.append((region, region, False))
        elif masks.max_thickness(fill[y0:y1, x0:x1]) > SOLID_RADIUS:
            jobs.append((region, region, True))
        else:
            jobs += [(cell, crop, False) for cell, crop in _tiles(region, LAMA_TILE, fill)]

    for index, (cell, crop, shrink) in enumerate(jobs):
        progress.update(index / len(jobs), f"Cleaning area {index + 1} of {len(jobs)}")
        x0, y0, x1, y1 = crop
        source, hole = canvas[y0:y1, x0:x1], pending[y0:y1, x0:x1]
        if shrink:
            scale = LAMA_MAX_CROP / max(x1 - x0, y1 - y0)
            small_w, small_h = round((x1 - x0) * scale), round((y1 - y0) * scale)
            output = engine.inpaint(_resize(source, small_w, small_h), _resize_mask(hole, small_w, small_h))
            output = _resize(output, x1 - x0, y1 - y0)
        else:
            output = engine.inpaint(source, hole)
        _commit(canvas, pending, output, cell, crop)
    progress.update(1.0)
    return canvas


def _diffusion_size(width: int, height: int) -> tuple[int, int]:
    """Scale the long side to 1024 and round both sides to a multiple of 64."""
    scale = DIFFUSION_SIZE / max(width, height)
    return max(round(width * scale / 64), 8) * 64, max(round(height * scale / 64), 8) * 64


def _diffuse_crop(
    engine,
    canvas: np.ndarray,
    pending: np.ndarray,
    rendered: np.ndarray,
    cell: Box,
    crop: Box,
    settings: DiffusionSettings,
    progress: Progress,
) -> None:
    x0, y0, x1, y1 = crop
    source, hole = canvas[y0:y1, x0:x1], pending[y0:y1, x0:x1]
    target_w, target_h = _diffusion_size(x1 - x0, y1 - y0)
    output = engine.inpaint(
        _resize(source, target_w, target_h), _resize_mask(hole, target_w, target_h), settings, progress
    )
    output = _resize(output, x1 - x0, y1 - y0)
    output = blending.match_ring_color(output, source, hole)
    cx0, cy0, cx1, cy1 = cell
    rendered[cy0:cy1, cx0:cx1] = output[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0]
    _commit(canvas, pending, output, cell, crop)


def diffusion_fill(
    engine, base: np.ndarray, fill: np.ndarray, settings: InpaintSettings, progress: Progress
) -> np.ndarray:
    """Repaint the mask with a diffusion engine.

    ``base`` is what the model starts from: the LaMa pre-fill, or the original image. The result
    also contains the model's rendering of the *surroundings*, which Poisson blending needs;
    ``composite`` is what guarantees that unmasked pixels keep their original values.
    """
    height, width = fill.shape
    canvas = base.copy()
    rendered = base.copy()
    options = settings.diffusion

    # (cell, crop, settings, refine). Refine passes repaint pixels an earlier pass has filled.
    jobs: list[tuple[Box, Box, DiffusionSettings, bool]] = []
    for region in masks.group_regions(fill, settings.context):
        long_side = max(region[2] - region[0], region[3] - region[1])
        minimum = max(DIFFUSION_MIN_CROP, long_side // 2)
        region = masks.expand_box(region, minimum, minimum, (width, height))
        x0, y0, x1, y1 = region
        if long_side <= DIFFUSION_MAX_CROP:
            jobs.append((region, region, options, False))
            continue
        tiles = _tiles(region, DIFFUSION_SIZE, fill)
        if masks.max_thickness(fill[y0:y1, x0:x1]) > SOLID_RADIUS:
            jobs.append((region, region, options, False))
            if engine.supports_refine:
                detail = replace(options, strength=0.35)
                jobs += [(cell, crop, detail, True) for cell, crop in tiles]
        else:
            jobs += [(cell, crop, options, False) for cell, crop in tiles]

    pending = fill.copy()
    for index, (cell, crop, options, refine) in enumerate(jobs):
        if refine:
            cx0, cy0, cx1, cy1 = cell
            pending[cy0:cy1, cx0:cx1] = fill[cy0:cy1, cx0:cx1]
        span = progress.span(index / len(jobs), (index + 1) / len(jobs), f"Area {index + 1} of {len(jobs)}: ")
        span.update(0.0, "preparing")
        _diffuse_crop(engine, canvas, pending, rendered, cell, crop, options, span)
    return rendered


def inpaint(
    manager: ModelManager, image: np.ndarray, mask: np.ndarray, settings: InpaintSettings, progress: Progress
) -> np.ndarray:
    """Repaint the masked area. Pixels outside the refined mask are returned bit-identical."""
    if not mask.any():
        raise StudioError("The mask is empty. Paint over the watermark or run auto-detect first.")
    refined = masks.refine(mask, settings.dilation, settings.feather)
    if refined.fill.mean() > 0.95:
        raise StudioError("The mask covers almost the whole image, so there is nothing left to rebuild it from.")

    if settings.engine in ("auto", "lama"):
        engine = load_lama(manager, progress.span(0.0, 0.2))
        repainted = lama_fill(engine, image, refined.fill, settings.context, progress.span(0.2, 0.95))
    else:
        base = image
        # FLUX Fill never looks under the mask, so a pre-fill would be wasted on it.
        if settings.engine == "sdxl" and settings.prefill:
            lama = load_lama(manager, progress.span(0.0, 0.05))
            base = lama_fill(lama, image, refined.fill, settings.context, progress.span(0.05, 0.1))
            release_memory()  # Hand LaMa's working buffers back before the big model runs.
        else:
            # Starting from anything but pure noise would let the watermark shine through.
            settings = replace(settings, diffusion=replace(settings.diffusion, strength=1.0))
        diffusion = _load_diffusion(manager, settings.engine, progress.span(0.1, 0.3))
        repainted = diffusion_fill(diffusion, base, refined.fill, settings, progress.span(0.3, 0.95))

    progress.update(0.96, "Blending")
    mode = settings.blend
    if mode == "auto":
        # LaMa already continues the surrounding tones; diffusion output profits from Poisson.
        mode = "feather" if settings.engine in ("auto", "lama") else "poisson"
    if mode == "poisson":
        repainted = blending.poisson(repainted, image, refined.fill)
    result = blending.composite(image, repainted, refined.alpha)
    progress.update(1.0, "Done")
    return result


def clean(
    manager: ModelManager, image: np.ndarray, mask: np.ndarray, settings: InpaintSettings, progress: Progress
) -> tuple[np.ndarray, Method]:
    """Remove what is masked with the best method for it, and say which one that was.

    ``auto`` first tries to recover the photo under a repeated see-through overlay. The overlay is
    then removed everywhere it repeats, including copies the mask missed. Anything else, such as
    a single logo or an opaque mark, is repainted.
    """
    if not mask.any():
        raise StudioError("The mask is empty. Paint over the watermark or run auto-detect first.")
    if settings.engine == "auto":
        overlay = find_overlay(image, mask, progress.span(0.0, 0.9))
        if overlay is not None:
            progress.update(0.92, "Recovering the photo underneath")
            result = remove_overlay(image, overlay)
            progress.update(1.0, "Done")
            return result, "recovered"
    return inpaint(manager, image, mask, settings, progress), "repainted"
