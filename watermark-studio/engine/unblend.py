"""Recover the photo under a repeated see-through overlay instead of repainting it.

A tiled watermark is one stamp blended with one colour and one opacity:

    seen = photo * (1 - m * opacity) + m * offset        (per channel, m = stamp matte, 0..1)

Everything except the photo repeats, so it can be measured: the spacing comes from the
autocorrelation of the image gradients, the stamp from the gradients all copies agree on, and
opacity and offset from comparing pixels on either side of every letter edge. Inverting the
formula then returns the real pixels. No neural network is involved, so nothing is invented.

``offset`` is deliberately independent of ``opacity``: that also covers overlays which simply
brighten or darken the photo.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .progress import Progress

# The stamp's shape is solved at this size; its edges are then refined at full resolution.
SHAPE_SIZE = 1000
DETAIL_SIZE = 2400
# Correlation peaks weaker than this many standard deviations are treated as chance.
MIN_PEAK = 6.0
MIN_SPACING = 40
# Below this share there is too little photo left under the overlay to amplify.
MIN_KEEP = 0.15
# A real overlay explains most of the steps at its own edges; a chance pattern does not.
MIN_EXPLAINED = 0.6


@dataclass(frozen=True)
class Overlay:
    matte: np.ndarray  # float32 0..1, image size
    keep: float  # Share of the photo that shines through: 1 - opacity
    offset: np.ndarray  # What the overlay adds, per channel
    copies: int

    @property
    def opacity(self) -> float:
        return 1.0 - self.keep


# --------------------------------------------------------------------------- helpers


def _disc(radius: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))


def _grow(mask: np.ndarray, radius: int) -> np.ndarray:
    return cv2.dilate(mask.astype(np.uint8), _disc(radius)) > 0


def _shrink(mask: np.ndarray, radius: int) -> np.ndarray:
    return cv2.erode(mask.astype(np.uint8), _disc(radius)) > 0


def _blur(image: np.ndarray, sigma: float) -> np.ndarray:
    return cv2.GaussianBlur(image, (0, 0), sigma)


def _masked_mean(image: np.ndarray, weight: np.ndarray, sigma: float) -> tuple[np.ndarray, np.ndarray]:
    share = _blur(weight, sigma)
    return _blur(image * weight[..., None], sigma) / np.maximum(share, 1e-4)[..., None], share


def _gradients(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    gx, gy = np.zeros_like(image), np.zeros_like(image)
    gx[:, :-1] = np.diff(image, axis=1)
    gy[:-1] = np.diff(image, axis=0)
    return gx, gy


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Median along axis 0."""
    order = np.argsort(values, axis=0)
    cumulative = np.cumsum(np.take_along_axis(weights, order, 0), axis=0)
    index = (cumulative >= 0.5 * cumulative[-1:]).argmax(axis=0)[None]
    return np.take_along_axis(np.take_along_axis(values, order, 0), index, 0)[0]


# --------------------------------------------------------------------------- repetition


@dataclass(frozen=True)
class _Symmetry:
    basis: np.ndarray  # 2x2, columns are the repeat vectors
    # Offsets under which only some copies match: staggered rows with uneven spacing.
    partial: list[np.ndarray]


def _off_lattice(basis: np.ndarray, vector: np.ndarray) -> np.ndarray:
    steps = np.linalg.solve(basis, vector)
    return basis @ (steps - np.round(steps))


def _reduce(basis: np.ndarray) -> np.ndarray:
    a, b = basis[:, 0].copy(), basis[:, 1].copy()
    while True:
        if a @ a > b @ b:
            a, b = b, a
        steps = round(float(a @ b) / float(a @ a))
        if steps == 0:
            return np.stack([a, b], axis=1)
        b = b - steps * a


