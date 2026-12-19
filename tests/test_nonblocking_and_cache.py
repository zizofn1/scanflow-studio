"""Regression tests for captures cache, non-blocking event loop, lock isolation, and SSE termination."""

import asyncio
import base64
import io
import threading
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import core.captures_cache as captures_cache
import core.config as core_config
import core.pipeline.progress as progress
import core.pipeline.typeset_stage as typeset_stage
import core.storage as core_storage
import dataset_manager as dm
import gdrive_sync
import routers.captures as captures_router
import routers.pipeline_jobs as pipeline_jobs_router
import vault


def _make_png_data_url() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (40, 120, 220)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    archived_dir = tmp_path / "archived"
    captures_dir.mkdir(parents=True)
    archived_dir.mkdir(parents=True)

    discover_path = tmp_path / "discover_sources.json"
    chapters_idx_path = tmp_path / "chapters_index.json"
    vault_key_path = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, typeset_stage, vault, pipeline_jobs_router):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir)
    for mod in (core_config, typeset_stage):
        monkeypatch.setattr(mod, "ARCHIVED_JSON_DIR", archived_dir)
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

    app = FastAPI()
    app.include_router(captures_router.router)
    app.include_router(pipeline_jobs_router.router)

    @app.get("/health")
    async def _health():
        return {"status": "ok"}

    return {"app": app, "captures_dir": captures_dir}


def test_captures_cache_hit_and_mutation_invalidations(isolated_app, monkeypatch):
    app = isolated_app["app"]
    captures_dir = isolated_app["captures_dir"]
    client = TestClient(app)

    calls = 0
    real_list_vault = vault.list_vault_files

    def _counting_list_vault(d, prefix=""):
        nonlocal calls
        calls += 1
        return real_list_vault(d, prefix)

    monkeypatch.setattr(vault, "list_vault_files", _counting_list_vault)

    # 1. POST /api/capture populates folder
    r = client.post(
        "/api/capture",
        json={
            "chapter_folder": "cache_ch1",
            "title": "Cache Ch 1",
            "url": "https://example.test/ch1",
            "lang": "kr",
            "slice_index": 1,
            "filename": "001.png",
            "image_data_url": _make_png_data_url(),
        },
    )
    assert r.status_code == 200

    # First GET scans folder once
    r1 = client.get("/api/captures")
    assert r1.status_code == 200
    assert len(r1.json()["chapters"]) == 1
    assert calls == 1

    # Second GET hits warm cache — zero extra vault scans
    r2 = client.get("/api/captures")
    assert r2.status_code == 200
    assert len(r2.json()["chapters"]) == 1
    assert calls == 1

    # 2. PUT bubbles invalidates cache immediately
    rb = client.put(
        "/api/captures/cache_ch1/bubbles",
        json={"pages": [{"image": "001.png", "bubbles": [{"text": "hi", "translation": "مرحبا"}]}]},
    )
    assert rb.status_code == 200
    r3 = client.get("/api/captures")
    assert r3.status_code == 200
    assert r3.json()["chapters"][0]["has_ocr"] is True
    assert calls == 2

    # 3. confirm-read invalidates cache immediately
    rc = client.post("/api/captures/cache_ch1/confirm-read")
    assert rc.status_code == 200
    r4 = client.get("/api/captures")
    assert r4.status_code == 200
    assert r4.json()["chapters"][0]["read_confirmed_at"] is not None
    assert calls == 3

    # 4. lock-all invalidates cache immediately
    rl = client.post("/api/captures/lock-all")
    assert rl.status_code == 200
    r5 = client.get("/api/captures")
    assert r5.status_code == 200
    assert r5.json()["chapters"][0]["is_locked"] is True
    assert calls == 4

    # 5. DELETE invalidates cache immediately
    rd = client.delete("/api/captures/cache_ch1")
    assert rd.status_code == 200
    r6 = client.get("/api/captures")
    assert r6.status_code == 200
    assert r6.json()["chapters"] == []
    captures_cache.invalidate_captures_cache(None, captures_dir)


def test_event_loop_not_blocked_during_import_pack(isolated_app, monkeypatch):
    app = isolated_app["app"]

    def _slow_pack(chapter_dir, valid_exts=()):
        time.sleep(0.25)
        return {"ok": True, "packed": 1}

    monkeypatch.setattr(vault, "pack_chapter_vault", _slow_pack)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Prime cache with one capture
            await client.post(
                "/api/capture",
                json={
                    "chapter_folder": "seed_ch",
                    "title": "Seed",
                    "lang": "kr",
                    "filename": "001.png",
                    "image_data_url": _make_png_data_url(),
                },
            )
            await client.get("/api/captures")

            import_task = asyncio.create_task(
                client.post(
                    "/api/chapters/import",
                    json={
                        "title": "Slow Import",
                        "url": "https://example.test/slow",
                        "lang": "kr",
                        "series": "Slow",
                        "chapter": "1",
                        "images": [{"data_url": _make_png_data_url()}],
                    },
                )
            )
            await asyncio.sleep(0.05)

            t0 = time.perf_counter()
            r_health, r_caps = await asyncio.gather(
                client.get("/health"),
                client.get("/api/captures"),
            )
            dt = time.perf_counter() - t0

            assert r_health.status_code == 200
            assert r_caps.status_code == 200
            assert dt < 0.20, f"Event loop stalled during import pack: {dt:.3f}s"

            r_imp = await import_task
            assert r_imp.status_code == 200

    asyncio.run(_run())


def test_get_jobs_persistence_status_does_not_block_on_persist_lock():
    locked_ev = threading.Event()
    release_ev = threading.Event()

    def _hold_persist_lock():
        with progress._jobs_persist_lock:
            locked_ev.set()
            release_ev.wait(timeout=2.0)

    t = threading.Thread(target=_hold_persist_lock)
    t.start()
    try:
        assert locked_ev.wait(timeout=1.0)
        t0 = time.perf_counter()
        status = progress.get_jobs_persistence_status()
        dt = time.perf_counter() - t0
        assert isinstance(status, dict)
        assert "ok" in status
        assert dt < 0.1, f"get_jobs_persistence_status blocked on _jobs_persist_lock: {dt:.3f}s"
    finally:
        release_ev.set()
        t.join(timeout=2.0)


@pytest.mark.parametrize("terminal_status", ["done", "error", "cancelled", "interrupted"])
def test_stream_job_terminates_on_terminal_statuses(isolated_app, terminal_status):
    app = isolated_app["app"]
    client = TestClient(app)
    jid = f"term_{terminal_status}"
    with progress._jobs_lock:
        progress.jobs[jid] = {
            "job_id": jid,
            "status": terminal_status,
            "pct": 100 if terminal_status == "done" else 10,
            "message": terminal_status,
        }
    try:
        resp = client.get(f"/api/jobs/{jid}/stream")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-cache"
        assert resp.headers.get("x-accel-buffering") == "no"
        assert f'"status": "{terminal_status}"' in resp.text
    finally:
        with progress._jobs_lock:
            progress.jobs.pop(jid, None)
