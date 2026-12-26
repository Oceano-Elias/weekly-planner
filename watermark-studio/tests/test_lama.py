"""Numerical parity of the native LaMa port with the official TorchScript checkpoint."""

from pathlib import Path

import numpy as np
import pytest
import torch

from engine import registry


@pytest.mark.skipif(not registry.is_downloaded("lama"), reason="run `python app.py --download lama` first")
def test_matches_the_official_checkpoint():
    from engine.device import DEVICE
    from engine.lama import LamaEngine
    from engine.progress import Progress

    # Recorded with torch 2.6 from the original big-lama.pt (sha256 7ba7aa7a…).
    fixture = np.load(Path(__file__).parent / "lama_reference.npz")
    engine = LamaEngine(Progress())
    image = torch.from_numpy(fixture["image"]).float().div(255)
    mask = torch.from_numpy(fixture["mask"]).float()
    with torch.inference_mode():
        result = engine.model(image.to(engine.device), mask.to(engine.device)).cpu()
    difference = (result - torch.from_numpy(fixture["output"])).abs().max().item()
    assert difference < (1e-4 if DEVICE.type == "cpu" else 2e-2)
