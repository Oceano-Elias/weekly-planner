import cv2
import numpy as np
import pytest

from engine import pipeline, unblend
from engine.pipeline import InpaintSettings, clean
from engine.progress import Progress

WIDTH, HEIGHT = 900, 620


def _photo() -> np.ndarray:
    """Texture at every scale plus a few hard edges, which is what makes real photos difficult."""
    rng = np.random.default_rng(3)
    image = np.full((HEIGHT, WIDTH, 3), 120.0)
    for size, strength in ((8, 45), (40, 25), (160, 12), (450, 6)):
        noise = rng.normal(0, strength, (size * HEIGHT // WIDTH + 1, size, 3)).astype(np.float32)
        image += cv2.resize(noise, (WIDTH, HEIGHT), interpolation=cv2.INTER_CUBIC)
    cv2.circle(image, (300, 330), 130, (60, 90, 170), -1)
    cv2.rectangle(image, (560, 120), (760, 480), (190, 120, 70), -1)
    image += rng.normal(0, 3, image.shape)
    return np.clip(image, 0, 255).round().astype(np.uint8)


def _stamp(stagger: int = 0) -> np.ndarray:
    side = 1400
    canvas = np.zeros((side, side), np.uint8)
    for row, y in enumerate(range(60, side, 120)):
        for x in range(-300 + (stagger if row % 2 else 0), side, 300):
            cv2.putText(canvas, "SAMPLE", (x, y), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 9, cv2.LINE_AA)
    turn = cv2.getRotationMatrix2D((side / 2, side / 2), 28, 1)
    canvas = cv2.warpAffine(canvas, turn, (side, side), flags=cv2.INTER_LINEAR)
    top, left = (side - HEIGHT) // 2, (side - WIDTH) // 2
    return canvas[top:top + HEIGHT, left:left + WIDTH].astype(np.float32) / 255


def _blend(photo: np.ndarray, stamp: np.ndarray, opacity: float, color: tuple[int, int, int]) -> np.ndarray:
    m = opacity * stamp[..., None]
    return np.clip(photo * (1 - m) + m * np.array(color), 0, 255).round().astype(np.uint8)


def _bands(stamp: np.ndarray) -> np.ndarray:
    return cv2.dilate((stamp > 0.3).astype(np.uint8), np.ones((31, 31))) > 0


def _error(a: np.ndarray, b: np.ndarray, where: np.ndarray) -> float:
    return float(np.abs(a[where].astype(float) - b[where]).mean())


@pytest.mark.parametrize(
    ("opacity", "color", "stagger"),
    [(0.35, (240, 230, 220), 0), (0.4, (0, 0, 0), 0), (0.35, (240, 230, 220), 120)],
    ids=["light", "dark", "staggered rows"],
)
def test_recovers_the_photo(opacity, color, stagger):
    photo, stamp = _photo(), _stamp(stagger)
    marked = _blend(photo, stamp, opacity, color)
    overlay = unblend.find_overlay(marked, _bands(stamp), Progress())
    assert overlay is not None
    assert overlay.opacity == pytest.approx(opacity, abs=0.04)
    result = unblend.remove_overlay(marked, overlay)
    letters = stamp > 0.02
    assert _error(result, photo, letters) < 0.15 * _error(marked, photo, letters)
    # Nothing outside the letters may change noticeably.
    assert _error(result, photo, ~cv2.dilate(letters.astype(np.uint8), np.ones((7, 7))).astype(bool)) < 0.5


def test_words_the_mask_missed_are_removed_too():
    photo, stamp = _photo(), _stamp()
    marked = _blend(photo, stamp, 0.35, (240, 230, 220))
    region = _bands(stamp)
    region[:, 620:] = False
    result = unblend.remove_overlay(marked, unblend.find_overlay(marked, region, Progress()))
    missed = stamp > 0.02
    missed[:, :660] = False
    assert _error(result, photo, missed) < 0.2 * _error(marked, photo, missed)


@pytest.mark.parametrize("case", ["no overlay", "opaque", "single mark"])
def test_declines_what_cannot_be_recovered(case):
    photo, stamp = _photo(), _stamp()
    region = _bands(stamp)
    if case == "opaque":
        photo = _blend(photo, stamp, 0.98, (240, 230, 220))
    elif case == "single mark":
        region = np.zeros_like(region)
        region[520:600, 640:880] = True
        photo = _blend(photo, stamp * region, 0.5, (255, 255, 255))
    assert unblend.find_overlay(photo, region, Progress()) is None


def test_auto_recovers_or_repaints(monkeypatch):
    calls = []

    def repaint(_manager, image, _mask, settings, _progress):
        calls.append(settings.engine)
        return image

    monkeypatch.setattr(pipeline, "inpaint", repaint)
    photo, stamp = _photo(), _stamp()
    marked = _blend(photo, stamp, 0.35, (240, 230, 220))
    assert clean(None, marked, _bands(stamp), InpaintSettings(), Progress())[1] == "recovered"
    assert calls == []
    assert clean(None, photo, _bands(stamp), InpaintSettings(), Progress())[1] == "repainted"
    assert clean(None, marked, _bands(stamp), InpaintSettings(engine="lama"), Progress())[1] == "repainted"
    assert calls == ["auto", "lama"]
