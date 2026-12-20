"""Focused offline unit tests for Batch B fixes (FIX-05, FIX-07, FIX-08, FIX-09, FIX-18).

All tests use tmp_path and monkeypatch path constants so live data/,
tm_cache.json, and models_ov/ are never mutated.
"""

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import ocr_engine
import translator as tr
import vault
from core.models import PipelineJobRequest, TranslateRequest
from core.pipeline import ocr_stage, progress, streaming, translate_stage
from routers import catalog as catalog_router
from routers import glossaries as glossaries_router


def _make_img(path: Path, size=(48, 48), color=(80, 120, 160), fmt="WEBP") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format=fmt)
    return path.read_bytes()


# ---------------------------------------------------------------------------
# FIX-07: glossary_path traversal rejection & control key stripping
# ---------------------------------------------------------------------------

def test_fix07_glossary_path_traversal_rejected_and_valid_allowed(tmp_path, monkeypatch):
    gl_dir = tmp_path / "glossaries"
    gl_dir.mkdir(parents=True)
    priv_dir = gl_dir / "private"
    priv_dir.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"secret": "nope"}), encoding="utf-8")
    valid = gl_dir / "my_series.json"
    valid.write_text(json.dumps({"Hero": "البطل"}), encoding="utf-8")

    monkeypatch.setattr(glossaries_router, "GLOSSARIES_DIR", gl_dir)
    monkeypatch.setattr(glossaries_router, "PRIVATE_GLOSSARIES_DIR", priv_dir)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="outside glossaries"):
        glossaries_router.resolve_series_glossary(None, str(outside))

    with pytest.raises(ValueError, match="outside glossaries"):
        glossaries_router.resolve_series_glossary(None, "../outside.json")

    loaded = glossaries_router.resolve_series_glossary(None, str(valid))
    assert loaded == {"Hero": "البطل"}


def test_fix07_save_glossary_strips_control_keys(tmp_path, monkeypatch):
    gl_dir = tmp_path / "glossaries"
    priv_dir = gl_dir / "private"
    monkeypatch.setattr(glossaries_router, "GLOSSARIES_DIR", gl_dir)
    monkeypatch.setattr(glossaries_router, "PRIVATE_GLOSSARIES_DIR", priv_dir)

    res = glossaries_router.save_glossary("demo", {"hello": "مرحبا", "private": True, "series": "x"})
    assert res["ok"] is True
    assert res["private"] is True
    assert res["count"] == 1

    saved = vault.read_json_locked(priv_dir / "demo.json", {})
    assert saved == {"hello": "مرحبا"}
    assert "private" not in saved
    assert "series" not in saved


# ---------------------------------------------------------------------------
# FIX-07: /proxy-img SSRF guard
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/health",
        "http://localhost:8000/",
        "http://192.168.1.1/a.png",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/a.png",
        "file:///etc/passwd",
    ],
)
def test_fix07_proxy_img_blocks_loopback_private_and_non_http(bad_url):
    app = FastAPI()
    app.include_router(catalog_router.router)
    client = TestClient(app)

    resp = client.get("/proxy-img", params={"url": bad_url})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# FIX-08: save_jobs_state() prunes completed_pages on terminal jobs only
# ---------------------------------------------------------------------------

def test_fix08_save_jobs_state_prunes_completed_pages_on_terminal_jobs(tmp_path, monkeypatch):
    state_path = tmp_path / "jobs_state.json"
    fake_jobs = {
        "j_done": {"job_id": "j_done", "status": "done", "completed_pages": [{"page_idx": 0}]},
        "j_err": {"job_id": "j_err", "status": "error", "completed_pages": [{"page_idx": 0}]},
        "j_cancel": {"job_id": "j_cancel", "status": "cancelled", "completed_pages": [{"page_idx": 0}]},
        "j_run": {"job_id": "j_run", "status": "running", "completed_pages": [{"page_idx": 0}, {"page_idx": 1}]},
    }
    monkeypatch.setattr(progress, "jobs", fake_jobs)
    monkeypatch.setattr(progress, "_last_jobs_save_ts", 0.0)

    ok = progress.save_jobs_state(force=True, jobs_state_path=state_path)
    assert ok is True
    saved = json.loads(state_path.read_text(encoding="utf-8"))

    assert "completed_pages" not in saved["j_done"]
    assert "completed_pages" not in saved["j_err"]
    assert "completed_pages" not in saved["j_cancel"]
    assert saved["j_run"]["completed_pages"] == [{"page_idx": 0}, {"page_idx": 1}]


# ---------------------------------------------------------------------------
# FIX-08: pack_chapter_vault(drop_root_raw_if_prepared=True)
# ---------------------------------------------------------------------------

def test_fix08_pack_chapter_vault_drops_root_raw_only_when_prepared_and_ocr_verified(tmp_path):
    # Case 1: prepared/ + translated/ + cover.webp + root raw + valid ocr_bubbles.json
    ch_dir = tmp_path / "ch_compact"
    _make_img(ch_dir / "cover.webp", size=(32, 32), fmt="WEBP")
    _make_img(ch_dir / "001.png", size=(32, 32), fmt="PNG")
    _make_img(ch_dir / "prepared" / "001.webp", size=(32, 32), fmt="WEBP")
    _make_img(ch_dir / "translated" / "001_ar.webp", size=(32, 32), fmt="WEBP")
    (ch_dir / "ocr_bubbles.json").write_text(
        json.dumps([{"image": str(ch_dir / "prepared" / "001.webp"), "bubbles": []}]),
        encoding="utf-8",
    )

    res = vault.pack_chapter_vault(ch_dir, drop_root_raw_if_prepared=True)
    assert res["ok"] is True
    assert res["dropped_raw"] == 1
    files = set(vault.list_vault_files(ch_dir))
    assert "cover.webp" in files
    assert "prepared/001.webp" in files
    assert "translated/001_ar.webp" in files
    assert "001.png" not in files
    assert "001.webp" not in files

    # Case 2: missing ocr_bubbles.json -> root raw image MUST be preserved
    ch_no_ocr = tmp_path / "ch_no_ocr"
    _make_img(ch_no_ocr / "cover.webp", size=(32, 32), fmt="WEBP")
    _make_img(ch_no_ocr / "001.png", size=(32, 32), fmt="PNG")
    _make_img(ch_no_ocr / "prepared" / "001.webp", size=(32, 32), fmt="WEBP")

    res2 = vault.pack_chapter_vault(ch_no_ocr, drop_root_raw_if_prepared=True)
    assert res2["ok"] is True
    assert res2["dropped_raw"] == 0
    files2 = set(vault.list_vault_files(ch_no_ocr))
    assert "cover.webp" in files2
    assert "prepared/001.webp" in files2
    assert ("001.png" in files2) or ("001.webp" in files2)


# ---------------------------------------------------------------------------
# FIX-05: translate_stage prompt cancel & is_sfx parity
# ---------------------------------------------------------------------------

