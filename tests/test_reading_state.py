"""Offline FastAPI TestClient tests for cross-device reading state sync & read status."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.pipeline_runtime as pipeline_runtime
import core.reading_state as core_reading_state
import core.storage as core_storage
import dataset_manager as dm
import routers.captures as captures_router
import routers.reading as reading_router
import vault


@pytest.fixture
def reading_env(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    archived_dir = tmp_path / "archived"
    captures_dir.mkdir(parents=True)
    archived_dir.mkdir(parents=True)
    reading_state_path = tmp_path / "reading_state.json"
    vault_key_path = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(core_config, "ARCHIVED_JSON_DIR", archived_dir)
    monkeypatch.setattr(pipeline_runtime, "archive_jsons_and_purge_images", lambda d, force=True: {"archived_jsons": []})
    monkeypatch.setattr(captures_router, "archive_jsons_and_purge_images", lambda d, force=True: {"archived_jsons": []})
    monkeypatch.setattr(core_config, "READING_STATE_PATH", reading_state_path)
    monkeypatch.setattr(core_reading_state, "READING_STATE_PATH", reading_state_path)
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )
    monkeypatch.setattr(dm, "get_dataset_folders_set", lambda: set())

    app = FastAPI()
    app.include_router(reading_router.router)
    app.include_router(captures_router.router)
    client = TestClient(app)
    return {
        "client": client,
        "captures_dir": captures_dir,
        "reading_state_path": reading_state_path,
    }


def _create_chapter(captures_dir, folder, series="Test Series", chapter="1", title=None):
    ch_dir = captures_dir / folder
    ch_dir.mkdir(parents=True, exist_ok=True)
    meta = {"title": title or folder, "series": series, "chapter": chapter}
    (ch_dir / "chapter_info.json").write_text(json.dumps(meta), encoding="utf-8")
    return ch_dir


def test_get_reading_state_empty(reading_env):
    resp = reading_env["client"].get("/api/reading-state")
    assert resp.status_code == 200
    assert resp.json() == {"progress": {}, "recent_reads": []}


def test_put_progress_persistence_and_timestamp_merge(reading_env):
    client = reading_env["client"]
    path = reading_env["reading_state_path"]

    # Initial write
    r1 = client.put(
        "/api/reading-state/progress/ch_01",
        json={
            "pct": 42.5,
            "series": "Solo Leveling",
            "title": "Chapter 1",
            "updated_at": "2026-12-19T10:00:00Z",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["updated"] is True
    assert r1.json()["progress"]["ch_01"]["pct"] == 42.5
    assert path.exists()

    # Stale update should NOT overwrite newer progress
    r_stale = client.put(
        "/api/reading-state/progress/ch_01",
        json={
            "pct": 10.0,
            "series": "Solo Leveling",
            "title": "Chapter 1",
            "updated_at": "2026-12-19T09:00:00Z",
        },
    )
    assert r_stale.status_code == 200
    assert r_stale.json()["updated"] is False
    assert r_stale.json()["progress"]["ch_01"]["pct"] == 42.5

    # Newer update SHOULD overwrite
    r_new = client.put(
        "/api/reading-state/progress/ch_01",
        json={
            "pct": 88.0,
            "series": "Solo Leveling",
            "title": "Chapter 1",
            "updated_at": "2026-12-19T11:00:00Z",
        },
    )
    assert r_new.status_code == 200
    assert r_new.json()["updated"] is True
    assert r_new.json()["progress"]["ch_01"]["pct"] == 88.0

    # Missing updated_at SHOULD overwrite with current UTC timestamp
    r_missing_ts = client.put(
        "/api/reading-state/progress/ch_01",
        json={"pct": 95.0},
    )
    assert r_missing_ts.status_code == 200
    assert r_missing_ts.json()["updated"] is True
    assert r_missing_ts.json()["progress"]["ch_01"]["pct"] == 95.0
    assert r_missing_ts.json()["recent_reads"][0]["series"] == "Solo Leveling"

    # Verify persisted JSON on disk
    disk = json.loads(path.read_text(encoding="utf-8"))
    assert disk["progress"]["ch_01"]["pct"] == 95.0
    assert len(disk["recent_reads"]) == 1


def test_recent_reads_dedup_and_cap_30(reading_env):
    client = reading_env["client"]
    for i in range(35):
        resp = client.put(
            f"/api/reading-state/progress/ch_{i:02d}",
            json={
                "pct": i * 2,
                "series": f"Series {i}",
                "title": f"Chapter {i}",
                "updated_at": f"2026-12-19T10:{i:02d}:00Z",
            },
        )
        assert resp.status_code == 200

    # Update an existing chapter to verify deduplication
    client.put(
        "/api/reading-state/progress/ch_34",
        json={
            "pct": 100,
            "series": "Series 34",
            "title": "Chapter 34",
            "updated_at": "2026-12-19T12:00:00Z",
        },
    )
    state = client.get("/api/reading-state").json()
    assert len(state["recent_reads"]) == 30
    assert state["recent_reads"][0]["folder"] == "ch_34"
    folders = [r["folder"] for r in state["recent_reads"]]
    assert len(folders) == len(set(folders))


def test_import_merges_second_device_without_overwriting_newer(reading_env):
    client = reading_env["client"]
    captures_dir = reading_env["captures_dir"]
    _create_chapter(captures_dir, "legacy_ch", series="S1", chapter="1")
    _create_chapter(captures_dir, "phone_ch", series="S1", chapter="2")
    _create_chapter(captures_dir, "pc_read_only", series="S2", chapter="1")

    # Device 1 imports legacy_ch
    r1 = client.post(
        "/api/reading-state/import",
        json={
            "progress": {"legacy_ch": {"pct": 55, "updated_at": "2026-12-19T12:00:00Z"}},
            "recent_reads": [
                {
                    "folder": "legacy_ch",
                    "series": "S1",
                    "title": "Legacy Ch",
                    "pct": 55,
                    "updatedAt": 1797681600000,
                }
            ],
            "read_chapters": ["pc_read_only"],
        },
    )
    assert r1.status_code == 200
    assert r1.json()["imported"] is True
    assert "pc_read_only" in r1.json()["backfilled_read"]

    # Device 2 merges into NON-EMPTY server state:
    # - older legacy_ch (should NOT overwrite 55%)
    # - new phone_ch at 100% (should be added AND backfilled)
    r2 = client.post(
        "/api/reading-state/import",
        json={
            "progress": {
                "legacy_ch": {"pct": 20, "updated_at": "2026-12-18T12:00:00Z"},
                "phone_ch": {"pct": 100, "updated_at": "2026-12-19T15:00:00Z"},
            },
            "recent_reads": [],
            "read_chapters": ["phone_ch"],
        },
    )
    assert r2.status_code == 200
    assert r2.json()["imported"] is True
    prog = r2.json()["progress"]
    assert prog["legacy_ch"]["pct"] == 55.0
    assert prog["phone_ch"]["pct"] == 100.0
    assert "phone_ch" in r2.json()["backfilled_read"]

    caps = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert caps["pc_read_only"]["read_confirmed_at"] is not None
    assert caps["phone_ch"]["read_confirmed_at"] is not None


def test_backfill_on_high_pct_and_lower_pct_does_not_clear(reading_env):
    client = reading_env["client"]
    captures_dir = reading_env["captures_dir"]
    _create_chapter(captures_dir, "ch_done", series="S", chapter="1")

    # Reaching pct >= 95 backfills read_confirmed_at
    r = client.put(
        "/api/reading-state/progress/ch_done",
        json={"pct": 96.0, "updated_at": "2026-12-19T10:00:00Z"},
    )
    assert r.status_code == 200

    caps = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    original_ts = caps["ch_done"]["read_confirmed_at"]
    assert original_ts is not None

    # Re-opening chapter at pct 3.0 MUST NOT clear read_confirmed_at
    r_low = client.put(
        "/api/reading-state/progress/ch_done",
        json={"pct": 3.0, "updated_at": "2026-12-19T12:00:00Z"},
    )
    assert r_low.status_code == 200

    caps_after = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert caps_after["ch_done"]["read_confirmed_at"] == original_ts


def test_explicit_unread_persists_and_not_flipped_by_older_pct_100(reading_env):
    client = reading_env["client"]
    captures_dir = reading_env["captures_dir"]
    _create_chapter(captures_dir, "ch_unread", series="S", chapter="1")

    # Mark read via high progress
    client.put(
        "/api/reading-state/progress/ch_unread",
        json={"pct": 100.0, "updated_at": "2026-12-19T10:00:00Z"},
    )
    caps = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert caps["ch_unread"]["read_confirmed_at"] is not None

    # Explicitly unmark as unread
    r_unmark = client.post("/api/captures/ch_unread/confirm-read?read=false")
    assert r_unmark.status_code == 200
    assert r_unmark.json()["read"] is False

    # Captures cache MUST be invalidated immediately
    caps_after = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert caps_after["ch_unread"]["read_confirmed_at"] is None

    # Reconcile MUST NOT flip it back to read because of older pct=100.0
    r_rec = client.post("/api/reading-state/reconcile")
    assert r_rec.status_code == 200
    assert "ch_unread" not in r_rec.json()["backfilled"]

    caps_final = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert caps_final["ch_unread"]["read_confirmed_at"] is None


def test_confirm_read_invalidates_captures_cache_immediately(reading_env):
    client = reading_env["client"]
    captures_dir = reading_env["captures_dir"]
    _create_chapter(captures_dir, "ch_cache", series="CacheSeries", chapter="1")

    # Warm captures cache
    warm = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert warm["ch_cache"]["read_confirmed_at"] is None

    # Confirm read
    r = client.post("/api/captures/ch_cache/confirm-read?mark_previous_only=false&read=true")
    assert r.status_code == 200
    assert "ch_cache" in r.json()["confirmed"]

    # Immediate GET /api/captures must reflect read_confirmed_at
    after = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert after["ch_cache"]["read_confirmed_at"] is not None


def test_delete_capture_cleans_reading_state(reading_env):
    client = reading_env["client"]
    _create_chapter(reading_env["captures_dir"], "del_ch", series="Del Series", chapter="1", title="Del Ch")

    client.put(
        "/api/reading-state/progress/del_ch",
        json={"pct": 60, "series": "Del Series", "title": "Del Ch"},
    )
    assert "del_ch" in client.get("/api/reading-state").json()["progress"]

    resp = client.delete("/api/captures/del_ch")
    assert resp.status_code == 200

    after = client.get("/api/reading-state").json()
    assert "del_ch" not in after["progress"]
    assert all(r["folder"] != "del_ch" for r in after["recent_reads"])
