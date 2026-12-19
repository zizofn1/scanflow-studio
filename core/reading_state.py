"""Centralized, thread-safe reading progress and recent reads storage."""

import json
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import core.config as core_config
from core.storage import atomic_write_json

logger = logging.getLogger(__name__)

MAX_RECENT_READS = 30
READING_STATE_PATH = core_config.READING_STATE_PATH

_reading_state_lock = threading.Lock()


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
    return {"progress": {}, "recent_reads": []}


def _read_state_unlocked() -> Dict[str, Any]:
    path = READING_STATE_PATH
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
    return {
        "progress": progress if isinstance(progress, dict) else {},
        "recent_reads": recent_reads if isinstance(recent_reads, list) else [],
    }


def _write_state_unlocked(state: Dict[str, Any]) -> None:
    atomic_write_json(READING_STATE_PATH, state)


def _copy_state(state: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "progress": {k: dict(v) if isinstance(v, dict) else v for k, v in state["progress"].items()},
        "recent_reads": [dict(r) for r in state["recent_reads"] if isinstance(r, dict)],
    }


def load_reading_state() -> Dict[str, Any]:
    """Return the current reading state {progress, recent_reads}."""
    with _reading_state_lock:
        return _copy_state(_read_state_unlocked())


def update_reading_progress(
    folder: str,
    pct: float,
    series: str = "",
    title: str = "",
    updated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Update progress[folder] and upsert recent_reads using timestamp-based merge."""
    clamped_pct = _clamp_pct(pct)
    with _reading_state_lock:
        state = _read_state_unlocked()
        progress: Dict[str, Any] = state["progress"]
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

        _write_state_unlocked(state)
        out = _copy_state(state)
        out["ok"] = True
        out["updated"] = True
        return out


def import_legacy_reading_state(
    progress: Optional[Dict[str, Any]],
    recent_reads: Optional[List[Any]],
) -> Dict[str, Any]:
    """One-time migration from localStorage when server reading_state.json is empty."""
    with _reading_state_lock:
        state = _read_state_unlocked()
        if state["progress"] or state["recent_reads"]:
            out = _copy_state(state)
            out["ok"] = True
            out["imported"] = False
            return out

        now_iso = _now_iso()
        new_progress: Dict[str, Dict[str, Any]] = {}
        if isinstance(progress, dict):
            for folder, val in progress.items():
                if not isinstance(folder, str) or not folder.strip():
                    continue
                fkey = folder.strip()
                if isinstance(val, dict):
                    pct = _clamp_pct(val.get("pct", 0.0))
                    ts = _normalize_ts(val.get("updated_at") or val.get("updatedAt")) or now_iso
                    new_progress[fkey] = {"pct": pct, "updated_at": ts}
                elif isinstance(val, (int, float)) and 0.0 <= float(val) <= 100.0:
                    new_progress[fkey] = {"pct": _clamp_pct(val), "updated_at": now_iso}

        deduped_recent: Dict[str, Dict[str, Any]] = {}
        if isinstance(recent_reads, list):
            for item in recent_reads:
                if not isinstance(item, dict):
                    continue
                folder = item.get("folder")
                if not isinstance(folder, str) or not folder.strip():
                    continue
                fkey = folder.strip()
                pct = _clamp_pct(item.get("pct", 0.0))
                ts = _normalize_ts(item.get("updated_at") or item.get("updatedAt")) or now_iso
                entry = {
                    "folder": fkey,
                    "series": str(item.get("series") or "").strip(),
                    "title": str(item.get("title") or "").strip(),
                    "pct": pct,
                    "updated_at": ts,
                }
                prev = deduped_recent.get(fkey)
                if prev is None or (_parse_iso_ts(ts) or 0.0) >= (_parse_iso_ts(prev.get("updated_at")) or 0.0):
                    deduped_recent[fkey] = entry
                if fkey not in new_progress:
                    new_progress[fkey] = {"pct": pct, "updated_at": ts}

        sorted_recent = sorted(
            deduped_recent.values(),
            key=lambda r: _parse_iso_ts(r.get("updated_at")) or 0.0,
            reverse=True,
        )[:MAX_RECENT_READS]

        new_state = {
            "progress": new_progress,
            "recent_reads": sorted_recent,
        }
        _write_state_unlocked(new_state)
        out = _copy_state(new_state)
        out["ok"] = True
        out["imported"] = True
        return out


def remove_reading_state_entry(folder: str) -> bool:
    """Remove a deleted chapter from both progress and recent_reads."""
    if not folder:
        return False
    with _reading_state_lock:
        state = _read_state_unlocked()
        changed = False
        if folder in state["progress"]:
            del state["progress"][folder]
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
