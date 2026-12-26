"""Loads engines on demand and decides which may share memory.

* ``compact``: LaMa and SAM 2, about 0.2 GB of weights each. They stay beside anything, so a Pro
  run (LaMa pre-fill, then diffusion) or a click between two runs never reloads a big model.
* ``standard``: Florence-2. Makes way for heavy engines and pushes them out.
* ``heavy``: SDXL and FLUX. Only one at a time, with nothing but compact engines beside it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal, Protocol, TypeVar

from .device import release_memory
from .progress import Progress

log = logging.getLogger("studio.manager")


Tier = Literal["compact", "standard", "heavy"]


class Engine(Protocol):
    name: str
    tier: Tier

    def unload(self) -> None: ...


E = TypeVar("E", bound=Engine)


class ModelManager:
    """Owns every loaded model.

    Not thread-safe by design: all calls happen on the single GPU worker thread (see
    ``backend.jobs``). MLX streams are bound to the thread that created them, so models must
    be created, used and released on the same thread.
    """

    def __init__(self) -> None:
        self._loaded: dict[str, Engine] = {}

    @property
    def loaded(self) -> list[str]:
        return list(self._loaded)

    def get(self, name: str, factory: Callable[[Progress], E], tier: Tier, progress: Progress) -> E:
        existing = self._loaded.get(name)
        if existing is not None:
            return existing  # type: ignore[return-value]

        evicted: dict[str, tuple[str, ...]] = {"compact": (), "standard": ("heavy",), "heavy": ("heavy", "standard")}
        for other in [key for key, engine in self._loaded.items() if engine.tier in evicted[tier]]:
            self.unload(other)

        log.info("Loading %s", name)
        try:
            engine = factory(progress)
        except BaseException:
            release_memory()
            raise
        self._loaded[name] = engine
        return engine

    def unload(self, name: str) -> None:
        engine = self._loaded.pop(name, None)
        if engine is None:
            return
        log.info("Unloading %s", name)
        engine.unload()
        del engine
        release_memory()

    def unload_all(self) -> None:
        for name in list(self._loaded):
            self.unload(name)
        release_memory()
