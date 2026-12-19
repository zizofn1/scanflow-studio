"""Google Drive OAuth status, interactive login, and manual chapter sync routes."""

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

import gdrive_sync
import vault
from core.captures_cache import invalidate_captures_cache
from core.config import CAPTURES_DIR, VALID_IMG_EXTS
from core.pipeline_runtime import sync_chapter_to_drive_sync
from core.storage import resolve_capture_dir

router = APIRouter()


@router.get("/api/gdrive/status")
def gdrive_status():
    return {"ok": True, **gdrive_sync.get_status()}


@router.post("/api/gdrive/auth")
def gdrive_auth():
    try:
        return gdrive_sync.authorize_interactive()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/captures/{folder}/drive-sync")
def sync_capture_to_drive(folder: str, force: bool = Query(False)):
    """Manual Envoyer (OCR-verified) or Force (skip verification) upload & in-place replace on Google Drive."""
    target_dir = resolve_capture_dir(folder)
    all_files = vault.list_vault_files(target_dir)
    has_ar = any(f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS for f in all_files)
    try:
        res = sync_chapter_to_drive_sync(target_dir, has_ar, force)
        invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
        return res
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))
