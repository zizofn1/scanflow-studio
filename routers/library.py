"""Persistent library series registry and cached series cover router."""

import mimetypes

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from core.library_series import (
    delete_library_series,
    list_library_series,
    resolve_series_cover_path,
)

router = APIRouter()


@router.get("/api/library/series")
def get_library_series():
    """Return all persisted library series (including 0-chapter preserved manhwas)."""
    return {"ok": True, "series": list_library_series()}


@router.delete("/api/library/series/{series_name:path}")
def remove_library_series(series_name: str):
    """Explicitly remove a series from the persistent library registry."""
    clean_name = (series_name or "").strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Invalid series name")
    deleted = delete_library_series(clean_name)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Library series not found: {clean_name}")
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