def _edge_signal(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Gradients with their magnitude evened out, so photo edges do not drown out faint letters."""
    gray = image.mean(axis=2)
    gx = cv2.Scharr(gray, cv2.CV_32F, 1, 0) / 32
    gy = cv2.Scharr(gray, cv2.CV_32F, 0, 1) / 32
    magnitude = np.hypot(gx, gy)
    scale = magnitude + np.median(magnitude) + 2
    return gx / scale, gy / scale


def find_symmetry(gx: np.ndarray, gy: np.ndarray, region: np.ndarray) -> _Symmetry | None:
    """Find how the edges repeat, or None when nothing inside ``region`` does."""
    height, width = region.shape
    weight = region.astype(np.float32)
    shape = cv2.getOptimalDFTSize(2 * height), cv2.getOptimalDFTSize(2 * width)

    def autocorrelation(field: np.ndarray) -> np.ndarray:
        spectrum = np.fft.rfft2(field, shape)
        return np.fft.fftshift(np.fft.irfft2(spectrum * np.conj(spectrum), shape))

    energy = autocorrelation(gx * weight) + autocorrelation(gy * weight)
    overlap = autocorrelation(weight) / max(float(weight.sum()), 1.0)
    cy, cx = shape[0] // 2, shape[1] // 2
    usable = overlap > 0.1
    raw = energy / energy[cy, cx] / np.maximum(overlap, 1e-3)
    raw = (raw - _blur(raw, 6)).astype(np.float32)
    strength = raw * np.sqrt(np.clip(overlap, 0, 1)) * usable
    strength /= max(float(strength[usable].std()), 1e-9)

    search = strength.copy()
    search[:cy] = 0  # The other half is a mirror image.
    search[cy, :cx] = 0
    cv2.circle(search, (cx, cy), MIN_SPACING, 0, -1)
    peaks: list[tuple[np.ndarray, float]] = []
    for _ in range(14):
        y, x = np.unravel_index(search.argmax(), search.shape)
        value = float(search[y, x])
        if value < MIN_PEAK or not (0 < y < shape[0] - 1 and 0 < x < shape[1] - 1):
            break
        p = strength[y - 1:y + 2, x - 1:x + 2]
        dx = 0.5 * (p[1, 2] - p[1, 0]) / (2 * p[1, 1] - p[1, 0] - p[1, 2] + 1e-9)
        dy = 0.5 * (p[2, 1] - p[0, 1]) / (2 * p[1, 1] - p[2, 1] - p[0, 1] + 1e-9)
        peaks.append((np.array([x - cx + np.clip(dx, -0.5, 0.5), y - cy + np.clip(dy, -0.5, 0.5)]), value))
        cv2.circle(search, (int(x), int(y)), 8, 0, -1)
    if not peaks:
        return None

    # A true repeat vector implies more repeats: its multiples and sums must show peaks as well.
    # An offset that matches only every other row fails that check.
    nearby = cv2.dilate(strength.astype(np.float32), np.ones((5, 5)))
    share = np.sqrt(np.clip(overlap, 1e-3, 1))

    def at(vector: np.ndarray) -> tuple[float, float] | None:
        x, y = round(float(vector[0])) + cx, round(float(vector[1])) + cy
        if not (0 <= x < shape[1] and 0 <= y < shape[0]) or not usable[y, x]:
            return None
        return float(nearby[y, x]), float(share[y, x])

    def support(vectors: list[np.ndarray]) -> float:
        total = 0.0
        seconds = range(-9, 10) if len(vectors) == 2 else (0,)
        for i in range(-9, 10):
            for j in seconds:
                point = i * vectors[0] + (j * vectors[1] if j else 0)
                if point[1] < -0.5 or (abs(point[1]) <= 0.5 and point[0] <= 0) or np.hypot(*point) < 20:
                    continue
                found = at(point)
                if found:
                    total += found[0] - 0.35 * reference * found[1]
        return total

    reference = max(value / seen[1] for vector, value in peaks if (seen := at(vector)))
    candidates = [[a] for a, _ in peaks]
    for i, (a, _) in enumerate(peaks):
        for b, _ in peaks[i + 1:]:
            if abs(a[0] * b[1] - a[1] * b[0]) > 0.25 * np.hypot(*a) * np.hypot(*b):
                candidates.append([a, b])
    vectors = max(candidates, key=support)

    if len(vectors) == 1:
        # Repeats along one line only: put the second period outside the image.
        a = vectors[0]
        normal = np.array([-a[1], a[0]]) / np.hypot(*a)
        basis = np.stack([a, normal * (abs(normal[0]) * width + abs(normal[1]) * height + 40)], axis=1)
    else:
        basis = np.stack(vectors, axis=1)
        points = np.stack([vector for vector, _ in peaks], axis=1)
        steps = np.linalg.solve(basis, points)
        fits = np.abs(basis @ (steps - np.round(steps))).max(axis=0) < 3
        whole = np.round(steps[:, fits])
        if fits.sum() > 2 and np.linalg.matrix_rank(whole) == 2:
            basis = np.linalg.lstsq(whole.T, points[:, fits].T, rcond=None)[0].T
    basis = _reduce(basis)

    partial: list[np.ndarray] = []
    for vector, value in peaks:
        rest = _off_lattice(basis, vector)
        seen = at(vector)
        if np.abs(rest).max() <= 4 or seen is None or len(partial) == 2:
            continue
        # Weak peaks, or offsets as short as a letter, only mean that some letters look alike.
        if value / seen[1] < 0.39 * reference or np.hypot(*rest) < 0.3 * np.hypot(*basis[:, 0]):
            continue
        known = any(np.abs(_off_lattice(basis, rest - sign * p)).max() <= 4 for p in partial for sign in (1, -1))
        if not known:
            partial.append(vector)
    return _Symmetry(basis, partial)


class _Cell:
    """One period of the pattern, and the mapping between it and the image."""

    def __init__(self, basis: np.ndarray, region: np.ndarray, pad: int = 8) -> None:
        self.basis, self.shape = basis, region.shape
        self.inverse = np.linalg.inv(basis)
        height, width = region.shape
        corners = np.array([[0, 0], basis[:, 0], basis[:, 1], basis.sum(axis=1)])
        self.origin = np.floor(corners.min(axis=0)) - pad
        size = np.ceil(corners.max(axis=0)) + pad - self.origin
        # A one-dimensional pattern has a huge second period, almost all of it outside the image.
        self.width, self.height = int(size[0]), int(size[1])
        reach = 2 + int(2 * np.hypot(height, width) / max(np.sqrt(abs(np.linalg.det(basis))) / 2, 1))
        reach = min(reach, 60)
        grid = np.array([(i, j) for i in range(-reach, reach + 1) for j in range(-reach, reach + 1)], float)
        self.shifts = grid @ basis.T
        ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
        self.image_map = self.wrap(xs, ys)
        ys, xs = np.mgrid[0:self.height, 0:self.width].astype(np.float32)
        self.cell_grid = xs + np.float32(self.origin[0]), ys + np.float32(self.origin[1])
        self.cell_map = self.wrap(*self.cell_grid)

    def wrap(self, xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Where in the cell the given image positions repeat."""
        (a, b), (c, d) = self.inverse
        u, v = a * xs + b * ys, c * xs + d * ys
        u, v = u - np.floor(u), v - np.floor(v)
        (a, b), (c, d) = self.basis
        return (a * u + b * v - self.origin[0]).astype(np.float32), (c * u + d * v - self.origin[1]).astype(np.float32)

    def to_image(self, cell: np.ndarray) -> np.ndarray:
        return cv2.remap(cell, *self.image_map, cv2.INTER_LINEAR)

    def periodic(self, cell: np.ndarray) -> np.ndarray:
        """Overwrite the padding and the redundant corners with their repeats."""
        return cv2.remap(cell, *self.cell_map, cv2.INTER_LINEAR)

    def visible(self, offset: np.ndarray | None = None) -> np.ndarray:
        """Positions of all copies of the cell that touch the image, optionally shifted by ``offset``."""
        at = self.shifts + self.origin + (0 if offset is None else offset)
        height, width = self.shape
        inside = (at[:, 0] < width) & (at[:, 1] < height) & (at[:, 0] + self.width > 0) & (at[:, 1] + self.height > 0)
        return at[inside]


class _Sampler:
    """Reads all copies of selected cell pixels. Skipping the empty rest keeps this fast."""

    def __init__(self, cell: _Cell, active: np.ndarray) -> None:
        self.cell, self.active = cell, active
        ys, xs = np.nonzero(active)
        self.count = len(xs)
        columns = 2048  # cv2.remap limits each side to 32767.
        padded = -(-self.count // columns) * columns
        self.xs = np.pad(xs, (0, padded - self.count)).reshape(-1, columns).astype(np.float32)
        self.ys = np.pad(ys, (0, padded - self.count)).reshape(-1, columns).astype(np.float32)

    def read(self, planes: np.ndarray, positions: np.ndarray) -> np.ndarray:
        """(copies, pixels, channels); 0 outside the image."""
        return np.stack([
            cv2.remap(
                planes, self.xs + np.float32(x), self.ys + np.float32(y), cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0),
            ).reshape(-1, planes.shape[2])[:self.count]
            for x, y in positions
        ])

    def fill(self, values: np.ndarray, empty: float = 0.0) -> np.ndarray:
        plane = np.full(self.active.shape, empty, np.float32)
        plane[self.active] = values
        return plane


# --------------------------------------------------------------------------- stamp shape


def _agreement(
    sampler: _Sampler, partial: list[np.ndarray], gx: np.ndarray, gy: np.ndarray, trust: np.ndarray, floor: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The gradients that the copies agree on, and how certain each one is.

    A letter edge appears in every copy; photo edges appear in one. With staggered rows, the
    copies in the other rows are found at +offset for some words and at -offset for others,
    so each neighbourhood takes whichever option agrees best.
    """
    planes = np.dstack([gx, gy, trust]).astype(np.float32)
    base = sampler.cell.visible()
    options = [base]
    for offset in partial:
        options += [np.concatenate([base, sampler.cell.visible(sign * offset)]) for sign in (1, -1)]

    best: list[np.ndarray] | None = None
    for positions in options:
        samples = sampler.read(planes, positions)
        x, y, weight = samples[..., 0], samples[..., 1], samples[..., 2]
        mx, my = _weighted_median(x, weight), _weighted_median(y, weight)
        miss = np.hypot(x - mx, y - my)
        spread = _weighted_median(miss, weight)
        explained = (weight * (np.hypot(x, y) - miss)).sum(axis=0) / np.maximum(weight.sum(axis=0), 1e-9)
        copies = weight.sum(axis=0) ** 2 / np.maximum((weight**2).sum(axis=0), 1e-12)
        size = _blur(sampler.fill(np.hypot(mx, my)), 0.8)
        error = _blur(sampler.fill(1.5 * spread / np.sqrt(np.maximum(copies, 1))), 0.8) + floor
        seen = sampler.fill(copies) > 1.3
        certain = np.clip(1 - (1.6 * error / np.maximum(size, 1e-6)) ** 2, 0, 1) * seen
        gain = _blur(np.maximum(sampler.fill(explained), 0) * seen, 16)
        if positions is base and partial:
            # Fewer copies agree more easily, also on photo edges that happen to line up.
            gain *= 0.4
        # A pixel that might or might not hold an edge must not count as proof that there is none.
        clear = 1 - np.clip(size / (1.6 * error), 0, 1)
        weight_ = (0.03 + 0.97 * np.maximum(certain, clear)) / error
        fields = [sampler.fill(mx) * certain, sampler.fill(my) * certain, weight_, gain]
        if best is None:
            best = fields
        else:
            better = fields[3] > best[3] * 1.05
            best = [np.where(better, new, old) for new, old in zip(fields, best, strict=True)]
    return tuple(plane.astype(np.float32) for plane in best[:3])


def _integrate(
    gx: np.ndarray,
    gy: np.ndarray,
    certainty: np.ndarray,
    allowed: np.ndarray,
    start: np.ndarray,
    top: float = 1.0,
    steps: int = 300,
) -> np.ndarray:
    """The matte (0..``top``, zero outside ``allowed``) whose gradients fit best.

    Least absolute differences with a primal-dual solver: unlike a least-squares fit, a few
    wrong gradients stay local instead of tilting whole letters.
    """
    rows, columns = np.flatnonzero(allowed.any(axis=1)), np.flatnonzero(allowed.any(axis=0))
    box = np.s_[max(rows[0] - 1, 0):rows[-1] + 2, max(columns[0] - 1, 0):columns[-1] + 2]
    result = np.zeros_like(start)
    gx, gy, certainty, allowed = gx[box], gy[box], certainty[box], allowed[box]
    matte = start[box] * allowed
    ahead = matte.copy()
    px, py = np.zeros_like(matte), np.zeros_like(matte)
    dx, dy = np.zeros_like(matte), np.zeros_like(matte)
    rate = 0.35
    for _ in range(steps):
        dx[:, :-1] = ahead[:, 1:] - ahead[:, :-1]
        dy[:-1] = ahead[1:] - ahead[:-1]
        px += rate * (dx - gx)
        py += rate * (dy - gy)
        norm = np.maximum(1, cv2.magnitude(px, py) / certainty)
        px /= norm
        py /= norm
        px[:, -1] = 0
        py[-1] = 0
        divergence = px + py
        divergence[:, 1:] -= px[:, :-1]
        divergence[1:] -= py[:-1]
        previous = matte
        matte = np.clip(matte + rate * (divergence - 0.0005), 0, top) * allowed
        ahead = 2 * matte - previous
    result[box] = matte
    return result


# --------------------------------------------------------------------------- opacity and colour


def _fit_blend(image: np.ndarray, inside: np.ndarray, outside: np.ndarray) -> tuple[float, np.ndarray, float] | None:
    """Fit ``inside = keep * outside + offset`` across all letter edges. Also returns the misfit."""
    a, share_a = _masked_mean(image, inside.astype(np.float32), 2.5)
    b, share_b = _masked_mean(image, outside.astype(np.float32), 2.5)
    edge = (share_a > 0.12) & (share_b > 0.12)
    y, x = a[edge], b[edge]
    if len(x) < 200:
        return None
    if len(x) > 100_000:
        x, y = x[::len(x) // 100_000 + 1], y[::len(y) // 100_000 + 1]

    # Coarse search first, because the fit below would lock onto whichever line is nearest.
    few_x, few_y = x[::max(1, len(x) // 6000)], y[::max(1, len(x) // 6000)]
    best = (np.inf, 1.0, np.zeros(3))
    for keep in np.arange(0.1, 1.0, 0.03):
        offset = np.median(few_y - keep * few_x, axis=0)
        for _ in range(3):
            miss = np.linalg.norm(few_y - offset - keep * few_x, axis=1)
            weight = 1 / (1 + (miss / (np.median(miss) + 0.5)) ** 2) ** 2
            offset = (weight[:, None] * (few_y - keep * few_x)).sum(axis=0) / weight.sum()
        miss = float(np.median(np.linalg.norm(few_y - offset - keep * few_x, axis=1))) / np.sqrt(keep)
        if miss < best[0]:
            best = (miss, float(keep), offset)

    miss, keep, offset = best
    residual = np.linalg.norm((y - offset) / keep - x, axis=1)
    scale = 1.2 * miss + 1
    for _ in range(30):
        weight = 1 / (1 + (residual / scale) ** 2) ** 2
        total = weight.sum()
        mean_x, mean_y = (weight[:, None] * x).sum(axis=0) / total, (weight[:, None] * y).sum(axis=0) / total
        spread_x = (weight[:, None] * (x - mean_x) ** 2).sum()
        spread_y = (weight[:, None] * (y - mean_y) ** 2).sum()
        # Both sides are equally noisy photo pixels, so the slope is the ratio of their spreads.
        # Ordinary regression would underestimate it.
        keep = float(np.sqrt(spread_y / max(spread_x, 1e-6)))
        offset = mean_y - keep * mean_x
        residual = np.linalg.norm((y - offset) / max(keep, 0.05) - x, axis=1)
        scale = float(np.median(residual)) + 1
    return keep, offset, float(np.median(residual))


def _invert(image: np.ndarray, matte: np.ndarray, keep: float, offset: np.ndarray) -> np.ndarray:
    m = matte[..., None]
    return (image - offset.astype(np.float32) * m) / (1 - (1 - keep) * m)


def _sides(matte: np.ndarray, gap: int) -> tuple[np.ndarray, np.ndarray]:
    return _shrink(matte > 0.6, 1), ~_grow(matte > 0.3, gap)


def _overlay_gradients(
    image: np.ndarray, matte: np.ndarray, keep: float, offset: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Image gradients in units of the matte itself, and how far to trust them.

    In these units every copy shows the same letter edge at the same height, whatever the photo
    below looks like, and photo edges of another colour or strength mostly cancel out.
    """
    guess = _invert(image, (matte > 0.5).astype(np.float32), max(keep, 0.05), offset)
    contrast = offset.astype(np.float32) - (1 - keep) * _blur(guess, 2)
    power = np.maximum((contrast**2).sum(axis=2), 25)
    gx, gy = _gradients(image)
    ex, ey = (gx * contrast).sum(axis=2) / power, (gy * contrast).sum(axis=2) / power
    noise = _blur(np.minimum(np.hypot(ex, ey), 1).astype(np.float32), 6)
    return ex, ey, 1 / (0.08 + noise)


class _Shape:
    """Solves for the matte of one period of the pattern."""

    def __init__(self, image: np.ndarray, region: np.ndarray, symmetry: _Symmetry) -> None:
        self.image, self.partial = image, symmetry.partial
        self.cell = cell = _Cell(symmetry.basis, region)
        # Words the detector missed are covered by their repeats.
        everything = _Sampler(cell, np.ones((cell.height, cell.width), bool))
        planes = np.dstack([region.astype(np.float32), np.ones(region.shape, np.float32)])
        votes = everything.read(planes, cell.visible()).sum(axis=0)
        share = everything.fill(votes[:, 0] / np.maximum(votes[:, 1], 1))
        voted = share > 0.3
        allowed = voted.copy()
        for partner in self._partners(share):
            allowed |= partner > 0.3
        # Places where only a word in another row suggests that there should be one.
        self.guessed = allowed & ~_grow(voted, 2)
        self.sampler = _Sampler(cell, _grow(allowed, 2))
        self.allowed = allowed.astype(np.float32)

    def _partners(self, plane: np.ndarray) -> list[np.ndarray]:
        """The plane as seen from the matching words in other rows."""
        xs, ys = self.cell.cell_grid
        return [
            cv2.remap(plane, *self.cell.wrap(xs + sign * offset[0], ys + sign * offset[1]), cv2.INTER_LINEAR)
            for offset in np.float32(self.partial)
            for sign in (1, -1)
        ]

    def _confirm(self, matte: np.ndarray) -> np.ndarray:
        """Drop guessed words that do not look like the word they were guessed from."""
        if not self.guessed.any():
            return matte
        energy = _blur(matte**2, 12)
        alike = np.zeros_like(matte)
        for partner in self._partners(np.where(self.guessed, 0, matte).astype(np.float32)):
            norm = np.sqrt(energy * _blur(partner**2, 12)) + 1e-3
            alike = np.maximum(alike, _blur(matte * partner, 12) / norm)
        return np.where(self.guessed & (alike < 0.8), 0, matte).astype(np.float32)

    def first(self) -> list[np.ndarray]:
        """Mattes from raw brightness steps, before opacity and colour are known. Likeliest first."""
        gx, gy = _gradients(self.image)
        texture = _blur(np.minimum(np.sqrt((gx**2 + gy**2).sum(axis=2)), 40), 6)
        ax, ay, certainty = _agreement(
            self.sampler, self.partial, gx.mean(axis=2), gy.mean(axis=2), 1 / (4 + texture), 0.4
        )
        # The height of the brightness step at letter edges is unknown, but its order of
        # magnitude is all the integration needs.
        strength = cv2.magnitude(ax, ay)
        if strength.max() <= 0:
            return []
        step = max(2.2 * float(np.percentile(strength[strength > 0], 90)), 4.0)
        weight = np.clip(certainty * step * 0.08, 0.05, 1)
        # Brighter or darker than the photo? Only the right sign can be integrated from zero
        # outside the region without going negative, so the wrong one leaves a larger misfit.
        attempts = []
        for sign in (1, -1):
            sx, sy = sign * ax / step, sign * ay / step
            attempt = _integrate(sx, sy, weight, self.allowed, np.zeros_like(self.allowed), top=4.0)
            mx, my = _gradients(attempt)
            attempts.append((float((weight * cv2.magnitude(mx - sx, my - sy)).sum()), attempt))
        # The true height is unknown, so split letters from gaps where the values themselves do.
        mattes = []
        for _, matte in sorted(attempts, key=lambda item: item[0]):
            top = max(float(matte.max()), 1e-6)
            levels = np.clip(matte[self.allowed > 0] / top * 255, 0, 255).astype(np.uint8)
            split, _ = cv2.threshold(levels[None], 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
            mattes.append(self.cell.periodic((matte > split / 255 * top).astype(np.float32)))
        return mattes

    def improve(self, ex: np.ndarray, ey: np.ndarray, trust: np.ndarray, start: np.ndarray | None) -> np.ndarray:
        ax, ay, certainty = _agreement(self.sampler, self.partial, ex, ey, trust, 0.01)
        begin = np.zeros_like(self.allowed) if start is None else (start > 0.5).astype(np.float32)
        matte = _integrate(ax, ay, np.clip(certainty * 0.08, 0.05, 1), self.allowed, begin)
        return self.cell.periodic(self._confirm(self.cell.periodic(matte)))


def _same_pattern(a: _Symmetry, b: _Symmetry) -> bool:
    return (
        len(a.partial) == len(b.partial)
        and max(np.abs(_off_lattice(a.basis, v)).max() for v in b.basis.T) < 2
        and max(np.abs(_off_lattice(b.basis, v)).max() for v in a.basis.T) < 2
    )


# --------------------------------------------------------------------------- edges


def _refine_edges(
    image: np.ndarray, cell: _Cell, partial: list[np.ndarray], shape: np.ndarray, keep: float, offset: np.ndarray
) -> np.ndarray:
    """Measure how far each half-covered edge pixel is covered, averaged over all copies.

    The photo below an edge is interpolated from the pixels on both sides of it that are already
    known, which turns the blend formula into one equation for the matte.
    """
    solid = shape > 0.5
    band = _grow(solid, 2) & ~_shrink(solid, 2)
    band = cell.periodic(band.astype(np.float32)) > 0
    if not band.any():
        return shape
    sampler = _Sampler(cell, band)
    base = cell.visible()
    options = [base]
    for vector in partial:
        options += [np.concatenate([base, cell.visible(sign * vector)]) for sign in (1, -1)]

    full = cell.to_image(solid.astype(np.float32)) > 0.5
    inside, outside = _shrink(full, 2), ~_grow(full, 2)
    known = (inside | outside).astype(np.float32)
    clean = np.where(inside[..., None], (image - offset.astype(np.float32)) / keep, image)
    photo, share = _masked_mean(clean, known, 1.2)
    contrast = offset.astype(np.float32) - (1 - keep) * photo
    power = (contrast**2).sum(axis=2)
    measured = ((image - photo) * contrast).sum(axis=2) / np.maximum(power, 25)
    rough = _blur(np.linalg.norm(clean - photo, axis=2) * known, 3) / np.maximum(_blur(known, 3), 1e-3)
    # Expected error of one measurement, in matte units.
    trust = (share > 0.02) / ((2 + rough) / np.sqrt(np.maximum(power, 25)) + 0.02)
    planes = np.dstack([np.clip(measured, -1, 2), trust]).astype(np.float32)

    prior = shape[band]
    best: tuple[np.ndarray, np.ndarray] | None = None
    for positions in options:
        samples = sampler.read(planes, positions)
        value, weight = samples[..., 0], samples[..., 1] ** 2
        near = weight / (1 + ((value - prior) / 0.25) ** 2) ** 2
        # The integrated shape counts as one more measurement, good to about 0.12.
        total = near.sum(axis=0) + 70
        mean = ((near * value).sum(axis=0) + 70 * prior) / total
        error = _blur(sampler.fill(((near * np.abs(value - mean)).sum(axis=0) + 10) / total), 10)
        plane = sampler.fill(mean)
        if best is None:
            best = plane, error
        else:
            better = error < best[1] * 0.95
            best = np.where(better, plane, best[0]), np.where(better, error, best[1])
    matte = cell.periodic(np.where(band, np.clip(best[0], 0, 1), solid).astype(np.float32))
    # Measurements scatter around fully covered and fully clear, so snap those two.
    return np.clip((matte - 0.04) / 0.92, 0, 1)


def _verify(image: np.ndarray, matte: np.ndarray, keep: float, offset: np.ndarray) -> tuple[np.ndarray, float]:
    """Clear the matte wherever this copy's edges do not look like the overlay's.

    Undoing a blend that never happened would add a mark instead of removing one. Also returns
    how much of the brightness steps along all edges the overlay explains (1 = all of them).
    """
    solid = matte > 0.5
    around, near_out = _masked_mean(image, (~_grow(solid, 2)).astype(np.float32), 2)
    within, near_in = _masked_mean(image, _shrink(solid, 1).astype(np.float32), 2)
    edge = (near_out > 0.1) & (near_in > 0.1)
    contrast = offset.astype(np.float32) - (1 - keep) * around
    # Least squares over a neighbourhood: 1 = exactly the expected step, 0 = no such step.
    expected = _blur((contrast**2).sum(axis=2) * edge, 13)
    measured = _blur(((within - around) * contrast).sum(axis=2) * edge, 13)
    harm = (measured < 0.38 * expected) & (expected > 1e-3)
    step = within - around
    unexplained = ((step - contrast) ** 2).sum(axis=2)[edge & ~harm].sum()
    total = (step**2).sum(axis=2)[edge].sum()
    kept = (contrast**2).sum(axis=2)[edge & ~harm].sum() / max(float((contrast**2).sum(axis=2)[edge].sum()), 1e-6)
    explained = float(kept) * (1 - float(unexplained) / max(float(total), 1e-6))
    return np.where(harm, 0, matte).astype(np.float32), explained


# --------------------------------------------------------------------------- public


def find_overlay(image: np.ndarray, region: np.ndarray, progress: Progress) -> Overlay | None:
    """Measure the repeated overlay inside ``region``, or None when there is no such overlay."""
    height, width = region.shape
    scale = min(1.0, SHAPE_SIZE / max(height, width))
    size = round(width * scale), round(height * scale)
    small = cv2.resize(image, size, interpolation=cv2.INTER_AREA) if scale < 1 else image
    small = small.astype(np.float32)
    small_region = cv2.resize(region.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0
    # Masks that hug the letters hide the surroundings every measurement compares against.
    if _shrink(small_region, 6).sum() < 0.4 * small_region.sum():
        small_region = _grow(small_region, 8)

    progress.update(0.02, "Measuring how the watermark repeats")
    symmetry = find_symmetry(*_edge_signal(small), small_region)
    if symmetry is None:
        return None
    progress.update(0.1, "Reading the watermark's shape")
    solver = _Shape(small, small_region, symmetry)
    shape, matte, fit = None, None, None
    for shape in solver.first():
        matte = solver.cell.to_image(shape)
        fit = _fit_blend(small, *_sides(matte, 2))
        # More than all of the photo shining through means letters and gaps are swapped.
        if fit is not None and fit[0] <= 1.03:
            break
    for round_ in range(2):
        progress.update(0.35 + 0.2 * round_, "Reading the watermark's shape")
        if fit is None:
            return None
        ex, ey, trust = _overlay_gradients(small, matte, *fit[:2])
        if round_ == 0:
            # Photo edges are mostly gone from this signal, so the spacing is far easier to see,
            # even in the words the detector missed.
            limit = np.maximum(np.hypot(ex, ey) / 0.5, 1)
            better = find_symmetry(ex / limit * trust, ey / limit * trust, np.ones_like(small_region))
            if better is not None and not _same_pattern(symmetry, better):
                symmetry, solver, shape = better, _Shape(small, small_region, better), None
        shape = solver.improve(ex, ey, trust, shape)
        matte = solver.cell.to_image(shape)
        fit = _fit_blend(small, *_sides(matte, 2))
    if fit is None:
        return None
    keep, offset, _ = fit
    cell = solver.cell
    progress.update(0.85, "Tracing the letter edges")
    detail = min(1.0, DETAIL_SIZE / max(height, width))
    if detail > scale:
        zoom = detail / scale
        size = round(width * detail), round(height * detail)
        work = cv2.resize(image, size, interpolation=cv2.INTER_AREA) if detail < 1 else image
        fine = _Cell(cell.basis * zoom, np.zeros((size[1], size[0]), bool))
        ys, xs = np.mgrid[0:fine.height, 0:fine.width].astype(np.float32)
        # Pixel centres: position p in the small image lies at (p + 0.5) * zoom - 0.5 in the large one.
        shape = cv2.remap(
            shape,
            ((xs + fine.origin[0] + 0.5) / zoom - 0.5 - cell.origin[0]).astype(np.float32),
            ((ys + fine.origin[1] + 0.5) / zoom - 0.5 - cell.origin[1]).astype(np.float32),
            cv2.INTER_LINEAR,
        )
        shape = fine.periodic(shape)
    else:
        zoom, work, fine = 1.0, small, cell
    shape = _refine_edges(
        work.astype(np.float32), fine, [zoom * vector for vector in symmetry.partial], shape, keep, offset
    )
    matte, explained = _verify(work.astype(np.float32), fine.to_image(shape), keep, offset)
    if explained < MIN_EXPLAINED or not MIN_KEEP <= keep <= 1.05 or not (matte > 0.5).any():
        return None
    if detail < 1:
        matte = cv2.resize(matte, (width, height), interpolation=cv2.INTER_LINEAR)
    return Overlay(np.clip(matte, 0, 1), keep, offset, len(cell.visible()))


def remove_overlay(image: np.ndarray, overlay: Overlay) -> np.ndarray:
    """Undo the blend. Pixels the overlay does not touch are returned bit-identical."""
    touched = overlay.matte > 0.004
    restored = _invert(image.astype(np.float32), overlay.matte, overlay.keep, overlay.offset)
    result = image.copy()
    result[touched] = np.clip(restored[touched], 0, 255).round().astype(np.uint8)
    return result
