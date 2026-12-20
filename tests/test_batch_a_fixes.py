"""Focused offline unit tests for Batch A fixes (FIX-01, FIX-02, FIX-03, FIX-06).

All tests use tmp_path and monkeypatch path constants so live data/ and root
tm_cache.json are never mutated.
"""

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

import gdrive_sync
import smart_stitcher as ss
import translator as tr
import typesetter
import vault
from core.pipeline import ocr_stage, typeset_stage
from routers import catalog as catalog_router


def _make_image_file(path: Path, size=(64, 64), color=(100, 120, 140), fmt="PNG") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format=fmt)
    return path.read_bytes()


# ---------------------------------------------------------------------------
# FIX-01: tm_cache path resolution, model-tagged keys, merge lock, series fallback
# ---------------------------------------------------------------------------

def test_fix01_ensure_tm_cache_path_migrates_legacy(tmp_path, monkeypatch):
    legacy = tmp_path / "tm_cache.json"
    target = tmp_path / "data" / "cache" / "tm_cache.json"
    legacy.write_text(json.dumps({"k1": "v1"}), encoding="utf-8")

    monkeypatch.setattr(tr, "LEGACY_TM_CACHE_PATH", str(legacy))
    monkeypatch.setattr(tr, "DEFAULT_TM_CACHE_PATH", str(target))

    resolved = tr.ensure_tm_cache_path(tr.DEFAULT_TM_CACHE_PATH)
    assert Path(resolved) == target
    assert target.exists()
    assert not legacy.exists()
    assert json.loads(target.read_text(encoding="utf-8")) == {"k1": "v1"}


def test_fix01_tm_key_and_translate_isolate_models():
    k_small = tr.tm_key("kr", "안녕하세요", model="Hy-MT3-1.8B")
    k_large = tr.tm_key("kr", "안녕하세요", model="Hy-MT3-7B")
    assert k_small != k_large

    cache = {k_small: "ترجمة صغيرة"}

    class FakePool:
        def __init__(self):
            self.calls = 0

        def post_json(self, path, payload):
            self.calls += 1
            return {
                "choices": [{"message": {"content": "ترجمة كبيرة"}}],
                "usage": {},
                "timings": {},
            }

    pool = FakePool()
    hit = tr.translate_one_instrumented(
        pool, 0, "안녕하세요", [], "kr", False, 120, None, cache, None, model="Hy-MT3-1.8B"
    )
    assert hit["cache_hit"] is True
    assert hit["ar"] == "ترجمة صغيرة"
    assert pool.calls == 0

    miss = tr.translate_one_instrumented(
        pool, 1, "안녕하세요", [], "kr", False, 120, None, cache, None, model="Hy-MT3-7B"
    )
    assert miss["cache_hit"] is False
    assert miss["ar"] == "ترجمة كبيرة"
    assert pool.calls == 1
    assert cache[k_small] == "ترجمة صغيرة"
    assert isinstance(cache[k_large], dict)
    assert tr.tm_entry_ar(cache[k_large]) == "ترجمة كبيرة"
    assert cache[k_large]["model"] == "Hy-MT3-7B"


