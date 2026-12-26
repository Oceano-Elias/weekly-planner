"""SAM 2.1: click- and box-prompted segmentation with cached image embeddings."""

from __future__ import annotations

from collections import OrderedDict

import numpy as np
import torch
from transformers import Sam2Model, Sam2Processor

from utils.masks import Box

from . import registry
from .device import DEVICE
from .progress import Progress

_CACHE_SIZE = 4  # Embeddings are about 20 MB each.


class Sam2Engine:
    name = "sam2"
    tier = "compact"

    def __init__(self, progress: Progress) -> None:
        path = registry.resolve("sam2", progress.span(0.0, 0.9))
        progress.update(0.92, "Loading SAM 2")
        self.processor = Sam2Processor.from_pretrained(path)
        self.model = Sam2Model.from_pretrained(path, dtype=torch.float32).to(DEVICE).eval()
        self._cache: OrderedDict[str, tuple[list[torch.Tensor], torch.Tensor]] = OrderedDict()

    def _embed(self, key: str, image: np.ndarray) -> tuple[list[torch.Tensor], torch.Tensor]:
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        inputs = self.processor(images=image.copy(), return_tensors="pt")
        with torch.inference_mode():
            embeddings = self.model.get_image_embeddings(inputs["pixel_values"].to(DEVICE))
        self._cache[key] = (embeddings, inputs["original_sizes"])
        while len(self._cache) > _CACHE_SIZE:
            self._cache.popitem(last=False)
        return self._cache[key]

    def segment(
        self,
        cache_key: str,
        image: np.ndarray,
        view: Box | None = None,
        points: list[tuple[float, float, int]] | None = None,
        box: Box | None = None,
    ) -> np.ndarray:
        """Return a full-size bool mask.

        SAM 2 works at 1024 px. ``view`` restricts it to the part of the image the user is looking
        at, so zooming in on a small mark directly yields a finer mask. Points are (x, y, label)
        in image pixels, label 1 = include, 0 = exclude.
        """
        height, width = image.shape[:2]
        x0, y0, x1, y1 = view or (0, 0, width, height)
        embeddings, sizes = self._embed(f"{cache_key}:{x0},{y0},{x1},{y1}", image[y0:y1, x0:x1])

        prompt: dict = {}
        if points:
            prompt["input_points"] = [[[[x - x0, y - y0] for x, y, _ in points]]]
            prompt["input_labels"] = [[[label for *_, label in points]]]
        if box is not None:
            prompt["input_boxes"] = [[[box[0] - x0, box[1] - y0, box[2] - x0, box[3] - y0]]]
        inputs = self.processor(**prompt, original_sizes=sizes, return_tensors="pt")
        tensors = {
            name: inputs[name].to(DEVICE, torch.float32 if name != "input_labels" else torch.int64)
            for name in ("input_points", "input_labels", "input_boxes")
            if name in inputs
        }
        # One click is ambiguous (letter, word, whole logo?), so let SAM propose three masks
        # and take the one it is most confident in. More prompts pin it down to one.
        ambiguous = box is None and len(points or []) == 1
        with torch.inference_mode():
            output = self.model(image_embeddings=embeddings, multimask_output=ambiguous, **tensors)
        candidates = self.processor.post_process_masks(output.pred_masks.cpu(), sizes)[0][0]
        best = int(output.iou_scores[0, 0].argmax())

        mask = np.zeros((height, width), bool)
        mask[y0:y1, x0:x1] = candidates[best].numpy().astype(bool)
        return mask

    def unload(self) -> None:
        self._cache.clear()
        del self.model, self.processor
