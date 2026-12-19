"""Disk cache for extension- and backend-fetched series chapter lists (6-hour TTL)."""

import hashlib
import json
import time
from pathlib import Path
from typing import List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from core.config import CHAPTERS_CACHE_DIR, CHAPTERS_CACHE_TTL_SECONDS
from core.storage import atomic_write_json


def normalize_series_url(url: str) -> str:
    """Normalize a series URL into a deterministic cache key string."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return ""
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() != "page"
    ]
    query_pairs.sort()
    query = urlencode(query_pairs)
    return urlunparse((scheme, netloc, path, "", query, ""))


def cache_key_for_url(url: str) -> str:
    """Return SHA-256 hex digest for the normalized series URL."""
    norm = normalize_series_url(url)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def get_cache_path(url: str, cache_dir: Path = CHAPTERS_CACHE_DIR) -> Path:
    """Return the JSON cache file path for a series URL."""
    return cache_dir / f"{cache_key_for_url(url)}.json"


def get_cached_chapters(
    url: str,
    ttl_seconds: float = CHAPTERS_CACHE_TTL_SECONDS,
    cache_dir: Path = CHAPTERS_CACHE_DIR,
    now: Optional[float] = None,
) -> Optional[dict]:
    """Read cached chapters for a series URL if present and within TTL."""
    norm = normalize_series_url(url)
    if not norm:
        return None
    path = get_cache_path(url, cache_dir=cache_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        return None
    if not isinstance(data, dict):
        return None
    try:
        cached_at = float(data.get("cached_at") or 0)
    except (TypeError, ValueError):
        cached_at = 0.0
    now_ts = time.time() if now is None else float(now)
    if cached_at <= 0 or (now_ts - cached_at) > ttl_seconds:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        return None
    chapters = data.get("chapters")
    if not isinstance(chapters, list) or len(chapters) == 0:
        return None
    return {
        "ok": True,
        "title": data.get("title") or url,
        "synopsis": data.get("synopsis") or "",
        "description": data.get("description") or "",
        "series_url": data.get("series_url") or url,
        "pages_scanned": int(data.get("pages_scanned") or 1),
        "chapters": chapters,
        "total": len(chapters),
        "cloudflare_blocked": False,
        "cached": True,
        "cache_source": data.get("source") or "extension",
        "cached_at": cached_at,
        "cache_age_sec": round(max(0.0, now_ts - cached_at), 1),
    }


def set_cached_chapters(
    url: str,
    chapters: List[dict],
    title: str = "",
    synopsis: str = "",
    description: str = "",
    source: str = "extension",
    pages_scanned: int = 1,
    ttl_seconds: float = CHAPTERS_CACHE_TTL_SECONDS,
    cache_dir: Path = CHAPTERS_CACHE_DIR,
    now: Optional[float] = None,
) -> Optional[dict]:
    """Persist a non-empty chapter list atomically with a TTL timestamp."""
    norm = normalize_series_url(url)
    if not norm or not isinstance(chapters, list) or len(chapters) == 0:
        return None
    now_ts = time.time() if now is None else float(now)
    payload = {
        "series_url": url.strip(),
        "normalized_url": norm,
        "title": title or "",
        "synopsis": synopsis or "",
        "description": description or "",
        "chapters": chapters,
        "total": len(chapters),
        "pages_scanned": int(pages_scanned or 1),
        "source": source or "extension",
        "cached_at": now_ts,
        "expires_at": now_ts + ttl_seconds,
    }
    atomic_write_json(get_cache_path(url, cache_dir=cache_dir), payload)
    return payload


def invalidate_cached_chapters(url: str, cache_dir: Path = CHAPTERS_CACHE_DIR) -> bool:
    """Remove the cached chapter list for a series URL if it exists."""
    norm = normalize_series_url(url)
    if not norm:
        return False
    path = get_cache_path(url, cache_dir=cache_dir)
    if not path.exists():
        return False
    try:
        path.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def purge_expired_chapter_cache(
    ttl_seconds: float = CHAPTERS_CACHE_TTL_SECONDS,
    cache_dir: Path = CHAPTERS_CACHE_DIR,
    now: Optional[float] = None,
) -> int:
    """Delete expired or corrupted cache JSON files and return the number removed."""
    if not cache_dir.exists():
        return 0
    now_ts = time.time() if now is None else float(now)
    removed = 0
    for path in cache_dir.glob("*.json"):
        expired = False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            cached_at = float(data.get("cached_at") or 0) if isinstance(data, dict) else 0.0
            if cached_at <= 0 or (now_ts - cached_at) > ttl_seconds:
                expired = True
        except Exception:
            expired = True
        if expired:
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except Exception:
                pass
    return removed
