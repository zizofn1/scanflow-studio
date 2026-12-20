"""Focused offline tests for Batch E (FEAT-02 — Re-translate Flagged Only).

All tests use tmp_path and monkeypatching so live data/ and tm_cache.json are never mutated.
"""

import json
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import translator as tr
import vault
from core.models import PipelineJobRequest, TranslateRequest
from core.pipeline import translate_stage, typeset_stage
from routers import captures as captures_router
from routers import pipeline_jobs as pipeline_jobs_router


def _make_img(path: Path, size=(48, 48), color=(80, 120, 160), fmt="WEBP") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format=fmt)
    return path.read_bytes()


# ---------------------------------------------------------------------------
# 1. PUT /api/captures/{folder}/bubbles — needs_review must NOT stamp edited_by
# ---------------------------------------------------------------------------

def test_put_bubbles_needs_review_toggle_does_not_stamp_user_edit(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    ch_dir = captures_dir / "ch_test"
    ch_dir.mkdir(parents=True)
    monkeypatch.setattr(captures_router, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(captures_router, "invalidate_captures_cache", lambda *a, **kw: None)
    monkeypatch.setattr("core.storage.CAPTURES_DIR", captures_dir)

    initial_pages = [
        {
            "image": str(ch_dir / "001.webp"),
            "bubbles": [
                {"text": "Hello", "translation": "مرحبا", "needs_review": False, "skip": False, "is_sfx": False},
                {"text": "World", "translation": "عالم", "needs_review": True, "skip": False, "is_sfx": False},
                {"text": "Manual", "translation": "يدوي", "needs_review": False, "skip": False, "is_sfx": False, "edited_by": "user"},
                {"text": "EditText", "translation": "قديم", "needs_review": False, "skip": False, "is_sfx": False},
                {"text": "EditTr", "translation": "قديم", "needs_review": False, "skip": False, "is_sfx": False},
                {"text": "EditSkip", "translation": "تخطي", "needs_review": False, "skip": False, "is_sfx": False},
                {"text": "EditSfx", "translation": "صوت", "needs_review": False, "skip": False, "is_sfx": False},
            ],
        }
    ]
    (ch_dir / "translated_bubbles.json").write_text(json.dumps(initial_pages, ensure_ascii=False), encoding="utf-8")

    app = FastAPI()
    app.include_router(captures_router.router)
    client = TestClient(app)

    updated_pages = json.loads(json.dumps(initial_pages))
    b = updated_pages[0]["bubbles"]
    b[0]["needs_review"] = True        # False -> True only: must NOT stamp user
    b[1]["needs_review"] = False       # True -> False only: must NOT stamp user
    b[2]["needs_review"] = True        # existing edited_by=user must stay user
    b[3]["text"] = "EditedText"        # text change: MUST stamp user
    b[4]["translation"] = "جديد"       # translation change: MUST stamp user
    b[5]["skip"] = True                # skip change: MUST stamp user
    b[6]["is_sfx"] = True              # is_sfx change: MUST stamp user

    resp = client.put("/api/captures/ch_test/bubbles", json={"pages": updated_pages})
    assert resp.status_code == 200

    saved = vault.read_json_locked(ch_dir / "translated_bubbles.json", [])
    sb = saved[0]["bubbles"]
    assert sb[0].get("edited_by") != "user"
    assert sb[0]["needs_review"] is True
    assert sb[1].get("edited_by") != "user"
    assert sb[1]["needs_review"] is False
    assert sb[2].get("edited_by") == "user"
    assert sb[2]["needs_review"] is True
    assert sb[3].get("edited_by") == "user"
    assert sb[4].get("edited_by") == "user"
    assert sb[5].get("edited_by") == "user"
    assert sb[6].get("edited_by") == "user"


# ---------------------------------------------------------------------------
# 2. run_translate_sync(..., flagged_only=True)
# ---------------------------------------------------------------------------

def test_translate_flagged_only_preserves_clean_and_user_bypasses_tm_and_returns_pages(tmp_path, monkeypatch):
    ch_dir = tmp_path / "ch_flag"
    ch_dir.mkdir(parents=True)
    tm_path = tmp_path / "tm_cache.json"

    model_id = "test-model-7b"
    stale_key = tr.tm_key("en", "Flagged line", model=model_id)
    tm_path.write_text(json.dumps({stale_key: "ترجمة قديمة من الكاش"}), encoding="utf-8")

    (ch_dir / "chapter_info.json").write_text(json.dumps({"lang": "en", "series": "Demo"}), encoding="utf-8")
    tr_pages = [
        {
            "image": str(ch_dir / "001.webp"),
            "num_bubbles": 2,
            "bubbles": [
                {"text": "Clean line", "translation": "سطر سليم", "needs_review": False, "skip": False},
                {"text": "User flagged", "translation": "تعديل المستخدم", "needs_review": True, "edited_by": "user", "skip": False},
            ],
        },
        {
            "image": str(ch_dir / "002.webp"),
            "num_bubbles": 2,
            "bubbles": [
                {"text": "Flagged line", "translation": "ترجمة سيئة", "needs_review": True, "skip": False},
                {"text": "Skipped flagged", "translation": "متخطى", "needs_review": True, "skip": True},
            ],
        },
    ]
    (ch_dir / "translated_bubbles.json").write_text(json.dumps(tr_pages, ensure_ascii=False), encoding="utf-8")

    calls = []

    class DummyPool:
        def __init__(self, *a, **kw):
            pass

        def close(self):
            pass

    def fake_translate_one(pool, idx, src, prev_ctx, lang, use_ctx, max_ctx, glossary, tm_cache, tm_lock, model=""):
        calls.append({"src": src, "tm_cache": tm_cache, "model": model})
        return {
            "id": idx,
            "src": src,
            "ar": "ترجمة جديدة من النموذج",
            "bypassed": False,
            "cache_hit": False,
            "needs_review": False,
            "is_sfx": False,
            "error": None,
        }

    monkeypatch.setattr(translate_stage, "ensure_llm_running", lambda: None)
    monkeypatch.setattr(translate_stage, "resolve_series_glossary", lambda *a, **kw: {})
    monkeypatch.setattr(translate_stage, "invalidate_captures_cache", lambda *a, **kw: None)
    monkeypatch.setattr(tr, "ThreadLocalHTTPPool", DummyPool)
    monkeypatch.setattr(tr, "fetch_server_info", lambda pool: {"model": model_id, "total_slots": 2})
    monkeypatch.setattr(tr, "ensure_tm_cache_path", lambda *a, **kw: str(tm_path))
    monkeypatch.setattr(tr, "translate_one_instrumented", fake_translate_one)

    req = TranslateRequest(folder="ch_flag", lang="en", flagged_only=True)
    res = translate_stage.run_translate_sync(ch_dir, req)

    assert res["ok"] is True
    assert res["flagged_only"] is True
    assert res["retranslated_bubbles"] == 1
    assert res["modified_page_indices"] == [1]

    # Only the single eligible flagged bubble was sent, with tm_cache bypassed
    assert len(calls) == 1
    assert calls[0]["src"] == "Flagged line"
    assert calls[0]["tm_cache"] is None

    saved = vault.read_json_locked(ch_dir / "translated_bubbles.json", [])
    assert saved[0]["bubbles"][0]["translation"] == "سطر سليم"
    assert saved[0]["bubbles"][1]["translation"] == "تعديل المستخدم"
    assert saved[0]["bubbles"][1]["edited_by"] == "user"
    assert saved[1]["bubbles"][0]["translation"] == "ترجمة جديدة من النموذج"
    assert saved[1]["bubbles"][0]["needs_review"] is False
    assert saved[1]["bubbles"][1]["translation"] == "متخطى"
    assert saved[1]["bubbles"][1]["needs_review"] is True

    # Stale TM entry was refreshed with the new clean translation
    refreshed_tm = json.loads(tm_path.read_text(encoding="utf-8"))
    assert tr.tm_entry_ar(refreshed_tm[stale_key]) == "ترجمة جديدة من النموذج"


def test_translate_flagged_only_zero_eligible_is_noop_without_llm(tmp_path, monkeypatch):
    ch_dir = tmp_path / "ch_noop"
    ch_dir.mkdir(parents=True)
    (ch_dir / "chapter_info.json").write_text(json.dumps({"lang": "en"}), encoding="utf-8")
    tr_pages = [
        {
            "image": str(ch_dir / "001.webp"),
            "num_bubbles": 2,
            "bubbles": [
                {"text": "Clean", "translation": "سليم", "needs_review": False, "skip": False},
                {"text": "User", "translation": "يدوي", "needs_review": True, "edited_by": "user", "skip": False},
            ],
        }
    ]
    (ch_dir / "translated_bubbles.json").write_text(json.dumps(tr_pages, ensure_ascii=False), encoding="utf-8")

    def fail_if_called(*a, **kw):
        raise AssertionError("LLM must not be started when 0 flagged bubbles are eligible")

    monkeypatch.setattr(translate_stage, "ensure_llm_running", fail_if_called)

    res = translate_stage.run_translate_sync(ch_dir, TranslateRequest(folder="ch_noop", lang="en", flagged_only=True))
    assert res["ok"] is True
    assert res["retranslated_bubbles"] == 0
    assert res["modified_page_indices"] == []
    assert res["flagged_only"] is True


# ---------------------------------------------------------------------------
# 3. run_typeset_sync(..., page_indices=[...])
# ---------------------------------------------------------------------------

def test_run_typeset_sync_page_indices_only_rerenders_selected_and_preserves_vault(tmp_path, monkeypatch):
    ch_dir = tmp_path / "ch_ts"
    p0_src = ch_dir / "prepared" / "001.webp"
    p1_src = ch_dir / "prepared" / "002.webp"
    _make_img(p0_src, color=(10, 20, 30))
    _make_img(p1_src, color=(40, 50, 60))

    p0_old_tr = _make_img(ch_dir / "translated" / "001_ar.webp", color=(200, 10, 10))
    _make_img(ch_dir / "translated" / "002_ar.webp", color=(10, 200, 10))

    (ch_dir / "translated_bubbles.json").write_text(
        json.dumps([
            {"image": str(p0_src), "bubbles": []},
            {"image": str(p1_src), "bubbles": []},
        ]),
        encoding="utf-8",
    )
    # Pack initial vault so untouched translated/001_ar.webp is inside the vault
    vault.pack_chapter_vault(ch_dir)

    rendered_pages = []

    def fake_render(page, out_file, font_path):
        rendered_pages.append(Path(out_file).name)
        _make_img(Path(out_file), color=(10, 10, 250))
        return 0.05

    monkeypatch.setattr("typesetter.find_arabic_font", lambda: "Cairo.ttf")
    monkeypatch.setattr("typesetter.render_translated_image", fake_render)
    monkeypatch.setattr(typeset_stage, "invalidate_captures_cache", lambda *a, **kw: None)
    monkeypatch.setattr(typeset_stage.gdrive_sync, "is_authorized", lambda: False)

    res = typeset_stage.run_typeset_sync(ch_dir, page_indices=[1])
    assert res["ok"] is True
    assert rendered_pages == ["002_ar.webp"]
    assert [r["page_idx"] for r in res["rendered"]] == [1]

    # Untouched page 0 translated bytes remain preserved verbatim in the vault
    p0_after = vault.read_vault_file(ch_dir, "translated/001_ar.webp")
    assert p0_after == p0_old_tr
    # Page 1 translated bytes exist in the vault
    p1_after = vault.read_vault_file(ch_dir, "translated/002_ar.webp")
    assert p1_after is not None and p1_after != p0_old_tr


# ---------------------------------------------------------------------------
# 4. Pipeline job flow with flagged_only=True
# ---------------------------------------------------------------------------

def test_pipeline_job_flagged_only_runs_selective_translate_and_typeset(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    ch_dir = captures_dir / "ch_job"
    ch_dir.mkdir(parents=True)
    monkeypatch.setattr(pipeline_jobs_router, "resolve_capture_dir", lambda f: ch_dir)
    monkeypatch.setattr(pipeline_jobs_router, "save_jobs_state", lambda force=False: True)
    monkeypatch.setattr(pipeline_jobs_router, "jobs", {})

    called = {"ocr": 0, "streaming": 0, "translate_req": None, "typeset_indices": None}

    monkeypatch.setattr(
        pipeline_jobs_router,
        "run_streaming_pipeline_sync",
        lambda *a, **kw: called.__setitem__("streaming", called["streaming"] + 1),
    )
    monkeypatch.setattr(
        pipeline_jobs_router,
        "run_ocr_sync",
        lambda *a, **kw: called.__setitem__("ocr", called["ocr"] + 1),
    )

    def fake_tr(target_dir, req, cb=None, cancel_check=None, cancel_event=None):
        called["translate_req"] = req
        return {
            "ok": True,
            "folder": target_dir.name,
            "pages": [],
            "total_bubbles": 2,
            "retranslated_bubbles": 1,
            "modified_page_indices": [1],
            "flagged_only": True,
        }

    def fake_ts(target_dir, page_idx=None, cb=None, cancel_event=None, page_indices=None):
        called["typeset_indices"] = page_indices
        return {
            "ok": True,
            "folder": target_dir.name,
            "rendered": [{"page_idx": 1, "file": "002_ar.webp", "url": "/captures/ch_job/translated/002_ar.webp", "time_sec": 0.1}],
        }

    monkeypatch.setattr(pipeline_jobs_router, "run_translate_sync", fake_tr)
    monkeypatch.setattr(pipeline_jobs_router, "run_typeset_sync", fake_ts)

    app = FastAPI()
    app.include_router(pipeline_jobs_router.router)
    client = TestClient(app)

    resp = client.post(
        "/api/jobs/pipeline",
        json={
            "folder": "ch_job",
            "lang": "en",
            "run_ocr": True,
            "run_translate": True,
            "run_typeset": True,
            "stream_pages": True,
            "flagged_only": True,
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    for _ in range(50):
        j = pipeline_jobs_router.jobs.get(job_id)
        if j and j.get("status") in ("done", "error", "cancelled"):
            break
        time.sleep(0.05)

    j = pipeline_jobs_router.jobs[job_id]
    assert j["status"] == "done"
    assert called["streaming"] == 0
    assert called["ocr"] == 0
    assert called["translate_req"].flagged_only is True
    assert called["translate_req"].bypass_tm_cache is True
    assert called["typeset_indices"] == [1]
    assert [p["page_idx"] for p in j["completed_pages"]] == [1]
    assert "1 bulle(s)" in j["message"]


def test_pipeline_job_flagged_only_zero_eligible_returns_noop_message(tmp_path, monkeypatch):
    ch_dir = tmp_path / "ch_job_noop"
    ch_dir.mkdir(parents=True)
    monkeypatch.setattr(pipeline_jobs_router, "resolve_capture_dir", lambda f: ch_dir)
    monkeypatch.setattr(pipeline_jobs_router, "save_jobs_state", lambda force=False: True)
    monkeypatch.setattr(pipeline_jobs_router, "jobs", {})

    typeset_called = {"count": 0}
    monkeypatch.setattr(
        pipeline_jobs_router,
        "run_translate_sync",
        lambda *a, **kw: {
            "ok": True,
            "folder": "ch_job_noop",
            "pages": [],
            "total_bubbles": 0,
            "retranslated_bubbles": 0,
            "modified_page_indices": [],
            "flagged_only": True,
        },
    )
    monkeypatch.setattr(
        pipeline_jobs_router,
        "run_typeset_sync",
        lambda *a, **kw: typeset_called.__setitem__("count", typeset_called["count"] + 1),
    )

    app = FastAPI()
    app.include_router(pipeline_jobs_router.router)
    client = TestClient(app)

    resp = client.post(
        "/api/jobs/pipeline",
        json={
            "folder": "ch_job_noop",
            "lang": "en",
            "run_ocr": False,
            "run_translate": True,
            "run_typeset": True,
            "flagged_only": True,
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    for _ in range(50):
        j = pipeline_jobs_router.jobs.get(job_id)
        if j and j.get("status") in ("done", "error", "cancelled"):
            break
        time.sleep(0.05)

    j = pipeline_jobs_router.jobs[job_id]
    assert j["status"] == "done"
    assert typeset_called["count"] == 0
    assert "Aucune bulle signalée" in j["message"]
