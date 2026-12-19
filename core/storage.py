"""JSON/vault storage helpers, safe path resolution, and source/link indexing."""

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

from fastapi import HTTPException

import vault
from core.config import (
    CAPTURES_DIR,
    CHAPTERS_INDEX_PATH,
    DISCOVER_SOURCES_PATH,
)

_folder_locks: Dict[str, asyncio.Lock] = {}
_folder_locks_guard = asyncio.Lock()


async def get_folder_lock(folder: str) -> asyncio.Lock:
    """Return a per-chapter asyncio.Lock for safe concurrent metadata writes."""
    async with _folder_locks_guard:
        if folder not in _folder_locks:
            _folder_locks[folder] = asyncio.Lock()
        return _folder_locks[folder]


def safe_segment(name: str, fallback: str = "chapter") -> str:
    """Sanitize a string into a safe Windows/POSIX filename segment."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]+', "_", (name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned[:80] or fallback


def resolve_capture_dir(folder: str) -> Path:
    """Resolve and validate a capture folder under CAPTURES_DIR."""
    safe = safe_segment(folder, "")
    if not safe:
        raise HTTPException(status_code=400, detail="Invalid folder name")
    target = (CAPTURES_DIR / safe).resolve()
    root = CAPTURES_DIR.resolve()
    if root not in target.parents or not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Capture folder not found: {safe}")
    return target


def _is_in_captures(path: Path) -> bool:
    try:
        return CAPTURES_DIR.resolve() in path.resolve().parents
    except Exception:
        return False


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON (encrypted via vault when inside data/captures/)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if _is_in_captures(path):
        vault.write_json_locked(path, data)
        return
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.05)


def read_capture_json(path: Path, default: Any = None) -> Any:
    """Read a possibly vault-locked JSON file, returning default on error."""
    try:
        return vault.read_json_locked(path, default=default)
    except Exception:
        return default


def record_chapter_link(
    url: str, title: str = "", series: str = "", chapter: str = "", folder: str = ""
) -> None:
    """Save every chapter link into an encrypted/locked JSON index (`data/chapters_index.json`)."""
    if not url or not url.startswith("http"):
        return
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        idx = vault.read_json_locked(CHAPTERS_INDEX_PATH, {}) or {}
        if not isinstance(idx, dict):
            idx = {}
        idx[url] = {
            "url": url,
            "site": host,
            "title": title,
            "series": series,
            "chapter": chapter,
            "folder": folder,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        vault.write_json_locked(CHAPTERS_INDEX_PATH, idx)
    except Exception:
        pass


def record_discover_source(raw_url: str) -> None:
    """Record custom site origin into data/discover_sources.json for future search/browse."""
    if not raw_url or not raw_url.startswith("http"):
        return
    try:
        parsed = urlparse(raw_url)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if not host or host in ("127.0.0.1", "localhost", "webtoons.com", "comic.naver.com", "mangadex.org"):
            return
        origin = f"{parsed.scheme}://{parsed.netloc}"
        sources = {}
        if DISCOVER_SOURCES_PATH.exists():
            try:
                sources = json.loads(DISCOVER_SOURCES_PATH.read_text(encoding="utf-8"))
            except Exception:
                sources = {}
        if not isinstance(sources, dict):
            sources = {}
        sources[host] = {
            "id": f"custom:{host}",
            "host": host,
            "origin": origin,
            "label": host,
            "last_used": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        DISCOVER_SOURCES_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = DISCOVER_SOURCES_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, DISCOVER_SOURCES_PATH)
    except Exception:
        pass


def load_custom_discover_sources() -> List[dict]:
    """Load saved custom sources sorted by most recently used."""
    if not DISCOVER_SOURCES_PATH.exists():
        return []
    try:
        data = json.loads(DISCOVER_SOURCES_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return sorted(data.values(), key=lambda x: x.get("last_used", ""), reverse=True)
    except Exception:
        pass
    return []
