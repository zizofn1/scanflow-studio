"""Settings, LLM profile selection, disk usage stats, and purge preview/execute router."""

import asyncio
from typing import Literal, Optional

import httpx
from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from core.captures_cache import invalidate_captures_cache
from core.config import CAPTURES_DIR, LLAMA_SERVER_URL
from core.pipeline_runtime import (
    get_captures_disk_usage_sync,
    preview_purge_local_images_sync,
    purge_expired_local_images_sync,
)
from core.settings import (
    detect_profile_from_model_path,
    get_profiles_info,
    load_settings,
    save_settings,
)

router = APIRouter()


class SettingsUpdateRequest(BaseModel):
    llm_profile: Optional[Literal["turbo", "quality"]] = None
    auto_purge_enabled: Optional[bool] = None
    purge_after_days: Optional[int] = Field(default=None, ge=1, le=365)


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
    return {
        "ok": True,
        "settings": settings,
        "profiles": profiles,
        "llama_live": llama_live,
        "disk_usage": disk_usage,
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
    restart_required = bool(
        llama_live["online"]
        and llama_live["detected_profile"]
        and llama_live["detected_profile"] != saved["llm_profile"]
    )
    return {
        "ok": True,
        "settings": saved,
        "profiles": profiles,
        "llama_live": llama_live,
        "disk_usage": disk_usage,
        "restart_required": restart_required,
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
