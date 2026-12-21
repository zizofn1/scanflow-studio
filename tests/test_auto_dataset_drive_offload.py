"""Offline unit tests for Google Drive offload of data/auto_dataset/ (tmp_path + mocked Drive only)."""

from __future__ import annotations

import base64
import json
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import dataset_manager as dm
import gdrive_sync
import routers.dataset as dataset_router


def _make_valid_zip(zip_path: Path, meta: dict) -> bytes:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    pad_bytes = b"\x00" * (12 * 1024)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("images/001.webp", pad_bytes)
        zf.writestr("ocr_bubbles.json", "[]")
        zf.writestr("chapter_info.json", json.dumps(meta, ensure_ascii=False))
    return zip_path.read_bytes()


def _make_tiny_png_data_url() -> str:
    rng = np.random.default_rng(7)
    img = rng.integers(0, 256, size=(64, 64, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return f"data:image/png;base64,{base64.b64encode(buf.tobytes()).decode('ascii')}"


@pytest.fixture
def offload_env(tmp_path: Path, monkeypatch):
    captures_dir = tmp_path / "captures"
    auto_dir = tmp_path / "auto_dataset"
    ds_root = tmp_path / "training_dataset"
    index_path = tmp_path / "auto_dataset_drive_index.json"
    sidecar_path = tmp_path / "dataset_categories_map.json"
    captures_dir.mkdir(parents=True)
    auto_dir.mkdir(parents=True)

    monkeypatch.setattr(core_config, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(core_config, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(core_config, "AUTO_DATASET_DRIVE_INDEX_PATH", index_path)
    monkeypatch.setattr(core_config, "DATASET_CATEGORIES_MAP_PATH", sidecar_path)
    monkeypatch.setattr(dataset_router, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(dataset_router, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(dm, "AUTO_DATASET_DRIVE_INDEX_PATH", index_path)
    monkeypatch.setattr(dm, "DATASET_CATEGORIES_MAP_PATH", sidecar_path)
    monkeypatch.setattr(dm, "DATASET_ROOT", ds_root)
    monkeypatch.setattr(dm, "RAW_ORGANIZED_ROOT", ds_root / "dataset_raw")
    monkeypatch.setattr(dm, "REC_DIR", ds_root / "ocr_rec")
    monkeypatch.setattr(dm, "REC_CROPS_DIR", ds_root / "ocr_rec" / "crops")
    monkeypatch.setattr(dm, "DET_DIR", ds_root / "ocr_det")
    monkeypatch.setattr(dm, "DET_IMGS_DIR", ds_root / "ocr_det" / "images")
    monkeypatch.setattr(dm, "TR_DIR", ds_root / "translation")
    monkeypatch.setattr(dm, "SAMPLES_INDEX", ds_root / "samples.json")

    app = FastAPI()
    app.include_router(dataset_router.router)
    client = TestClient(app)

    return {
        "client": client,
        "captures_dir": captures_dir,
        "auto_dir": auto_dir,
        "index_path": index_path,
        "sidecar_path": sidecar_path,
    }


def _mock_ok_uploader(zip_path: Path, rel_path: str, existing_file_id=None):
    sz = zip_path.stat().st_size
    md5, sha256 = gdrive_sync.compute_file_hashes(zip_path)
    return {
        "ok": True,
        "verified": True,
        "file_id": f"drv_{rel_path.replace('/', '_')}",
        "name": zip_path.name,
        "drive_folder_path": f"ScanFlow_AutoDataset/{Path(rel_path).parent.as_posix()}",
        "size_bytes": sz,
        "md5": md5,
        "sha256": sha256,
    }


def test_offload_success_updates_index_deletes_local_and_keeps_progress_no_double_count(offload_env):
    auto_dir = offload_env["auto_dir"]
    captures_dir = offload_env["captures_dir"]
    index_path = offload_env["index_path"]

    zp = auto_dir / "solo_leveling" / "ch01.zip"
    _make_valid_zip(
        zp,
        {
            "series": "Solo Leveling",
            "chapter": "1",
            "lang": "korean",
            "category": "action_fantasy",
            "total_pages": 10,
            "total_bubbles": 25,
            "url": "https://example.com/solo/1",
        },
    )
    orig_size = zp.stat().st_size

    # Step 1: upload without deleting local -> progress MUST still count exactly 1 chapter (no double-count)
    res_keep = dm.offload_single_archive_to_drive(
        zp, auto_dir, delete_local=False, index_path=index_path, uploader=_mock_ok_uploader
    )
    assert res_keep["ok"] is True
    assert res_keep["drive_status"] == "synced"
    assert res_keep["local_status"] == "full"
    assert res_keep["reclaimed_bytes"] == 0
    assert zp.is_file()

    prog_both = dm.get_category_progress(captures_dir, auto_dir, drive_index_path=index_path)
    assert prog_both["dataset_matrix"]["action_fantasy"]["chapters"]["kr"] == 1
    assert prog_both["totals"]["dataset"]["chapters"]["total"] == 1

    # Step 2: upload with delete_local=True -> local ZIP removed, index marked offloaded_deleted, progress still 1
    res_del = dm.offload_single_archive_to_drive(
        zp, auto_dir, delete_local=True, index_path=index_path, uploader=_mock_ok_uploader
    )
    assert res_del["ok"] is True
    assert res_del["local_status"] == "offloaded_deleted"
    assert res_del["reclaimed_bytes"] == orig_size
    assert not zp.exists()

    idx = dm.load_auto_dataset_drive_index(index_path=index_path)
    entry = idx["entries"]["solo_leveling/ch01.zip"]
    assert entry["drive_file_id"] == "drv_solo_leveling_ch01.zip"
    assert entry["local_status"] == "offloaded_deleted"
    assert entry["bubble_count"] == 25
    assert entry["category"] == "action_fantasy"

    prog_after = dm.get_category_progress(captures_dir, auto_dir, drive_index_path=index_path)
    assert prog_after["dataset_matrix"]["action_fantasy"]["chapters"]["kr"] == 1
    assert prog_after["totals"]["dataset"]["chapters"]["total"] == 1
    item = prog_after["dataset_series_by_category"]["action_fantasy"][0]
    assert item["drive_synced"] is True
    assert item["offloaded_chapters"] == 1


def test_offload_failure_or_bad_size_keeps_local_zip_untouched(offload_env):
    auto_dir = offload_env["auto_dir"]
    index_path = offload_env["index_path"]

    zp = auto_dir / "safe_series" / "ch02.zip"
    orig_bytes = _make_valid_zip(zp, {"series": "Safe Series", "chapter": "2", "lang": "en"})

    def _bad_size_uploader(zip_path: Path, rel_path: str, existing_file_id=None):
        return {"ok": True, "verified": True, "file_id": "abc", "size_bytes": 123}

    res1 = dm.offload_single_archive_to_drive(
        zp, auto_dir, delete_local=True, index_path=index_path, uploader=_bad_size_uploader
    )
    assert res1["ok"] is False
    assert res1["drive_status"] == "error"
    assert zp.is_file()
    assert zp.read_bytes() == orig_bytes
    assert dm.load_auto_dataset_drive_index(index_path=index_path)["entries"] == {}

    def _empty_id_uploader(zip_path: Path, rel_path: str, existing_file_id=None):
        return {"ok": True, "verified": True, "file_id": "", "size_bytes": zip_path.stat().st_size}

    res2 = dm.offload_single_archive_to_drive(
        zp, auto_dir, delete_local=True, index_path=index_path, uploader=_empty_id_uploader
    )
    assert res2["ok"] is False
    assert zp.is_file()
    assert zp.read_bytes() == orig_bytes


def test_skip_existing_skips_drive_only_chapter(offload_env, monkeypatch):
    client = offload_env["client"]
    index_path = offload_env["index_path"]

    dm.upsert_auto_dataset_drive_entry(
        "devouring_domain/ch53.zip",
        {
            "series": "Devouring Domain",
            "series_key": dm.normalize_auto_series_key("Devouring Domain"),
            "chapter": "ch53",
            "lang": "en",
            "category": "action_fantasy",
            "total_pages": 14,
            "bubble_count": 48,
            "drive_file_id": "drv_53",
            "size_bytes": 99999,
            "local_status": "offloaded_deleted",
        },
        index_path=index_path,
    )

    def _fail_ocr(*args, **kwargs):
        raise AssertionError("OCR should not run when chapter is already on Drive")

    monkeypatch.setattr(dataset_router, "_auto_collect_ocr_and_compress", _fail_ocr)

    resp = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "Devouring Domain Ch.53",
            "series": "Devouring Domain",
            "chapter": "53",
            "lang": "en",
            "skip_existing": True,
            "images": [{"url": "https://example.com/1.jpg"}],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["skipped"] is True
    assert data["source"] == "drive"
    assert data["drive_file_id"] == "drv_53"
    assert data["total_bubbles"] == 48


def test_v1_never_mutated_and_requires_explicit_delete_local_v1(offload_env):
    auto_dir = offload_env["auto_dir"]
    index_path = offload_env["index_path"]
    captures_dir = offload_env["captures_dir"]

    v1_zip = auto_dir / "v1" / "en_eleceed" / "ch01.zip"
    orig_bytes = _make_valid_zip(v1_zip, {"series": "en_eleceed", "chapter": "1", "lang": "ch"})
    dm.set_sidecar_series_category("v1/en_eleceed", "action_fantasy", source="manual")

    # Even with delete_local=True, v1/ ZIP MUST stay locally unless delete_local_v1=True
    res_keep = dm.offload_auto_dataset_batch(
        auto_dir,
        dry_run=False,
        include_v1=True,
        delete_local=True,
        delete_local_v1=False,
        index_path=index_path,
        uploader=_mock_ok_uploader,
    )
    assert res_keep["ok"] is True
    assert res_keep["uploaded_count"] == 1
    assert res_keep["deleted_local_count"] == 0
    assert v1_zip.is_file()
    assert v1_zip.read_bytes() == orig_bytes

    # Explicit opt-in delete_local_v1=True deletes the verified local v1/ ZIP without re-uploading
    res_del = dm.offload_auto_dataset_batch(
        auto_dir,
        dry_run=False,
        include_v1=True,
        delete_local=True,
        delete_local_v1=True,
        index_path=index_path,
        uploader=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should resume and skip re-upload")),
    )
    assert res_del["ok"] is True
    assert res_del["skipped_already_synced"] == 1
    assert res_del["deleted_local_count"] == 1
    assert not v1_zip.exists()

    # Sidecar category for v1/ still resolves seamlessly after local deletion
    prog = dm.get_category_progress(captures_dir, auto_dir, drive_index_path=index_path)
    assert prog["dataset_matrix"]["action_fantasy"]["chapters"]["en"] == 1


def test_process_chapter_auto_offloads_when_authorized_and_pending_when_offline(offload_env, monkeypatch):
    client = offload_env["client"]
    auto_dir = offload_env["auto_dir"]
    data_url = _make_tiny_png_data_url()

    class _FakeOCR:
        def process_image(self, path, debug_out_path=None):
            return {"image": Path(path).name, "num_bubbles": 3, "bubbles": []}

    monkeypatch.setattr(dataset_router, "get_ocr_engine", lambda *a, **kw: _FakeOCR())

    # Case 1: Drive offline -> keep local ZIP with drive_status="pending"
    monkeypatch.setattr(gdrive_sync, "is_authorized", lambda: False)
    r_pending = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "Offline Series Ch.1",
            "series": "Offline Series",
            "chapter": "1",
            "lang": "kr",
            "auto_stitch": False,
            "images": [{"data_url": data_url}],
        },
    )
    assert r_pending.status_code == 200
    assert r_pending.json()["drive_status"] == "pending"
    assert (auto_dir / "offline_series" / "ch01.zip").is_file()

    # Case 2: Drive authorized -> upload, verify, delete local ZIP
    monkeypatch.setattr(gdrive_sync, "is_authorized", lambda: True)
    monkeypatch.setattr(gdrive_sync, "upload_auto_dataset_archive", _mock_ok_uploader)
    r_ok = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "Online Series Ch.2",
            "series": "Online Series",
            "chapter": "2",
            "lang": "kr",
            "auto_stitch": False,
            "images": [{"data_url": data_url}],
        },
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["drive_status"] == "synced"
    assert body["local_status"] == "offloaded_deleted"
    assert body["reclaimed_bytes"] > 0
    assert not (auto_dir / "online_series" / "ch02.zip").exists()

    # List endpoint still reports the offloaded archive (0 MB local)
    lst = client.get("/api/auto-collector/list").json()
    by_ser = {item["series"]: item for item in lst["items"]}
    assert "online_series" in by_ser
    assert by_ser["online_series"]["drive_synced"] is True
    assert by_ser["online_series"]["local_status"] == "offloaded_deleted"


def test_drive_status_and_offload_endpoints_dry_run_and_execute(offload_env, monkeypatch):
    client = offload_env["client"]
    auto_dir = offload_env["auto_dir"]

    _make_valid_zip(auto_dir / "direct_a" / "ch01.zip", {"series": "Direct A", "chapter": "1", "lang": "kr"})
    _make_valid_zip(auto_dir / "v1" / "en_b" / "ch01.zip", {"series": "en_b", "chapter": "1", "lang": "ch"})

    monkeypatch.setattr(gdrive_sync, "is_authorized", lambda: True)
    monkeypatch.setattr(gdrive_sync, "upload_auto_dataset_archive", _mock_ok_uploader)

    st = client.get("/api/dataset/drive-status")
    assert st.status_code == 200
    assert st.json()["local_total_count"] == 2
    assert st.json()["local_direct_count"] == 1
    assert st.json()["local_v1_count"] == 1

    dry = client.post("/api/dataset/offload-to-drive?dry_run=true&include_v1=true&delete_local=true")
    assert dry.status_code == 200
    assert dry.json()["dry_run"] is True
    assert dry.json()["to_upload_count"] == 2
    assert (auto_dir / "direct_a" / "ch01.zip").is_file()
    assert (auto_dir / "v1" / "en_b" / "ch01.zip").is_file()

    exe = client.post(
        "/api/dataset/offload-to-drive?dry_run=false&include_v1=true&delete_local=true&delete_local_v1=false"
    )
    assert exe.status_code == 200
    assert exe.json()["uploaded_count"] == 2
    assert exe.json()["deleted_local_count"] == 1
    assert not (auto_dir / "direct_a" / "ch01.zip").exists()
    assert (auto_dir / "v1" / "en_b" / "ch01.zip").is_file()
