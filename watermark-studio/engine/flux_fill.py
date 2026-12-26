"""Studio Pro Mode: 4-bit FLUX.1 Fill [dev] on Apple MLX through mflux."""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from . import registry
from .device import GB, GPU_BUDGET_GB
from .diffusion import DiffusionSettings
from .errors import StudioError
from .progress import Progress


class _StepReporter:
    """mflux in-loop callback. Exceptions propagate, which is how cancellation stops the loop."""

    def __init__(self) -> None:
        self.progress = Progress()
        self.total = 1
        self.step = 0

    def call_in_loop(self, t, seed, prompt, latents, config, time_steps) -> None:  # noqa: ANN001
        import mlx.core as mx

        mx.eval(latents)  # MLX is lazy: without this, the bar would run ahead of the actual work.
        self.step += 1
        self.progress.update(
            self.step / self.total, f"Reconstructing texture, step {self.step} of {self.total}"
        )


class FluxFillEngine:
    name = "flux"
    tier = "heavy"
    supports_refine = False  # Fill [dev] always starts from pure noise inside the mask.

    def __init__(self, progress: Progress) -> None:
        try:
            import mlx.core as mx
            from mflux.models.flux.variants.fill.flux_fill import Flux1Fill
        except ImportError as exc:
            raise StudioError("FLUX Fill needs Apple Silicon with mflux installed. Use SDXL instead.") from exc

        mx.set_memory_limit(int(GPU_BUDGET_GB * GB))
        mx.set_cache_limit(1 * GB)

        path = registry.resolve("flux", progress.span(0.0, 0.9))
        progress.update(0.92, "Loading FLUX Fill")
        # The weights are already 4-bit, so the 24 GB full-precision transformer is never read.
        self.model = Flux1Fill(model_path=str(path))
        self.reporter = _StepReporter()
        self.model.callbacks.register(self.reporter)

    def inpaint(
        self, image: np.ndarray, mask: np.ndarray, settings: DiffusionSettings, progress: Progress
    ) -> np.ndarray:
        """Repaint ``mask`` in an HxWx3 uint8 image whose sides are multiples of 16."""
        height, width = mask.shape
        self.reporter.progress = progress
        self.reporter.total = settings.steps
        self.reporter.step = 0
        with tempfile.TemporaryDirectory(prefix="studio-flux-") as folder:
            image_path, mask_path = Path(folder) / "image.png", Path(folder) / "mask.png"
            Image.fromarray(image).save(image_path, compress_level=1)
            Image.fromarray(mask.astype(np.uint8) * 255).save(mask_path, compress_level=1)
            result = self.model.generate_image(
                seed=settings.seed,
                prompt=settings.prompt,
                image_path=image_path,
                masked_image_path=mask_path,
                num_inference_steps=settings.steps,
                height=height,
                width=width,
                guidance=settings.guidance,
            )
        return np.asarray(result.image.convert("RGB"))

    def unload(self) -> None:
        del self.model
