"""Offline tests for Auto All pre-flight pipeline_state detection and reset-pipeline endpoint."""

import io
import threading
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import core.config as core_config
import core.pipeline.progress as pipeline_progress
import core.storage as core_storage
import dataset_manager as dm
import routers.captures as captures_router
import routers.pipeline_jobs as pipeline_jobs_router
import vault


def _png_bytes(color=(100, 140, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 160), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True)
    vault_key_path = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir, raising=False)
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )
    monkeypatch.setattr(dm, "get_dataset_folders_set", lambda: set())
    monkeypatch.setattr(pipeline_progress, "jobs", {})

    app = FastAPI()
    app.include_router(captures_router.router)
    app.include_router(pipeline_jobs_router.router)
    return {
        "client": TestClient(app),
        "captures_dir": captures_dir,
    }


def _create_chapter(
    captures_dir,
    name: str,
    *,
    num_raw: int = 2,
    num_prep: int = 0,
    num_translated: int = 0,
    with_cover: bool = True,
    ocr_pages=None,
    translated_pages=None,
    prev_pages=None,
    read_confirmed_at=None,
    pack_vault: bool = False,
):
    ch = captures_dir / name
    ch.mkdir(parents=True, exist_ok=True)
    for i in range(1, num_raw + 1):
        (ch / f"{i:03d}.png").write_bytes(_png_bytes((i * 20, 80, 150)))
    if with_cover:
        (ch / "cover.jpg").write_bytes(_png_bytes((220, 50, 50)))
    if num_prep > 0:
        prep = ch / "prepared"
        prep.mkdir(exist_ok=True)
        for i in range(1, num_prep + 1):
            (prep / f"{i:03d}.png").write_bytes(_png_bytes((i * 30, 120, 90)))
    if num_translated > 0:
        tr_dir = ch / "translated"
        tr_dir.mkdir(exist_ok=True)
        for i in range(1, num_translated + 1):
            (tr_dir / f"{i:03d}_ar.png").write_bytes(_png_bytes((30, i * 40, 200)))

    meta = {
        "title": f"Title {name}",
        "series": "Solo Test",
        "chapter": "1",
        "url": f"https://example.test/{name}",
        "lang": "kr",
        "category": "action",
        "cover_url": "https://example.test/cover.jpg",
        "auto_stitch": True,
        "stitch_manifest": {"prepared_count": num_prep},
    }
    if read_confirmed_at is not None:
        meta["read_confirmed_at"] = read_confirmed_at
    vault.write_json_locked(ch / "chapter_info.json", meta)

    if ocr_pages is not None:
        vault.write_json_locked(ch / "ocr_bubbles.json", ocr_pages)
    if translated_pages is not None:
        vault.write_json_locked(ch / "translated_bubbles.json", translated_pages)
    if prev_pages is not None:
        vault.write_json_locked(ch / "prev_translated_bubbles.json", prev_pages)

    if pack_vault:
        vault.pack_chapter_vault(ch, core_config.VALID_IMG_EXTS, drop_root_raw_if_prepared=False)
    return ch


def test_pipeline_state_detection_clean_partial_completed(env):
    cdir = env["captures_dir"]
    client = env["client"]

    _create_chapter(cdir, "ch_clean", num_raw=2)
    _create_chapter(
        cdir,
        "ch_ocr_only",
        num_raw=2,
        ocr_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": ""}]}],
    )
    _create_chapter(
        cdir,
        "ch_prev_only",
        num_raw=2,
        prev_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": "مرحبا"}]}],
    )
    _create_chapter(
        cdir,
        "ch_partial_pages",
        num_raw=4,
        num_translated=1,
        ocr_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": ""}]}],
        translated_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": "مرحبا"}]}],
    )
    _create_chapter(
        cdir,
        "ch_completed",
        num_raw=2,
        num_translated=2,
        ocr_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": ""}]}],
        translated_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": "مرحبا"}]}],
        pack_vault=True,
    )
    _create_chapter(
        cdir,
        "ch_read_confirmed",
        num_raw=2,
        num_translated=1,
        translated_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": "مرحبا"}]}],
        read_confirmed_at=1700000000.0,
    )

    list_resp = client.get("/api/captures")
    assert list_resp.status_code == 200
    by_folder = {ch["folder"]: ch for ch in list_resp.json()["chapters"]}

    assert by_folder["ch_clean"]["pipeline_state"] == "clean"
    assert by_folder["ch_ocr_only"]["pipeline_state"] == "partial"
    assert by_folder["ch_prev_only"]["pipeline_state"] == "partial"
    assert by_folder["ch_prev_only"]["has_prev_translations"] is True
    assert by_folder["ch_partial_pages"]["pipeline_state"] == "partial"
    assert by_folder["ch_completed"]["pipeline_state"] == "completed"
    assert by_folder["ch_completed"]["has_translated_vault"] is True
    assert by_folder["ch_read_confirmed"]["pipeline_state"] == "completed"

    detail_clean = client.get("/api/captures/ch_clean").json()
    assert detail_clean["pipeline_state"] == "clean"
    assert detail_clean["ocr_bubble_count"] == 0
    assert detail_clean["translated_bubble_count"] == 0

    detail_comp = client.get("/api/captures/ch_completed").json()
    assert detail_comp["pipeline_state"] == "completed"
    assert detail_comp["has_translated_vault"] is True
    assert detail_comp["ocr_bubble_count"] == 1
    assert detail_comp["translated_bubble_count"] == 1
    assert detail_comp["translated_pages_count"] == 2


