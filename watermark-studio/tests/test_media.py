import io
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from utils import ffmpeg
from utils.media import encode_picture, load_picture


def _bytes(img: Image.Image, fmt="PNG", **options) -> bytes:
    buffer = io.BytesIO()
    img.save(buffer, fmt, **options)
    return buffer.getvalue()


def test_lossless_round_trip_keeps_alpha():
    rng = np.random.default_rng(0)
    pixels = rng.integers(0, 256, (40, 60, 4), np.uint8)
    picture = load_picture(_bytes(Image.fromarray(pixels)))
    for fmt in ("png", "webp"):
        data, _ = encode_picture(picture, fmt, quality=100)
        again = load_picture(data)
        assert np.array_equal(again.alpha, pixels[..., 3])
        visible = pixels[..., 3] > 0  # WebP may drop the colour of invisible pixels.
        assert np.array_equal(again.rgb[visible], pixels[..., :3][visible])


def test_exif_rotation_is_applied_once():
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = "Camera"
    picture = load_picture(_bytes(Image.new("RGB", (60, 40)), "JPEG", exif=exif.tobytes()))
    assert picture.size == (40, 60)
    data, _ = encode_picture(picture, "jpg")
    again = load_picture(data)
    assert again.size == (40, 60)
    with Image.open(io.BytesIO(data)) as img:
        assert img.getexif()[0x010F] == "Camera"


def test_sixteen_bit_and_cmyk_are_converted():
    deep = np.linspace(0, 65535, 2400).reshape(40, 60).astype(np.uint16)
    rgb = load_picture(_bytes(Image.fromarray(deep))).rgb
    assert rgb.min() == 0 and rgb.max() == 255
    assert load_picture(_bytes(Image.new("CMYK", (60, 40), (0, 0, 0, 0)), "JPEG")).rgb.mean() > 250


def test_garbage_is_rejected_readably():
    with pytest.raises(ValueError, match="damaged or not a supported image"):
        load_picture(b"not an image")


needs_ffmpeg = pytest.mark.skipif(not ffmpeg.available(), reason="ffmpeg is not installed")


@needs_ffmpeg
@pytest.mark.parametrize(
    "size, filters, audio", [("641x361", "format=yuv444p", "aac"), ("320x180", "format=yuv420p", "pcm_s16le")]
)
def test_video_round_trip(tmp_path: Path, size, filters, audio):
    source, target = tmp_path / "in.mov", tmp_path / "out.mp4"
    subprocess.run(
        [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=0.4",
         "-f", "lavfi", "-i", "sine=duration=0.4", "-vf", f"scale={size.replace('x', ':')},{filters}",
         "-c:v", "libx264", "-c:a", audio, str(source)],
        check=True,
    )  # fmt: skip
    info = ffmpeg.probe(source)
    assert (info.width, info.height) == tuple(map(int, size.split("x")))
    frames = [frame.copy() for frame in ffmpeg.read_frames(source, info)]
    assert len(frames) == 10
    writer = ffmpeg.FrameWriter(target, source, info)
    for frame in frames:
        writer.write(frame)
    writer.finish()
    result = ffmpeg.probe(target)
    assert (result.width, result.height) == (info.width + info.width % 2, info.height + info.height % 2)
    assert result.audio_codecs == ("aac",)
    decoded = list(ffmpeg.read_frames(target, result))
    assert len(decoded) == 10
    bias = decoded[5][: info.height, : info.width].astype(float) - frames[5]
    assert np.abs(bias.mean(axis=(0, 1))).max() < 1.5  # A wrong colour matrix shifts by far more.


@needs_ffmpeg
def test_unreadable_video_raises(tmp_path: Path):
    path = tmp_path / "x.mp4"
    path.write_bytes(b"nope")
    with pytest.raises(ffmpeg.FFmpegError):
        ffmpeg.probe(path)


def test_variable_frame_rate_uses_the_nominal_rate():
    assert ffmpeg._frame_rate({"avg_frame_rate": "20/1", "r_frame_rate": "30/1"}) == 30
    bogus = {"avg_frame_rate": "30000/1001", "r_frame_rate": "90000/1"}
    assert float(ffmpeg._frame_rate(bogus)) == pytest.approx(29.97, 0.001)
    assert ffmpeg._frame_rate({"avg_frame_rate": "0/0", "r_frame_rate": "25/1"}) == 25
