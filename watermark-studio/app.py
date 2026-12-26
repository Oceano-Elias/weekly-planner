"""Cleanplate launcher: `python app.py`, or `python app.py --download` to fetch weights up front."""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import webbrowser

# Before any Hugging Face or torch import: no telemetry, CPU fallback for missing Metal ops.
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

DEFAULT_MODELS = ["lama", "sam2", "florence-large", "sdxl", "sdxl-vae"]


def _free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"No free port between {preferred} and {preferred + 19}.")


def _download(keys: list[str]) -> None:
    from engine import registry
    from engine.errors import StudioError
    from engine.progress import Progress

    unknown = [key for key in keys if key not in registry.MODELS]
    if unknown:
        raise SystemExit(f"Unknown model: {', '.join(unknown)}. Choose from: {', '.join(registry.MODELS)}")
    for key in keys:
        label = registry.MODELS[key].label
        try:
            registry.resolve(key, Progress(lambda _fraction, message: print(f"\r{message:<90}", end="", flush=True)))
        except StudioError as exc:
            raise SystemExit(f"\n{exc}") from exc
        print(f"\r{label + ': ready':<90}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--download", nargs="*", metavar="MODEL", help="Download weights and exit. Default: everything except FLUX."
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.download is not None:
        _download(args.download or DEFAULT_MODELS)
        return

    import uvicorn

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  Cleanplate is starting at {url}  (Ctrl+C to quit)\n", file=sys.stderr)
    if not args.no_browser:
        threading.Timer(2.0, webbrowser.open, [url]).start()
    uvicorn.run("backend.main:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
