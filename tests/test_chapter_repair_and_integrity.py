"""Offline unit tests for image completeness checks, in-place re-import, and smart repair merge."""

import io

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import core.captures_cache as captures_cache
import core.config as core_config
import core.storage as core_storage
import dataset_manager as dm
import gdrive_sync
import routers.captures as captures_router
import vault
from core.pipeline.repair_merge import match_and_reuse_translations, recover_missed_ocr_bubbles


def _make_valid_png(width: int = 200, height: int = 300, color=(120, 140, 180)) -> bytes:
    """Create a valid PNG larger than 1 KB with dimensions >= 100x100."""
    rng = np.random.default_rng(42)
    arr = rng.integers(0, 255, size=(height, width, 3), dtype=np.uint8)
    arr[:10, :, :] = np.array(color, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    data = buf.getvalue()
    assert len(data) > 1024
    return data


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True)
    discover_path = tmp_path / "discover_sources.json"
    chapters_idx_path = tmp_path / "chapters_index.json"
    vault_key_path = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir)
    for mod in (core_config, core_storage):
        monkeypatch.setattr(mod, "DISCOVER_SOURCES_PATH", discover_path)
        monkeypatch.setattr(mod, "CHAPTERS_INDEX_PATH", chapters_idx_path)

    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )
    monkeypatch.setattr(dm, "get_dataset_folders_set", lambda: set())
    monkeypatch.setattr(gdrive_sync, "is_authorized", lambda: False)
    captures_cache.invalidate_captures_cache(None, captures_dir)

    app = FastAPI()
    app.include_router(captures_router.router)
    return {"app": app, "captures_dir": captures_dir}


def test_import_completeness_check_complete_vs_partial_and_corrupt(isolated_app, monkeypatch):
    valid_png = _make_valid_png(180, 240)

    async def _fake_sleep(_delay):
        return None

    async def _fetch_all_ok(client, url, referer="", min_bytes=200):
        return valid_png, "image/png", ".png"

    monkeypatch.setattr(captures_router.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fetch_all_ok)

    client = TestClient(isolated_app["app"])
    resp_ok = client.post(
        "/api/chapters/import",
        json={
            "title": "Complete Ch",
            "url": "https://example.com/ch1",
            "lang": "en",
            "series": "Integrity Demo",
            "chapter": "1",
            "images": [
                {"url": "https://cdn.example/1.png"},
                {"url": "https://cdn.example/2.png"},
            ],
        },
    )
    assert resp_ok.status_code == 200
    body_ok = resp_ok.json()
    integ_ok = body_ok["images_integrity"]
    assert integ_ok["complete"] is True
    assert integ_ok["requested"] == 2
    assert integ_ok["saved"] == 2
    assert integ_ok["failed"] == 0
    assert integ_ok["corrupt"] == 0
    assert body_ok["capture"]["images_incomplete"] is False

    # Partial failure -> incomplete = True
    async def _fetch_partial(client, url, referer="", min_bytes=200):
        if url.endswith("3.png"):
            return None
        return valid_png, "image/png", ".png"

    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fetch_partial)
    resp_part = client.post(
        "/api/chapters/import",
        json={
            "title": "Partial Ch",
            "url": "https://example.com/ch2",
            "lang": "en",
            "series": "Integrity Demo",
            "chapter": "2",
            "images": [
                {"url": "https://cdn.example/1.png"},
                {"url": "https://cdn.example/2.png"},
                {"url": "https://cdn.example/3.png"},
            ],
        },
    )
    assert resp_part.status_code == 200
    body_part = resp_part.json()
    integ_part = body_part["images_integrity"]
    assert integ_part["complete"] is False
    assert integ_part["failed"] == 1
    assert integ_part["saved"] == 2
    assert body_part["capture"]["images_incomplete"] is True

    # Corrupt / tiny image -> corrupt > 0 and complete = False
    async def _fetch_corrupt(client, url, referer="", min_bytes=200):
        if url.endswith("2.png"):
            return b"not-a-valid-image" * 80, "image/png", ".png"
        return valid_png, "image/png", ".png"

    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fetch_corrupt)
    resp_bad = client.post(
        "/api/chapters/import",
        json={
            "title": "Corrupt Ch",
            "url": "https://example.com/ch3",
            "lang": "en",
            "series": "Integrity Demo",
            "chapter": "3",
            "images": [
                {"url": "https://cdn.example/1.png"},
                {"url": "https://cdn.example/2.png"},
            ],
        },
    )
    assert resp_bad.status_code == 200
    integ_bad = resp_bad.json()["images_integrity"]
    assert integ_bad["complete"] is False
    assert integ_bad["corrupt"] == 1


