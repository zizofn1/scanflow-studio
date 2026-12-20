"""Settings, LLM profile/speed selection, memory control, restart, disk usage, and purge router."""

import asyncio
import threading
from typing import Literal, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from core.captures_cache import invalidate_captures_cache
from core.config import CAPTURES_DIR, LLAMA_SERVER_URL
from core.llama_manager import (
    RESTART_EXIT_CODE,
    get_memory_stats,
    start_llm,
    stop_llm,
    trigger_system_restart,
    trim_process_memory,
)
from core.pipeline_runtime import (
    get_captures_disk_usage_sync,
    is_any_pipeline_job_active,
    preview_purge_local_images_sync,
    purge_expired_local_images_sync,
    unload_ocr_engines,
)
from core.settings import (
    detect_profile_from_model_path,
    get_profiles_info,
    load_settings,
    save_settings,
)

router = APIRouter()

_ACTIVE_JOB_MSG = (
    "Une tâche OCR ou de traduction est en cours. Patientez ou annulez-la avant de continuer."
)


class SettingsUpdateRequest(BaseModel):
    llm_profile: Optional[Literal["turbo", "q8", "quality"]] = None
    llm_slots: Optional[Literal[2, 4, 6]] = None
    auto_purge_enabled: Optional[bool] = None
    purge_after_days: Optional[int] = Field(default=None, ge=1, le=365)


class SystemRestartRequest(BaseModel):
    llm_profile: Optional[Literal["turbo", "q8", "quality"]] = None
    llm_slots: Optional[Literal[2, 4, 6]] = None


def _assert_no_active_jobs() -> None:
    if is_any_pipeline_job_active():
        raise HTTPException(status_code=409, detail=_ACTIVE_JOB_MSG)


def _compute_restart_required(settings: dict, llama_live: dict) -> bool:
    if not llama_live.get("online"):
        return False
    detected = llama_live.get("detected_profile")
    profile_mismatch = bool(detected and detected != settings.get("llm_profile"))
    live_slots = int(llama_live.get("total_slots") or 0)
    slots_mismatch = bool(live_slots and live_slots != int(settings.get("llm_slots") or 2))
    return profile_mismatch or slots_mismatch


async def _fetch_llama_live() -> dict:
    online = False
    model_path = ""
    total_slots = 0
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{LLAMA_SERVER_URL}/health")
            if r.status_code == 200:
                online = True
                try:
                    pr = await client.get(f"{LLAMA_SERVER_URL}/props")
                    if pr.status_code == 200:
                        pdata = pr.json()
                        model_path = str(pdata.get("model_path") or "")
                        total_slots = int(pdata.get("total_slots") or 0)
                except Exception:
                    pass
    except Exception:
        pass
    return {
        "online": online,
        "url": LLAMA_SERVER_URL,
        "model_path": model_path,
        "total_slots": total_slots,
        "detected_profile": detect_profile_from_model_path(model_path),
    }


@router.get("/api/settings")
async def get_settings_endpoint():
    settings = await asyncio.to_thread(load_settings)
    profiles = await asyncio.to_thread(get_profiles_info)
    llama_live, disk_usage = await asyncio.gather(
        _fetch_llama_live(),
        asyncio.to_thread(get_captures_disk_usage_sync, settings["purge_after_days"]),
    )
    restart_required = _compute_restart_required(settings, llama_live)
    return {
        "ok": True,
        "settings": settings,
        "profiles": profiles,
        "llama_live": llama_live,
        "disk_usage": disk_usage,
        "restart_required": restart_required,
    }


@router.put("/api/settings")
async def update_settings_endpoint(req: SettingsUpdateRequest):
    updates = req.model_dump(exclude_none=True)
    saved = await asyncio.to_thread(save_settings, updates)
    profiles = await asyncio.to_thread(get_profiles_info)
    llama_live, disk_usage = await asyncio.gather(
        _fetch_llama_live(),
        asyncio.to_thread(get_captures_disk_usage_sync, saved["purge_after_days"]),
    )
    restart_required = _compute_restart_required(saved, llama_live)
    return {
        "ok": True,
        "settings": saved,
        "profiles": profiles,
        "llama_live": llama_live,
        "disk_usage": disk_usage,
        "restart_required": restart_required,
    }


