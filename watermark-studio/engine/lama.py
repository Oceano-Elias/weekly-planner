"""Fast Mode: LaMa inpainting at native resolution."""

from __future__ import annotations

import logging

import numpy as np
import torch
from safetensors.torch import load_file

from . import registry
from .device import DEVICE
from .lama_net import LamaGenerator
from .progress import Progress

log = logging.getLogger("studio.lama")

# Mean absolute error (0..1 scale) tolerated between the accelerated and CPU outputs.
_PARITY_TOLERANCE = 5e-3


class LamaEngine:
    name = "lama"
    tier = "compact"

    def __init__(self, progress: Progress) -> None:
        weights = registry.resolve("lama", progress.span(0.0, 0.9)) / "big-lama.safetensors"
        progress.update(0.92, "Loading LaMa")
        state = {key.removeprefix("generator."): value for key, value in load_file(weights).items()}
        model = LamaGenerator().eval().requires_grad_(False)
        model.load_state_dict(state, strict=True)
        self.device = DEVICE
        self.model = self._place(model)

    def _place(self, model: LamaGenerator) -> LamaGenerator:
        """Move to the GPU and verify its FFTs numerically, degrading step by step if they are wrong.

        MPS FFT support varies between PyTorch and macOS releases, and failures can be silent
        (garbage pixels, not exceptions). One small reference inference settles it.
        """
        if DEVICE.type == "cpu":
            return model

        generator = torch.Generator().manual_seed(7)
        image = torch.rand(1, 3, 128, 192, generator=generator)
        mask = torch.zeros(1, 1, 128, 192)
        mask[..., 40:88, 60:130] = 1
        with torch.inference_mode():
            reference = model(image, mask)
            model = model.to(DEVICE)
            for fft_on_cpu in (False, True):
                model.set_fft_on_cpu(fft_on_cpu)
                try:
                    result = model(image.to(DEVICE), mask.to(DEVICE)).cpu()
                except (RuntimeError, NotImplementedError) as exc:
                    log.warning("LaMa self-test raised with fft_on_cpu=%s: %s", fft_on_cpu, exc)
                    continue
                error = (result - reference).abs().mean().item()
                if error <= _PARITY_TOLERANCE:  # False for NaN as well.
                    log.info("LaMa on %s verified (fft_on_cpu=%s, error %.1e)", DEVICE, fft_on_cpu, error)
                    return model
                log.warning("LaMa self-test mismatch with fft_on_cpu=%s: error %.3g", fft_on_cpu, error)

        log.warning("LaMa falls back to CPU: this PyTorch/macOS pair cannot run it correctly on %s", DEVICE)
        self.device = torch.device("cpu")
        model.set_fft_on_cpu(False)
        return model.to("cpu")

    def inpaint(self, image: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """Fill ``mask`` (HxW bool) in an HxWx3 uint8 image. Any size; padded to a multiple of 8."""
        return self.inpaint_batch(image[None], mask)[0]

    def inpaint_batch(self, images: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """Fill the same mask in a batch of NxHxWx3 uint8 images."""
        count, height, width = images.shape[:3]
        pad_h, pad_w = -height % 8, -width % 8
        padded = np.pad(images, ((0, 0), (0, pad_h), (0, pad_w), (0, 0)), mode="symmetric")
        padded_mask = np.pad(mask, ((0, pad_h), (0, pad_w)), mode="symmetric")

        pixels = torch.from_numpy(padded).to(self.device).permute(0, 3, 1, 2).float().div_(255)
        fill = torch.from_numpy(padded_mask.astype(np.float32)).to(self.device)[None, None]
        with torch.inference_mode():
            output = self.model(pixels, fill.expand(count, -1, -1, -1))
            output = output.mul(255).round_().clamp_(0, 255).to(torch.uint8)
        return output.permute(0, 2, 3, 1).cpu().numpy()[:, :height, :width]

    def unload(self) -> None:
        del self.model
