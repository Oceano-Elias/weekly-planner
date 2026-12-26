"""Lossless-minded image input and output."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms, ImageOps

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # HEIC input is optional.
    pass

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".heic", ".heif"}
Image.MAX_IMAGE_PIXELS = 200_000_000  # 200 MP: beyond any camera, still guards against decompression bombs.

_ORIENTATION = 0x0112


@dataclass
class Picture:
    """Decoded pixels plus everything needed to write the file back faithfully."""

    rgb: np.ndarray  # HxWx3 uint8
    alpha: np.ndarray | None  # HxW uint8
    icc: bytes | None
    exif: bytes | None

    @property
    def size(self) -> tuple[int, int]:
        return self.rgb.shape[1], self.rgb.shape[0]

    def with_pixels(self, rgb: np.ndarray) -> Picture:
        return Picture(rgb, self.alpha, self.icc, self.exif)


def _to_8bit(img: Image.Image) -> Image.Image:
    if img.mode.startswith("I") or img.mode == "F":
        values = np.asarray(img).astype(np.float64)
        peak = 65535.0 if values.max() > 255 else 255.0
        return Image.fromarray((values / peak * 255).round().clip(0, 255).astype(np.uint8))
    return img


def load_picture(source: bytes | Path) -> Picture:
    """Decode an image, applying EXIF rotation. Raises ``ValueError`` for unreadable files."""
    try:
        with Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as opened:
            exif = opened.getexif()
            icc = opened.info.get("icc_profile")
            img = ImageOps.exif_transpose(opened)
            img.load()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("This file is damaged or not a supported image.") from exc

    if img.mode == "CMYK":
        if icc:
            img = ImageCms.profileToProfile(
                img, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"), outputMode="RGB"
            )
        icc = None
    img = _to_8bit(img)

    alpha = None
    if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
        img = img.convert("RGBA")
        channel = np.asarray(img.getchannel("A"))
        alpha = channel.copy() if channel.min() < 255 else None
    if img.mode == "L":
        icc = None  # A grey profile would be invalid on the RGB file we write.
    rgb = np.asarray(img.convert("RGB")).copy()

    if _ORIENTATION in exif:
        del exif[_ORIENTATION]  # Rotation is baked into the pixels now.
    return Picture(rgb, alpha, icc, exif.tobytes() if len(exif) else None)


def encode_picture(picture: Picture, fmt: str, quality: int = 95) -> tuple[bytes, str]:
    """Encode at full resolution. Returns (bytes, media type). ``quality`` 100 makes WebP lossless."""
    img = Image.fromarray(picture.rgb)
    if picture.alpha is not None and fmt != "jpg":
        img.putalpha(Image.fromarray(picture.alpha))
    elif picture.alpha is not None:
        backdrop = Image.new("RGB", img.size, "white")
        backdrop.paste(img, mask=Image.fromarray(picture.alpha))
        img = backdrop

    options: dict = {}
    if picture.icc:
        options["icc_profile"] = picture.icc
    if picture.exif:
        options["exif"] = picture.exif
    buffer = io.BytesIO()
    if fmt == "png":
        img.save(buffer, "PNG", compress_level=6, **options)
        return buffer.getvalue(), "image/png"
    if fmt == "webp":
        if max(img.size) > 16383:
            raise ValueError("WebP is limited to 16383 px per side. Export as PNG instead.")
        img.save(buffer, "WEBP", lossless=quality >= 100, quality=quality, method=4, **options)
        return buffer.getvalue(), "image/webp"
    if fmt == "jpg":
        # 4:4:4 keeps full colour resolution, which matters for red text and logos.
        img.save(buffer, "JPEG", quality=min(quality, 100), subsampling=0, optimize=True, **options)
        return buffer.getvalue(), "image/jpeg"
    raise ValueError(f"Unsupported export format: {fmt}")


def encode_preview(picture: Picture) -> bytes:
    """Fast lossless PNG for the canvas, colour-managed by the browser through the ICC profile."""
    img = Image.fromarray(picture.rgb)
    if picture.alpha is not None:
        img.putalpha(Image.fromarray(picture.alpha))
    buffer = io.BytesIO()
    img.save(buffer, "PNG", compress_level=1, **({"icc_profile": picture.icc} if picture.icc else {}))
    return buffer.getvalue()
