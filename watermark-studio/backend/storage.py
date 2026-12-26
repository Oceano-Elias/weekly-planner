"""On-disk session workspace for uploaded images, their edit history, videos and batches."""

from __future__ import annotations

import os
import shutil
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from engine.errors import StudioError
from utils.media import Picture, encode_preview, load_picture

WORKSPACE = Path(os.environ.get("STUDIO_WORKSPACE", Path(__file__).resolve().parent.parent / "workspace"))
_MAX_AGE_SECONDS = 24 * 3600
_CACHED_VERSIONS = 6


class NotFound(StudioError):
    pass


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def prepare_workspace() -> None:
    """Create the workspace and drop leftovers from sessions older than a day."""
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - _MAX_AGE_SECONDS
    for entry in WORKSPACE.iterdir():
        # Only folders this app names itself: <kind>-<12 hex digits>.
        kind, _, suffix = entry.name.partition("-")
        ours = entry.is_dir() and kind in {"image", "video", "batch"} and len(suffix) == 12
        if ours and entry.stat().st_mtime < cutoff:
            shutil.rmtree(entry, ignore_errors=True)


def folder(kind: str, item_id: str) -> Path:
    path = WORKSPACE / f"{kind}-{item_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class ImageRecord:
    id: str
    name: str
    width: int
    height: int
    original: Picture  # Carries alpha and metadata for every version
    versions: int = 1
    lock: threading.Lock = field(default_factory=threading.Lock)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "width": self.width,
            "height": self.height,
            "versions": self.versions,
        }


class ImageStore:
    """Version 0 is the upload; each edit appends a version. Pixels live on disk, a few in RAM."""

    def __init__(self) -> None:
        self._records: dict[str, ImageRecord] = {}
        self._cache: OrderedDict[tuple[str, int], np.ndarray] = OrderedDict()
        self._lock = threading.Lock()

    def add(self, name: str, picture: Picture) -> ImageRecord:
        width, height = picture.size
        if min(width, height) < 16:
            raise StudioError("This image is too small to edit.")
        item_id = new_id()
        self._write(item_id, 0, picture)
        # Keep metadata only; the pixels are read back from disk when needed.
        slim = Picture(np.empty((0, 0, 3), np.uint8), picture.alpha, picture.icc, picture.exif)
        record = ImageRecord(item_id, name, width, height, slim)
        self._records[item_id] = record
        return record

    def get(self, item_id: str) -> ImageRecord:
        try:
            return self._records[item_id]
        except KeyError:
            raise NotFound("This image is no longer open. Load it again.") from None

    def path(self, item_id: str, version: int) -> Path:
        record = self.get(item_id)
        if not 0 <= version < record.versions:
            raise NotFound(f"Version {version} does not exist.")
        return folder("image", item_id) / f"v{version}.png"

    def pixels(self, item_id: str, version: int) -> np.ndarray:
        """Read-only RGB array of one version."""
        key = (item_id, version)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        rgb = load_picture(self.path(item_id, version)).rgb
        self._remember(key, rgb)
        return rgb

    def picture(self, item_id: str, version: int) -> Picture:
        return self.get(item_id).original.with_pixels(self.pixels(item_id, version))

    def add_version(self, item_id: str, rgb: np.ndarray) -> int:
        record = self.get(item_id)
        with record.lock:
            version = record.versions
            self._write(item_id, version, record.original.with_pixels(rgb))
            record.versions += 1
        return version

    def _write(self, item_id: str, version: int, picture: Picture) -> None:
        (folder("image", item_id) / f"v{version}.png").write_bytes(encode_preview(picture))
        self._remember((item_id, version), picture.rgb)

    def _remember(self, key: tuple[str, int], rgb: np.ndarray) -> None:
        rgb.flags.writeable = False
        with self._lock:
            self._cache[key] = rgb
            self._cache.move_to_end(key)
            while len(self._cache) > _CACHED_VERSIONS:
                self._cache.popitem(last=False)