def test_fix05_translate_stage_cancel_event_and_is_sfx(tmp_path, monkeypatch):
    ch_dir = tmp_path / "ch_tr"
    ch_dir.mkdir(parents=True)
    (ch_dir / "chapter_info.json").write_text(json.dumps({"lang": "kr"}), encoding="utf-8")
    (ch_dir / "ocr_bubbles.json").write_text(
        json.dumps([
            {
                "image": str(ch_dir / "001.webp"),
                "num_bubbles": 1,
                "bubbles": [{"id": 1, "text": "쾅!", "script": "korean"}],
            }
        ]),
        encoding="utf-8",
    )

    monkeypatch.setattr(translate_stage, "ensure_llm_running", lambda: None)
    monkeypatch.setattr(translate_stage, "resolve_series_glossary", lambda *a, **k: {})
    monkeypatch.setattr(translate_stage, "invalidate_captures_cache", lambda *a, **k: None)
    monkeypatch.setattr(translate_stage.vault, "pack_chapter_vault", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(tr, "ensure_tm_cache_path", lambda p: str(tmp_path / "tm_cache.json"))
    monkeypatch.setattr(tr, "load_json_dict", lambda p: {})
    monkeypatch.setattr(tr, "save_json_dict", lambda p, d: None)
    monkeypatch.setattr(tr, "fetch_server_info", lambda pool: {"model": "test-m", "total_slots": 2})

    # Pre-set cancel_event exits immediately
    ev = threading.Event()
    ev.set()
    with pytest.raises(RuntimeError, match="cancelled"):
        translate_stage.run_translate_sync(
            ch_dir,
            TranslateRequest(folder=ch_dir.name, lang="kr"),
            cancel_event=ev,
        )

    # Normal run writes bubble["is_sfx"]
    monkeypatch.setattr(
        tr,
        "translate_one_instrumented",
        lambda *a, **k: {
            "id": 0,
            "src": "쾅!",
            "ar": "بوم!",
            "bypassed": False,
            "cache_hit": False,
            "error": None,
            "needs_review": False,
            "is_sfx": True,
        },
    )
    out = translate_stage.run_translate_sync(
        ch_dir,
        TranslateRequest(folder=ch_dir.name, lang="kr", workers=4),
        cancel_event=threading.Event(),
    )
    assert out["ok"] is True
    assert out["pages"][0]["bubbles"][0]["is_sfx"] is True


# ---------------------------------------------------------------------------
# FIX-05: streaming preserves full ocr_bubbles.json on cancel & resets paused status
# ---------------------------------------------------------------------------

def test_fix05_streaming_preserves_full_ocr_on_cancel_and_unpauses(tmp_path, monkeypatch):
    ch_dir = tmp_path / "ch_stream"
    _make_img(ch_dir / "001.webp")
    _make_img(ch_dir / "002.webp")
    (ch_dir / "chapter_info.json").write_text(json.dumps({"lang": "kr"}), encoding="utf-8")

    full_ocr = [
        {"image": str(ch_dir / "001.webp"), "num_bubbles": 1, "bubbles": [{"id": 1, "text": "안녕", "script": "korean"}]},
        {"image": str(ch_dir / "002.webp"), "num_bubbles": 1, "bubbles": [{"id": 1, "text": "반가워", "script": "korean"}]},
    ]
    ocr_path = ch_dir / "ocr_bubbles.json"
    ocr_path.write_text(json.dumps(full_ocr), encoding="utf-8")

    page1_ocr_done = threading.Event()
    page2_gate = threading.Event()
    tr_started = threading.Event()

    class FakeEng:
        def process_image(self, path, debug_out_path=None, **kwargs):
            if Path(path).name == "001.webp":
                page1_ocr_done.set()
                return {"image": path, "num_bubbles": 1, "bubbles": [{"id": 1, "text": "안녕", "script": "korean"}]}
            page2_gate.wait(timeout=2.0)
            return {"image": path, "num_bubbles": 1, "bubbles": [{"id": 1, "text": "반가워", "script": "korean"}]}

    monkeypatch.setattr(progress, "JOBS_STATE_PATH", tmp_path / "jobs_state.json")
    monkeypatch.setattr(streaming, "get_ocr_engine", lambda *a, **k: FakeEng())
    monkeypatch.setattr(streaming, "ensure_llm_running", lambda: None)
    monkeypatch.setattr(streaming, "resolve_series_glossary", lambda *a, **k: {})
    monkeypatch.setattr(streaming, "invalidate_captures_cache", lambda *a, **k: None)
    monkeypatch.setattr(streaming.vault, "unpack_chapter_vault", lambda d: 0)
    monkeypatch.setattr(streaming.vault, "pack_chapter_vault", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(streaming.gdrive_sync, "is_authorized", lambda: False)
    monkeypatch.setattr(tr, "ensure_tm_cache_path", lambda p: str(tmp_path / "tm_cache.json"))
    monkeypatch.setattr(tr, "load_json_dict", lambda p: {})
    monkeypatch.setattr(tr, "save_json_dict", lambda p, d: None)
    monkeypatch.setattr(tr, "fetch_server_info", lambda pool: {"model": "test-m", "total_slots": 2})

    ev = threading.Event()
    job = {
        "job_id": "j_stream",
        "status": "paused",
        "paused": True,
        "cancelled": False,
        "completed_pages": [],
        "_cancel_event": ev,
    }

    def _unpause_then_cancel():
        page1_ocr_done.wait(timeout=2.0)
        time.sleep(0.05)
        job["paused"] = False
        deadline = time.time() + 2.0
        while job.get("status") != "running" and time.time() < deadline:
            time.sleep(0.02)
        tr_started.wait(timeout=2.0)
        ev.set()
        page2_gate.set()

    def _slow_tr(*a, **k):
        tr_started.set()
        ev.wait(timeout=2.0)
        return {
            "id": 0,
            "src": "안녕",
            "ar": "مرحبا",
            "bypassed": False,
            "cache_hit": False,
            "error": None,
            "needs_review": False,
            "is_sfx": False,
        }

    monkeypatch.setattr(tr, "translate_one_instrumented", _slow_tr)
    t = threading.Thread(target=_unpause_then_cancel, daemon=True)
    t.start()

    streaming.run_streaming_pipeline_sync(
        ch_dir,
        PipelineJobRequest(folder=ch_dir.name, lang="kr", auto_stitch=False, resume=False),
        job,
        cancel_event=ev,
    )
    t.join(timeout=2.0)

    # Full 2-page ocr_bubbles.json must remain untouched (not overwritten with 1-page truncated list)
    after_ocr = json.loads(ocr_path.read_text(encoding="utf-8"))
    assert len(after_ocr) == 2
    assert job["status"] == "running"


# ---------------------------------------------------------------------------
# FIX-09: prune_dead_ov_gpu_cache removes only *.cl_cache
# ---------------------------------------------------------------------------

def test_fix09_prune_dead_ov_gpu_cache_only_deletes_cl_cache(tmp_path):
    models_dir = tmp_path / "models_ov"
    ov_cache = models_dir / "ov_cache"
    ov_cache.mkdir(parents=True)

    xml_file = models_dir / "model_fp16.xml"
    bin_file = models_dir / "model_fp16.bin"
    blob_file = ov_cache / "cpu_model.blob"
    cl1 = ov_cache / "a.cl_cache"
    cl2 = ov_cache / "b.cl_cache"

    xml_file.write_bytes(b"xml")
    bin_file.write_bytes(b"bin")
    blob_file.write_bytes(b"blob")
    cl1.write_bytes(b"12345")
    cl2.write_bytes(b"67890")

    res = ocr_stage.prune_dead_ov_gpu_cache(str(models_dir))
    assert res["ok"] is True
    assert res["removed_files"] == 2
    assert res["freed_bytes"] == 10
    assert xml_file.exists()
    assert bin_file.exists()
    assert blob_file.exists()
    assert not cl1.exists()
    assert not cl2.exists()
    assert ocr_engine.prune_dead_ov_gpu_cache(str(tmp_path / "missing"))["removed_files"] == 0