def test_reimport_images_snapshots_prev_preserves_cover_and_metadata(isolated_app, monkeypatch):
    captures_dir = isolated_app["captures_dir"]
    folder = "demo_ch1"
    ch_dir = captures_dir / folder
    (ch_dir / "prepared").mkdir(parents=True)
    (ch_dir / "translated").mkdir(parents=True)

    old_png = _make_valid_png(150, 200, (10, 10, 10))
    cover_png = _make_valid_png(160, 220, (200, 10, 10))
    new_png = _make_valid_png(200, 260, (20, 200, 20))

    (ch_dir / "001.png").write_bytes(old_png)
    (ch_dir / "cover.png").write_bytes(cover_png)
    (ch_dir / "prepared" / "001.png").write_bytes(old_png)
    (ch_dir / "translated" / "001_ar.webp").write_bytes(old_png)

    vault.write_json_locked(
        ch_dir / "chapter_info.json",
        {
            "title": "Demo Chapter 1",
            "series": "Demo Series",
            "chapter": "1",
            "url": "https://example.com/demo/ch1",
            "lang": "kr",
            "read_confirmed_at": 1700000000.0,
        },
    )
    prev_bubbles = [
        {
            "image": "001.png",
            "bubbles": [
                {"id": 1, "bubble_box": [10, 10, 100, 50], "text": "안녕하세요", "translation": "مرحبا", "edited_by": "user"}
            ],
        }
    ]
    vault.write_json_locked(ch_dir / "translated_bubbles.json", prev_bubbles)
    vault.pack_chapter_vault(ch_dir, core_config.VALID_IMG_EXTS)

    async def _fake_sleep(_delay):
        return None

    async def _fetch_new(client, url, referer="", min_bytes=200):
        return new_png, "image/png", ".png"

    monkeypatch.setattr(captures_router.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fetch_new)

    client = TestClient(isolated_app["app"])
    resp = client.post(
        f"/api/captures/{folder}/reimport-images",
        json={
            "images": [
                "https://cdn.example/new1.png",
                "https://cdn.example/new2.png",
            ],
            "referer": "https://example.com/demo/ch1",
            "chapter_url": "https://example.com/demo/ch1",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["has_prev_translations"] is True
    assert body["saved_count"] == 2
    assert body["images_integrity"]["complete"] is True

    # Previous translations snapshotted (vault-locked)
    snap_path = ch_dir / "prev_translated_bubbles.json"
    assert snap_path.exists()
    assert vault.read_json_locked(snap_path) == prev_bubbles

    # Metadata preserved
    meta_after = vault.read_json_locked(ch_dir / "chapter_info.json")
    assert meta_after["series"] == "Demo Series"
    assert meta_after["chapter"] == "1"
    assert meta_after["url"] == "https://example.com/demo/ch1"
    assert meta_after["lang"] == "kr"
    assert meta_after["read_confirmed_at"] == 1700000000.0
    assert meta_after["images_integrity"]["complete"] is True

    # Stale prepared/ & translated/ removed, cover.* preserved
    all_files = set(vault.list_vault_files(ch_dir))
    assert any(f.startswith("cover.") for f in all_files)
    assert not any(f.startswith("prepared/") for f in all_files)
    assert not any(f.startswith("translated/") for f in all_files)
    assert len([f for f in all_files if "/" not in f and not f.startswith("cover.")]) == 2


def test_reimport_images_does_not_delete_existing_on_cdn_blocked(isolated_app, monkeypatch):
    captures_dir = isolated_app["captures_dir"]
    folder = "protected_ch"
    ch_dir = captures_dir / folder
    ch_dir.mkdir(parents=True)
    orig_png = _make_valid_png(140, 200, (50, 50, 200))
    (ch_dir / "001.png").write_bytes(orig_png)
    vault.write_json_locked(ch_dir / "chapter_info.json", {"title": "Protected", "url": "https://example.com/p"})
    vault.pack_chapter_vault(ch_dir, core_config.VALID_IMG_EXTS)
    before_files = sorted(vault.list_vault_files(ch_dir))

    async def _fake_sleep(_delay):
        return None

    async def _fetch_fail(client, url, referer="", min_bytes=200):
        return None

    monkeypatch.setattr(captures_router.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fetch_fail)

    client = TestClient(isolated_app["app"])
    resp = client.post(
        f"/api/captures/{folder}/reimport-images",
        json={"images": ["https://blocked.cdn/1.png", "https://blocked.cdn/2.png"]},
    )
    assert resp.status_code == 502
    assert resp.headers.get("X-Import-Error-Code") == "cdn_blocked"
    assert sorted(vault.list_vault_files(ch_dir)) == before_files


def test_match_and_reuse_translations_exact_fuzzy_and_shifted_pages():
    prev_pages = [
        {
            "image": "001.png",
            "bubbles": [
                {"id": 1, "bubble_box": [10, 10, 100, 40], "text": "Hello!", "translation": "مرحبا 1", "edited_by": "user"},
                {"id": 2, "bubble_box": [10, 100, 200, 140], "text": "What are you doing here today?", "translation": "ماذا تفعل هنا اليوم؟", "is_sfx": False, "skip": False, "needs_review": False},
                {"id": 3, "bubble_box": [10, 200, 100, 240], "text": "Hello!", "translation": "مرحبا 2"},
            ],
        }
    ]
    new_ocr_pages = [
        {
            "image": "001.png",
            "bubbles": [
                {"id": 1, "bubble_box": [12, 12, 102, 42], "text": "Hello!"},
            ],
        },
        {
            "image": "002.png",
            "bubbles": [
                {"id": 1, "bubble_box": [10, 30, 210, 70], "text": "What are you doing here today"},  # minor OCR drift
                {"id": 2, "bubble_box": [10, 120, 180, 160], "text": "Wait, I remember this place!"},  # brand new
                {"id": 3, "bubble_box": [10, 220, 100, 260], "text": "Hello!"},
            ],
        },
    ]

    alignment = match_and_reuse_translations(prev_pages, new_ocr_pages)
    assert alignment["reused_count"] == 3
    assert alignment["newly_translated_needed"] == 1

    b_p0_0 = new_ocr_pages[0]["bubbles"][0]
    assert b_p0_0["reused_from_prev"] is True
    assert b_p0_0["translation"] == "مرحبا 1"
    assert b_p0_0["edited_by"] == "user"

    b_p1_0 = new_ocr_pages[1]["bubbles"][0]
    assert b_p1_0["reused_from_prev"] is True
    assert b_p1_0["translation"] == "ماذا تفعل هنا اليوم؟"

    b_p1_1 = new_ocr_pages[1]["bubbles"][1]
    assert not b_p1_1.get("reused_from_prev")
    assert "translation" not in b_p1_1

    b_p1_2 = new_ocr_pages[1]["bubbles"][2]
    assert b_p1_2["reused_from_prev"] is True
    assert b_p1_2["translation"] == "مرحبا 2"


def test_recover_missed_ocr_bubbles_crops_between_neighbors_and_maps_bbox():
    prev_pages = [
        {
            "image": "001.png",
            "bubbles": [
                {"id": 1, "bubble_box": [20, 20, 200, 80], "text": "First line here", "translation": "السطر الأول"},
                {"id": 2, "bubble_box": [30, 150, 210, 200], "text": "Hidden middle bubble", "translation": "الفقاعة المخفية"},
                {"id": 3, "bubble_box": [20, 320, 200, 380], "text": "Last line here", "translation": "السطر الأخير"},
            ],
        }
    ]
    new_ocr_pages = [
        {
            "image": "001.png",
            "bubbles": [
                {"id": 1, "bubble_box": [20, 20, 200, 80], "text": "First line here"},
                {"id": 2, "bubble_box": [20, 320, 200, 380], "text": "Last line here"},
            ],
        }
    ]

    alignment = match_and_reuse_translations(prev_pages, new_ocr_pages)
    assert alignment["reused_count"] == 2

    page_img = np.full((500, 300, 3), 255, dtype=np.uint8)
    seen_crops = []

    def _loader(page_idx: int):
        assert page_idx == 0
        return page_img

    def _mock_ocr(crop, min_score=0.30):
        seen_crops.append((crop.shape, min_score))
        # Crop starts at y_top = 80 - 16 = 64 -> bubble at full-page y=[150, 200] is crop y=[86, 136]
        return [
            {
                "text": "Hidden midle buble",  # fuzzy match (< 0.75 or >= 0.55)
                "bubble_box": [30, 86, 210, 136],
            }
        ]

    stats = recover_missed_ocr_bubbles(
        prev_pages,
        new_ocr_pages,
        alignment,
        _loader,
        _mock_ocr,
        min_score=0.30,
        fuzzy_threshold=0.55,
        pad_px=16,
    )

    assert len(seen_crops) == 1
    assert seen_crops[0][1] == pytest.approx(0.30)
    # Strip should be from y=64 to y=336 => height 272
    assert seen_crops[0][0][0] == 272

    assert stats["reused_count"] == 2
    assert stats["recovered_ocr_count"] == 1
    assert stats["unrecovered_prev_count"] == 0

    bubbles = new_ocr_pages[0]["bubbles"]
    assert len(bubbles) == 3
    assert new_ocr_pages[0]["num_bubbles"] == 3
    mid = bubbles[1]
    assert mid["bubble_box"] == [30, 150, 210, 200]
    assert mid["translation"] == "الفقاعة المخفية"
    assert mid["recovered_from_prev"] is True
    assert mid["reused_from_prev"] is True
    assert [b["id"] for b in bubbles] == [1, 2, 3]