def test_fix01_save_json_dict_merges_existing_entries(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy_tm_cache.json"
    cache_file = tmp_path / "data" / "cache" / "tm_cache.json"
    monkeypatch.setattr(tr, "LEGACY_TM_CACHE_PATH", str(legacy))
    monkeypatch.setattr(tr, "DEFAULT_TM_CACHE_PATH", str(cache_file))

    tr.save_json_dict(str(cache_file), {"a": "1", "b": "2"})
    tr.save_json_dict(str(cache_file), {"b": "20", "c": "3"})

    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved == {"a": "1", "b": "20", "c": "3"}


# ---------------------------------------------------------------------------
# FIX-02: _has_locked_vault_data scope, corrupt ZIP, WebP magic bytes, Drive safety
# ---------------------------------------------------------------------------

def test_fix02_has_locked_vault_data_scans_outside_captures(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir()
    index_path = tmp_path / "chapters_index.json"
    archived_dir = tmp_path / "archived_chapters"
    private_dir = tmp_path / "glossaries" / "private"

    monkeypatch.setattr(vault, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(vault, "CHAPTERS_INDEX_PATH", index_path)
    monkeypatch.setattr(vault, "ARCHIVED_CHAPTERS_DIR", archived_dir)
    monkeypatch.setattr(vault, "PRIVATE_GLOSSARIES_DIR", private_dir)

    assert vault._has_locked_vault_data() is False

    # 1. Locked chapters_index.json
    index_path.write_text(json.dumps({"_sflow_locked": 2, "payload": "x"}), encoding="utf-8")
    assert vault._has_locked_vault_data() is True
    index_path.unlink()
    assert vault._has_locked_vault_data() is False

    # 2. Locked file in archived_chapters/
    arch_file = archived_dir / "ep1" / "ocr_bubbles.json"
    arch_file.parent.mkdir(parents=True)
    arch_file.write_text(json.dumps({"_sflow_locked": 2, "payload": "y"}), encoding="utf-8")
    assert vault._has_locked_vault_data() is True
    arch_file.unlink()
    assert vault._has_locked_vault_data() is False

    # 3. Locked file in glossaries/private/
    priv_file = private_dir / "my_series.json"
    priv_file.parent.mkdir(parents=True)
    priv_file.write_text(json.dumps({"_sflow_locked": 2, "payload": "z"}), encoding="utf-8")
    assert vault._has_locked_vault_data() is True


def test_fix02_read_vault_file_handles_corrupt_zip(tmp_path):
    chapter_dir = tmp_path / "ch_corrupt"
    chapter_dir.mkdir()
    vault_path = chapter_dir / vault.VAULT_FILENAME
    # Starts with ZIP magic bytes but is truncated/corrupt
    vault_path.write_bytes(b"PK\x03\x04not-a-valid-zip-archive")

    assert vault.read_vault_file(chapter_dir, "001.webp") is None


def test_fix02_compress_to_webp_skips_reencode_on_webp_magic_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (20, 40, 60)).save(buf, format="WEBP", quality=80)
    webp_bytes = buf.getvalue()

    out_bytes, out_name = vault._compress_to_webp(webp_bytes, "prepared/001.png")
    assert out_bytes is webp_bytes
    assert out_name == "prepared/001.webp"


def test_fix02_gdrive_upload_fallback_only_on_404(tmp_path, monkeypatch):
    vault_file = tmp_path / "chapter_vault.sflow"
    vault_file.write_bytes(b"dummy")

    class HttpErrorLike(Exception):
        def __init__(self, status):
            super().__init__(f"HTTP {status}")
            self.resp = SimpleNamespace(status=status)

    def _make_service(update_exc):
        calls = {"update": 0, "create": 0}

        class FakeExec:
            def __init__(self, fn):
                self._fn = fn

            def execute(self):
                return self._fn()

        class FakeFiles:
            def update(self, **kwargs):
                calls["update"] += 1
                def _run():
                    raise update_exc
                return FakeExec(_run)

            def create(self, **kwargs):
                calls["create"] += 1
                return FakeExec(lambda: {"id": "new_id", "name": "ch.sflow", "size": 5})

        class FakeService:
            def files(self):
                return FakeFiles()

        return FakeService(), calls

    monkeypatch.setattr(gdrive_sync, "_ensure_folder", lambda service, name, parent_id=None: "fid")

    # Transient 500 error must NOT fall back to files().create()
    svc_500, calls_500 = _make_service(HttpErrorLike(500))
    monkeypatch.setattr(gdrive_sync, "_build_service", lambda: svc_500)
    with pytest.raises(HttpErrorLike):
        gdrive_sync.upload_or_replace_vault(vault_file, "Series", "ch1", existing_file_id="old_id")
    assert calls_500 == {"update": 1, "create": 0}

    # 404 (deleted on Drive) SHOULD fall back to files().create()
    svc_404, calls_404 = _make_service(HttpErrorLike(404))
    monkeypatch.setattr(gdrive_sync, "_build_service", lambda: svc_404)
    res = gdrive_sync.upload_or_replace_vault(vault_file, "Series", "ch1", existing_file_id="old_id")
    assert res["file_id"] == "new_id"
    assert res["replaced"] is False
    assert calls_404 == {"update": 1, "create": 1}


def test_fix02_sync_chapter_to_drive_merges_concurrent_meta(tmp_path, monkeypatch):
    ch_dir = tmp_path / "ch_drive_merge"
    ch_dir.mkdir()
    meta_path = ch_dir / "chapter_info.json"
    meta_path.write_text(json.dumps({"series": "MySeries", "lang": "kr"}), encoding="utf-8")
    (ch_dir / vault.VAULT_FILENAME).write_bytes(b"PK\x03\x04")

    monkeypatch.setattr(typeset_stage.gdrive_sync, "is_authorized", lambda: True)
    monkeypatch.setattr(typeset_stage.vault, "pack_chapter_vault", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(typeset_stage.vault, "list_vault_files", lambda *a, **k: ["001.webp"])
    monkeypatch.setattr(typeset_stage, "invalidate_captures_cache", lambda *a, **k: None)

    def fake_upload(**kwargs):
        # Simulate concurrent read confirmation written while Drive upload is in flight
        cur = json.loads(meta_path.read_text(encoding="utf-8"))
        cur["read_confirmed_at"] = 1234567890
        meta_path.write_text(json.dumps(cur), encoding="utf-8")
        return {"file_id": "drv_123", "replaced": False}

    monkeypatch.setattr(typeset_stage.gdrive_sync, "upload_or_replace_vault", fake_upload)

    res = typeset_stage.sync_chapter_to_drive_sync(ch_dir, expect_translated=False, force=True)
    assert res["ok"] is True

    final_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert final_meta["read_confirmed_at"] == 1234567890
    assert final_meta["drive_file_id"] == "drv_123"
    assert final_meta["drive_status"] == "synced_raw"


# ---------------------------------------------------------------------------
# FIX-03: Exclude cover.* from stitching/OCR/cleanup & preserve real extension
# ---------------------------------------------------------------------------

def test_fix03_stitcher_excludes_cover(tmp_path):
    in_dir = tmp_path / "ch_stitch"
    out_dir = in_dir / "prepared"
    _make_image_file(in_dir / "cover.jpg", size=(100, 150), color=(255, 0, 0), fmt="JPEG")
    _make_image_file(in_dir / "001.png", size=(100, 120), color=(0, 255, 0), fmt="PNG")

    manifest = ss.stitch_and_slice_chapter(str(in_dir), str(out_dir))
    assert manifest["source_count"] == 1
    assert manifest["prepared_count"] == 1


def test_fix03_cleanup_preserves_cover_image(tmp_path):
    ch_dir = tmp_path / "ch_cleanup"
    prep_dir = ch_dir / "prepared"
    _make_image_file(ch_dir / "cover.webp", size=(32, 32), fmt="WEBP")
    _make_image_file(ch_dir / "001.png", size=(32, 32), fmt="PNG")
    _make_image_file(prep_dir / "001.webp", size=(32, 32), fmt="WEBP")
    (ch_dir / "ocr_bubbles.json").write_text(
        json.dumps([{"image": str(prep_dir / "001.webp"), "bubbles": []}]),
        encoding="utf-8",
    )

    removed = ocr_stage.cleanup_redundant_raw_images(ch_dir)
    assert removed == 1
    assert not (ch_dir / "001.png").exists()
    assert (ch_dir / "cover.webp").exists()


def test_fix03_apply_cover_preserves_extension(tmp_path, monkeypatch):
    ch_dir = tmp_path / "captures" / "ch_cover"
    ch_dir.mkdir(parents=True)
    monkeypatch.setattr(catalog_router, "resolve_capture_dir", lambda name: ch_dir)
    monkeypatch.setattr(catalog_router, "invalidate_captures_cache", lambda *a, **k: None)
    monkeypatch.setattr(catalog_router.vault, "unpack_chapter_vault", lambda d: 0)
    monkeypatch.setattr(catalog_router.vault, "pack_chapter_vault", lambda d, exts: {"ok": True})

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 80, 160)).save(buf, format="WEBP")
    webp_bytes = buf.getvalue()

    (ch_dir / "cover.jpg").write_bytes(b"old")
    updated, first_url = catalog_router._apply_cover_to_folders_sync(["ch_cover"], webp_bytes, ".webp")
    assert updated == 1
    assert first_url == "/captures/ch_cover/cover.webp"
    assert (ch_dir / "cover.webp").read_bytes() == webp_bytes
    assert not (ch_dir / "cover.jpg").exists()


# ---------------------------------------------------------------------------
# FIX-06: typesetter skip flag, translation=None safety, save_image_safe error
# ---------------------------------------------------------------------------

def test_fix06_render_honors_skip_and_handles_none_translation(tmp_path, monkeypatch):
    src_img = tmp_path / "page.webp"
    out_img = tmp_path / "page_ar.webp"
    _make_image_file(src_img, size=(200, 200), color=(240, 240, 240), fmt="WEBP")

    cleaned_ids = []
    drawn_texts = []

    def fake_clean(img_bgr, bubble):
        cleaned_ids.append(bubble["id"])
        return None, False, True, False

    def fake_draw(draw, text, *args, **kwargs):
        drawn_texts.append(text)

    monkeypatch.setattr(typesetter, "clean_bubble_region", fake_clean)
    monkeypatch.setattr(typesetter, "draw_arabic_in_bubble", fake_draw)

    page_data = {
        "image": str(src_img),
        "bubbles": [
            {"id": 1, "bubble_box": [10, 10, 80, 50], "translation": "تجاهل", "skip": True},
            {"id": 2, "bubble_box": [10, 60, 80, 100], "translation": None},
            {"id": 3, "bubble_box": [10, 110, 180, 160], "translation": "مرحبا"},
        ],
    }

    typesetter.render_translated_image(page_data, str(out_img), font_path="unused.ttf")
    assert cleaned_ids == [3]
    assert drawn_texts == ["مرحبا"]
    assert out_img.exists()


def test_fix06_save_image_safe_raises_on_encode_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(typesetter.cv2, "imencode", lambda ext, img, params: (False, None))
    arr = np.zeros((16, 16, 3), dtype=np.uint8)
    with pytest.raises(RuntimeError, match="Failed to encode image"):
        typesetter.save_image_safe(arr, str(tmp_path / "fail.webp"))
