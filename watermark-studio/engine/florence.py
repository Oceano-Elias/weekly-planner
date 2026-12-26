"""Florence-2: open-vocabulary detection of watermarks, logos, timestamps and overlay text."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

import numpy as np
import torch
from PIL import Image
from transformers import AutoProcessor, Florence2ForConditionalGeneration

from utils.masks import Box, pad_box, split_cells

from . import registry
from .device import DEVICE
from .progress import Progress

GROUNDING = "<CAPTION_TO_PHRASE_GROUNDING>"
OCR = "<OCR_WITH_REGION>"

# Phrase grounding always returns *something*; for absent phrases that is typically a box
# around the whole picture. Larger boxes than this are treated as "not found".
_MAX_AREA = 0.55


@dataclass(frozen=True)
class Detection:
    label: str
    box: Box
    source: str  # "grounding" or "ocr"
    polygon: tuple[tuple[int, int], ...]  # Follows rotated text, unlike the box

    def as_dict(self) -> dict:
        return asdict(self)


def _iou(a: Box, b: Box) -> float:
    inter_w = min(a[2], b[2]) - max(a[0], b[0])
    inter_h = min(a[3], b[3]) - max(a[1], b[1])
    if inter_w <= 0 or inter_h <= 0:
        return 0.0
    inter = inter_w * inter_h
    area = lambda box: (box[2] - box[0]) * (box[3] - box[1])  # noqa: E731
    return inter / (area(a) + area(b) - inter)


def drop_outliers(detections: list[Detection]) -> list[Detection]:
    """In a repeating pattern every mark is about the same size; a much larger box is a false hit."""
    if len(detections) < 4:
        return detections
    areas = [(d.box[2] - d.box[0]) * (d.box[3] - d.box[1]) for d in detections]
    limit = 4 * float(np.median(areas))
    return [item for item, area in zip(detections, areas, strict=True) if area <= limit]


def deduplicate(detections: list[Detection], threshold: float = 0.6) -> list[Detection]:
    kept: list[Detection] = []
    for candidate in detections:
        if all(_iou(candidate.box, other.box) < threshold for other in kept):
            kept.append(candidate)
    return kept


class FlorenceEngine:
    tier = "standard"

    def __init__(self, key: str, progress: Progress) -> None:
        self.name = key
        path = registry.resolve(key, progress.span(0.0, 0.9))
        progress.update(0.92, "Loading Florence-2")
        self.processor = AutoProcessor.from_pretrained(path)
        self.model = Florence2ForConditionalGeneration.from_pretrained(path, dtype=torch.float32).to(DEVICE).eval()

    def _run(self, image: Image.Image, task: str, phrase: str = "") -> dict:
        inputs = self.processor(text=task + phrase, images=image, return_tensors="pt").to(DEVICE)
        with torch.inference_mode():
            tokens = self.model.generate(**inputs, max_new_tokens=1024, num_beams=3, do_sample=False)
        text = self.processor.batch_decode(tokens, skip_special_tokens=False)[0]
        return self.processor.post_process_generation(text, task=task, image_size=image.size)[task]

    def detect(
        self,
        image: np.ndarray,
        phrases: list[str],
        ocr_pattern: str | None,
        tile: int | None,
        progress: Progress,
    ) -> list[Detection]:
        """Find ``phrases`` and, when ``ocr_pattern`` is given, text matching that regular expression.

        Florence-2 sees a 768 px version of its input, so small or repeated marks vanish on large
        images. ``tile`` adds overlapping close-ups of that many pixels.
        """
        height, width = image.shape[:2]
        views: list[Box] = [(0, 0, width, height)]
        if tile and max(width, height) > tile:
            cells = split_cells((0, 0, width, height), tile)
            views += [pad_box(cell, tile // 6, (width, height)) for cell in cells]

        pattern = re.compile(ocr_pattern, re.IGNORECASE) if ocr_pattern else None
        steps = len(views) * (len(phrases) + (pattern is not None))
        done = 0
        found: list[Detection] = []

        def add(label: str, corners: list[tuple[float, float]], view: Box, source: str) -> None:
            polygon = tuple((round(x) + view[0], round(y) + view[1]) for x, y in corners)
            xs, ys = zip(*polygon, strict=True)
            view_area = (view[2] - view[0]) * (view[3] - view[1])
            box = pad_box((min(xs), min(ys), max(xs), max(ys)), 0, (width, height))
            area = max(box[2] - box[0], 0) * max(box[3] - box[1], 0)
            if 16 <= area <= view_area * _MAX_AREA:
                found.append(Detection(label.strip() or source, box, source, polygon))

        for view in views:
            crop = Image.fromarray(image[view[1]:view[3], view[0]:view[2]])
            if pattern is not None:
                progress.update(done / steps, "Reading overlay text")
                result = self._run(crop, OCR)
                for quad, label in zip(result["quad_boxes"], result["labels"], strict=False):
                    text = label.replace("</s>", "").strip()
                    if pattern.search(text):
                        add(text, list(zip(quad[0::2], quad[1::2], strict=True)), view, "ocr")
                done += 1
            for phrase in phrases:
                progress.update(done / steps, f"Looking for “{phrase}”")
                result = self._run(crop, GROUNDING, phrase)
                for (x0, y0, x1, y1), label in zip(result["bboxes"], result["labels"], strict=False):
                    add(label or phrase, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], view, "grounding")
                done += 1

        progress.update(1.0)
        return deduplicate(found)

    def unload(self) -> None:
        del self.model, self.processor
