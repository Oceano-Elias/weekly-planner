"""Studio Pro Mode: SDXL inpainting in half precision on Metal."""

from __future__ import annotations

import numpy as np
import torch
from diffusers import AutoencoderKL, StableDiffusionXLInpaintPipeline
from PIL import Image

from . import registry
from .device import DEVICE
from .diffusion import DiffusionSettings
from .errors import StudioError
from .progress import Progress


class SDXLEngine:
    name = "sdxl"
    tier = "heavy"
    supports_refine = True  # Can lightly repaint an existing fill (strength < 1).

    def __init__(self, progress: Progress) -> None:
        path = registry.resolve("sdxl", progress.span(0.0, 0.85))
        vae_path = registry.resolve("sdxl-vae", progress.span(0.85, 0.9))
        progress.update(0.92, "Loading SDXL")
        dtype = torch.bfloat16 if DEVICE.type == "cpu" else torch.float16
        # The stock SDXL VAE overflows to NaN (black images) in float16; this one does not.
        vae = AutoencoderKL.from_pretrained(vae_path, dtype=dtype)
        # Not AutoPipelineForInpainting: it imports every diffusers pipeline, and one of those needs
        # torch.jit.script, which current PyTorch no longer has.
        self.pipe = StableDiffusionXLInpaintPipeline.from_pretrained(
            path, vae=vae, dtype=dtype, variant="fp16", use_safetensors=True
        ).to(DEVICE)
        self.pipe.enable_attention_slicing()
        self.pipe.vae.enable_slicing()
        self.pipe.set_progress_bar_config(disable=True)
        self._embeds: tuple[tuple[str, str], tuple] | None = None

    def _encode(self, settings: DiffusionSettings) -> tuple:
        """Tiles share one prompt, so its embeddings are computed once."""
        key = (settings.prompt, settings.negative_prompt)
        if self._embeds is None or self._embeds[0] != key:
            with torch.inference_mode():
                encoded = self.pipe.encode_prompt(
                    prompt=settings.prompt,
                    negative_prompt=settings.negative_prompt,
                    device=DEVICE,
                    num_images_per_prompt=1,
                    do_classifier_free_guidance=True,
                )
            self._embeds = (key, encoded)
        return self._embeds[1]

    def inpaint(
        self, image: np.ndarray, mask: np.ndarray, settings: DiffusionSettings, progress: Progress
    ) -> np.ndarray:
        """Repaint ``mask`` in an HxWx3 uint8 image whose sides are multiples of 8."""
        height, width = mask.shape
        prompt, negative, pooled, negative_pooled = self._encode(settings)
        # diffusers runs only steps * strength denoising steps.
        total = max(int(settings.steps * settings.strength), 1)

        def on_step(_pipe, step: int, _timestep, kwargs: dict) -> dict:
            progress.update((step + 1) / total, f"Reconstructing texture, step {step + 1} of {total}")
            return kwargs

        with torch.inference_mode():
            output = self.pipe(
                prompt_embeds=prompt,
                negative_prompt_embeds=negative,
                pooled_prompt_embeds=pooled,
                negative_pooled_prompt_embeds=negative_pooled,
                image=Image.fromarray(image),
                mask_image=Image.fromarray(mask.astype(np.uint8) * 255),
                height=height,
                width=width,
                num_inference_steps=settings.steps,
                guidance_scale=settings.guidance,
                strength=settings.strength,
                generator=torch.Generator("cpu").manual_seed(settings.seed),
                callback_on_step_end=on_step,
                output_type="np",
            ).images[0]
        if not np.isfinite(output).all():
            raise StudioError("SDXL produced invalid pixels (NaN). Try again with a different seed or lower guidance.")
        return (output * 255).round().astype(np.uint8)

    def unload(self) -> None:
        self._embeds = None
        del self.pipe
