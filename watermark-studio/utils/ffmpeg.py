"""Thin wrappers around the ffmpeg and ffprobe binaries."""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np

# Audio codecs that an MP4 container accepts without re-encoding.
_MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "alac", "opus"}
_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}


class FFmpegError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


@dataclass(frozen=True)
class VideoInfo:
    width: int  # As displayed, after rotation
    height: int
    fps: Fraction
    duration: float
    frames: int
    audio_codecs: tuple[str, ...]
    matrix: str
    primaries: str
    transfer: str
    full_range: bool
    is_hdr: bool


def _rotation(stream: dict) -> int:
    for item in stream.get("side_data_list", []):
        if "rotation" in item:
            return int(item["rotation"])
    return int(stream.get("tags", {}).get("rotate", 0))


def _frame_rate(stream: dict) -> Fraction:
    def parse(name: str) -> Fraction:
        numerator, _, denominator = stream.get(name, "0/1").partition("/")
        return Fraction(int(numerator), int(denominator or 1)) if int(denominator or 1) else Fraction(0)

    average, nominal = parse("avg_frame_rate"), parse("r_frame_rate")
    # Variable-rate footage (phones, screen recordings) averages below its nominal rate. Using the
    # nominal one keeps every frame of motion. Some files report nonsense there, hence the bounds.
    if nominal and (not average or average < nominal <= min(average * 2, Fraction(120))):
        return nominal
    return average or Fraction(30)


def probe(path: Path) -> VideoInfo:
    command = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise FFmpegError(f"This file is not a readable video. {result.stderr.strip()}")
    data = json.loads(result.stdout)
    video = next(
        (s for s in data["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    if video is None:
        raise FFmpegError("This file has no video track.")

    width, height = int(video["width"]), int(video["height"])
    if _rotation(video) % 180:
        width, height = height, width
    fps = _frame_rate(video)
    duration = float(video.get("duration") or data["format"].get("duration") or 0)

    def tag(name: str, default: str) -> str:
        value = video.get(name, "unknown")
        return default if value in ("unknown", "unspecified", "reserved", "gbr") else value

    # Untagged files follow the usual convention: HD is BT.709, SD is BT.601.
    fallback = "bt709" if height >= 720 else "smpte170m"
    transfer = tag("color_transfer", fallback)
    return VideoInfo(
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        frames=max(int(round(duration * fps)), 1),
        audio_codecs=tuple(s.get("codec_name", "") for s in data["streams"] if s["codec_type"] == "audio"),
        matrix=tag("color_space", fallback),
        primaries=tag("color_primaries", fallback),
        transfer=transfer,
        full_range=video.get("color_range") == "pc",
        is_hdr=transfer in _HDR_TRANSFERS,
    )


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.kill()
    process.wait()
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            with contextlib.suppress(BrokenPipeError):
                stream.close()


def read_frames(path: Path, info: VideoInfo, start: float = 0.0, limit: int | None = None) -> Iterator[np.ndarray]:
    """Yield RGB frames at a constant rate.

    ffmpeg is used rather than ``cv2.VideoCapture`` because it applies phone rotation, honours the
    file's colour matrix, and resamples variable-frame-rate footage so audio cannot drift.
    """
    source_range = "pc" if info.full_range else "tv"
    filters = (
        f"fps={info.fps}:start_time=0,"
        f"scale={info.width}:{info.height}:in_color_matrix={info.matrix}:in_range={source_range}:out_range=pc"
        ":flags=accurate_rnd+full_chroma_int,format=rgb24"
    )
    command = ["ffmpeg", "-v", "error", "-nostdin"]
    if start > 0:
        command += ["-ss", f"{start:.3f}"]
        filters = filters.replace(":start_time=0", "")
    command += ["-i", str(path), "-map", "0:V:0", "-vf", filters]
    if limit is not None:
        command += ["-frames:v", str(limit)]
    command += ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]

    size = info.width * info.height * 3
    # stderr goes to a file: an unread pipe would deadlock once its buffer fills.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, bufsize=size)
        assert process.stdout is not None
        finished = False
        try:
            while len(data := process.stdout.read(size)) == size:
                yield np.frombuffer(data, np.uint8).reshape(info.height, info.width, 3)
            finished = True
        finally:
            if finished:
                process.wait()
            code = process.returncode
            _stop(process)
        if code:
            errors.seek(0)
            raise FFmpegError(f"Decoding failed: {errors.read().decode(errors='replace').strip()[-600:]}")


class FrameWriter:
    """Encodes RGB frames to H.264 and muxes in the untouched audio of ``source``."""

    def __init__(self, target: Path, source: Path, info: VideoInfo, crf: int = 16) -> None:
        copy_audio = all(codec in _MP4_AUDIO for codec in info.audio_codecs)
        # H.264 4:2:0 needs even dimensions; odd sources get one replicated row or column.
        filters = (
            f"scale=out_color_matrix={info.matrix}:in_range=pc:out_range=tv:flags=accurate_rnd+full_chroma_int,"
            "format=yuv420p,pad=ceil(iw/2)*2:ceil(ih/2)*2"
        )
        command = [
            "ffmpeg", "-v", "error", "-y", "-nostdin",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{info.width}x{info.height}", "-r", str(info.fps),
            "-i", "pipe:0", "-i", str(source),
            "-map", "0:v:0", "-map", "1:a?", "-map_metadata", "1",
            "-vf", filters,
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
            "-colorspace", info.matrix, "-color_primaries", info.primaries, "-color_trc", info.transfer,
            "-color_range", "tv",
            "-c:a", "copy" if copy_audio else "aac",
        ]
        if not copy_audio:
            command += ["-b:a", "256k"]
        command += ["-movflags", "+faststart", str(target)]
        self._errors = tempfile.TemporaryFile()
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=self._errors)

    def write(self, frame: np.ndarray) -> None:
        assert self._process.stdin is not None
        try:
            self._process.stdin.write(np.ascontiguousarray(frame).data)
        except BrokenPipeError as exc:
            self._process.wait()
            raise FFmpegError(f"Encoding failed: {self._error_text()}") from exc

    def _error_text(self) -> str:
        self._errors.seek(0)
        return self._errors.read().decode(errors="replace").strip()[-600:]

    def finish(self) -> None:
        assert self._process.stdin is not None
        self._process.stdin.close()
        if self._process.wait() != 0:
            raise FFmpegError(f"Encoding failed: {self._error_text()}")
        self._errors.close()

    def abort(self) -> None:
        _stop(self._process)
        self._errors.close()
