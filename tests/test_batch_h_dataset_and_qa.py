"""Focused tests for Batch H: FIX-04 (dataset vault & read-only summary) and FEAT-08 (flagged queue & edits sync)."""

import json
import os
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

import dataset_manager as dm
import routers.captures as captures_router
import routers.dataset as dataset_router
import scraper_bridge
import vault


def _setup_isolated_dataset(tmp_path: Path, monkeypatch):
    ds_root = tmp_path / "training_dataset"
    raw_root = ds_root / "dataset_raw"
    rec_dir = ds_root / "ocr_rec"
    rec_crops = rec_dir / "crops"
    det_dir = ds_root / "ocr_det"
    det_imgs = det_dir / "images"
    tr_dir = ds_root / "translation"
    samples_idx = ds_root / "samples.json"

    monkeypatch.setattr(dm, "DATASET_ROOT", ds_root)
    monkeypatch.setattr(dm, "RAW_ORGANIZED_ROOT", raw_root)
    monkeypatch.setattr(dm, "REC_DIR", rec_dir)
    monkeypatch.setattr(dm, "REC_CROPS_DIR", rec_crops)
    monkeypatch.setattr(dm, "DET_DIR", det_dir)
    monkeypatch.setattr(dm, "DET_IMGS_DIR", det_imgs)
    monkeypatch.setattr(dm, "TR_DIR", tr_dir)
    monkeypatch.setattr(dm, "SAMPLES_INDEX", samples_idx)
    return {
        "root": ds_root,
        "raw": raw_root,
        "rec": rec_dir,
        "crops": rec_crops,
        "det": det_dir,
        "det_imgs": det_imgs,
        "tr": tr_dir,
        "index": samples_idx,
    }


def _make_vault_chapter(captures_dir: Path, folder: str, pages: list, meta: dict) -> Path:
    ch_dir = captures_dir / folder
    prep_dir = ch_dir / "prepared"
    prep_dir.mkdir(parents=True, exist_ok=True)

    # Create a real synthetic PNG page
    img = np.full((240, 200, 3), 245, dtype=np.uint8)
    cv2.rectangle(img, (20, 20), (160, 100), (40, 40, 40), 2)
    img_path = prep_dir / "001.png"
    ok, buf = cv2.imencode(".png", img)
    assert ok
    img_path.write_bytes(buf.tobytes())

    vault.write_json_locked(ch_dir / "chapter_info.json", meta)
    vault.write_json_locked(ch_dir / "translated_bubbles.json", pages)
    vault.pack_chapter_vault(ch_dir, drop_root_raw_if_prepared=False)

    # Confirm loose image was packed and removed
    assert (ch_dir / vault.VAULT_FILENAME).exists()
    assert not img_path.exists()
    return ch_dir


def _setup_isolated_vault(tmp_path: Path, monkeypatch) -> Path:
    key_path = tmp_path / ".vault_key"
    key_path.write_bytes(b"test_vault_key_for_batch_h_0123456789")
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    monkeypatch.setattr(vault, "CAPTURES_DIR", captures_dir)
    return captures_dir


def test_dataset_manager_vault_packed_no_duplication_and_readonly_summary(tmp_path, monkeypatch):
    captures_dir = _setup_isolated_vault(tmp_path, monkeypatch)
    ds = _setup_isolated_dataset(tmp_path, monkeypatch)

    pages = [
        {
            "image": "prepared/001.png",
            "bubbles": [
                {
                    "id": 1,
                    "bubble_box": [20, 20, 160, 100],
                    "text": "안녕하세요",
                    "translation": "مرحبا",
                    "script": "korean",
                    "avg_score": 0.96,
                    "edited_by": "user",
                },
                {
                    "id": 2,
                    "bubble_box": [20, 120, 160, 200],
                    "text": "Hello",
                    "translation": "أهلاً",
                    "script": "en",
                    "avg_score": 0.91,
                },
            ],
        }
    ]
    ch_dir = _make_vault_chapter(
        captures_dir,
        "solo_ch01",
        pages,
        {"title": "Solo Ch 1", "series": "Solo", "chapter": "1", "lang": "kr"},
    )

    res = dm.collect_all_chapters(captures_dir)
    assert res["ok"] is True
    assert res["chapters_collected"] == 1
    assert res["rec_samples"] == 2
    assert res["det_pages"] == 1
    assert res["by_lang"]["KR"] == 1
    assert res["by_lang"]["EN"] == 1

    # Single canonical image storage (no duplicate crops/raw copies in dataset_raw/)
    assert len(list(ds["crops"].glob("*.png"))) == 2
    assert len(list(ds["det_imgs"].glob("*.png"))) == 1
    assert list(ds["raw"].rglob("*.png")) == []

    # get_dataset_summary must NOT rewrite manifests on read
    rec_gt = ds["rec"] / "rec_gt.txt"
    det_gt = ds["det"] / "det_gt.txt"
    pairs_f = ds["tr"] / "pairs.jsonl"
    assert rec_gt.exists() and det_gt.exists() and pairs_f.exists()

    old_ts = time.time() - 120
    for p in (rec_gt, det_gt, pairs_f):
        os.utime(p, (old_ts, old_ts))
    mtimes_before = {p: p.stat().st_mtime_ns for p in (rec_gt, det_gt, pairs_f)}

    summary = dm.get_dataset_summary(limit=50)
    assert summary["total_crops"] == 2
    assert summary["by_lang"]["KR"] == 1
    assert summary["by_lang"]["EN"] == 1
    mtimes_after = {p: p.stat().st_mtime_ns for p in (rec_gt, det_gt, pairs_f)}
    assert mtimes_after == mtimes_before

    # Deleting a single sample accurately decrements by_lang
    en_sample = next(s for s in summary["samples"] if s["lang"] == "EN")
    del_one = dm.delete_sample(en_sample["id"])
    assert del_one["ok"] is True
    assert del_one["by_lang"]["EN"] == 0
    assert del_one["by_lang"]["KR"] == 1

    # Deleting the chapter cleans up crops, det images, and dataset_raw/ chapter folder
    del_ch = dm.delete_chapter_from_dataset(ch_dir.name)
    assert del_ch["ok"] is True
    assert del_ch["removed_crops"] == 1
    assert list(ds["crops"].glob("*.png")) == []
    assert list(ds["det_imgs"].glob("*.png")) == []
    assert list(ds["raw"].rglob("ocr_rec.txt")) == []