@router.get("/api/settings/memory")
async def get_memory_endpoint():
    stats = await asyncio.to_thread(get_memory_stats)
    return {"ok": True, **stats}


@router.post("/api/settings/memory/free")
async def free_memory_endpoint():
    _assert_no_active_jobs()

    def _free_sync() -> dict:
        before = get_memory_stats()
        before_mb = round(before["backend_ram_mb"] + before["llm_ram_mb"], 1)
        llm_stopped = stop_llm()
        ocr_unloaded = unload_ocr_engines()
        invalidate_captures_cache(None, CAPTURES_DIR)
        trim_process_memory()
        after = get_memory_stats()
        after_mb = round(after["backend_ram_mb"] + after["llm_ram_mb"], 1)
        freed_mb = round(max(0.0, before_mb - after_mb), 1)
        return {
            "ok": True,
            "status": "ok",
            "before_mb": before_mb,
            "after_mb": after_mb,
            "freed_mb": freed_mb,
            "llm_stopped": llm_stopped,
            "ocr_unloaded": ocr_unloaded,
            "memory": after,
        }

    return await asyncio.to_thread(_free_sync)


@router.post("/api/settings/llm/start")
async def start_llm_endpoint():
    settings = await asyncio.to_thread(load_settings)
    res = await asyncio.to_thread(
        start_llm,
        settings["llm_profile"],
        settings["llm_slots"],
        True,
        60.0,
    )
    if not res.get("ok"):
        raise HTTPException(
            status_code=502,
            detail=res.get("error") or "Impossible de démarrer llama-server.",
        )
    memory = await asyncio.to_thread(get_memory_stats)
    return {"ok": True, **res, "memory": memory}


@router.post("/api/settings/llm/stop")
async def stop_llm_endpoint():
    _assert_no_active_jobs()
    stopped = await asyncio.to_thread(stop_llm)
    memory = await asyncio.to_thread(get_memory_stats)
    return {"ok": True, "stopped": stopped, "memory": memory}


@router.post("/api/settings/system/restart")
async def restart_system_endpoint(req: Optional[SystemRestartRequest] = None):
    _assert_no_active_jobs()
    updates = req.model_dump(exclude_none=True) if req is not None else {}
    if updates:
        saved = await asyncio.to_thread(save_settings, updates)
    else:
        saved = await asyncio.to_thread(load_settings)
    await asyncio.to_thread(stop_llm)
    timer = threading.Timer(0.35, trigger_system_restart)
    timer.daemon = True
    timer.start()
    return {
        "ok": True,
        "status": "restarting",
        "settings": saved,
        "exit_code": RESTART_EXIT_CODE,
    }


@router.get("/api/settings/storage")
async def get_storage_stats_endpoint():
    stats = await asyncio.to_thread(get_captures_disk_usage_sync)
    return {"ok": True, **stats}


@router.get("/api/settings/purge-preview")
async def purge_preview_endpoint(days: Optional[int] = Query(default=None, ge=1, le=365)):
    preview = await asyncio.to_thread(preview_purge_local_images_sync, days)
    return {"ok": True, **preview}


@router.post("/api/settings/purge-execute")
async def purge_execute_endpoint(days: Optional[int] = Query(default=None, ge=1, le=365)):
    result = await asyncio.to_thread(purge_expired_local_images_sync, True, days)
    if result.get("count", 0) > 0:
        invalidate_captures_cache(None, CAPTURES_DIR)
    disk_usage = await asyncio.to_thread(get_captures_disk_usage_sync, days)
    return {**result, "disk_usage": disk_usage}
