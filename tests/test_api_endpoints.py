"""Offline FastAPI TestClient tests for capture and settings endpoints."""

import base64
import io
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import core.config as core_config
import core.pipeline.typeset_stage as typeset_stage
import core.reading_state as core_reading_state
import core.settings as core_settings
import core.storage as core_storage
import dataset_manager as dm
import routers.captures as captures_router
import routers.settings as settings_router
import vault


def _make_png_bytes_and_data_url() -> tuple[bytes, str]:
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), (120, 80, 200)).save(buf, format="PNG")
    raw = buf.getvalue()
    data_url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    return raw, data_url


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    archived_dir = tmp_path / "archived"
    captures_dir.mkdir(parents=True)
    archived_dir.mkdir(parents=True)

    discover_path = tmp_path / "discover_sources.json"
    chapters_idx_path = tmp_path / "chapters_index.json"
    settings_path = tmp_path / "settings.json"
    reading_state_path = tmp_path / "reading_state.json"
    vault_key_path = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, typeset_stage, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir)
    for mod in (core_config, typeset_stage):
        monkeypatch.setattr(mod, "ARCHIVED_JSON_DIR", archived_dir)
    for mod in (core_config, core_storage):
        monkeypatch.setattr(mod, "DISCOVER_SOURCES_PATH", discover_path)
        monkeypatch.setattr(mod, "CHAPTERS_INDEX_PATH", chapters_idx_path)
    for mod in (core_config, core_settings):
        monkeypatch.setattr(mod, "SETTINGS_PATH", settings_path)
    for mod in (core_config, core_reading_state):
        monkeypatch.setattr(mod, "READING_STATE_PATH", reading_state_path)

    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )
    monkeypatch.setattr(dm, "get_dataset_folders_set", lambda: set())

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
    app.include_router(captures_router.router)
    app.include_router(settings_router.router)
    client = TestClient(app)
    return {
        "client": client,
        "tmp_path": tmp_path,
        "captures_dir": captures_dir,
        "discover_path": discover_path,
        "settings_path": settings_path,
    }


