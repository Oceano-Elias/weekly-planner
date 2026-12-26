"""Progress reporting and cooperative cancellation, passed down into every engine."""

from __future__ import annotations

from collections.abc import Callable

from .errors import JobCancelled


class Progress:
    """Reports a 0..1 fraction and a message. ``span`` maps a sub-task onto part of the bar."""

    def __init__(
        self,
        report: Callable[[float, str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        start: float = 0.0,
        end: float = 1.0,
        prefix: str = "",
    ) -> None:
        self._report = report
        self._is_cancelled = is_cancelled
        self._start = start
        self._end = end
        self._prefix = prefix

    def check(self) -> None:
        if self._is_cancelled is not None and self._is_cancelled():
            raise JobCancelled()

    def update(self, fraction: float, message: str = "") -> None:
        self.check()
        if self._report is not None:
            clamped = min(max(fraction, 0.0), 1.0)
            text = f"{self._prefix}{message}" if message else ""
            self._report(self._start + (self._end - self._start) * clamped, text)

    def silent(self) -> Progress:
        """Same cancellation, no reporting: for sub-steps too small to show."""
        return Progress(is_cancelled=self._is_cancelled)

    def span(self, start: float, end: float, prefix: str = "") -> Progress:
        width = self._end - self._start
        return Progress(
            self._report,
            self._is_cancelled,
            self._start + width * start,
            self._start + width * end,
            self._prefix + prefix,
        )
