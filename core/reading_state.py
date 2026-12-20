"""Centralized, thread-safe reading progress, recent reads, and read-override storage."""

import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import core.config as core_config
from core.captures_cache import invalidate_captures_cache
from core.storage import (
    StorageReadError,
    atomic_write_json,
    folder_lock,
    read_capture_json,
    safe_segment,
)

logger = logging.getLogger(__name__)

MAX_RECENT_READS = 30
READ_PCT_THRESHOLD = 95.0
READING_STATE_PATH = core_config.READING_STATE_PATH
def _reading_state_path() -> Path:
    return core_config.READING_STATE_PATH

_reading_state_lock = threading.Lock()


def _captures_dir() -> Path:
    return core_config.CAPTURES_DIR


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso_ts(value: Optional[str]) -> Optional[float]:
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


def _clamp_pct(value: Any) -> float:
    try:
        num = float(value)
    except (ValueError, TypeError):
        return 0.0
    return round(max(0.0, min(100.0, num)), 2)


def _normalize_ts(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return value.strip() if _parse_iso_ts(value) is not None else None
    if isinstance(value, (int, float)) and value > 0:
        # Handle epoch milliseconds (JS Date.now()) or seconds
        sec = value / 1000.0 if value > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(sec, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        except (OSError, OverflowError, ValueError):
            return None
    return None


def _empty_state() -> Dict[str, Any]:
    return {"progress": {}, "recent_reads": [], "read_overrides": {}}


def _read_state_unlocked() -> Dict[str, Any]:
    path = _reading_state_path()
    if not path.exists():
        return _empty_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to read reading state %s: %s", path, exc)
        return _empty_state()
    if not isinstance(raw, dict):
        return _empty_state()
    progress = raw.get("progress")
    recent_reads = raw.get("recent_reads")
    read_overrides = raw.get("read_overrides")
    return {
        "progress": progress if isinstance(progress, dict) else {},
        "recent_reads": recent_reads if isinstance(recent_reads, list) else [],
        "read_overrides": read_overrides if isinstance(read_overrides, dict) else {},
    }


def _write_state_unlocked(state: Dict[str, Any]) -> None:
    atomic_write_json(_reading_state_path(), state)


def _copy_state(state: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "progress": {k: dict(v) if isinstance(v, dict) else v for k, v in state["progress"].items()},
        "recent_reads": [dict(r) for r in state["recent_reads"] if isinstance(r, dict)],
    }


def _is_blocked_by_unread_override(
    read_overrides: Dict[str, Any],
    folder: str,
    incoming_ts: Optional[float],
) -> bool:
    ov = read_overrides.get(folder)
    if not isinstance(ov, dict) or ov.get("read") is not False:
        return False
    override_ts = _parse_iso_ts(ov.get("updated_at"))
    if incoming_ts is None:
        return True
    if override_ts is None:
        return True
    return override_ts >= incoming_ts


def _backfill_chapter_read_confirmed(folder: str, now: Optional[float] = None) -> bool:
    """Safely set read_confirmed_at in chapter_info.json if missing and invalidate cache.

    Must NOT be called while holding `_reading_state_lock`.
    """
    safe = safe_segment(folder, "")
    if not safe:
        return False
    cap_dir = _captures_dir()
    target_dir = (cap_dir / safe).resolve()
    root = cap_dir.resolve()
    if root not in target_dir.parents or not target_dir.exists() or not target_dir.is_dir():
        return False
    meta_path = target_dir / "chapter_info.json"
    with folder_lock(target_dir.name):
        try:
            meta = read_capture_json(meta_path, {}, raise_on_error=True) or {}
        except StorageReadError as exc:
            logger.error("Failed to backfill read_confirmed_at for %s: %s", target_dir.name, exc)
            return False
        if meta.get("read_confirmed_at"):
            return False
        meta["read_confirmed_at"] = now if now is not None else time.time()
        atomic_write_json(meta_path, meta)
    invalidate_captures_cache(target_dir.name, cap_dir)
    return True


def load_reading_state() -> Dict[str, Any]:
    """Return the current reading state {progress, recent_reads}."""
    with _reading_state_lock:
        return _copy_state(_read_state_unlocked())


def set_read_override(folder: str, is_read: bool, updated_at: Optional[str] = None) -> None:
    """Record an explicit user read/unread decision so older progress cannot flip it back."""
    if not folder:
        return
    eff_ts = _normalize_ts(updated_at) or _now_iso()
    with _reading_state_lock:
        state = _read_state_unlocked()
        state["read_overrides"][folder] = {
            "read": bool(is_read),
            "updated_at": eff_ts,
        }
        _write_state_unlocked(state)


def is_explicitly_unread(folder: str) -> bool:
    """Return True if the user explicitly unmarked this chapter as unread."""
    if not folder:
        return False
    with _reading_state_lock:
        state = _read_state_unlocked()
        ov = state["read_overrides"].get(folder)
        return isinstance(ov, dict) and ov.get("read") is False


def update_reading_progress(
    folder: str,
    pct: float,
    series: str = "",
    title: str = "",
    updated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Update progress[folder] and upsert recent_reads using timestamp-based merge."""
    clamped_pct = _clamp_pct(pct)
    should_backfill = False
    with _reading_state_lock:
        state = _read_state_unlocked()
        progress: Dict[str, Any] = state["progress"]
        read_overrides: Dict[str, Any] = state["read_overrides"]
        recent_reads: List[Dict[str, Any]] = [
            r for r in state["recent_reads"] if isinstance(r, dict) and r.get("folder")
        ]

        existing_entry = progress.get(folder)
        existing_ts = (
            _parse_iso_ts(existing_entry.get("updated_at"))
            if isinstance(existing_entry, dict)
            else None
        )
        incoming_ts = _parse_iso_ts(updated_at)

        if incoming_ts is not None and existing_ts is not None and incoming_ts < existing_ts:
            out = _copy_state(state)
            out["ok"] = True
            out["updated"] = False
            return out

        effective_ts = updated_at.strip() if (updated_at and incoming_ts is not None) else _now_iso()
        effective_ts_sec = _parse_iso_ts(effective_ts)
        progress[folder] = {"pct": clamped_pct, "updated_at": effective_ts}

        prev_recent = next((r for r in recent_reads if r.get("folder") == folder), None)
        eff_series = (series or "").strip() or (prev_recent.get("series", "") if prev_recent else "")
        eff_title = (title or "").strip() or (prev_recent.get("title", "") if prev_recent else "")

        recent_reads = [r for r in recent_reads if r.get("folder") != folder]
        recent_reads.append({
            "folder": folder,
            "series": eff_series,
            "title": eff_title,
            "pct": clamped_pct,
            "updated_at": effective_ts,
        })
        recent_reads.sort(key=lambda r: _parse_iso_ts(r.get("updated_at")) or 0.0, reverse=True)
        state["recent_reads"] = recent_reads[:MAX_RECENT_READS]
        state["progress"] = progress

        if clamped_pct >= READ_PCT_THRESHOLD and not _is_blocked_by_unread_override(
            read_overrides, folder, effective_ts_sec
        ):
            read_overrides[folder] = {"read": True, "updated_at": effective_ts}
            should_backfill = True

        state["read_overrides"] = read_overrides
        _write_state_unlocked(state)
        out = _copy_state(state)
        out["ok"] = True
        out["updated"] = True

    if should_backfill:
        _backfill_chapter_read_confirmed(folder)

    return out


def import_legacy_reading_state(
    progress: Optional[Dict[str, Any]],
    recent_reads: Optional[List[Any]],
    read_chapters: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Merge legacy localStorage data per-folder into server reading state."""
    to_backfill: Set[str] = set()
    changed = False
    with _reading_state_lock:
        state = _read_state_unlocked()
        srv_progress: Dict[str, Any] = state["progress"]
        srv_overrides: Dict[str, Any] = state["read_overrides"]
        recent_map: Dict[str, Dict[str, Any]] = {}
        for r in state["recent_reads"]:
            if isinstance(r, dict) and isinstance(r.get("folder"), str) and r["folder"].strip():
                recent_map[r["folder"].strip()] = dict(r)

        now_iso = _now_iso()

        def _merge_progress(fkey: str, pct: float, ts_str: str) -> None:
            nonlocal changed
            existing = srv_progress.get(fkey)
            existing_ts = (
                _parse_iso_ts(existing.get("updated_at"))
                if isinstance(existing, dict)
                else None
            )
            incoming_ts = _parse_iso_ts(ts_str)
            if existing is None or existing_ts is None or (
                incoming_ts is not None and incoming_ts > existing_ts
            ):
                srv_progress[fkey] = {"pct": pct, "updated_at": ts_str}
                changed = True

        if isinstance(progress, dict):
            for folder, val in progress.items():
                if not isinstance(folder, str) or not folder.strip():
                    continue
                fkey = folder.strip()
                if isinstance(val, dict):
                    raw_pct = val.get("pct", 0.0)
                    pct = _clamp_pct(raw_pct)
                    ts_str = _normalize_ts(val.get("updated_at") or val.get("updatedAt")) or now_iso
                    _merge_progress(fkey, pct, ts_str)
                elif isinstance(val, (int, float)) and 0.0 < float(val) <= 100.0:
                    # Ignore legacy 0-pixel or >100px scrollTop values
                    _merge_progress(fkey, _clamp_pct(val), now_iso)

        if isinstance(recent_reads, list):
            for item in recent_reads:
                if not isinstance(item, dict):
                    continue
                folder = item.get("folder")
                if not isinstance(folder, str) or not folder.strip():
                    continue
                fkey = folder.strip()
                pct = _clamp_pct(item.get("pct", 0.0))
                ts_str = _normalize_ts(item.get("updated_at") or item.get("updatedAt")) or now_iso
                incoming_ts = _parse_iso_ts(ts_str)

                prev = recent_map.get(fkey)
                prev_ts = _parse_iso_ts(prev.get("updated_at")) if prev else None
                inc_series = str(item.get("series") or "").strip()
                inc_title = str(item.get("title") or "").strip()
                if prev is None or prev_ts is None or (incoming_ts is not None and incoming_ts > prev_ts):
                    recent_map[fkey] = {
                        "folder": fkey,
                        "series": inc_series or (prev.get("series", "") if prev else ""),
                        "title": inc_title or (prev.get("title", "") if prev else ""),
                        "pct": pct,
                        "updated_at": ts_str,
                    }
                    changed = True
                elif (not prev.get("series") and inc_series) or (not prev.get("title") and inc_title):
                    prev["series"] = prev.get("series") or inc_series
                    prev["title"] = prev.get("title") or inc_title
                    changed = True

                _merge_progress(fkey, pct, ts_str)

        sorted_recent = sorted(
            recent_map.values(),
            key=lambda r: _parse_iso_ts(r.get("updated_at")) or 0.0,
            reverse=True,
        )[:MAX_RECENT_READS]

        # Collect eligible chapters for read_confirmed_at backfill
        if isinstance(read_chapters, list):
            for raw_folder in read_chapters:
                if not isinstance(raw_folder, str) or not raw_folder.strip():
                    continue
                fkey = raw_folder.strip()
                ov = srv_overrides.get(fkey)
                if isinstance(ov, dict) and ov.get("read") is False:
                    continue
                to_backfill.add(fkey)

        for fkey, entry in srv_progress.items():
            if not isinstance(entry, dict):
                continue
            pct = _clamp_pct(entry.get("pct", 0.0))
            if pct >= READ_PCT_THRESHOLD:
                entry_ts = _parse_iso_ts(entry.get("updated_at"))
                if not _is_blocked_by_unread_override(srv_overrides, fkey, entry_ts):
                    to_backfill.add(fkey)

        if changed:
            state["progress"] = srv_progress
            state["recent_reads"] = sorted_recent
            state["read_overrides"] = srv_overrides
            _write_state_unlocked(state)

        out = _copy_state(state)
        out["ok"] = True
        out["imported"] = True

    backfilled: List[str] = []
    for fkey in sorted(to_backfill):
        if _backfill_chapter_read_confirmed(fkey):
            backfilled.append(fkey)

    out["backfilled_read"] = backfilled
    return out


def reconcile_reading_state_with_captures() -> Dict[str, Any]:
    """Idempotently backfill read_confirmed_at for chapters with pct >= 95 unless explicitly unread."""
    to_backfill: List[str] = []
    with _reading_state_lock:
        state = _read_state_unlocked()
        srv_progress = state["progress"]
        srv_overrides = state["read_overrides"]
        for fkey, entry in srv_progress.items():
            if not isinstance(entry, dict):
                continue
            pct = _clamp_pct(entry.get("pct", 0.0))
            if pct >= READ_PCT_THRESHOLD:
                entry_ts = _parse_iso_ts(entry.get("updated_at"))
                if not _is_blocked_by_unread_override(srv_overrides, fkey, entry_ts):
                    to_backfill.append(fkey)

    backfilled: List[str] = []
    for fkey in to_backfill:
        if _backfill_chapter_read_confirmed(fkey):
            backfilled.append(fkey)

    return {"ok": True, "backfilled": backfilled}


def remove_reading_state_entry(folder: str) -> bool:
    """Remove a deleted chapter from progress, recent_reads, and read_overrides."""
    if not folder:
        return False
    with _reading_state_lock:
        state = _read_state_unlocked()
        changed = False
        if folder in state["progress"]:
            del state["progress"][folder]
            changed = True
        if folder in state["read_overrides"]:
            del state["read_overrides"][folder]
            changed = True
        orig_len = len(state["recent_reads"])
        state["recent_reads"] = [
            r for r in state["recent_reads"] if not (isinstance(r, dict) and r.get("folder") == folder)
        ]
        if len(state["recent_reads"]) != orig_len:
            changed = True
        if changed:
            _write_state_unlocked(state)
        return changed


def remove_recent_read(folder: str) -> Dict[str, Any]:
    """Remove a chapter from recent_reads only (e.g., ContinueShelf dismiss)."""
    with _reading_state_lock:
        state = _read_state_unlocked()
        orig_len = len(state["recent_reads"])
        state["recent_reads"] = [
            r for r in state["recent_reads"] if not (isinstance(r, dict) and r.get("folder") == folder)
        ]
        if len(state["recent_reads"]) != orig_len:
            _write_state_unlocked(state)
        out = _copy_state(state)
        out["ok"] = True
        return out