def test_capture_endpoint_with_url_payload(api_env):
    _, data_url = _make_png_bytes_and_data_url()
    resp = api_env["client"].post(
        "/api/capture",
        json={
            "chapter_folder": "demo_ch1",
            "title": "Demo Chapter 1",
            "url": "https://example-scan.test/manga/ch-1",
            "lang": "kr",
            "slice_index": 1,
            "filename": "001.png",
            "width": 2,
            "height": 2,
            "image_data_url": data_url,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert (api_env["captures_dir"] / "demo_ch1" / "001.png").exists()
    assert (api_env["captures_dir"] / "demo_ch1" / "chapter_info.json").exists()

    discover = json.loads(api_env["discover_path"].read_text(encoding="utf-8"))
    assert "example-scan.test" in discover


def test_capture_endpoint_with_source_url_payload(api_env):
    _, data_url = _make_png_bytes_and_data_url()
    resp1 = api_env["client"].post(
        "/api/capture",
        json={
            "chapter_folder": "demo_ch2",
            "title": "Demo Chapter 2",
            "url": "",
            "source_url": "https://alt-source.test/read/ch-2",
            "lang": "en",
            "slice_index": 1,
            "filename": "001.png",
            "image_data_url": data_url,
        },
    )
    assert resp1.status_code == 200
    assert resp1.json()["ok"] is True

    discover = json.loads(api_env["discover_path"].read_text(encoding="utf-8"))
    assert "alt-source.test" in discover

    # When both are supplied, source_url takes precedence for discover recording
    resp2 = api_env["client"].post(
        "/api/capture",
        json={
            "chapter_folder": "demo_ch2",
            "title": "Demo Chapter 2",
            "url": "https://ignored-url.test/read/ch-2",
            "source_url": "https://preferred-source.test/read/ch-2",
            "lang": "en",
            "slice_index": 2,
            "filename": "002.png",
            "image_data_url": data_url,
        },
    )
    assert resp2.status_code == 200
    discover = json.loads(api_env["discover_path"].read_text(encoding="utf-8"))
    assert "preferred-source.test" in discover
    assert "ignored-url.test" not in discover


def test_capture_endpoint_rejects_invalid_data_url(api_env):
    r1 = api_env["client"].post(
        "/api/capture",
        json={
            "chapter_folder": "bad_ch",
            "filename": "001.png",
            "image_data_url": "not-a-data-url",
        },
    )
    assert r1.status_code == 400

    r2 = api_env["client"].post(
        "/api/capture",
        json={
            "chapter_folder": "bad_ch",
            "filename": "001.png",
            "image_data_url": "data:image/png;base64,!!!invalid!!!",
        },
    )
    assert r2.status_code == 400


def test_captures_list_detail_serve_and_lock_all(api_env):
    png_bytes, data_url = _make_png_bytes_and_data_url()
    client = api_env["client"]
    cap_resp = client.post(
        "/api/capture",
        json={
            "chapter_folder": "vault_ch",
            "title": "Vault Chapter",
            "url": "https://scan.test/vault-ch",
            "lang": "kr",
            "slice_index": 1,
            "filename": "001.png",
            "image_data_url": data_url,
        },
    )
    assert cap_resp.status_code == 200

    list_resp = client.get("/api/captures")
    assert list_resp.status_code == 200
    chapters = list_resp.json()["chapters"]
    assert len(chapters) == 1
    assert chapters[0]["folder"] == "vault_ch"
    assert chapters[0]["image_count"] == 1

    detail_resp = client.get("/api/captures/vault_ch")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["ok"] is True
    assert detail["images"][0]["url"] == "/captures/vault_ch/001.png"

    serve_resp = client.get("/captures/vault_ch/001.png")
    assert serve_resp.status_code == 200
    assert serve_resp.content == png_bytes

    lock_resp = client.post("/api/captures/lock-all")
    assert lock_resp.status_code == 200
    assert lock_resp.json() == {"ok": True, "locked_chapters": 1}
    assert (api_env["captures_dir"] / "vault_ch" / vault.VAULT_FILENAME).exists()

    serve_after = client.get("/captures/vault_ch/001.png")
    assert serve_after.status_code == 200
    assert len(serve_after.content) > 0


def test_update_bubbles_marks_manual_edit_and_confirm_read(api_env):
    _, data_url = _make_png_bytes_and_data_url()
    client = api_env["client"]
    assert (
        client.post(
            "/api/capture",
            json={
                "chapter_folder": "edit_ch",
                "title": "Edit Chapter",
                "lang": "kr",
                "filename": "001.png",
                "image_data_url": data_url,
            },
        ).status_code
        == 200
    )

    put_resp = client.put(
        "/api/captures/edit_ch/bubbles",
        json={
            "pages": [
                {
                    "image": "001.png",
                    "bubbles": [{"text": "안녕", "translation": "مرحبا"}],
                }
            ]
        },
    )
    assert put_resp.status_code == 200

    detail = client.get("/api/captures/edit_ch").json()
    assert detail["ocr_pages"][0]["bubbles"][0]["edited_by"] == "user"

    confirm_resp = client.post("/api/captures/edit_ch/confirm-read")
    assert confirm_resp.status_code == 200
    body = confirm_resp.json()
    assert body["ok"] is True
    assert "edit_ch" in body["confirmed"]
    assert body["purge_after_days"] == 3


def test_settings_get_put_and_validation(api_env, monkeypatch):
    client = api_env["client"]
    get_resp = client.get("/api/settings")
    assert get_resp.status_code == 200
    s = get_resp.json()["settings"]
    assert s["llm_profile"] == "turbo"
    assert s["auto_purge_enabled"] is False
    assert s["purge_after_days"] == 3

    put_resp = client.put(
        "/api/settings",
        json={
            "llm_profile": "quality",
            "auto_purge_enabled": True,
            "purge_after_days": 14,
        },
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["settings"] == {
        "llm_profile": "quality",
        "llm_slots": 2,
        "ner_model": "auto",
        "auto_purge_enabled": True,
        "purge_after_days": 14,
        "auto_dataset_drive_offload": True,
        "vlm_ocr_fallback": False,
    }
    assert api_env["settings_path"].exists()
    assert client.get("/api/settings").json()["settings"]["purge_after_days"] == 14

    async def _llama_running_turbo():
        return {
            "online": True,
            "url": "http://127.0.0.1:8080",
            "model_path": "models/Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf",
            "total_slots": 6,
            "detected_profile": "turbo",
        }

    monkeypatch.setattr(settings_router, "_fetch_llama_live", _llama_running_turbo)
    mismatch_resp = client.put("/api/settings", json={"llm_profile": "quality"})
    assert mismatch_resp.status_code == 200
    assert mismatch_resp.json()["restart_required"] is True

    assert client.put("/api/settings", json={"purge_after_days": 0}).status_code == 422
    assert client.put("/api/settings", json={"llm_profile": "invalid"}).status_code == 422


def test_settings_storage_and_purge_preview(api_env):
    client = api_env["client"]
    st = client.get("/api/settings/storage")
    assert st.status_code == 200
    assert st.json()["ok"] is True

    pv = client.get("/api/settings/purge-preview")
    assert pv.status_code == 200
    assert pv.json()["ok"] is True
