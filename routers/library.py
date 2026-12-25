"""Persistent library series registry and cached series cover router."""

import mimetypes

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

import core.config as core_config
from core.captures_cache import invalidate_captures_cache
from core.events import publish_event
from core.library_series import (
    delete_library_series,
    list_library_series,
    normalize_series_key,
    resolve_series_cover_path,
    set_series_category,
)
from core.models import SeriesCategoryUpdateRequest
from core.storage import folder_lock, read_capture_json
import vault

router = APIRouter()


@router.get("/api/library/series")
def get_library_series():
    """Return all persisted library series (including 0-chapter preserved manhwas)."""
    return {"ok": True, "series": list_library_series()}


@router.put("/api/library/series/category")
def update_library_series_category(req: SeriesCategoryUpdateRequest):
    """Set a series' canonical dataset category and optionally propagate it to local chapters."""
    clean_name = (req.series or "").strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Series name is required")
    entry = set_series_category(clean_name, req.category)
    updated_chapters = 0
    if req.apply_to_chapters and core_config.CAPTURES_DIR.exists():
        target_key = normalize_series_key(clean_name)
        for d in sorted(core_config.CAPTURES_DIR.iterdir()):
            if not d.is_dir():
                continue
            meta_path = d / "chapter_info.json"
            if not meta_path.exists():
                continue
            meta = read_capture_json(meta_path, {}, raise_on_error=False) or {}
            if not isinstance(meta, dict):
                continue
            ch_series = str(meta.get("series") or meta.get("title") or d.name).strip()
            if normalize_series_key(ch_series) != target_key:
                continue
            with folder_lock(d.name):
                fresh = read_capture_json(meta_path, {}, raise_on_error=False) or {}
                if not isinstance(fresh, dict):
                    fresh = {}
                fresh["category"] = req.category
                vault.write_json_locked(meta_path, fresh)
                updated_chapters += 1
    invalidate_captures_cache(None, core_config.CAPTURES_DIR)
    publish_event("library_changed", {"action": "updated"})
    publish_event("captures_changed", {"action": "bulk"})
    return {
        "ok": True,
        "series": entry["name"] if entry else clean_name,
        "category": req.category,
        "updated_chapters": updated_chapters,
    }


@router.delete("/api/library/series/{series_name:path}")
def remove_library_series(series_name: str):
    """Explicitly remove a series from the persistent library registry."""
    clean_name = (series_name or "").strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Invalid series name")
    deleted = delete_library_series(clean_name)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Library series not found: {clean_name}")
    publish_event("library_changed", {"action": "deleted", "series": clean_name})
    return {"ok": True, "deleted": clean_name}


@router.get("/api/library/series-cover/{filename}")
def serve_series_cover(filename: str):
    """Serve a cached series cover image from data/series_covers/."""
    target = resolve_series_cover_path(filename)
    if target is None:
        raise HTTPException(status_code=404, detail="Series cover not found")
    mime, _ = mimetypes.guess_type(target.name)
    return Response(
        content=target.read_bytes(),
        media_type=mime or "image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )
