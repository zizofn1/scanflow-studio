"""Regression tests for Batch 1 (v1.34.2) core backend & pipeline bug fixes."""

import io
import json
import struct
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.models import LangEnum, TranslateRequest
from core.pipeline import ocr_stage, progress, typeset_stage
import gdrive_sync


def test_gdrive_extract_json_uses_build_service(tmp_path):
    """extract_json_files_from_drive_zip must call _build_service (not undefined _get_service)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("chapter_info.json", json.dumps({"title": "Ch 1"}))
    raw_zip = buf.getvalue()

    mock_creds = MagicMock(token="tok")
    mock_service = MagicMock()
    mock_service.files.return_value.get.return_value.execute.return_value = {"size": str(len(raw_zip))}

    def fake_range_get(_fid, start, end, token=None, timeout=30.0):
        return raw_zip[start : end + 1]

    with (
        patch.object(gdrive_sync, "_load_credentials", return_value=mock_creds),
        patch.object(gdrive_sync, "_build_service", return_value=mock_service) as m_build,
        patch.object(gdrive_sync, "_drive_range_get", side_effect=fake_range_get),
    ):
        res = gdrive_sync.extract_json_files_from_drive_zip("fid123", tmp_path, file_size=0)

    m_build.assert_called_once()
    assert "chapter_info.json" in res["extracted"]
    assert (tmp_path / "chapter_info.json").exists()


def test_is_any_pipeline_job_active_includes_paused():
    jid = "_test_paused_job_v134"
    with progress._jobs_lock:
        progress.jobs[jid] = {"job_id": jid, "status": "paused", "_alive": True}
    try:
        assert progress.is_any_pipeline_job_active() is True
        with progress._jobs_lock:
            progress.jobs[jid]["_alive"] = False
        assert progress.is_any_pipeline_job_active() is False
    finally:
        with progress._jobs_lock:
            progress.jobs.pop(jid, None)


def test_verify_translated_chapter_skips_skip_sfx_and_noise(tmp_path):
    """skip=True, is_sfx=True (empty AR), and isolated OCR noise should not count as bad bubbles."""
    tr_dir = tmp_path / "translated"
    tr_dir.mkdir()
    (tr_dir / "001.webp").write_bytes(b"RIFF")

    pages = [
        {
            "image": "001.webp",
            "bubbles": [
                {"text": "Hello friend", "translation": "مرحبا يا صديقي", "skip": False},
                {"text": "Some ignored watermark", "translation": "", "skip": True},
                {"text": "WHOOSH", "translation": "", "is_sfx": True},
                {"text": "!", "translation": ""},
            ],
        }
    ]
    (tmp_path / "translated_bubbles.json").write_text(json.dumps(pages), encoding="utf-8")

    fake_eng = MagicMock()
    fake_eng.process_image.return_value = {"bubbles": []}
    with patch.object(typeset_stage, "get_ocr_engine", return_value=fake_eng):
        ok, msg = typeset_stage.verify_translated_chapter_for_drive(tmp_path)

    assert ok is True, msg


def test_auto_detect_chapter_lang_falls_back_to_prepared(tmp_path):
    prep = tmp_path / "prepared"
    prep.mkdir()
    (prep / "001.webp").write_bytes(b"img")

    fake_eng = MagicMock()
    fake_eng.process_image.return_value = {"bubbles": [{"text": "안녕하세요"}]}
    with patch.object(ocr_stage, "get_ocr_engine", return_value=fake_eng):
        lang = ocr_stage.auto_detect_chapter_lang(tmp_path, {})

    assert lang is LangEnum.KR
    fake_eng.process_image.assert_called_once()


def test_flagged_only_skips_cross_results_bleed_and_clears_stale_reason(tmp_path):
    """When flagged_only=True, two non-adjacent flagged bubbles shouldn't trigger cross-bleed check."""
    pages = [
        {
            "image": "001.webp",
            "bubbles": [
                {
                    "text": "Flagged one",
                    "translation": "قديم",
                    "needs_review": True,
                    "review_reason": "old_reason",
                },
                {
                    "text": "Normal ok bubble",
                    "translation": "عادي تماما",
                    "needs_review": False,
                },
                {
                    "text": "Normal ok bubble 2",
                    "translation": "عادي ايضا",
                    "needs_review": False,
                },
                {
                    "text": "Flagged two",
                    "translation": "قديم",
                    "needs_review": True,
                    "review_reason": "old_reason_2",
                },
            ],
        }
    ]
    (tmp_path / "translated_bubbles.json").write_text(json.dumps(pages), encoding="utf-8")
    (tmp_path / "chapter_info.json").write_text(json.dumps({"lang": "en"}), encoding="utf-8")

    import translator as tr
    from core.pipeline import translate_stage

    def fake_tr_one(pool, idx, text, prev_ctx, b_lang, use_ctx, max_ctx_chars, glossary, tm_cache, tm_lock, model="", **kw):
        return {
            "id": idx,
            "src": text,
            "ar": "مرحبا بك",
            "bypassed": False,
            "cache_hit": False,
            "error": None,
            "needs_review": False,
            "is_sfx": False,
        }

    fake_pool = MagicMock()
    with (
        patch.object(translate_stage, "ensure_llm_running"),
        patch.object(tr, "ThreadLocalHTTPPool", return_value=fake_pool),
        patch.object(tr, "fetch_server_info", return_value={"model": "test", "total_slots": 2}),
        patch.object(tr, "translate_one_instrumented", side_effect=fake_tr_one),
        patch.object(tr, "has_context_bleed", side_effect=AssertionError("should not run bleed check on flagged_only")),
        patch.object(tr, "save_json_dict"),
        patch.object(tr, "load_json_dict", return_value={}),
        patch.object(tr, "ensure_tm_cache_path", return_value=str(tmp_path / "tm.json")),
    ):
        res = translate_stage.run_translate_sync(
            tmp_path,
            TranslateRequest(folder=tmp_path.name, lang="en", flagged_only=True, ctx_window=3),
            pack_vault=False,
        )

    assert res["retranslated_bubbles"] == 2
    b0 = res["pages"][0]["bubbles"][0]
    b3 = res["pages"][0]["bubbles"][3]
    assert b0["needs_review"] is False
    assert "review_reason" not in b0
    assert b3["needs_review"] is False
    assert "review_reason" not in b3
    fake_pool.close.assert_called_once()


def test_ocr_batch_endpoint_returns_count_and_metadata(tmp_path):
    from fastapi.testclient import TestClient
    import scraper_bridge

    client = TestClient(scraper_bridge.app)
    with patch("routers.pipeline_jobs.run_ocr_sync", return_value={"ok": True, "pages": []}):
        with patch("routers.pipeline_jobs.resolve_capture_dir", return_value=tmp_path):
            resp = client.post("/api/ocr/batch", json={"folders": ["ch1", "ch2"], "lang": "en", "workers": 1})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["count"] == 2
    assert data["job_id"]
    with progress._jobs_lock:
        job = dict(progress.jobs[data["job_id"]])
    assert job["category"] == "translation"
    assert job["kind"] == "ocr_batch"
    assert job["folders"] == ["ch1", "ch2"]
    assert "pct" in job and "created_at" in job and "updated_at" in job
