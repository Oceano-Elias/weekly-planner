import io
import json
import time
import zipfile

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend import main
from engine import batch


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app, base_url="http://127.0.0.1") as instance:
        yield instance


def _png(pixels: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, "PNG")
    return buffer.getvalue()


def _wait(client, response) -> dict:
    assert response.status_code == 200, response.text
    job = response.json()
    for _ in range(200):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


@pytest.fixture
def fake_inpaint(monkeypatch):
    def run(_manager, image, mask, _settings, _progress):
        result = image.copy()
        result[mask] = 255
        return result, "repainted"

    monkeypatch.setattr(main, "clean", run)
    monkeypatch.setattr(batch, "clean", run)


def test_edit_and_export(client, fake_inpaint):
    pixels = np.zeros((80, 120, 3), np.uint8)
    mask = np.zeros((80, 120), np.uint8)
    mask[20:40, 30:60] = 255
    image = client.post("/api/images", files={"file": ("photo.png", _png(pixels))}).json()
    assert (image["width"], image["height"]) == (120, 80)
    job = _wait(client, client.post(f"/api/images/{image['id']}/inpaint", files={"mask": _png(mask)}))
    assert job["status"] == "done" and job["result"] == {"version": 1, "method": "repainted"}
    export = client.get(f"/api/images/{image['id']}/export", params={"version": 1, "format": "png"})
    assert "photo-clean.png" in export.headers["content-disposition"]
    result = np.asarray(Image.open(io.BytesIO(export.content)))
    assert np.array_equal(result.any(axis=2), mask > 0)


def test_batch_survives_bad_files_and_unsafe_names(client, fake_inpaint):
    good = _png(np.zeros((60, 60, 3), np.uint8))
    mask = np.zeros((60, 60), np.uint8)
    mask[:10, :10] = 255
    batch_id = client.post("/api/batches").json()["id"]
    for path, data in (("a/x.png", good), ("../../x.png", good), ("a/x.jpg", good), ("bad.jpg", b"junk")):
        added = client.post(f"/api/batches/{batch_id}/files", files={"file": ("f", data)}, data={"path": path})
        assert added.is_success
    job = _wait(
        client,
        client.post(
            f"/api/batches/{batch_id}/start",
            data={"params": json.dumps({"source": "mask", "format": "png"})},
            files={"mask": _png(mask)},
        ),
    )
    assert job["result"]["summary"] == {"cleaned": 3, "unchanged": 0, "error": 1, "total": 4}
    archive = zipfile.ZipFile(io.BytesIO(client.get(f"/api/batches/{batch_id}/download").content))
    assert sorted(archive.namelist()) == ["a/x-2.png", "a/x.png", "x.png"]


def test_foreign_pages_cannot_drive_the_app(client):
    assert client.post("/api/batches", headers={"Origin": "https://example.com"}).status_code == 403
    assert client.get("/api/system", headers={"Host": "example.com"}).status_code == 400
    assert client.post("/api/batches", headers={"Origin": "http://127.0.0.1:7860"}).status_code == 200


def test_errors_are_readable(client):
    assert client.get("/api/images/unknown/versions/0").status_code == 404
    response = client.post("/api/images", files={"file": ("x.png", b"junk")})
    assert response.status_code == 400 and "supported image" in response.json()["detail"]
