"""Mask decoding, refinement and region planning."""

from __future__ import annotations

import io
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

Box = tuple[int, int, int, int]  # x0, y0, x1, y1 (exclusive)


def _ellipse(radius: int) -> np.ndarray:
    size = 2 * radius + 1
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def dilate(mask: np.ndarray, radius: int) -> np.ndarray:
    if radius <= 0:
        return mask.copy()
    return cv2.dilate(mask.astype(np.uint8), _ellipse(radius)).astype(bool)


def decode_mask(data: bytes, size: tuple[int, int]) -> np.ndarray:
    """Decode a PNG into a bool mask of ``size`` (width, height).

    Canvas exports carry the mask in the alpha channel; mask files made elsewhere are usually
    white on black. Both are accepted.
    """
    with Image.open(io.BytesIO(data)) as img:
        if "A" in img.getbands() and img.getchannel("A").getextrema()[0] < 255:
            channel = img.getchannel("A")
        else:
            channel = img.convert("L")
        if channel.size != size:
            channel = channel.resize(size, Image.Resampling.BILINEAR)
        return np.asarray(channel) >= 128


def encode_mask(mask: np.ndarray) -> bytes:
    """Encode a bool or 0..255 mask as an RGBA PNG: white with the mask in alpha."""
    alpha = mask.astype(np.uint8) * 255 if mask.dtype == bool else mask.astype(np.uint8)
    rgba = np.dstack((np.full((*alpha.shape, 3), 255, np.uint8), alpha))
    buffer = io.BytesIO()
    Image.fromarray(rgba).save(buffer, "PNG", compress_level=1)
    return buffer.getvalue()


@dataclass(frozen=True)
class RefinedMask:
    fill: np.ndarray  # bool: every pixel the model must repaint (core plus feather ramp)
    alpha: np.ndarray  # float32 0..1: weight of repainted pixels in the final composite


