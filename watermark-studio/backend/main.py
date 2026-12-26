"""HTTP API and static frontend. Listens on localhost only."""

from __future__ import annotations

import logging
import re
import shutil
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Annotated
from urllib.parse import quote, urlsplit

import numpy as np
import transformers
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from engine import device, registry
from engine.batch import BatchItem, process_batch
from engine.detection import detect
from engine.errors import StudioError
from engine.pipeline import clean
from engine.presets import PRESETS
from engine.video import process_video
from utils import ffmpeg
from utils.masks import decode_mask, encode_mask, refine
from utils.media import IMAGE_SUFFIXES, Picture, encode_picture, load_picture

from . import storage
from .jobs import JobQueue
from .schemas import BatchBody, DetectBody, InpaintBody, SegmentBody, VideoBody

log = logging.getLogger("studio.api")
STATIC = Path(__file__).resolve().parent / "static"
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

images = storage.ImageStore()
jobs = JobQueue()
videos: dict[str, dict] = {}
batches: dict[str, dict] = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    transformers.logging.set_verbosity_error()  # Its checkpoint-type notices are noise here.
    storage.prepare_workspace()
    device.configure_memory_limits()
    log.info("Running on %s with a %.0f GB GPU budget", device.DEVICE, device.GPU_BUDGET_GB)
    yield
    await run_in_threadpool(jobs.shutdown)


