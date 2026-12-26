"""Exceptions shared by the engine layer."""


class StudioError(RuntimeError):
    """An error with a message that is safe and useful to show to the user."""


class JobCancelled(Exception):
    """Raised inside a worker when the user cancels the running job."""