def refine(mask: np.ndarray, dilation: int, feather: int) -> RefinedMask:
    """Grow the mask, then add a soft ramp *outside* it.

    The ramp never enters the user's mask: blending original pixels back in there would leave a
    ghost of the watermark. Outside ``fill``, alpha is exactly 0, so those pixels stay untouched.
    """
    core = dilate(mask, dilation)
    if feather <= 0 or not core.any():
        return RefinedMask(core, core.astype(np.float32))
    fill = dilate(core, feather)
    half = dilate(core, max(feather // 2, 1)).astype(np.float32)
    ramp = cv2.GaussianBlur(half, (0, 0), sigmaX=max(feather / 4, 0.6))
    alpha = np.where(core, 1.0, ramp * fill).astype(np.float32)
    return RefinedMask(fill, alpha)


def bounding_box(mask: np.ndarray) -> Box | None:
    rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    if rows.size == 0:
        return None
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def _component_boxes(mask: np.ndarray) -> list[Box]:
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    return [
        (int(x), int(y), int(x + w), int(y + h))
        for x, y, w, h in stats[1:, :4]
    ]


def pad_box(box: Box, padding: int, size: tuple[int, int]) -> Box:
    width, height = size
    x0, y0, x1, y1 = box
    return max(x0 - padding, 0), max(y0 - padding, 0), min(x1 + padding, width), min(y1 + padding, height)


def group_regions(mask: np.ndarray, padding: int) -> list[Box]:
    """Bounding boxes of mask clusters whose padded surroundings do not overlap each other.

    Returned boxes include the padding. Rasterising boxes and re-labelling them until nothing
    merges stays fast even for text masks with thousands of separate strokes.
    """
    height, width = mask.shape
    boxes = [pad_box(box, padding, (width, height)) for box in _component_boxes(mask)]
    while len(boxes) > 1:
        canvas = np.zeros((height, width), np.uint8)
        for x0, y0, x1, y1 in boxes:
            canvas[y0:y1, x0:x1] = 1
        merged = _component_boxes(canvas)
        if len(merged) == len(boxes):
            break
        boxes = merged
    return boxes


def expand_box(box: Box, min_width: int, min_height: int, size: tuple[int, int]) -> Box:
    """Grow a box to a minimum size, sliding it back inside the image where needed."""
    width, height = size

    def grow(low: int, high: int, minimum: int, limit: int) -> tuple[int, int]:
        minimum = min(minimum, limit)
        missing = minimum - (high - low)
        if missing <= 0:
            return low, high
        low = min(max(low - missing // 2, 0), limit - minimum)
        return low, low + minimum

    x0, x1 = grow(box[0], box[2], min_width, width)
    y0, y1 = grow(box[1], box[3], min_height, height)
    return x0, y0, x1, y1


def max_thickness(mask: np.ndarray) -> float:
    """Radius in pixels of the largest disc that fits in the mask: small for text, large for solid objects."""
    if not mask.any():
        return 0.0
    framed = np.pad(mask.astype(np.uint8), 1)
    return float(cv2.distanceTransform(framed, cv2.DIST_L2, 3).max())


def split_cells(box: Box, cell: int) -> list[Box]:
    """Partition a box into a grid of roughly equal cells no larger than ``cell``."""
    x0, y0, x1, y1 = box
    columns = max(1, -(-(x1 - x0) // cell))
    rows = max(1, -(-(y1 - y0) // cell))
    xs = np.linspace(x0, x1, columns + 1).round().astype(int)
    ys = np.linspace(y0, y1, rows + 1).round().astype(int)
    return [
        (int(xs[c]), int(ys[r]), int(xs[c + 1]), int(ys[r + 1]))
        for r in range(rows)
        for c in range(columns)
    ]


def polygon_mask(polygon: list[tuple[int, int]], box: Box, margin: int) -> np.ndarray:
    """Rasterise a polygon, grown by ``margin``, into a bool array the size of ``box``."""
    x0, y0, x1, y1 = box
    canvas = np.zeros((y1 - y0, x1 - x0), np.uint8)
    corners = np.array(polygon, np.int32) - (x0, y0)
    cv2.fillPoly(canvas, [cv2.convexHull(corners)], 1)
    return dilate(canvas.astype(bool), margin)


def stroke_mask(image: np.ndarray, box: Box, area: np.ndarray) -> np.ndarray | None:
    """Segment overlay strokes (text, line logos) inside ``area`` of a box by local contrast.

    Overlays shift every pixel they cover in the same direction, while texture varies both ways.
    Keeping only the dominant direction is what separates letters from fur or foliage.
    Returns a bool array the size of the box, or None when no plausible strokes are found.
    """
    x0, y0, x1, y1 = box
    patch = image[y0:y1, x0:x1]
    if min(patch.shape[:2]) < 8 or area.sum() < 64:
        return None
    lab = cv2.cvtColor(patch, cv2.COLOR_RGB2LAB)
    # The background estimate must see past a full letter, so scale it with the text height.
    kernel = int(np.clip(2 * max_thickness(area), 9, 101)) | 1
    background = np.dstack([cv2.medianBlur(channel, kernel) for channel in cv2.split(lab)])
    delta = cv2.GaussianBlur(lab.astype(np.float32) - background, (0, 0), 0.8)

    lightness = delta[..., 0]
    if np.clip(lightness, 0, None)[area].sum() < np.clip(-lightness, 0, None)[area].sum():
        lightness = -lightness
    signal = np.clip(np.maximum(lightness, np.abs(delta[..., 1:]).max(axis=2)), 0, 255).astype(np.uint8)
    threshold, _ = cv2.threshold(signal[area][None], 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    strokes = (signal > max(threshold * 0.75, 6)) & area

    # Drop specks far smaller than a letter stroke.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(strokes.astype(np.uint8), connectivity=8)
    large = stats[:, cv2.CC_STAT_AREA] >= max(area.sum() * 0.002, 8)
    large[0] = False
    strokes = large[labels] if count > 1 else strokes
    if not 0.03 <= strokes.sum() / area.sum() <= 0.7:
        return None
    return dilate(strokes, 2)
