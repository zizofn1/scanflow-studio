"""Offline tests for exact job wall-clock timings and per-step timings (Fix #5)."""

import time
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.glossary_extractor as glossary_extractor
import core.llama_manager as llama_manager
import core.pipeline.progress as pipeline_progress
import core.pipeline_runtime as pipeline_runtime
import core.storage as core_storage
import routers.pipeline_jobs as pipeline_jobs_router


@pytest.fixture
def jobs_env(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True)
    ch_dir = captures_dir / "demo_ch1"
    ch_dir.mkdir()
    (ch_dir / "001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (ch_dir / "chapter_info.json").write_text(
        '{"title": "Demo Chapter 1", "series": "Demo Series", "lang": "en"}',
        encoding="utf-8",
    )
    (ch_dir / "ocr_bubbles.json").write_text(
        '[{"page_idx": 0, "image": "001.png", "bubbles": [{"text": "Hello", "translation": ""}]}]',
        encoding="utf-8",
    )

    jobs_state_path = tmp_path / "jobs_state.json"
    fresh_jobs = {}

    monkeypatch.setattr(core_config, "CAPTURES_DIR", captures_dir, raising=False)
    monkeypatch.setattr(core_storage, "CAPTURES_DIR", captures_dir, raising=False)
    monkeypatch.setattr(pipeline_progress, "JOBS_STATE_PATH", jobs_state_path)
    monkeypatch.setattr(pipeline_runtime, "JOBS_STATE_PATH", jobs_state_path)
    monkeypatch.setattr(pipeline_progress, "jobs", fresh_jobs)
    monkeypatch.setattr(pipeline_runtime, "jobs", fresh_jobs)
    monkeypatch.setattr(pipeline_jobs_router, "jobs", fresh_jobs)

    app = FastAPI()
    app.include_router(pipeline_jobs_router.router)
    with TestClient(app) as client:
        yield {
            "client": client,
            "captures_dir": captures_dir,
            "jobs": fresh_jobs,
        }


def _wait_for_terminal(client: TestClient, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        res = client.get("/api/jobs/active?include_recent=true")
        assert res.status_code == 200
        for j in res.json()["jobs"]:
            if j.get("job_id") == job_id and j.get("status") in ("done", "error", "cancelled"):
                return j
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} did not reach terminal state within {timeout}s")


def test_nonstream_pipeline_records_exact_elapsed_and_step_timings_and_freezes(jobs_env, monkeypatch):
    client = jobs_env["client"]

    def fake_ocr(*_args, **_kwargs):
        time.sleep(0.05)
        return {"ok": True, "lang": "en", "pages": []}

    def fake_find_ner():
        return "mock-qwen3.gguf"

    def fake_extract_glossary(*_args, **_kwargs):
        time.sleep(0.05)
        return {"draft_entries": {}}

    def fake_translate(*_args, **_kwargs):
        time.sleep(0.05)
        return {"ok": True, "modified_page_indices": [0], "retranslated_bubbles": 1}

    def fake_typeset(*_args, **_kwargs):
        time.sleep(0.05)
        return {"ok": True, "rendered": []}

    monkeypatch.setattr(pipeline_jobs_router, "run_ocr_sync", fake_ocr)
    monkeypatch.setattr(llama_manager, "is_ner_model_available", lambda *a, **kw: True)
    monkeypatch.setattr(glossary_extractor, "extract_glossary_for_chapters", fake_extract_glossary)
    monkeypatch.setattr(pipeline_jobs_router, "run_translate_sync", fake_translate)
    monkeypatch.setattr(pipeline_jobs_router, "run_typeset_sync", fake_typeset)

    resp = client.post(
        "/api/jobs/pipeline",
        json={
            "folder": "demo_ch1",
            "lang": "en",
            "series": "Demo Series",
            "run_ocr": True,
            "run_translate": True,
            "run_typeset": True,
            "stream_pages": False,
            "glossary_mode": "before",
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    job = _wait_for_terminal(client, job_id)
    assert job["status"] == "done"
    assert isinstance(job["started_at"], (int, float))
    assert isinstance(job["finished_at"], (int, float))
    assert job["finished_at"] >= job["started_at"]
    assert job["elapsed_s"] == round(job["finished_at"] - job["started_at"], 1)
    assert job["elapsed_sec"] == job["elapsed_s"]

    step_timings = job["step_timings"]
    for step in ("ocr", "glossary", "translate", "typeset"):
        assert step in step_timings, f"Missing step timing for {step}"
        assert step_timings[step] >= 0.0

    frozen_finished = job["finished_at"]
    frozen_elapsed = job["elapsed_s"]
    time.sleep(0.15)
    res2 = client.get("/api/jobs/active?include_recent=true")
    job2 = next(j for j in res2.json()["jobs"] if j["job_id"] == job_id)
    assert job2["finished_at"] == frozen_finished
    assert job2["elapsed_s"] == frozen_elapsed


def test_cancel_freezes_elapsed_and_preserves_completed_step_timings(jobs_env, monkeypatch):
    client = jobs_env["client"]
    job_holder = {}

    def fake_ocr(*_args, **_kwargs):
        time.sleep(0.05)
        return {"ok": True, "lang": "en", "pages": []}

    def fake_translate(*_args, **_kwargs):
        jid = job_holder["id"]
        client.post(f"/api/jobs/{jid}/cancel")
        time.sleep(0.05)
        return {"ok": True, "modified_page_indices": [], "retranslated_bubbles": 0}

    monkeypatch.setattr(pipeline_jobs_router, "run_ocr_sync", fake_ocr)
    monkeypatch.setattr(pipeline_jobs_router, "run_translate_sync", fake_translate)

    resp = client.post(
        "/api/jobs/pipeline",
        json={
            "folder": "demo_ch1",
            "lang": "en",
            "series": "Demo Series",
            "run_ocr": True,
            "run_translate": True,
            "run_typeset": False,
            "stream_pages": False,
            "glossary_mode": "off",
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    job_holder["id"] = job_id

    job = _wait_for_terminal(client, job_id)
    assert job["status"] == "cancelled"
    assert isinstance(job["finished_at"], (int, float))
    assert job["elapsed_s"] == round(job["finished_at"] - job["started_at"], 1)
    assert "ocr" in job["step_timings"]
