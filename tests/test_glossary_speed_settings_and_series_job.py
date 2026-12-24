"""Offline unit & integration tests for Batch 2 of v1.30.0 (Fixes #1, #2, #3).

Uses `tmp_path` + mocked HTTP/subprocess only — never mutates live `data/`, `glossaries/`, or `models/`.
"""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.glossary_extractor as ge
import core.llama_manager as llama_manager
import core.pipeline.progress as progress
import core.settings as core_settings
import core.storage as core_storage
import routers.glossaries as glossaries_router
import routers.pipeline_jobs as pipeline_jobs_router
import routers.settings as settings_router
import vault


# ---------------------------------------------------------------------------
# 1. Streaming repetition circuit-breaker in call_qwen3_ner()
# ---------------------------------------------------------------------------


def test_qwen3_streaming_circuit_breaker_aborts_tier_and_repeat_loop(monkeypatch):
    sse_payloads = [
        "N|Renee|character|F|\n",
        "N|Lavard Greystone|character|M|\n",
        "N|Lartania|place|N/A|\n",
        "N|Fourth tier|title|N/A|\n",
        "N|Fifth tier|title|N/A|\n",
        "N|Third tier|title|N/A|\n",
        "N|Second tier|title|N/A|\n",
        "N|First tier|title|N/A|\n",
        "N|Fourth tier|title|N/A|\n",
        "N|Fifth tier|title|N/A|\n",
        "N|Third tier|title|N/A|\n",
        "N|Should Not Be Read|character|M|\n",
    ]
    lines_yielded = 0
    captured_req = {}

    class _FakeStreamResp:
        headers = {"content-type": "text/event-stream"}

        def raise_for_status(self):
            return None

        def iter_lines(self):
            nonlocal lines_yielded
            for chunk in sse_payloads:
                lines_yielded += 1
                yield "data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]})
            yield "data: [DONE]"

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @contextmanager
        def stream(self, method, url, json=None):
            captured_req["method"] = method
            captured_req["url"] = url
            captured_req["json"] = json
            yield _FakeStreamResp()

    monkeypatch.setattr(ge.httpx, "Client", _FakeClient)

    res = ge.call_qwen3_ner("http://127.0.0.1:18091", "Ep 34", "Renee went to Lartania.", [])
    assert captured_req["json"]["repeat_penalty"] == 1.15
    assert captured_req["json"]["repeat_last_n"] == 128
    assert captured_req["json"]["max_tokens"] == 420
    assert captured_req["json"]["stream"] is True
    assert res["aborted_loop"] is True
    assert res["predicted_n"] > 0
    # Stream aborted early before reading the trailing line
    assert lines_yielded < len(sse_payloads)
    terms = [e["term"] for e in res["result"]["new_entries"]]
    assert terms == ["Renee", "Lavard Greystone", "Lartania"]


# ---------------------------------------------------------------------------
# 2. Wave-based parallel Stage 3 chaining
# ---------------------------------------------------------------------------


def test_stage3_wave_parallel_chains_lartania_into_lartanian_labyrinth(monkeypatch):
    call_log = []
    log_lock = threading.Lock()
    client_inits = 0

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            nonlocal client_inits
            client_inits += 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            prompt = json["messages"][0]["content"]
            with log_lock:
                call_log.append(prompt)
            if "Lartanian Labyrinth" in prompt:
                assert "Lartania" in prompt and "لارتانيا" in prompt
                ar = "متاهة لارتانيا"
            elif "Count Palateo" in prompt:
                assert "Palateo" in prompt and "بالاتيو" in prompt
                ar = "الكونت بالاتيو"
            elif "Lartania" in prompt:
                ar = "لارتانيا"
            elif "Palateo" in prompt:
                ar = "بالاتيو"
            else:
                ar = "ريني"

            class _Resp:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {"choices": [{"message": {"content": ar}}]}

            return _Resp()

    monkeypatch.setattr(ge.httpx, "Client", _FakeClient)

    entries = {
        "lartanian labyrinth": {"term": "Lartanian Labyrinth", "type": "place", "gender": "N/A"},
        "count palateo": {"term": "Count Palateo", "type": "character", "gender": "M"},
        "lartania": {"term": "Lartania", "type": "place", "gender": "N/A"},
        "palateo": {"term": "Palateo", "type": "character", "gender": "M"},
    }
    meta = ge.translate_promoted_terms(
        entries,
        hy_mt_url="http://127.0.0.1:8080",
        ensure_running=False,
        max_workers=4,
    )
    assert client_inits == 1
    assert meta["translated"] == 4
    assert meta["rejected"] == 0
    assert meta["chained_hits"] == 2
    assert entries["lartania"]["ar"] == "لارتانيا"
    assert entries["lartanian labyrinth"]["ar"] == "متاهة لارتانيا"
    assert entries["palateo"]["ar"] == "بالاتيو"
    assert entries["count palateo"]["ar"] == "الكونت بالاتيو"


