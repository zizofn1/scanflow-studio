"""Unit tests for Auto-Collector skip_existing behavior (tmp_path only)."""

import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

import core.config as core_config
import routers.dataset as dataset_router
import scraper_bridge


def _create_existing_archive(auto_dir: Path, series_slug: str, filename: str, meta: dict) -> Path:
    target = auto_dir / series_slug / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("chapter_info.json", json.dumps(meta, ensure_ascii=False))
    return target


def test_process_chapter_skip_existing_true_skips_without_download_or_ocr(tmp_path, monkeypatch):
    auto_dir = tmp_path / "auto_dataset"
    monkeypatch.setattr(core_config, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(dataset_router, "AUTO_DATASET_DIR", auto_dir)

    _create_existing_archive(
        auto_dir,
        "solo_leveling",
        "ch05.zip",
        {
            "series": "Solo Leveling",
            "chapter": "5",
            "category": "action",
            "total_pages": 12,
            "total_bubbles": 34,
        },
    )

    async def _fail_fetch(*args, **kwargs):
        raise AssertionError("fetch_image_bytes_smart should not be called when skipping")

    def _fail_ocr(*args, **kwargs):
        raise AssertionError("_auto_collect_ocr_and_compress should not be called when skipping")

    monkeypatch.setattr(dataset_router, "fetch_image_bytes_smart", _fail_fetch)
    monkeypatch.setattr(dataset_router, "_auto_collect_ocr_and_compress", _fail_ocr)

    client = TestClient(scraper_bridge.app)
    resp = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "Solo Leveling Ch.5",
            "url": "https://example.com/solo-leveling/chapter-5",
            "series": "Solo Leveling",
            "chapter": "5",
            "lang": "kr",
            "skip_existing": True,
            "images": [{"url": "https://example.com/1.jpg"}],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["skipped"] is True
    assert data["series"] == "solo_leveling"
    assert data["filename"] == "ch05.zip"
    assert data["total_pages"] == 12
    assert data["total_bubbles"] == 34
    assert data["zip_bytes"] > 0
    assert list((auto_dir / "solo_leveling").glob("_work_*")) == []


def test_process_chapter_skip_existing_defaults_to_true(tmp_path, monkeypatch):
    auto_dir = tmp_path / "auto_dataset"
    monkeypatch.setattr(core_config, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(dataset_router, "AUTO_DATASET_DIR", auto_dir)

    _create_existing_archive(
        auto_dir,
        "solo_leveling",
        "ch05.zip",
        {"series": "Solo Leveling", "chapter": "5", "total_pages": 8, "total_bubbles": 19},
    )

    client = TestClient(scraper_bridge.app)
    resp = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "Solo Leveling Ch.5",
            "series": "Solo Leveling",
            "chapter": "5",
            "lang": "kr",
            "images": [{"url": "https://example.com/1.jpg"}],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["skipped"] is True
    assert data["filename"] == "ch05.zip"


def test_process_chapter_skip_existing_false_does_not_skip(tmp_path, monkeypatch):
    auto_dir = tmp_path / "auto_dataset"
    monkeypatch.setattr(core_config, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(dataset_router, "AUTO_DATASET_DIR", auto_dir)

    _create_existing_archive(
        auto_dir,
        "solo_leveling",
        "ch05.zip",
        {"series": "Solo Leveling", "chapter": "5", "total_pages": 8, "total_bubbles": 19},
    )

    client = TestClient(scraper_bridge.app)
    resp = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "Solo Leveling Ch.5",
            "series": "Solo Leveling",
            "chapter": "5",
            "lang": "kr",
            "skip_existing": False,
            "images": [],
        },
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "No images provided"
