"""Cross-device reading progress and recent reads API router."""

from fastapi import APIRouter, HTTPException

from core.models import LegacyReadingStateImportRequest, ReadingProgressUpdateRequest
from core.reading_state import (
    import_legacy_reading_state,
    load_reading_state,
    remove_recent_read,
    update_reading_progress,
)

router = APIRouter()


@router.get("/api/reading-state")
def get_reading_state():
    """Return unified reading state {progress, recent_reads}."""
    return load_reading_state()


@router.put("/api/reading-state/progress/{folder}")
def put_reading_progress(folder: str, req: ReadingProgressUpdateRequest):
    """Update progress[folder] and upsert recent_reads with timestamp merge."""
    clean_folder = (folder or "").strip()
    if not clean_folder:
        raise HTTPException(status_code=400, detail="Invalid folder name")
    return update_reading_progress(
        folder=clean_folder,
        pct=req.pct,
        series=req.series,
        title=req.title,
        updated_at=req.updated_at,
    )


@router.post("/api/reading-state/import")
def post_import_legacy_reading_state(req: LegacyReadingStateImportRequest):
    """One-time migration endpoint from legacy localStorage when server state is empty."""
    return import_legacy_reading_state(
        progress=req.progress,
        recent_reads=req.recent_reads,
    )


@router.delete("/api/reading-state/recent/{folder}")
def delete_recent_read(folder: str):
    """Remove a chapter from recent_reads (Continue Reading shelf dismiss)."""
    clean_folder = (folder or "").strip()
    if not clean_folder:
        raise HTTPException(status_code=400, detail="Invalid folder name")
    return remove_recent_read(clean_folder)
