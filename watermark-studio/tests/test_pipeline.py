"""Pipeline behaviour with stand-in models, so no weights are needed."""

import numpy as np
import pytest

from engine import pipeline
from engine.batch import place_mask
from engine.diffusion import DiffusionSettings
from engine.errors import JobCancelled, StudioError
from engine.manager import ModelManager
from engine.progress import Progress
from utils import masks


class FakeModel:
    """Paints masked pixels with a constant and records the crops it was given."""

    def __init__(self, name="lama", value=77, tier="compact", supports_refine=True):
        self.name, self.value, self.tier, self.supports_refine = name, value, tier, supports_refine
        self.sizes, self.strengths, self.unloaded = [], [], False

    def inpaint(self, image, mask, settings=None, progress=None):
        assert image.shape[:2] == mask.shape
        self.sizes.append(mask.shape)
        if settings is not None:
            self.strengths.append(settings.strength)
            progress.update(1.0, "step")
        output = image.copy()
        output[mask] = self.value
        return output

    def unload(self):
        self.unloaded = True


@pytest.fixture
def manager(monkeypatch):
    fake = ModelManager()
    fake.lama, fake.pro = FakeModel(), FakeModel("sdxl", 180, "heavy")
    monkeypatch.setattr(pipeline, "load_lama", lambda m, p: m.get("lama", lambda _: fake.lama, "compact", p))
    monkeypatch.setattr(pipeline, "_load_diffusion", lambda m, _n, p: m.get("sdxl", lambda _: fake.pro, "heavy", p))
    return fake


def _scene(height=1800, width=2600):
    rng = np.random.default_rng(3)
    return rng.integers(0, 60, (height, width, 3), np.uint8), np.zeros((height, width), bool)


@pytest.mark.parametrize("engine", ["lama", "sdxl"])
def test_only_masked_pixels_change(manager, engine):
    image, mask = _scene()
    mask[1600:1700, 2300:2580] = True
    settings = pipeline.InpaintSettings(engine=engine, blend="feather")
    result = pipeline.inpaint(manager, image, mask, settings, Progress())
    refined = masks.refine(mask, settings.dilation, settings.feather)
    assert np.array_equal(result[~refined.fill], image[~refined.fill])
    assert (result[mask] > 70).all()


def test_full_frame_grid_is_tiled_and_completely_filled(manager):
    image, mask = _scene()
    mask[::120, :] = True
    mask = masks.dilate(mask, 10)
    result = pipeline.inpaint(manager, image, mask, pipeline.InpaintSettings(dilation=2, feather=0), Progress())
    assert (result[mask] == 77).all()
    assert len(manager.lama.sizes) > 1
    assert max(max(size) for size in manager.lama.sizes) <= pipeline.LAMA_TILE


def test_solid_object_gets_a_whole_pass_then_refinement(manager):
    image, mask = _scene()
    mask[400:1300, 700:1900] = True
    settings = pipeline.InpaintSettings(engine="sdxl", blend="feather", diffusion=DiffusionSettings(strength=0.9))
    result = pipeline.inpaint(manager, image, mask, settings, Progress())
    assert manager.pro.strengths[0] == 0.9 and set(manager.pro.strengths[1:]) == {0.35}
    assert (result[mask] > 150).all()
    assert all(side % 64 == 0 and side <= 1024 for size in manager.pro.sizes for side in size)


def test_without_prefill_diffusion_starts_from_pure_noise(manager):
    image, mask = _scene(600, 600)
    mask[200:260, 200:300] = True
    settings = pipeline.InpaintSettings(engine="sdxl", prefill=False, diffusion=DiffusionSettings(strength=0.5))
    pipeline.inpaint(manager, image, mask, settings, Progress())
    assert manager.pro.strengths == [1.0]


def test_pro_runs_do_not_reload_the_big_model(manager):
    image, mask = _scene(600, 600)
    mask[200:260, 200:300] = True
    for _ in range(2):
        pipeline.inpaint(manager, image, mask, pipeline.InpaintSettings(engine="sdxl"), Progress())
    assert sorted(manager.loaded) == ["lama", "sdxl"] and not manager.pro.unloaded


def test_big_models_never_share_memory():
    manager = ModelManager()
    engines = {}
    for name, tier in (("lama", "compact"), ("florence", "standard"), ("sdxl", "heavy")):
        engines[name] = manager.get(name, lambda _, n=name, t=tier: FakeModel(n, tier=t), tier, Progress())
    assert manager.loaded == ["lama", "sdxl"] and engines["florence"].unloaded
    manager.get("flux", lambda _: FakeModel("flux", tier="heavy"), "heavy", Progress())
    assert manager.loaded == ["lama", "flux"] and engines["sdxl"].unloaded
    manager.get("florence", lambda _: FakeModel("florence", tier="standard"), "standard", Progress())
    assert manager.loaded == ["lama", "florence"]


def test_small_images_work(manager):
    image, mask = _scene(40, 50)
    mask[10:20, 10:20] = True
    for engine in ("lama", "sdxl"):
        result = pipeline.inpaint(manager, image, mask, pipeline.InpaintSettings(engine=engine), Progress())
        assert result.shape == image.shape


def test_unusable_masks_are_explained(manager):
    image, mask = _scene(200, 200)
    with pytest.raises(StudioError, match="empty"):
        pipeline.inpaint(manager, image, mask, pipeline.InpaintSettings(), Progress())
    with pytest.raises(StudioError, match="almost the whole image"):
        pipeline.inpaint(manager, image, ~mask, pipeline.InpaintSettings(), Progress())


def test_cancellation_stops_between_tiles(manager):
    image, mask = _scene()
    mask[::100, :] = True
    calls = {"count": 0}

    def cancelled():
        calls["count"] += 1
        return calls["count"] > 4

    with pytest.raises(JobCancelled):
        pipeline.inpaint(manager, image, mask, pipeline.InpaintSettings(), Progress(is_cancelled=cancelled))


def test_batch_mask_placement():
    mask = np.zeros((100, 200), bool)
    mask[80:95, 160:190] = True  # Bottom right, 10 px from the right and 5 px from the bottom
    corner = place_mask(mask, (400, 300), "corner")
    assert masks.bounding_box(corner) == (360, 280, 390, 295)
    scaled = place_mask(mask, (400, 200), "scale")
    assert masks.bounding_box(scaled) == (320, 160, 380, 190)