app = FastAPI(title="Cleanplate", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# A page on the internet must not be able to drive this app: reject foreign Host headers (DNS
# rebinding) and foreign Origins (cross-site form posts).
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.middleware("http")
async def reject_foreign_origins(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and request.method not in ("GET", "HEAD") and urlsplit(origin).hostname not in LOCAL_HOSTS:
        return JSONResponse({"detail": "Cross-site requests are not allowed."}, status_code=403)
    return await call_next(request)


@app.exception_handler(StudioError)
async def studio_error(_request: Request, exc: StudioError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=404 if isinstance(exc, storage.NotFound) else 400)


@app.exception_handler(ffmpeg.FFmpegError)
async def ffmpeg_error(_request: Request, exc: ffmpeg.FFmpegError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=400)


def _parse(model, raw: str):
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        issues = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise HTTPException(422, f"Invalid settings. {issues}") from exc


def _parse_mask(data: bytes, size: tuple[int, int]) -> np.ndarray:
    try:
        return decode_mask(data, size)
    except OSError as exc:
        raise StudioError("The mask could not be read.") from exc


def _attachment(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}


# --------------------------------------------------------------------------- system


@app.get("/api/system")
def system() -> dict:
    return {
        "device": device.DEVICE.type,
        "memory": asdict(device.memory_snapshot()),
        "loaded": jobs.manager.loaded,
        "active_jobs": jobs.active,
        "ffmpeg": ffmpeg.available(),
        "models": [
            {
                "key": spec.key,
                "label": spec.label,
                "download_gb": spec.download_gb,
                "license": spec.license,
                "commercial_use": spec.commercial_use,
                "downloaded": registry.is_downloaded(spec.key),
            }
            for spec in registry.MODELS.values()
        ],
        "presets": [preset.as_dict() for preset in PRESETS.values()],
    }


@app.post("/api/system/unload")
def unload() -> dict:
    def work(_job, manager, _progress) -> dict:
        manager.unload_all()
        return {}

    return jobs.submit("unload", work).as_dict()


# --------------------------------------------------------------------------- jobs


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    return jobs.get(job_id).as_dict()


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    return jobs.cancel(job_id).as_dict()


@app.get("/api/jobs/{job_id}/mask.png")
def job_mask(job_id: str) -> Response:
    artifact = jobs.get(job_id).artifact
    if artifact is None:
        raise HTTPException(404, "This job produced no mask.")
    return Response(artifact, media_type="image/png")


# --------------------------------------------------------------------------- images


@app.post("/api/images")
def upload_image(file: Annotated[UploadFile, File()]) -> dict:
    try:
        picture = load_picture(file.file.read())
    except ValueError as exc:
        raise StudioError(str(exc)) from exc
    return images.add(Path(file.filename or "image").name, picture).as_dict()


@app.get("/api/images/{image_id}/versions/{version}")
def image_version(image_id: str, version: int) -> FileResponse:
    return FileResponse(
        images.path(image_id, version), media_type="image/png", headers={"Cache-Control": "private, max-age=86400"}
    )


@app.post("/api/images/{image_id}/segment")
def segment(image_id: str, body: SegmentBody) -> dict:
    record = images.get(image_id)
    images.path(image_id, body.version)  # Validates the version before queueing.
    view = None
    if body.view:
        x0, y0, x1, y1 = body.view
        x0, x1 = max(min(x0, record.width), 0), max(min(x1, record.width), 0)
        y0, y1 = max(min(y0, record.height), 0), max(min(y1, record.height), 0)
        if x1 - x0 >= 32 and y1 - y0 >= 32:
            view = (x0, y0, x1, y1)

    def work(job, manager, progress) -> dict:
        from engine.sam2 import Sam2Engine

        engine = manager.get("sam2", Sam2Engine, tier="compact", progress=progress.span(0.0, 0.8))
        progress.update(0.8, "Segmenting")
        mask = engine.segment(
            f"{image_id}/{body.version}",
            images.pixels(image_id, body.version),
            view=view,
            points=[(p.x, p.y, p.label) for p in body.points],
        )
        job.artifact = encode_mask(mask)
        return {"coverage": float(mask.mean())}

    return jobs.submit("segment", work).as_dict()


@app.post("/api/images/{image_id}/detect")
def detect_overlays(image_id: str, body: DetectBody) -> dict:
    images.path(image_id, body.version)
    settings = body.settings()
    if not settings.phrases and not settings.ocr_pattern:
        raise StudioError("Describe what to look for, for example “watermark”.")

    def work(job, manager, progress) -> dict:
        pixels = images.pixels(image_id, body.version)
        mask, found = detect(manager, pixels, f"{image_id}/{body.version}", settings, progress)
        job.artifact = encode_mask(mask)
        return {"detections": [item.as_dict() for item in found], "coverage": float(mask.mean())}

    return jobs.submit("detect", work).as_dict()


@app.post("/api/images/{image_id}/matte")
def preview_matte(
    image_id: str,
    mask: Annotated[UploadFile, File()],
    dilation: Annotated[int, Form(ge=0, le=64)] = 6,
    feather: Annotated[int, Form(ge=0, le=64)] = 6,
) -> Response:
    """The blending matte that dilation and feathering would produce, for the mask inspector."""
    record = images.get(image_id)
    drawn = _parse_mask(mask.file.read(), (record.width, record.height))
    alpha = refine(drawn, dilation, feather).alpha
    return Response(encode_mask((alpha * 255).round().astype(np.uint8)), media_type="image/png")


@app.post("/api/images/{image_id}/inpaint")
def inpaint_image(
    image_id: str,
    mask: Annotated[UploadFile, File()],
    params: Annotated[str, Form()] = "{}",
    version: Annotated[int, Form(ge=0)] = 0,
) -> dict:
    record = images.get(image_id)
    images.path(image_id, version)
    body = _parse(InpaintBody, params)
    drawn = _parse_mask(mask.file.read(), (record.width, record.height))

    def work(_job, manager, progress) -> dict:
        result, method = clean(manager, images.pixels(image_id, version), drawn, body.settings(), progress)
        return {"version": images.add_version(image_id, result), "method": method}

    return jobs.submit("inpaint", work).as_dict()


@app.get("/api/images/{image_id}/export")
def export_image(
    image_id: str,
    version: Annotated[int, Query(ge=0)] = 0,
    format: Annotated[str, Query(pattern="^(png|webp|jpg)$")] = "png",
    quality: Annotated[int, Query(ge=50, le=100)] = 95,
) -> Response:
    record = images.get(image_id)
    try:
        data, media_type = encode_picture(images.picture(image_id, version), format, quality)
    except ValueError as exc:
        raise StudioError(str(exc)) from exc
    return Response(data, media_type=media_type, headers=_attachment(f"{Path(record.name).stem}-clean.{format}"))


# --------------------------------------------------------------------------- video


def _require_ffmpeg() -> None:
    if not ffmpeg.available():
        raise StudioError("Video needs ffmpeg. Install it with “brew install ffmpeg”, then restart the app.")


@app.post("/api/videos")
def upload_video(file: Annotated[UploadFile, File()]) -> dict:
    """Store a video and open its first frame as an image, so every masking tool works on it."""
    _require_ffmpeg()
    name = Path(file.filename or "video.mp4").name
    suffix = Path(name).suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise StudioError("Open an MP4, MOV or M4V file.")
    video_id = storage.new_id()
    home = storage.folder("video", video_id)
    source = home / f"source{suffix}"
    try:
        with source.open("wb") as target:
            shutil.copyfileobj(file.file, target, 4 * 1024 * 1024)
        info = ffmpeg.probe(source)
        frame = next(iter(ffmpeg.read_frames(source, info, limit=1)), None)
        if frame is None:
            raise StudioError("No frames could be decoded from this video.")
        record = images.add(f"{Path(name).stem} (frame 1)", Picture(frame.copy(), None, None, None))
    except Exception:
        shutil.rmtree(home, ignore_errors=True)
        raise
    videos[video_id] = {"source": source, "name": name, "home": home, "image_id": record.id}
    return {
        "id": video_id,
        "name": name,
        "image": record.as_dict(),
        "fps": round(float(info.fps), 3),
        "duration": round(info.duration, 2),
        "frames": info.frames,
        "audio": bool(info.audio_codecs),
        "hdr": info.is_hdr,
    }


def _video(video_id: str) -> dict:
    if video_id not in videos:
        raise storage.NotFound("This video is no longer open. Load it again.")
    return videos[video_id]


@app.post("/api/videos/{video_id}/process")
def process_video_route(
    video_id: str, mask: Annotated[UploadFile, File()], params: Annotated[str, Form()] = "{}"
) -> dict:
    video = _video(video_id)
    record = images.get(video["image_id"])
    body = _parse(VideoBody, params)
    drawn = _parse_mask(mask.file.read(), (record.width, record.height))
    target = video["home"] / "clean.mp4"

    def work(_job, manager, progress) -> dict:
        partial = video["home"] / "partial.mp4"
        stats = process_video(manager, video["source"], partial, drawn, body.settings(), progress)
        partial.replace(target)
        return stats

    return jobs.submit("video", work).as_dict()


@app.get("/api/videos/{video_id}/{which}.mp4")
def video_file(video_id: str, which: str, download: bool = False) -> FileResponse:
    video = _video(video_id)
    path = {"source": video["source"], "clean": video["home"] / "clean.mp4"}.get(which)
    if path is None or not path.exists():
        raise HTTPException(404, "This file does not exist yet.")
    media_type = "video/mp4" if path.suffix != ".mov" else "video/quicktime"
    headers = _attachment(f"{Path(video['name']).stem}-clean.mp4") if download else {"Cache-Control": "no-store"}
    return FileResponse(path, media_type=media_type, headers=headers)


# --------------------------------------------------------------------------- batch


def _batch(batch_id: str) -> dict:
    if batch_id not in batches:
        raise storage.NotFound("This batch is no longer open. Start a new one.")
    return batches[batch_id]


def _safe_relative(name: str) -> str:
    """Keep sub-folders of a dropped folder but nothing that could escape the archive."""
    parts = [re.sub(r"[\x00-\x1f:]", "_", p) for p in PurePosixPath(name.replace("\\", "/")).parts]
    return "/".join(p for p in parts if p not in ("/", "..", ".", "")) or "image"


@app.post("/api/batches")
def create_batch() -> dict:
    batch_id = storage.new_id()
    batches[batch_id] = {"home": storage.folder("batch", batch_id), "items": [], "job": None}
    return {"id": batch_id}


@app.post("/api/batches/{batch_id}/files")
def add_batch_file(
    batch_id: str, file: Annotated[UploadFile, File()], path: Annotated[str, Form(max_length=1024)] = ""
) -> dict:
    batch = _batch(batch_id)
    if batch["job"] is not None:
        raise StudioError("This batch has already started.")
    name = _safe_relative(path or file.filename or "image")
    suffix = Path(name).suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise StudioError(f"{name} is not a supported image.")
    source = batch["home"] / f"in-{len(batch['items']):05d}{suffix}"
    with source.open("wb") as target:
        shutil.copyfileobj(file.file, target)
    batch["items"].append(BatchItem(source, name))
    return {"count": len(batch["items"])}


@app.post("/api/batches/{batch_id}/start")
def start_batch(
    batch_id: str,
    params: Annotated[str, Form()] = "{}",
    mask: Annotated[UploadFile | None, File()] = None,
) -> dict:
    batch = _batch(batch_id)
    items: list[BatchItem] = batch["items"]
    if not items:
        raise StudioError("Add at least one image.")
    if batch["job"] is not None:
        raise StudioError("This batch has already started.")
    body = _parse(BatchBody, params)
    if body.source == "mask":
        if mask is None:
            raise StudioError("Draw a mask in the Image tab first, or switch to auto-detect.")
        try:
            with Image.open(mask.file) as img:
                size = img.size
        except OSError as exc:
            raise StudioError("The mask could not be read.") from exc
        mask.file.seek(0)
        make_mask = (_parse_mask(mask.file.read(), size), body.placement)
    else:
        make_mask = body.detect.settings()

    def work(job, manager, progress) -> dict:
        def publish() -> None:
            job.result = {"items": [item.as_dict() for item in items]}

        summary = process_batch(
            manager,
            items,
            batch["home"],
            make_mask,
            body.inpaint.settings(),
            body.format,
            body.quality,
            progress,
            publish,
        )
        return {"items": [item.as_dict() for item in items], "summary": summary}

    job = jobs.submit("batch", work)
    batch["job"] = job.id
    return job.as_dict()


@app.get("/api/batches/{batch_id}/download")
def download_batch(batch_id: str) -> FileResponse:
    archive = _batch(batch_id)["home"] / "cleaned.zip"
    job_id = _batch(batch_id)["job"]
    if job_id is None or not jobs.get(job_id).finished or not archive.exists():
        raise HTTPException(404, "The archive is not ready yet.")
    return FileResponse(archive, media_type="application/zip", headers=_attachment("cleaned.zip"))


# --------------------------------------------------------------------------- frontend

if STATIC.is_dir():
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="frontend")
else:

    @app.get("/")
    def missing_frontend() -> Response:
        return Response("Frontend not built. Run: cd frontend && npm install && npm run build", media_type="text/plain")
