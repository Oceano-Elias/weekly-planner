import io

import numpy as np
import pytest
from PIL import Image

from utils import blending, masks


def _mask(height=200, width=300, box=(100, 60, 180, 110)):
    mask = np.zeros((height, width), bool)
    mask[box[1]:box[3], box[0]:box[2]] = True
    return mask


def test_refine_keeps_core_opaque_and_outside_untouched():
    mask = _mask()
    refined = masks.refine(mask, dilation=4, feather=10)
    assert (refined.alpha[masks.dilate(mask, 4)] == 1).all()
    assert (refined.alpha[~refined.fill] == 0).all()
    ramp = refined.alpha[refined.fill & ~masks.dilate(mask, 4)]
    assert 0 <= ramp.min() < 0.3 and 0.7 < ramp.max() <= 1


def test_refine_without_growth_is_identity():
    mask = _mask()
    refined = masks.refine(mask, 0, 0)
    assert np.array_equal(refined.fill, mask)
    assert np.array_equal(refined.alpha, mask.astype(np.float32))


def test_mask_png_round_trip_and_grayscale_masks():
    mask = _mask()
    assert np.array_equal(masks.decode_mask(masks.encode_mask(mask), (300, 200)), mask)
    buffer = io.BytesIO()
    Image.fromarray(mask.astype(np.uint8) * 255).save(buffer, "PNG")
    assert np.array_equal(masks.decode_mask(buffer.getvalue(), (300, 200)), mask)


def test_fully_masked_canvas_export_is_not_read_as_grayscale():
    everything = np.ones((50, 60), bool)
    assert masks.decode_mask(masks.encode_mask(everything), (60, 50)).all()


def test_regions_merge_only_when_context_overlaps():
    mask = np.zeros((1000, 1000), bool)
    mask[10:30, 10:30] = mask[40:60, 40:60] = True
    mask[900:950, 900:950] = True
    regions = sorted(masks.group_regions(mask, 32))
    assert regions == [(0, 0, 92, 92), (868, 868, 982, 982)]


def test_cells_partition_the_box_exactly():
    hits = np.zeros((900, 1300), int)
    for x0, y0, x1, y1 in masks.split_cells((13, 7, 1290, 880), 400):
        assert x1 - x0 <= 400 and y1 - y0 <= 400
        hits[y0:y1, x0:x1] += 1
    assert (hits[7:880, 13:1290] == 1).all() and hits.sum() == 873 * 1277


@pytest.mark.parametrize("box", [(0, 0, 10, 10), (290, 190, 300, 200), (140, 90, 150, 100)])
def test_expand_box_stays_inside_and_contains_the_original(box):
    x0, y0, x1, y1 = masks.expand_box(box, 128, 400, (300, 200))
    assert x0 >= 0 and y0 >= 0 and x1 <= 300 and y1 <= 200
    assert x0 <= box[0] and y0 <= box[1] and x1 >= box[2] and y1 >= box[3]
    assert x1 - x0 == 128 and y1 - y0 == 200


def test_composite_leaves_unmasked_pixels_bit_identical():
    rng = np.random.default_rng(0)
    original = rng.integers(0, 256, (200, 300, 3), np.uint8)
    refined = masks.refine(_mask(), 4, 8)
    result = blending.composite(original, 255 - original, refined.alpha)
    assert np.array_equal(result[~refined.fill], original[~refined.fill])
    assert np.array_equal(result[_mask()], (255 - original)[_mask()])


def _gradient_and_shifted(shift):
    gradient = np.linspace(40, 200, 300, dtype=np.float32)[None, :, None].repeat(200, 0).repeat(3, 2)
    return gradient.round().astype(np.uint8), (gradient + shift).round().astype(np.uint8)


def test_poisson_removes_an_offset_that_varies_along_the_mask():
    original, _ = _gradient_and_shifted(0)
    drift = np.linspace(10, 40, 200, dtype=np.float32)[:, None, None]
    generated = (original + drift).round().astype(np.uint8)
    fill = _mask()
    result = blending.poisson(generated, original, fill)
    assert np.array_equal(result[~fill], original[~fill])
    # Also fails if the clone lands displaced, because the gradient would no longer line up.
    assert np.abs(result[fill].astype(int) - original[fill]).max() <= 3


@pytest.mark.parametrize("box", [(0, 0, 80, 60), (220, 150, 300, 200), (0, 90, 300, 120)])
def test_colour_correction_works_at_image_borders(box):
    original, generated = _gradient_and_shifted(30)
    fill = _mask(box=box)
    result = blending.poisson(blending.match_ring_color(generated, original, fill), original, fill)
    assert np.array_equal(result[~fill], original[~fill])
    assert np.abs(result[fill].astype(int) - original[fill]).max() <= 3


def test_ring_match_removes_a_global_shift():
    original = np.full((200, 300, 3), 100, np.uint8)
    corrected = blending.match_ring_color(original + 20, original, _mask())
    assert np.array_equal(corrected, original)


def test_stroke_mask_prefers_the_overlay_over_texture():
    rng = np.random.default_rng(1)
    image = rng.integers(90, 110, (80, 200, 3), np.uint8)
    truth = np.zeros((80, 200), bool)
    truth[30:36, 20:180] = truth[45:51, 20:180] = True
    image[truth] = 200
    found = masks.stroke_mask(image, (0, 0, 200, 80), np.ones((80, 200), bool))
    assert found is not None
    assert found[truth].all() and found.mean() < 0.35