# ---------------------------------------------------------------------------
# 3. Settings ner_model discovery, persistence, traversal guard, and resolver
# ---------------------------------------------------------------------------


def test_settings_ner_model_discovery_persistence_and_traversal_guard(tmp_path, monkeypatch):
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "Qwen3-4B-Q4_K_M.gguf").write_bytes(b"0" * 1024)
    (models_dir / "Custom-NER-3B.gguf").write_bytes(b"0" * 2048)
    (models_dir / "Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf").write_bytes(b"0" * 512)
    settings_path = tmp_path / "settings.json"
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir()

    monkeypatch.setattr(core_config, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(core_settings, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(core_settings, "MODELS_DIR", models_dir)
    monkeypatch.setattr(llama_manager, "MODELS_DIR", models_dir)
    monkeypatch.setattr(core_config, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(settings_router, "CAPTURES_DIR", captures_dir)

    async def _offline_llama():
        return {
            "online": False,
            "url": "http://127.0.0.1:8080",
            "model_path": "",
            "total_slots": 0,
            "detected_profile": None,
        }

    monkeypatch.setattr(settings_router, "_fetch_llama_live", _offline_llama)

    app = FastAPI()
    app.include_router(settings_router.router)
    client = TestClient(app)

    r_get = client.get("/api/settings")
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["ner_model"] == "auto"
    assert body["resolved_ner_model"] == "Qwen3-4B-Q4_K_M.gguf"
    filenames = [m["filename"] for m in body["available_ner_models"]]
    assert filenames[0] == "Qwen3-4B-Q4_K_M.gguf"
    assert "Custom-NER-3B.gguf" in filenames
    assert any(
        m["filename"] == "Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf" and m["is_translation_model"]
        for m in body["available_ner_models"]
    )

    # Path traversal rejected
    assert client.put("/api/settings", json={"ner_model": "../evil.gguf"}).status_code == 422
    assert client.put("/api/settings", json={"ner_model": "sub/model.gguf"}).status_code == 422
    assert client.put("/api/settings", json={"ner_model": "not_a_gguf.bin"}).status_code == 422
    assert client.put("/api/settings", json={"ner_model": "missing.gguf"}).status_code == 422

    # Selecting specific model persists & updates find_ner_model_path()
    r_put = client.put("/api/settings", json={"ner_model": "Custom-NER-3B.gguf"})
    assert r_put.status_code == 200
    assert r_put.json()["ner_model"] == "Custom-NER-3B.gguf"
    assert r_put.json()["resolved_ner_model"] == "Custom-NER-3B.gguf"
    assert llama_manager.find_ner_model_path(models_dir).name == "Custom-NER-3B.gguf"

    # Missing configured model falls back cleanly to None
    core_settings.save_settings({"ner_model": "deleted.gguf"})
    assert llama_manager.find_ner_model_path(models_dir) is None


# ---------------------------------------------------------------------------
# 4. POST /api/jobs/glossary-series & single-swap start_series_pipeline_job
# ---------------------------------------------------------------------------


def _run_with_client(env):
    return TestClient(env["app"])


def _setup_pipeline_env(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    glossaries_dir = tmp_path / "glossaries"
    priv_dir = glossaries_dir / "private"
    models_dir = tmp_path / "models"
    captures_dir.mkdir(parents=True)
    priv_dir.mkdir(parents=True)
    models_dir.mkdir(parents=True)
    (models_dir / "Qwen3-4B-Q4_K_M.gguf").write_bytes(b"0" * 1024)

    settings_path = tmp_path / "settings.json"
    jobs_path = tmp_path / "jobs_state.json"
    vault_key_path = tmp_path / ".vault_key"
    vault_key_path.write_text("0" * 64, encoding="utf-8")

    for mod in (core_config, core_storage, pipeline_jobs_router, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir)
    for mod in (core_config, glossaries_router, ge):
        monkeypatch.setattr(mod, "GLOSSARIES_DIR", glossaries_dir)
    monkeypatch.setattr(core_config, "PRIVATE_GLOSSARIES_DIR", priv_dir)
    monkeypatch.setattr(glossaries_router, "PRIVATE_GLOSSARIES_DIR", priv_dir)
    monkeypatch.setattr(core_config, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(core_settings, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(llama_manager, "MODELS_DIR", models_dir)
    monkeypatch.setattr(progress, "JOBS_STATE_PATH", jobs_path)
    monkeypatch.setattr(pipeline_jobs_router, "save_jobs_state", lambda force=False: True)
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)

    progress.jobs.clear()

    app = FastAPI()
    app.include_router(pipeline_jobs_router.router)
    return {
        "app": app,
        "captures_dir": captures_dir,
        "glossaries_dir": glossaries_dir,
    }


def _wait_for_job_done(job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = progress.snapshot_job(job_id)
        if snap and snap.get("status") in ("done", "error", "cancelled"):
            return snap
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


def test_glossary_series_job_single_swap_vault_and_preserve_existing(tmp_path, monkeypatch):
    env = _setup_pipeline_env(tmp_path, monkeypatch)

    # Create ch2 (vault-packed), ch1 (loose JSON), and ch3 (no OCR -> skipped)
    ch1 = env["captures_dir"] / "TestSeries_Ch_1"
    ch2 = env["captures_dir"] / "TestSeries_Ch_2"
    ch3 = env["captures_dir"] / "TestSeries_Ch_3"
    ch1.mkdir()
    ch2.mkdir()
    ch3.mkdir()

    (ch1 / "chapter_info.json").write_text(
        json.dumps({"series": "TestSeries", "lang": "en"}), encoding="utf-8"
    )
    (ch1 / "ocr_bubbles.json").write_text(
        json.dumps([{"image": "001.png", "bubbles": [{"text": "Renee entered Lartania."}]}]),
        encoding="utf-8",
    )
    (ch2 / "chapter_info.json").write_text(
        json.dumps({"series": "TestSeries", "lang": "en"}), encoding="utf-8"
    )
    vault.write_json_locked(
        ch2 / "translated_bubbles.json",
        [{"image": "001.png", "bubbles": [{"text": "Renee met Count Palateo."}]}],
    )
    (ch3 / "chapter_info.json").write_text(
        json.dumps({"series": "TestSeries", "lang": "en"}), encoding="utf-8"
    )

    # Existing user glossary entry MUST be preserved untouched
    g_path = env["glossaries_dir"] / "TestSeries.json"
    g_path.write_text(
        json.dumps({"Renee": {"ar": "ريني اليدوية", "type": "character", "gender": "F"}}),
        encoding="utf-8",
    )

    extract_calls = []

    def _fake_extract(series_slug, batches, existing_g, **kwargs):
        extract_calls.append((series_slug, [b[0] for b in batches]))
        return {
            "draft_entries": {
                "Renee": {"ar": "ريني الجديدة", "type": "character", "gender": "F", "aliases": []},
                "Lartania": {"ar": "لارتانيا", "type": "place", "gender": "N/A", "aliases": []},
            },
            "quarantined_count": 3,
            "stage3": {"status": "completed", "translated": 2, "rejected": 0, "chained_hits": 0},
            "chapters": [{"chapter": b[0]} for b in batches],
        }

    monkeypatch.setattr(ge, "extract_glossary_for_chapters", _fake_extract)

    with TestClient(env["app"]) as client:
        # Active job conflict returns 409
        monkeypatch.setattr(pipeline_jobs_router, "is_any_pipeline_job_active", lambda: True)
        assert (
            client.post(
                "/api/jobs/glossary-series",
                json={"series": "TestSeries", "folders": [ch2.name, ch1.name, ch3.name]},
            ).status_code
            == 409
        )

        monkeypatch.setattr(pipeline_jobs_router, "is_any_pipeline_job_active", lambda: False)
        resp = client.post(
            "/api/jobs/glossary-series",
            json={"series": "TestSeries", "folders": [ch2.name, ch1.name, ch3.name]},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["eligible_chapters"] == 2
        assert body["chapters_skipped"] == 1

        done_job = _wait_for_job_done(body["job_id"])
    assert done_job["status"] == "done"
    assert len(extract_calls) == 1
    assert extract_calls[0][1] == ["TestSeries_Ch_1", "TestSeries_Ch_2"]
    assert done_job["summary"] == {
        "added": 1,
        "existing_preserved": 1,
        "quarantined": 3,
        "chapters_processed": 2,
        "chapters_skipped": 1,
    }
    assert isinstance(done_job["elapsed_s"], float)
    assert "glossary" in done_job["step_timings"]

    saved_g = json.loads(g_path.read_text(encoding="utf-8"))
    assert saved_g["Renee"]["ar"] == "ريني اليدوية"
    assert saved_g["Lartania"]["ar"] == "لارتانيا"


def test_series_pipeline_auto_glossary_runs_single_swap_before_translate(tmp_path, monkeypatch):
    env = _setup_pipeline_env(tmp_path, monkeypatch)

    ch1 = env["captures_dir"] / "Batch_Ch_1"
    ch2 = env["captures_dir"] / "Batch_Ch_2"
    ch1.mkdir()
    ch2.mkdir()
    (ch1 / "chapter_info.json").write_text(
        json.dumps({"series": "BatchSeries", "lang": "en"}), encoding="utf-8"
    )
    (ch1 / "ocr_bubbles.json").write_text(
        json.dumps([{"image": "001.png", "bubbles": [{"text": "Renee."}]}]),
        encoding="utf-8",
    )
    (ch2 / "chapter_info.json").write_text(
        json.dumps({"series": "BatchSeries", "lang": "en"}), encoding="utf-8"
    )

    events = []

    def _fake_ocr(target_dir, req, *args, **kwargs):
        events.append(("ocr", target_dir.name))
        (target_dir / "ocr_bubbles.json").write_text(
            json.dumps([{"image": "001.png", "bubbles": [{"text": "Palateo."}]}]),
            encoding="utf-8",
        )
        return {"ok": True}

    def _fake_extract(series_slug, batches, existing_g, **kwargs):
        events.append(("glossary", [b[0] for b in batches]))
        return {
            "draft_entries": {"Palateo": {"ar": "بالاتيو", "type": "character", "gender": "M"}},
            "quarantined_count": 0,
            "chapters": [{"chapter": b[0]} for b in batches],
        }

    def _fake_translate(target_dir, req, *args, **kwargs):
        events.append(("translate", target_dir.name))
        return {"ok": True}

    def _fake_typeset(target_dir, *args, **kwargs):
        events.append(("typeset", target_dir.name))
        return {"ok": True}

    monkeypatch.setattr(pipeline_jobs_router, "run_ocr_sync", _fake_ocr)
    monkeypatch.setattr(ge, "extract_glossary_for_chapters", _fake_extract)
    monkeypatch.setattr(pipeline_jobs_router, "run_translate_sync", _fake_translate)
    monkeypatch.setattr(pipeline_jobs_router, "run_typeset_sync", _fake_typeset)

    with TestClient(env["app"]) as client:
        resp = client.post(
            "/api/jobs/series-pipeline",
            json={
                "folders": [ch1.name, ch2.name],
                "series": "BatchSeries",
                "lang": "en",
                "auto_glossary": True,
            },
        )
        assert resp.status_code == 200
        done_job = _wait_for_job_done(resp.json()["job_id"])
    assert done_job["status"] == "done"

    # OCR only ran for ch2 (ch1 already had OCR)
    assert events.count(("ocr", "Batch_Ch_2")) == 1
    assert ("ocr", "Batch_Ch_1") not in events
    # Glossary ran ONCE for both chapters BEFORE any translate call
    gloss_idx = next(i for i, e in enumerate(events) if e[0] == "glossary")
    first_tr_idx = next(i for i, e in enumerate(events) if e[0] == "translate")
    assert events[gloss_idx] == ("glossary", ["Batch_Ch_1", "Batch_Ch_2"])
    assert gloss_idx < first_tr_idx
    assert ("translate", "Batch_Ch_1") in events
    assert ("translate", "Batch_Ch_2") in events
