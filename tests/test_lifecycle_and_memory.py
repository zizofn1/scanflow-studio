"""Offline tests for LLM profiles, llm_slots, Vulkan args, free-RAM, and restart endpoints."""

import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.llama_manager as llama_manager
import core.settings as core_settings
import routers.settings as settings_router


@pytest.fixture
def settings_env(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True)

    monkeypatch.setattr(core_config, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(core_settings, "SETTINGS_PATH", settings_path)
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
    monkeypatch.setattr(
        settings_router,
        "get_captures_disk_usage_sync",
        lambda days=None: {
            "captures_dir": str(captures_dir),
            "purge_after_days": days or 3,
            "auto_purge_enabled": False,
            "total_bytes": 0,
            "vault_bytes": 0,
            "images_bytes": 0,
            "json_bytes": 0,
            "total_chapters": 0,
            "purged_chapters": 0,
            "active_chapters": 0,
            "eligible_for_purge_count": 0,
            "eligible_reclaimable_bytes": 0,
        },
    )

    llama_manager.reset_restart_state()
    app = FastAPI()
    app.include_router(settings_router.router)
    client = TestClient(app)
    return {"client": client, "settings_path": settings_path}


def test_settings_profiles_slots_and_coercion(settings_env):
    assert set(core_settings.LLM_PROFILES.keys()) == {"turbo", "q8", "quality"}

    # Default settings
    loaded = core_settings.load_settings()
    assert loaded["llm_profile"] == "turbo"
    assert loaded["llm_slots"] == 2

    # Valid slots persistence
    for slot in (2, 4, 6):
        saved = core_settings.save_settings({"llm_profile": "q8", "llm_slots": slot})
        assert saved["llm_profile"] == "q8"
        assert saved["llm_slots"] == slot
        assert core_settings.load_settings()["llm_slots"] == slot

    # Invalid slots safely coerced to 2
    settings_env["settings_path"].write_text(
        json.dumps({"llm_profile": "unknown", "llm_slots": 99}),
        encoding="utf-8",
    )
    sanitized = core_settings.load_settings()
    assert sanitized["llm_profile"] == "turbo"
    assert sanitized["llm_slots"] == 2


def test_detect_profile_and_build_llama_args(monkeypatch):
    for var in (
        "SCANFLOW_LLM_THREADS",
        "SCANFLOW_LLM_BATCH_THREADS",
        "SCANFLOW_LLM_BATCH",
        "SCANFLOW_LLM_KV_TYPE",
        "SCANFLOW_LLM_CTX_SIZE",
        "SCANFLOW_LLM_CACHE_RAM_MB",
    ):
        monkeypatch.delenv(var, raising=False)
    # Pin 2-core / 8 GB fallback hardware so assertions are deterministic on any host
    monkeypatch.setattr(core_settings, "_detect_hardware_specs", lambda: (2, 4, 8.0))

    assert core_settings.detect_profile_from_model_path("models/Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf") == "turbo"
    assert core_settings.detect_profile_from_model_path("models/Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf") == "turbo"
    assert core_settings.detect_profile_from_model_path("models/Hy-MT3-1.8B-MangaAR-Q8_0.gguf") == "q8"
    assert core_settings.detect_profile_from_model_path("models/Hy-MT3-1.8B-MangaAR-v2-Q8_0.gguf") == "q8"
    assert core_settings.detect_profile_from_model_path("models/Hy-MT3-7B-MangaAR-Q4_K_M.gguf") == "quality"
    assert core_settings.detect_profile_from_model_path("models/Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf") == "quality"
    assert core_settings.detect_profile_from_model_path("") is None

    def _flag_val(args, flag):
        return args[args.index(flag) + 1]

    a_turbo_2 = core_settings.build_llama_server_args("turbo", 2, model_path="models/t.gguf")
    assert _flag_val(a_turbo_2, "-np") == "2"
    assert _flag_val(a_turbo_2, "-c") == "3072"
    assert _flag_val(a_turbo_2, "-t") == "2"
    assert _flag_val(a_turbo_2, "-ngl") == "99"
    assert _flag_val(a_turbo_2, "-fa") == "on"
    assert _flag_val(a_turbo_2, "-ctk") == "q8_0"
    assert _flag_val(a_turbo_2, "-ctv") == "q8_0"
    assert _flag_val(a_turbo_2, "-b") == "256"
    assert _flag_val(a_turbo_2, "-ub") == "256"
    assert "-cb" in a_turbo_2
    assert _flag_val(a_turbo_2, "--port") == "8080"

    a_q8_4 = core_settings.build_llama_server_args("q8", 4, model_path="models/q8.gguf")
    assert _flag_val(a_q8_4, "-np") == "4"
    assert _flag_val(a_q8_4, "-c") == "6144"

    a_turbo_6 = core_settings.build_llama_server_args("turbo", 6, model_path="models/t.gguf")
    assert _flag_val(a_turbo_6, "-np") == "6"
    assert _flag_val(a_turbo_6, "-c") == "9216"

    # 7B quality caps context to prevent Intel iGPU OOM
    a_qual_2 = core_settings.build_llama_server_args("quality", 2, model_path="models/q7.gguf")
    assert _flag_val(a_qual_2, "-c") == "3072"
    a_qual_4 = core_settings.build_llama_server_args("quality", 4, model_path="models/q7.gguf")
    assert _flag_val(a_qual_4, "-c") == "4096"
    a_qual_6 = core_settings.build_llama_server_args("quality", 6, model_path="models/q7.gguf")
    assert _flag_val(a_qual_6, "-c") == "4096"


def test_free_memory_conflict_when_active(settings_env, monkeypatch):
    monkeypatch.setattr(settings_router, "is_any_pipeline_job_active", lambda: True)
    called = {"stop": False, "unload": False}
    monkeypatch.setattr(settings_router, "stop_llm", lambda: called.__setitem__("stop", True) or True)
    monkeypatch.setattr(settings_router, "unload_ocr_engines", lambda: called.__setitem__("unload", True) or 2)

    resp = settings_env["client"].post("/api/settings/memory/free")
    assert resp.status_code == 409
    assert called["stop"] is False
    assert called["unload"] is False


def test_free_memory_succeeds_when_idle(settings_env, monkeypatch):
    monkeypatch.setattr(settings_router, "is_any_pipeline_job_active", lambda: False)
    calls = {"stop": 0, "unload": 0, "trim": 0}
    stats_seq = iter([
        {
            "backend_ram_mb": 300.0,
            "llm_ram_mb": 1400.0,
            "llm_running": True,
            "llm_pid": 1234,
            "ocr_loaded_count": 2,
            "system_used_mb": 6000.0,
            "system_total_mb": 8192.0,
            "system_percent": 73.2,
        },
        {
            "backend_ram_mb": 180.0,
            "llm_ram_mb": 0.0,
            "llm_running": False,
            "llm_pid": None,
            "ocr_loaded_count": 0,
            "system_used_mb": 4480.0,
            "system_total_mb": 8192.0,
            "system_percent": 54.7,
        },
    ])
    monkeypatch.setattr(settings_router, "get_memory_stats", lambda: next(stats_seq))
    monkeypatch.setattr(settings_router, "stop_llm", lambda: calls.__setitem__("stop", calls["stop"] + 1) or True)
    monkeypatch.setattr(settings_router, "unload_ocr_engines", lambda: calls.__setitem__("unload", calls["unload"] + 1) or 2)
    monkeypatch.setattr(settings_router, "trim_process_memory", lambda: calls.__setitem__("trim", calls["trim"] + 1))

    resp = settings_env["client"].post("/api/settings/memory/free")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["before_mb"] == 1700.0
    assert body["after_mb"] == 180.0
    assert body["freed_mb"] == 1520.0
    assert body["llm_stopped"] is True
    assert body["ocr_unloaded"] == 2
    assert calls == {"stop": 1, "unload": 1, "trim": 1}


def test_system_restart_conflict_and_idle(settings_env, monkeypatch):
    monkeypatch.setattr(settings_router, "is_any_pipeline_job_active", lambda: True)
    resp_409 = settings_env["client"].post(
        "/api/settings/system/restart",
        json={"llm_profile": "q8", "llm_slots": 4},
    )
    assert resp_409.status_code == 409

    # Now idle: should save settings, stop LLM, and invoke restart hook -> exit code 42
    monkeypatch.setattr(settings_router, "is_any_pipeline_job_active", lambda: False)
    stopped = {"flag": False}
    monkeypatch.setattr(settings_router, "stop_llm", lambda: stopped.__setitem__("flag", True) or True)
    ev = threading.Event()
    llama_manager.register_restart_hook(ev.set)

    try:
        resp_ok = settings_env["client"].post(
            "/api/settings/system/restart",
            json={"llm_profile": "q8", "llm_slots": 4},
        )
        assert resp_ok.status_code == 200
        body = resp_ok.json()
        assert body["status"] == "restarting"
        assert body["exit_code"] == 42
        assert body["settings"]["llm_profile"] == "q8"
        assert body["settings"]["llm_slots"] == 4
        assert stopped["flag"] is True
        assert ev.wait(timeout=2.0)
        assert llama_manager.is_restart_requested() is True
    finally:
        llama_manager.register_restart_hook(None)
        llama_manager.reset_restart_state()
