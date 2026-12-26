"""Compositing of repainted crops into the untouched original."""

from __future__ import annotations

import cv2
import numpy as np

from .masks import bounding_box, dilate, pad_box


def match_ring_color(generated: np.ndarray, original: np.ndarray, fill: np.ndarray, ring: int = 24) -> np.ndarray:
    """Remove the global colour shift that diffusion VAEs introduce.

    Both images show the same known pixels just outside the mask, so their mean difference
    there is exactly the shift to undo inside it.
    """
    band = dilate(fill, ring) & ~fill
    if band.sum() < 64:
        return generated
    shift = original[band].astype(np.float32).mean(axis=0) - generated[band].astype(np.float32).mean(axis=0)
    return np.clip(generated.astype(np.float32) + shift, 0, 255).round().astype(np.uint8)


# seamlessClone erodes its mask by this much and uses the target's gradients in that band.
_CLONE_EROSION = 3


def poisson(source: np.ndarray, target: np.ndarray, fill: np.ndarray) -> np.ndarray:
    """``cv2.seamlessClone`` with its mask erosion undone and support for masks at the image border.

    ``source`` must hold the model's own rendering of the pixels just outside ``fill`` as well.
    Pasting it into the original first would put a step at the mask edge, and Poisson cloning
    preserves steps instead of removing them.
    """
    box = bounding_box(fill)
    if box is None:
        return target.copy()
    height, width = fill.shape
    x0, y0, x1, y1 = pad_box(box, 16, (width, height))
    border = 8  # The clone needs known pixels on every side of the mask.
    frame = (border, border, border, border, cv2.BORDER_REPLICATE)
    src = cv2.copyMakeBorder(source[y0:y1, x0:x1], *frame)
    dst = cv2.copyMakeBorder(target[y0:y1, x0:x1], *frame)
    framed_fill = cv2.copyMakeBorder(fill[y0:y1, x0:x1].astype(np.uint8), *frame).astype(bool)
    # Beyond the image edge there is no original to match, so continue the repainted pixels.
    outside = np.ones(framed_fill.shape, bool)
    outside[border:-border, border:-border] = False
    dst[outside & framed_fill] = src[outside & framed_fill]

    mask = dilate(framed_fill & ~outside, _CLONE_EROSION).astype(np.uint8) * 255
    mx, my, mw, mh = cv2.boundingRect(mask)
    cloned = cv2.seamlessClone(src, dst, mask, (mx + mw // 2, my + mh // 2), cv2.NORMAL_CLONE)

    result = target.copy()
    selected = fill[y0:y1, x0:x1]
    result[y0:y1, x0:x1][selected] = cloned[border:-border, border:-border][selected]
    return result


def composite(original: np.ndarray, repainted: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Alpha-blend, writing only where alpha > 0 so every other pixel stays bit-identical."""
    result = original.copy()
    touched = alpha > 0
    weight = alpha[touched][:, None]
    blended = repainted[touched].astype(np.float32) * weight + original[touched].astype(np.float32) * (1 - weight)
    result[touched] = np.clip(blended, 0, 255).round().astype(np.uint8)
    return result
