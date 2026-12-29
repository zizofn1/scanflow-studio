"""Tests for Batch 5 (v1.35.0) new features: live LLM switch, backup verify/restore, glossary audit/delete, VLM toggle."""

import io
import json
import zipfile
from unittest.mock import patch

from fastapi.testclient import TestClient

import scraper_bridge
from routers import glossaries as g_router
from routers import settings as s_router


def test_settings_llm_switch_and_vlm_fields():
    client = TestClient(scraper_bridge.app)
    with (
        patch("routers.settings.is_any_pipeline_job_active", return_value=False),
        patch("routers.settings.save_settings", return_value={
            "llm_profile": "turbo",
            "llm_slots": 4,
            "ner_model": "auto",
            "auto_purge_enabled": False,
            "purge_after_days": 3,
            "auto_dataset_drive_offload": True,
            "vlm_ocr_fallback": True,
        }),
        patch("routers.settings.stop_llm", return_value=True) as m_stop,
        patch("routers.settings.start_llm", return_value={
            "ok": True,
            "model_path": "models/Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf",
            "total_slots": 4,
        }) as m_start,
        patch("routers.settings.get_memory_stats", return_value={
            "backend_ram_mb": 100.0,
            "llm_ram_mb": 900.0,
            "system_total_mb": 16000.0,
            "system_avail_mb": 8000.0,
        }),
    ):
        resp = client.post("/api/settings/llm/switch", json={"llm_profile": "turbo", "llm_slots": 4})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["restart_required"] is False
    m_stop.assert_called_once()
    m_start.assert_called_once()

    # Check GET /api/settings includes vlm_ocr_available
    get_resp = client.get("/api/settings")
    assert get_resp.status_code == 200
    assert "vlm_ocr_available" in get_resp.json()


def test_backup_verify_and_restore_security_and_roundtrip(tmp_path):
    client = TestClient(scraper_bridge.app)

    # 1. Invalid zip
    bad_resp = client.post("/api/settings/backup/verify", content=b"not a zip")
    assert bad_resp.status_code == 400

    # 2. Path traversal rejected
    trav_buf = io.BytesIO()
    with zipfile.ZipFile(trav_buf, "w") as zf:
        zf.writestr("../evil.json", "{}")
    trav_resp = client.post("/api/settings/backup/verify", content=trav_buf.getvalue())
    assert trav_resp.status_code == 400

    # 3. Valid backup verify + restore into redirected tmp_path
    valid_buf = io.BytesIO()
    with zipfile.ZipFile(valid_buf, "w") as zf:
        zf.writestr("glossaries/test_v135.json", json.dumps({"Kayden": {"ar": "كايدن"}}))
        zf.writestr("manifest.json", json.dumps({"version": 1, "file_count": 1}))
    valid_bytes = valid_buf.getvalue()

    fake_gl_dir = tmp_path / "glossaries"
    fake_gl_dir.mkdir()
    with (
        patch.object(s_router, "GLOSSARIES_DIR", fake_gl_dir),
        patch("routers.settings.is_any_pipeline_job_active", return_value=False),
    ):
        v_resp = client.post("/api/settings/backup/verify", content=valid_bytes)
        assert v_resp.status_code == 200
        v_data = v_resp.json()
        assert v_data["valid"] is True
        assert v_data["file_count"] == 1
        assert "glossaries/test_v135.json" in v_data["files"]

        r_resp = client.post("/api/settings/backup/restore", content=valid_bytes)
        assert r_resp.status_code == 200
        r_data = r_resp.json()
        assert r_data["ok"] is True
        assert r_data["restored_count"] == 1
        assert (fake_gl_dir / "test_v135.json").exists()

        # 4. Tampered SHA-256 in manifest rejected
        tampered_buf = io.BytesIO()
        with zipfile.ZipFile(tampered_buf, "w") as zf:
            zf.writestr("glossaries/test_v135.json", json.dumps({"Kayden": {"ar": "تلاعب"}}))
            zf.writestr(
                "manifest.json",
                json.dumps({
                    "version": 1,
                    "file_count": 1,
                    "files": [{"path": "glossaries/test_v135.json", "sha256": "0" * 64}],
                }),
            )
        t_resp = client.post("/api/settings/backup/verify", content=tampered_buf.getvalue())
        assert t_resp.status_code == 400
        assert "SHA-256" in t_resp.json().get("detail", "")


def test_glossary_ci_resolution_audit_and_delete(tmp_path):
    client = TestClient(scraper_bridge.app)
    pub_dir = tmp_path / "glossaries"
    priv_dir = tmp_path / "private_glossaries"
    pub_dir.mkdir()
    priv_dir.mkdir()
    target = pub_dir / "solo_leveling.json"
    target.write_text(
        json.dumps({"Jinwoo": {"ar": "جينوو"}, "BadEmpty": {"ar": ""}}),
        encoding="utf-8",
    )

    with (
        patch.object(g_router, "GLOSSARIES_DIR", pub_dir),
        patch.object(g_router, "PRIVATE_GLOSSARIES_DIR", priv_dir),
    ):
        # Case/slug-insensitive lookup
        p, is_priv = g_router._glossary_file_for("Solo Leveling")
        assert p == target
        assert is_priv is False

        # Audit endpoint
        a_resp = client.post("/api/glossaries/Solo Leveling/audit")
        assert a_resp.status_code == 200
        a_data = a_resp.json()
        assert a_data["ok"] is True
        assert a_data["total"] == 2
        assert a_data["issue_count"] >= 1

        # Default deletion blocked
        d_def = client.delete("/api/glossaries/default")
        assert d_def.status_code == 400

        # Normal deletion works
        d_ok = client.delete("/api/glossaries/Solo Leveling")
        assert d_ok.status_code == 200
        assert not target.exists()
