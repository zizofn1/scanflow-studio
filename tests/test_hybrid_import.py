"""Unit tests for Hybrid Download Mode on POST /api/chapters/import."""

import base64

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.captures_cache as captures_cache
import core.config as core_config
import core.storage as core_storage
import dataset_manager as dm
import gdrive_sync
import routers.captures as captures_router
import vault

_FAKE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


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


def test_import_chapter_forwards_referer_and_saves_images(isolated_app, monkeypatch):
    seen_referers: list[tuple[str, str]] = []

    async def _fake_fetch(client, url, referer="", min_bytes=200):
        seen_referers.append((url, referer))
        payload = _FAKE_PNG + b"\x00" * 600
        return payload, "image/png", ".png"

    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fake_fetch)

    client = TestClient(isolated_app["app"])
    resp = client.post(
        "/api/chapters/import",
        json={
            "title": "Hybrid Test Ch.1",
            "url": "https://comix.li/title/demo/1-chapter-1",
            "referer": "https://comix.li/title/demo/1-chapter-1",
            "lang": "en",
            "series": "Hybrid Demo",
            "chapter": "1",
            "cover_url": "https://cdn.example/cover.png",
            "images": [
                {"url": "https://cdn.example/page1.png"},
                {"url": "https://cdn.example/page2.png"},
            ],
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["requested_count"] == 2
    assert body["saved_count"] == 2
    assert body["failed_count"] == 0
    assert body["capture"]["image_count"] == 2
    assert ("https://cdn.example/page1.png", "https://comix.li/title/demo/1-chapter-1") in seen_referers
    assert ("https://cdn.example/page2.png", "https://comix.li/title/demo/1-chapter-1") in seen_referers
    assert ("https://cdn.example/cover.png", "https://comix.li/title/demo/1-chapter-1") in seen_referers


def test_import_chapter_retries_transient_failure_and_reports_counts(isolated_app, monkeypatch):
    attempts: dict[str, int] = {}

    async def _fake_sleep(_delay):
        return None

    async def _fake_fetch_flaky(client, url, referer="", min_bytes=200):
        attempts[url] = attempts.get(url, 0) + 1
        # Simulate transient failure on first attempt for page2, succeeds on retry
        if url.endswith("page2.png") and attempts[url] == 1:
            return None
        return _FAKE_PNG + b"\x00" * 600, "image/png", ".png"

    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fake_fetch_flaky)
    monkeypatch.setattr(captures_router.asyncio, "sleep", _fake_sleep)

    client = TestClient(isolated_app["app"])
    resp = client.post(
        "/api/chapters/import",
        json={
            "title": "Retry Test Ch.4",
            "url": "https://comix.li/title/demo/4-chapter-4",
            "referer": "https://comix.li/title/demo/4-chapter-4",
            "lang": "en",
            "series": "Retry Demo",
            "chapter": "4",
            "images": [
                {"url": "https://cdn.example/page1.png"},
                {"url": "https://cdn.example/page2.png"},
                {"url": "https://cdn.example/page3.png"},
            ],
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["requested_count"] == 3
    assert body["saved_count"] == 3
    assert body["failed_count"] == 0
    assert attempts["https://cdn.example/page2.png"] == 2


def test_import_chapter_reports_partial_failed_count_when_above_threshold(isolated_app, monkeypatch):
    async def _fake_sleep(_delay):
        return None

    async def _fake_fetch_partial_ok(client, url, referer="", min_bytes=200):
        if url.endswith("page3.png"):
            return None
        return _FAKE_PNG + b"\x00" * 600, "image/png", ".png"

    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fake_fetch_partial_ok)
    monkeypatch.setattr(captures_router.asyncio, "sleep", _fake_sleep)

    client = TestClient(isolated_app["app"])
    resp = client.post(
        "/api/chapters/import",
        json={
            "title": "Partial OK Ch.5",
            "url": "https://comix.li/title/demo/5-chapter-5",
            "referer": "https://comix.li/title/demo/5-chapter-5",
            "lang": "en",
            "series": "Retry Demo",
            "chapter": "5",
            "images": [
                {"url": "https://cdn.example/page1.png"},
                {"url": "https://cdn.example/page2.png"},
                {"url": "https://cdn.example/page3.png"},
            ],
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["requested_count"] == 3
    assert body["saved_count"] == 2
    assert body["failed_count"] == 1


def test_import_chapter_returns_cdn_blocked_and_cleans_up_on_403_or_majority_failure(
    isolated_app, monkeypatch
):
    captures_dir = isolated_app["captures_dir"]

    async def _fake_fetch_blocked(client, url, referer="", min_bytes=200):
        return None

    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fake_fetch_blocked)

    client = TestClient(isolated_app["app"])
    resp = client.post(
        "/api/chapters/import",
        json={
            "title": "Blocked Ch.2",
            "url": "https://comix.li/title/demo/2-chapter-2",
            "referer": "https://comix.li/title/demo/2-chapter-2",
            "lang": "en",
            "series": "Blocked Demo",
            "chapter": "2",
            "images": [
                {"url": "https://blocked.cdn/1.webp"},
                {"url": "https://blocked.cdn/2.webp"},
                {"url": "https://blocked.cdn/3.webp"},
            ],
        },
    )

    assert resp.status_code == 502
    assert resp.headers.get("X-Import-Error-Code") == "cdn_blocked"
    assert "CDN_BLOCKED" in resp.json()["detail"]
    assert list(captures_dir.iterdir()) == []

    # Majority failure (1/3 saved -> <50%) should also trigger cdn_blocked and clean up
    calls = {"n": 0}

    async def _fake_fetch_partial(client, url, referer="", min_bytes=200):
        calls["n"] += 1
        if calls["n"] == 1:
            return _FAKE_PNG + b"\x00" * 600, "image/png", ".png"
        return None

    monkeypatch.setattr(captures_router, "fetch_image_bytes_smart", _fake_fetch_partial)
    resp2 = client.post(
        "/api/chapters/import",
        json={
            "title": "Partial Ch.3",
            "url": "https://comix.li/title/demo/3-chapter-3",
            "referer": "https://comix.li/title/demo/3-chapter-3",
            "lang": "en",
            "series": "Blocked Demo",
            "chapter": "3",
            "images": [
                {"url": "https://blocked.cdn/1.webp"},
                {"url": "https://blocked.cdn/2.webp"},
                {"url": "https://blocked.cdn/3.webp"},
            ],
        },
    )

    assert resp2.status_code == 502
    assert resp2.headers.get("X-Import-Error-Code") == "cdn_blocked"
    assert "1/3 saved" in resp2.json()["detail"]
    assert list(captures_dir.iterdir()) == []
