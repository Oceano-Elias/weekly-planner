"""Pinned model catalogue and offline-first weight resolution."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from huggingface_hub import constants, snapshot_download
from huggingface_hub.errors import LocalEntryNotFoundError

from .errors import StudioError
from .progress import Progress


@dataclass(frozen=True)
class ModelSpec:
    key: str
    label: str
    repo_id: str
    revision: str  # Pinned commit: weights can never change underneath you.
    patterns: tuple[str, ...]
    download_gb: float
    license: str
    commercial_use: bool


_SPECS = [
    ModelSpec(
        "lama", "LaMa (Big-LaMa)", "biali/big-lama", "7c08f99e50637330f0f30170b76799214b0381ad",
        ("big-lama.safetensors",), 0.2, "Apache-2.0", True,
    ),
    ModelSpec(
        "sam2", "SAM 2.1 Hiera Small", "facebook/sam2.1-hiera-small", "ee5bba1d82bb8749febdf90f45e84b687142ba03",
        ("*.json", "model.safetensors"), 0.18, "Apache-2.0", True,
    ),
    ModelSpec(
        "florence-base", "Florence-2 Base", "florence-community/Florence-2-base",
        "00921df66db728a9ceb750f5eca43e5c203a2051",
        ("*.json", "*.txt", "model.safetensors"), 0.46, "MIT", True,
    ),
    ModelSpec(
        "florence-large", "Florence-2 Large", "florence-community/Florence-2-large",
        "4271c66b88cdbc05735372ec13b2360108de5317",
        ("*.json", "*.txt", "model.safetensors"), 1.55, "MIT", True,
    ),
    ModelSpec(
        "sdxl", "SDXL Inpainting", "diffusers/stable-diffusion-xl-1.0-inpainting-0.1",
        "115134f363124c53c7d878647567d04daf26e41e",
        ("*.json", "*.txt", "text_encoder/*.fp16.safetensors", "text_encoder_2/*.fp16.safetensors",
         "unet/*.fp16.safetensors"),
        6.8, "OpenRAIL++-M", True,
    ),
    ModelSpec(
        "sdxl-vae", "SDXL VAE (fp16 fix)", "madebyollin/sdxl-vae-fp16-fix",
        "207b116dae70ace3637169f1ddd2434b91b3a8cd",
        ("config.json", "diffusion_pytorch_model.safetensors"), 0.33, "MIT", True,
    ),
    ModelSpec(
        "flux", "FLUX.1 Fill [dev] 4-bit", "mflux-community/flux-1-dev-fill-mflux-q4",
        "a165707a846d60e70a2106980ece147ed66636f9",
        ("*.json", "*.safetensors"), 9.6, "FLUX [dev] Non-Commercial", False,
    ),
]

MODELS: dict[str, ModelSpec] = {spec.key: spec for spec in _SPECS}


def _local_path(spec: ModelSpec) -> Path | None:
    try:
        return Path(
            snapshot_download(
                spec.repo_id, revision=spec.revision, allow_patterns=list(spec.patterns), local_files_only=True
            )
        )
    except (LocalEntryNotFoundError, FileNotFoundError):
        return None


def _marker(spec: ModelSpec) -> Path:
    # snapshot_download(local_files_only=True) succeeds on partial snapshots, so completed
    # downloads are recorded explicitly.
    folder = "models--" + spec.repo_id.replace("/", "--")
    return Path(constants.HF_HUB_CACHE) / folder / f".studio-complete-{spec.revision}"


def is_downloaded(key: str) -> bool:
    spec = MODELS[key]
    return _marker(spec).exists() and _local_path(spec) is not None


def _downloaded_bytes(spec: ModelSpec) -> int:
    blobs = Path(constants.HF_HUB_CACHE) / ("models--" + spec.repo_id.replace("/", "--")) / "blobs"
    total = 0
    if blobs.is_dir():
        for path in blobs.iterdir():
            try:
                total += path.stat().st_size
            except FileNotFoundError:  # A finished ".incomplete" file was just renamed.
                continue
    return total


def resolve(key: str, progress: Progress | None = None) -> Path:
    """Return the local snapshot folder. Touches the network only when weights are missing."""
    spec = MODELS[key]
    if is_downloaded(key):
        path = _local_path(spec)
        if path is not None:
            return path

    progress = progress or Progress()
    outcome: dict[str, object] = {}

    def download() -> None:
        try:
            outcome["path"] = snapshot_download(
                spec.repo_id, revision=spec.revision, allow_patterns=list(spec.patterns)
            )
        except Exception as exc:  # Re-raised on the calling thread below.
            outcome["error"] = exc

    thread = threading.Thread(target=download, name=f"download-{key}", daemon=True)
    thread.start()
    while thread.is_alive():
        thread.join(timeout=0.5)
        done = _downloaded_bytes(spec) / 1e9
        if done >= spec.download_gb * 0.97:
            progress.update(0.99, f"Verifying {spec.label}")
        else:
            progress.update(
                done / spec.download_gb,
                f"Downloading {spec.label}, first run only ({done:.1f} of {spec.download_gb:.1f} GB)",
            )

    if "error" in outcome:
        raise StudioError(
            f"Could not download {spec.label}. Check your internet connection and free disk space, then "
            f"try again; the download resumes where it stopped. ({outcome['error']})"
        )
    marker = _marker(spec)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    return Path(str(outcome["path"]))
