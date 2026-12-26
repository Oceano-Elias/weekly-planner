"""Device selection and memory accounting for Apple Silicon."""

from __future__ import annotations

import gc
import os
import sys
from dataclasses import dataclass

# Must be set before torch is imported anywhere in the process.
os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import psutil  # noqa: E402
import torch  # noqa: E402

GB = 1024**3

# Hard ceiling for GPU allocations made through PyTorch and MLX. The Python process,
# decoded images and FastAPI need roughly 1.5 GB on top, which keeps the app below 16 GB.
GPU_BUDGET_GB = float(os.environ.get("STUDIO_GPU_BUDGET_GB", "14"))


def _pick_device() -> torch.device:
    forced = os.environ.get("STUDIO_DEVICE")
    if forced:
        return torch.device(forced)
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


DEVICE = _pick_device()
IS_MPS = DEVICE.type == "mps"


def configure_memory_limits() -> None:
    """Cap both GPU allocators so a runaway job fails cleanly instead of swapping."""
    if IS_MPS:
        recommended = torch.mps.recommended_max_memory()
        if recommended:
            fraction = min(GPU_BUDGET_GB * GB / recommended, 1.0)
            torch.mps.set_per_process_memory_fraction(fraction)
    # MLX limits are applied by the FLUX engine: importing mlx here would cost start-up time.


def mlx_loaded() -> bool:
    return "mlx.core" in sys.modules


def release_memory() -> None:
    """Return freed model memory to macOS. Call after dropping the last reference to a model."""
    gc.collect()
    if IS_MPS:
        torch.mps.synchronize()
        torch.mps.empty_cache()
    if mlx_loaded():
        import mlx.core as mx

        mx.clear_cache()


@dataclass(frozen=True)
class MemorySnapshot:
    gpu_gb: float
    process_gb: float
    system_used_gb: float
    system_total_gb: float
    budget_gb: float


def memory_snapshot() -> MemorySnapshot:
    gpu = 0
    if IS_MPS:
        gpu += torch.mps.driver_allocated_memory()
    if mlx_loaded():
        import mlx.core as mx

        gpu += mx.get_active_memory() + mx.get_cache_memory()
    virtual = psutil.virtual_memory()
    return MemorySnapshot(
        gpu_gb=round(gpu / GB, 2),
        process_gb=round(psutil.Process().memory_info().rss / GB, 2),
        system_used_gb=round((virtual.total - virtual.available) / GB, 2),
        system_total_gb=round(virtual.total / GB, 1),
        budget_gb=GPU_BUDGET_GB,
    )