def test_series_flagged_endpoint_reads_locked_chapters(tmp_path, monkeypatch):
    captures_dir = _setup_isolated_vault(tmp_path, monkeypatch)
    monkeypatch.setattr(captures_router, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(
        captures_router,
        "resolve_capture_dir",
        lambda folder: captures_dir / folder,
    )

    ch1 = captures_dir / "ch_01"
    ch1.mkdir()
    vault.write_json_locked(
        ch1 / "translated_bubbles.json",
        [
            {"image": "001.png", "bubbles": [{"text": "a", "needs_review": False}]},
            {
                "image": "002.png",
                "bubbles": [
                    {"text": "b", "needs_review": True, "edited_by": "user"},
                    {"text": "c", "needs_review": True},
                ],
            },
        ],
    )

    ch2 = captures_dir / "ch_02"
    ch2.mkdir()
    vault.write_json_locked(
        ch2 / "ocr_bubbles.json",
        [{"image": "001.png", "bubbles": [{"text": "x", "needs_review": True}]}],
    )

    client = TestClient(scraper_bridge.app)
    resp = client.get("/api/series/flagged", params={"folders": "ch_01,ch_02"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["total_flagged"] == 3
    assert data["chapters"]["ch_01"] == {
        "flagged": 2,
        "first_flagged_page_idx": 1,
        "manual_edits": 1,
    }
    assert data["chapters"]["ch_02"] == {
        "flagged": 1,
        "first_flagged_page_idx": 0,
        "manual_edits": 0,
    }


def test_sync_manual_edits_endpoint_deduplicates_and_skips_non_user(tmp_path, monkeypatch):
    captures_dir = _setup_isolated_vault(tmp_path, monkeypatch)
    ds = _setup_isolated_dataset(tmp_path, monkeypatch)
    monkeypatch.setattr(dataset_router, "CAPTURES_DIR", captures_dir)

    ch1 = captures_dir / "series_ch01"
    ch1.mkdir()
    vault.write_json_locked(ch1 / "chapter_info.json", {"lang": "kr"})
    vault.write_json_locked(
        ch1 / "translated_bubbles.json",
        [
            {
                "image": "001.png",
                "bubbles": [
                    {"text": "가자", "translation": "لنذهب", "script": "korean", "edited_by": "user"},
                    {"text": "가자", "translation": "لنذهب", "script": "korean", "edited_by": "user"},  # duplicate
                    {"text": "자동", "translation": "تلقائي", "script": "korean"},  # not user edited
                    {"text": "쾅", "translation": "بوم", "script": "korean", "edited_by": "user", "skip": True},
                ],
            }
        ],
    )

    ch2 = captures_dir / "series_ch02"
    ch2.mkdir()
    vault.write_json_locked(ch2 / "chapter_info.json", {"lang": "en"})
    vault.write_json_locked(
        ch2 / "translated_bubbles.json",
        [
            {
                "image": "001.png",
                "bubbles": [
                    {"text": "Stop!", "translation": "توقف!", "script": "en", "edited_by": "user"},
                ],
            }
        ],
    )

    client = TestClient(scraper_bridge.app)
    r1 = client.post("/api/dataset/sync-edits")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["ok"] is True
    assert d1["exported"] == 2
    assert d1["added"] == 2
    assert d1["total_pairs"] == 2

    pairs_lines = [
        json.loads(line)
        for line in (ds["tr"] / "pairs.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(pairs_lines) == 2
    assert {(x["src"], x["ar"]) for x in pairs_lines} == {("가자", "لنذهب"), ("Stop!", "توقف!")}

    # Repeat sync is idempotent
    r2 = client.post("/api/dataset/sync-edits")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["added"] == 0
    assert d2["total_pairs"] == 2
