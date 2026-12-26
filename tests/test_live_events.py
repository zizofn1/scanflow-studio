"""Tests for instant /health, live SSE EventBus, and library_series mtime cache."""

import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

import core.config as core_config
import core.events as live_events
import core.library_series as library_series
import scraper_bridge


def test_health_is_instant_without_llama_io(monkeypatch):
    monkeypatch.setattr(scraper_bridge, "LLAMA_SERVER_URL", "http://127.0.0.1:59999")
    t0 = time.perf_counter()
    res = asyncio.run(scraper_bridge.health_check())
    dt = time.perf_counter() - t0
    assert res["status"] == "ok"
    assert "llama_online" in res
    assert "captures_count" in res
    assert dt < 0.05, f"health_check should be O(1) instant, took {dt:.3f}s"


def test_event_bus_cross_thread_publish_and_sse_format():
    async def _run():
        sub = live_events.subscribe(maxsize=8)
        _loop, q = sub
        try:
            def _worker():
                live_events.publish_event(
                    "captures_changed",
                    {"action": "added", "folder": "test_ch_1"},
                )

            t = threading.Thread(target=_worker)
            t.start()
            t.join(timeout=2.0)

            ev = await asyncio.wait_for(q.get(), timeout=1.0)
            assert ev["type"] == "captures_changed"
            assert ev["data"] == {"action": "added", "folder": "test_ch_1"}
            formatted = live_events.format_sse_event(ev["type"], ev["data"])
            assert formatted.startswith("event: captures_changed\ndata: ")
            assert formatted.endswith("\n\n")
            parsed = json.loads(formatted.split("data: ", 1)[1].strip())
            assert parsed["folder"] == "test_ch_1"
        finally:
            live_events.unsubscribe(sub)

    asyncio.run(_run())


def test_api_events_endpoint_streams_connected_and_closes():
    client = TestClient(scraper_bridge.app)
    with client.stream("GET", "/api/events") as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in (resp.headers.get("content-type") or "")
        assert resp.headers.get("cache-control") == "no-cache"
        assert resp.headers.get("x-accel-buffering") == "no"
        lines = []
        for line in resp.iter_lines():
            lines.append(line)
            if line == "":
                break
        joined = "\n".join(lines)
        assert "event: connected" in joined
        assert '"ok": true' in joined
        live_events.close_all_subscribers()


def test_library_series_registry_mtime_cache_and_isolation(tmp_path, monkeypatch):
    lib_a = tmp_path / "lib_a.json"
    lib_b = tmp_path / "lib_b.json"
    covers = tmp_path / "covers"
    covers.mkdir()

    monkeypatch.setattr(core_config, "SERIES_COVERS_DIR", covers)
    monkeypatch.setattr(core_config, "LIBRARY_SERIES_PATH", lib_a)
    library_series.upsert_library_series("Solo Leveling", category="action_fantasy")
    assert library_series.get_series_category("Solo Leveling") == "action_fantasy"

    # Update directly via API and confirm cache reflects immediately
    library_series.set_series_category("Solo Leveling", "romance_rofan")
    assert library_series.get_series_category("Solo Leveling") == "romance_rofan"

    # Switch to a separate registry file and verify strict isolation
    monkeypatch.setattr(core_config, "LIBRARY_SERIES_PATH", lib_b)
    assert library_series.get_series_category("Solo Leveling") == ""
    library_series.upsert_library_series("Solo Leveling", category="comedy_parody")
    assert library_series.get_series_category("Solo Leveling") == "comedy_parody"

    # Back to lib_a still holds its own cached value
    monkeypatch.setattr(core_config, "LIBRARY_SERIES_PATH", lib_a)
    assert library_series.get_series_category("Solo Leveling") == "romance_rofan"


def test_resolve_capture_dir_supports_long_imported_folder_names_and_blocks_traversal(tmp_path, monkeypatch):
    from fastapi import HTTPException
    import core.storage as core_storage

    captures_dir = tmp_path / "captures"
    captures_dir.mkdir()
    monkeypatch.setattr(core_storage, "CAPTURES_DIR", captures_dir)

    long_name = "I_Banged_All_My_Classmates_After_Graduation_—_Chapter_15_October_1,_2026_2026-12-16_19-45_a1b2c3"
    assert len(long_name) > 80
    long_dir = captures_dir / long_name
    long_dir.mkdir()

    assert core_storage.resolve_capture_dir(long_name) == long_dir.resolve()

    for bad in ("", "   ", "..", "../evil", "a/b", "a\\b", "bad:name"):
        with pytest.raises(HTTPException) as exc_info:
            core_storage.resolve_capture_dir(bad)
        assert exc_info.value.status_code in (400, 404)