def test_reset_pipeline_preserves_raw_cover_and_metadata(env):
    cdir = env["captures_dir"]
    client = env["client"]

    ch = _create_chapter(
        cdir,
        "ch_vaulted",
        num_raw=2,
        num_prep=2,
        num_translated=2,
        with_cover=True,
        ocr_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": ""}]}],
        translated_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": "مرحبا"}]}],
        prev_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "old", "translation": "قديم"}]}],
        pack_vault=True,
    )

    resp = client.post("/api/captures/ch_vaulted/reset-pipeline")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["pipeline_state"] == "clean"
    assert body["preserved_cover"] is True
    assert body["preserved_images"] == 2

    assert not (ch / "ocr_bubbles.json").exists()
    assert not (ch / "translated_bubbles.json").exists()
    assert not (ch / "prev_translated_bubbles.json").exists()

    vault_files = vault.list_vault_files(ch)
    assert any(f.startswith("cover.") for f in vault_files)
    assert not any(f.startswith("prepared/") for f in vault_files)
    assert not any(f.startswith("translated/") for f in vault_files)
    assert len([f for f in vault_files if "/" not in f and not f.startswith("cover.")]) == 2

    meta = core_storage.read_capture_json(ch / "chapter_info.json", {})
    assert meta["series"] == "Solo Test"
    assert meta["chapter"] == "1"
    assert meta["url"] == "https://example.test/ch_vaulted"
    assert meta["lang"] == "kr"
    assert meta["title"] == "Title ch_vaulted"
    assert meta["category"] == "action"
    assert meta["cover_url"] == "https://example.test/cover.jpg"
    assert "stitch_manifest" not in meta
    assert "auto_stitch" not in meta

    detail = client.get("/api/captures/ch_vaulted").json()
    assert detail["pipeline_state"] == "clean"
    assert detail["has_translated_vault"] is False


def test_reset_pipeline_promotes_prepared_when_compacted(env):
    cdir = env["captures_dir"]
    client = env["client"]

    ch = _create_chapter(
        cdir,
        "ch_compacted",
        num_raw=0,
        num_prep=3,
        num_translated=3,
        with_cover=True,
        ocr_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": ""}]}],
        translated_pages=[{"page_idx": 0, "filename": "001.png", "bubbles": [{"text": "안녕", "translation": "مرحبا"}]}],
        pack_vault=True,
    )

    resp = client.post("/api/captures/ch_compacted/reset-pipeline")
    assert resp.status_code == 200
    body = resp.json()
    assert body["preserved_images"] == 3
    assert body["preserved_cover"] is True

    vault_files = vault.list_vault_files(ch)
    assert not any(f.startswith("prepared/") for f in vault_files)
    assert not any(f.startswith("translated/") for f in vault_files)
    assert len([f for f in vault_files if "/" not in f and not f.startswith("cover.")]) == 3


def test_reset_rejected_with_409_when_job_active(env):
    cdir = env["captures_dir"]
    client = env["client"]
    _create_chapter(cdir, "ch_busy", num_raw=2)

    pipeline_progress.jobs["job123"] = {
        "job_id": "job123",
        "folder": "ch_busy",
        "status": "running",
        "_alive": True,
        "_cancel_event": threading.Event(),
    }

    resp = client.post("/api/captures/ch_busy/reset-pipeline")
    assert resp.status_code == 409

    job_resp = client.post(
        "/api/jobs/pipeline",
        json={
            "folder": "ch_busy",
            "lang": "kr",
            "reset_existing": True,
        },
    )
    assert job_resp.status_code == 409
