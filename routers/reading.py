"""Cross-device reading progress and recent reads API router."""

from fastapi import APIRouter, HTTPException

from core.events import publish_event
from core.models import LegacyReadingStateImportRequest, ReadingProgressUpdateRequest
from core.reading_state import (
    import_legacy_reading_state,
    load_reading_state,
    reconcile_reading_state_with_captures,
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
    res = update_reading_progress(
        folder=clean_folder,
        pct=req.pct,
        series=req.series,
        title=req.title,
        updated_at=req.updated_at,
    )
    publish_event("reading_changed", {"folder": clean_folder})
    return res


@router.post("/api/reading-state/import")
def post_import_legacy_reading_state(req: LegacyReadingStateImportRequest):
    """Per-folder merge endpoint from legacy localStorage (including read_chapters)."""
    return import_legacy_reading_state(
        progress=req.progress,
        recent_reads=req.recent_reads,
        read_chapters=req.read_chapters,
    )


@router.post("/api/reading-state/reconcile")
def post_reconcile_reading_state():
    """Idempotently backfill read_confirmed_at for chapters with pct >= 95."""
    return reconcile_reading_state_with_captures()


@router.delete("/api/reading-state/recent/{folder}")
def delete_recent_read(folder: str):
    """Remove a chapter from recent_reads (Continue Reading shelf dismiss)."""
    clean_folder = (folder or "").strip()
    if not clean_folder:
        raise HTTPException(status_code=400, detail="Invalid folder name")
    res = remove_recent_read(clean_folder)
    publish_event("reading_changed", {"folder": clean_folder})
    return res
