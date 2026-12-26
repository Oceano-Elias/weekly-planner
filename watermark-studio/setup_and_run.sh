#!/usr/bin/env bash
# One command to install and start Cleanplate on an Apple Silicon Mac.
#
#   ./setup_and_run.sh                 install if needed, then open the app
#   ./setup_and_run.sh --download      also fetch the model weights now (about 9 GB), then exit
#   ./setup_and_run.sh --port 8000     any other option goes to app.py
#
# Written for the bash 3.2 that ships with macOS.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
VENV=".venv"

say()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[31mError:\033[0m %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- platform
[ "$(uname -s)" = "Darwin" ] || fail "This script is for macOS."
if [ "$(uname -m)" != "arm64" ]; then
    if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = "1" ]; then
        fail "Terminal is running under Rosetta. In Finder, open Get Info on your terminal app, turn off 'Open using Rosetta', and try again."
    fi
    fail "This app needs an Apple Silicon Mac."
fi
MACOS_MAJOR="$(sw_vers -productVersion | cut -d. -f1)"
[ "$MACOS_MAJOR" -ge 14 ] || fail "macOS 14 or newer is required (PyTorch has no builds for older versions)."

# Homebrew is not on PATH in every shell.
if ! command -v brew >/dev/null 2>&1 && [ -x /opt/homebrew/bin/brew ]; then
    eval "$(/opt/homebrew/bin/brew shellenv)"
fi
HAS_BREW=0
if command -v brew >/dev/null 2>&1; then HAS_BREW=1; fi

# ---------------------------------------------------------------- python
is_native() { "$1" -c 'import platform, sys; sys.exit(platform.machine() != "arm64")' >/dev/null 2>&1; }

find_python() {
    local name
    for name in python3.12 python3.11; do
        if command -v "$name" >/dev/null 2>&1 && is_native "$(command -v "$name")"; then
            command -v "$name"
            return 0
        fi
    done
    return 1
}

if [ ! -x "$VENV/bin/python" ]; then
    if ! PYTHON="$(find_python)"; then
        [ "$HAS_BREW" = "1" ] || fail "Python 3.12 is missing. Install it from https://www.python.org/downloads/ or install Homebrew (https://brew.sh), then run this again."
        say "Installing Python 3.12"
        brew install python@3.12
        PYTHON="$(find_python)" || fail "Python 3.12 was installed but could not be found. Open a new terminal window and run this again."
    fi
    say "Creating a virtual environment with $("$PYTHON" --version)"
    "$PYTHON" -m venv "$VENV"
fi

# ---------------------------------------------------------------- ffmpeg (video only)
if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    if [ "$HAS_BREW" = "1" ]; then
        say "Installing ffmpeg"
        brew install ffmpeg || say "ffmpeg could not be installed. Images work; video stays off until it is."
    else
        say "ffmpeg is missing, so video is turned off. Everything else works. To add it: https://brew.sh, then 'brew install ffmpeg'."
    fi
fi

# ---------------------------------------------------------------- packages
# Reinstall only when the pinned versions change.
STAMP="$VENV/.installed"
WANTED="$(cat requirements.txt constraints.txt | shasum -a 256 | cut -d' ' -f1)"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$WANTED" ]; then
    say "Installing packages (first run only, takes a few minutes)"
    "$VENV/bin/python" -m pip install --quiet --upgrade pip
    "$VENV/bin/python" -m pip install --only-binary :all: -r requirements.txt
    printf '%s' "$WANTED" > "$STAMP"
fi

"$VENV/bin/python" -c 'import sys, torch; sys.exit(not torch.backends.mps.is_available())' \
    || say "Warning: Metal is not available to PyTorch, so models will run on the CPU and be slow."

# ---------------------------------------------------------------- run
export PYTORCH_ENABLE_MPS_FALLBACK=1
exec "$VENV/bin/python" app.py "$@"
