"""Offline FastAPI TestClient tests for cross-device reading state sync."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.pipeline_runtime as pipeline_runtime
import core.reading_state as core_reading_state
import core.storage as core_storage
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

    app = FastAPI()
    app.include_router(reading_router.router)
    app.include_router(captures_router.router)
    client = TestClient(app)
    return {
        "client": client,
        "captures_dir": captures_dir,
        "reading_state_path": reading_state_path,
    }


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


def test_import_legacy_only_when_empty(reading_env):
    client = reading_env["client"]
    payload = {
        "progress": {"legacy_ch": {"pct": 55, "updated_at": "2026-12-18T12:00:00Z"}},
        "recent_reads": [
            {
                "folder": "legacy_ch",
                "series": "Legacy Series",
                "title": "Legacy Ch",
                "pct": 55,
                "updatedAt": 1797595200000,
            }
        ],
    }
    r1 = client.post("/api/reading-state/import", json=payload)
    assert r1.status_code == 200
    assert r1.json()["imported"] is True
    assert r1.json()["progress"]["legacy_ch"]["pct"] == 55.0

    # Second import should NOT overwrite non-empty server state
    r2 = client.post(
        "/api/reading-state/import",
        json={
            "progress": {"other_ch": {"pct": 20}},
            "recent_reads": [],
        },
    )
    assert r2.status_code == 200
    assert r2.json()["imported"] is False
    assert "legacy_ch" in r2.json()["progress"]
    assert "other_ch" not in r2.json()["progress"]


def test_delete_capture_cleans_reading_state(reading_env):
    client = reading_env["client"]
    ch_dir = reading_env["captures_dir"] / "del_ch"
    ch_dir.mkdir()
    (ch_dir / "chapter_info.json").write_text(json.dumps({"title": "Del Ch"}), encoding="utf-8")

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
