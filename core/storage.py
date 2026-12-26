"""JSON/vault storage helpers, safe path resolution, and source/link indexing."""

import asyncio
import binascii
import json
import logging
import os
import re
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from urllib.parse import urlparse

from fastapi import HTTPException

import vault
from core.config import (
    CAPTURES_DIR,
    CHAPTERS_INDEX_PATH,
    DISCOVER_SOURCES_PATH,
    VALID_IMG_EXTS,
)

logger = logging.getLogger(__name__)

_NAT_SORT_RE = re.compile(r"(\d+)")


def natural_sort_key(value: Any) -> tuple:
    """Sort key ordering numeric runs numerically (1, 2, ..., 10 instead of 1, 10, 2)."""
    s = value.name if isinstance(value, Path) else str(value)
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in _NAT_SORT_RE.split(s)
        if part
    )


class StorageReadError(RuntimeError):
    """Raised when an existing JSON/vault file cannot be read (corrupted JSON or wrong vault key)."""

    def __init__(self, path: Path, reason: str, cause: Optional[Exception] = None):
        self.path = path
        self.reason = reason
        self.cause = cause
        super().__init__(f"Failed to read '{path}': {reason}")


_folder_locks: Dict[str, asyncio.Lock] = {}
_folder_locks_guard = asyncio.Lock()
_folder_thread_locks: Dict[str, threading.RLock] = {}
_folder_thread_locks_guard = threading.Lock()
_chapters_index_lock = threading.Lock()
_discover_sources_lock = threading.Lock()


async def get_folder_lock(folder: str) -> asyncio.Lock:
    """Return a per-chapter asyncio.Lock for safe concurrent metadata writes."""
    key = Path(folder).name
    async with _folder_locks_guard:
        if key not in _folder_locks:
            _folder_locks[key] = asyncio.Lock()
        return _folder_locks[key]


def get_folder_thread_lock(folder: str) -> threading.RLock:
    """Return a per-chapter threading.RLock for safe concurrent sync/threaded metadata writes."""
    key = Path(folder).name
    with _folder_thread_locks_guard:
        if key not in _folder_thread_locks:
            _folder_thread_locks[key] = threading.RLock()
        return _folder_thread_locks[key]


@contextmanager
def folder_lock(folder_or_path: Union[str, Path]):
    """Context manager acquiring the per-chapter thread lock for a folder name or Path."""
    name = folder_or_path.name if isinstance(folder_or_path, Path) else Path(folder_or_path).name
    lock = get_folder_thread_lock(name)
    lock.acquire()
    try:
        yield lock
    finally:
        lock.release()


def safe_segment(name: str, fallback: str = "chapter", max_len: int = 80) -> str:
    """Sanitize a string into a safe Windows/POSIX filename segment."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]+', "_", (name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned[:max_len] or fallback


def resolve_capture_dir(folder: str) -> Path:
    """Resolve and validate a capture folder under CAPTURES_DIR without truncating long names."""
    raw = (folder or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw or re.search(r'[<>:"/\\|?*\x00-\x1F]', raw):
        raise HTTPException(status_code=400, detail="Invalid folder name")
    root = CAPTURES_DIR.resolve()
    target = (CAPTURES_DIR / raw).resolve()
    if target.parent == root and target.exists() and target.is_dir():
        return target
    # Backwards-compatible fallback for callers passing unsanitized/truncated names
    safe = safe_segment(raw, "", max_len=80)
    if safe and safe != raw:
        fallback_target = (CAPTURES_DIR / safe).resolve()
        if fallback_target.parent == root and fallback_target.exists() and fallback_target.is_dir():
            return fallback_target
    raise HTTPException(status_code=404, detail=f"Capture folder not found: {raw}")


def _is_in_captures(path: Path) -> bool:
    try:
        return CAPTURES_DIR.resolve() in path.resolve().parents
    except Exception:
        return False


def _capture_folder_for_path(path: Path) -> Optional[str]:
    try:
        rel = path.resolve().relative_to(CAPTURES_DIR.resolve())
        return rel.parts[0] if rel.parts else None
    except Exception:
        return None


def _replace_with_retry(tmp: Path, target: Path, attempts: int = 8) -> None:
    try:
        for attempt in range(attempts):
            try:
                os.replace(tmp, target)
                return
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.05)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(path: Union[str, Path], text: str) -> None:
    """Atomically write UTF-8 text using a unique temp file and os.replace retry."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    _replace_with_retry(tmp, p)


def atomic_write_json(path: Union[str, Path], data: Any) -> None:
    """Atomically write JSON (encrypted via vault and locked per-folder when inside data/captures/)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if _is_in_captures(p):
        folder_name = _capture_folder_for_path(p)
        if folder_name:
            with get_folder_thread_lock(folder_name):
                vault.write_json_locked(p, data)
        else:
            vault.write_json_locked(p, data)
        from core.captures_cache import invalidate_captures_cache
        invalidate_captures_cache(folder_name, CAPTURES_DIR)
        return
    atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2))


def read_capture_json(path: Path, default: Any = None, *, raise_on_error: bool = True) -> Any:
    """Read a possibly vault-locked JSON file.

    Returns `default` if the file does not exist. If the file exists but cannot be
    parsed or decrypted (corrupted JSON / wrong vault key), logs the error and raises
    `StorageReadError` unless `raise_on_error=False`.
    """
    p = Path(path)
    if not p.exists():
        return default
    try:
        return vault.read_json_locked(p, default=default)
    except (ValueError, json.JSONDecodeError, KeyError, RuntimeError, OSError, binascii.Error) as exc:
        logger.error("Failed to read capture JSON %s: %s", p, exc)
        if raise_on_error:
            raise StorageReadError(p, str(exc), cause=exc) from exc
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
        with _chapters_index_lock:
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
        with _discover_sources_lock:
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
            atomic_write_text(DISCOVER_SOURCES_PATH, json.dumps(sources, ensure_ascii=False, indent=2))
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


def verify_chapter_images_integrity(
    target_dir: Path,
    requested_count: Optional[int] = None,
    failed_count: int = 0,
) -> Dict[str, Any]:
    """Verify loose root chapter images (excluding cover.*) for size, Pillow decode, and dimensions."""
    from PIL import Image

    img_files = sorted(
        (
            p
            for p in target_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() in VALID_IMG_EXTS
            and p.stem.lower() != "cover"
        ),
        key=natural_sort_key,
    ) if target_dir.exists() and target_dir.is_dir() else []

    corrupt = 0
    for p in img_files:
        try:
            if p.stat().st_size <= 1024:
                corrupt += 1
                continue
            with Image.open(p) as img:
                w, h = img.size
                img.verify()
            if w < 100 or h < 100:
                corrupt += 1
        except Exception:
            corrupt += 1

    saved = len(img_files)
    if requested_count is not None and requested_count > 0:
        requested = int(requested_count)
    else:
        requested = saved + max(0, int(failed_count))
    failed = max(int(failed_count), max(0, requested - saved))
    complete = failed == 0 and saved >= requested and corrupt == 0 and saved > 0
    checked_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {
        "complete": complete,
        "requested": requested,
        "saved": saved,
        "failed": failed,
        "corrupt": corrupt,
        "checked_at": checked_at,
    }


def compute_chapter_pipeline_state(
    *,
    total_pages: int,
    translated_pages_count: int,
    has_ocr: bool,
    has_translation: bool,
    has_prev_translations: bool = False,
    ocr_bubble_count: Optional[int] = None,
    translated_bubble_count: Optional[int] = None,
    read_confirmed_at: Optional[float] = None,
) -> str:
    """Classify a chapter's pipeline state as 'clean', 'partial', or 'completed'."""
    has_translated_output = translated_pages_count > 0
    if ocr_bubble_count is not None and translated_bubble_count is not None:
        if (
            ocr_bubble_count == 0
            and translated_bubble_count == 0
            and not has_translated_output
            and not has_prev_translations
        ):
            return "clean"
    else:
        if not (has_ocr or has_translation or has_translated_output or has_prev_translations):
            return "clean"

    threshold = max(1, int(total_pages * 0.9)) if total_pages > 0 else 1
    if has_translated_output and (
        (
            total_pages > 0
            and translated_pages_count >= threshold
            and (
                has_translation
                or (translated_bubble_count or 0) > 0
                or bool(read_confirmed_at)
                or translated_pages_count >= total_pages
            )
        )
        or (bool(read_confirmed_at) and has_translation)
    ):
        return "completed"
    return "partial"


def reset_chapter_pipeline_sync(target_dir: Path) -> Dict[str, Any]:
    """Reset stale OCR/translation/typeset artifacts while preserving chapter images, cover.*, and metadata."""
    from core.captures_cache import invalidate_captures_cache

    removed_artifacts: List[str] = []
    preserved_images = 0
    preserved_cover = False

    with folder_lock(target_dir.name):
        vault_path = target_dir / vault.VAULT_FILENAME
        had_vault = vault_path.exists()

        loose_files: List[str] = []
        for p in target_dir.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(target_dir).as_posix()
            if rel == vault.VAULT_FILENAME:
                continue
            loose_files.append(rel)

        loose_set = set(loose_files)
        vault_files: List[str] = []
        if had_vault:
            try:
                with vault.open_chapter_vault(target_dir) as cv:
                    vault_files = [
                        rel
                        for rel in cv.list_files()
                        if rel not in loose_set
                    ]
                    all_rels = sorted(set(loose_files) | set(vault_files))

                    vault_cover_rels = [
                        rel
                        for rel in vault_files
                        if "/" not in rel
                        and Path(rel).stem.lower() == "cover"
                        and Path(rel).suffix.lower() in VALID_IMG_EXTS
                    ]
                    has_loose_cover = any(
                        "/" not in rel
                        and Path(rel).stem.lower() == "cover"
                        and Path(rel).suffix.lower() in VALID_IMG_EXTS
                        for rel in loose_files
                    )
                    if not has_loose_cover and vault_cover_rels:
                        for rel in vault_cover_rels:
                            raw = cv.read_file(rel)
                            if raw:
                                (target_dir / rel).write_bytes(raw)
                                has_loose_cover = True
                                break

                    root_raw_rels = [
                        rel
                        for rel in all_rels
                        if "/" not in rel
                        and Path(rel).stem.lower() != "cover"
                        and Path(rel).suffix.lower() in VALID_IMG_EXTS
                    ]
                    if root_raw_rels:
                        for rel in root_raw_rels:
                            dest = target_dir / rel
                            if not dest.exists():
                                raw = cv.read_file(rel)
                                if raw:
                                    dest.write_bytes(raw)
                    else:
                        prep_rels = [
                            rel
                            for rel in all_rels
                            if rel.startswith("prepared/")
                            and Path(rel).suffix.lower() in VALID_IMG_EXTS
                        ]
                        for rel in prep_rels:
                            name = Path(rel).name
                            if Path(name).stem.lower() == "cover" and has_loose_cover:
                                continue
                            dest = target_dir / name
                            if not dest.exists():
                                raw = cv.read_file(rel)
                                if raw:
                                    dest.write_bytes(raw)
            except Exception as exc:
                logger.warning("Failed inspecting vault during reset for %s: %s", target_dir.name, exc)
        else:
            has_loose_cover = any(
                "/" not in rel
                and Path(rel).stem.lower() == "cover"
                and Path(rel).suffix.lower() in VALID_IMG_EXTS
                for rel in loose_files
            )
            has_root_raw = any(
                "/" not in rel
                and Path(rel).stem.lower() != "cover"
                and Path(rel).suffix.lower() in VALID_IMG_EXTS
                for rel in loose_files
            )
            if not has_root_raw:
                prep_dir = target_dir / "prepared"
                if prep_dir.exists() and prep_dir.is_dir():
                    for p in sorted(prep_dir.iterdir(), key=natural_sort_key):
                        if not p.is_file() or p.suffix.lower() not in VALID_IMG_EXTS:
                            continue
                        if p.stem.lower() == "cover" and has_loose_cover:
                            continue
                        dest = target_dir / p.name
                        if not dest.exists():
                            shutil.move(str(p), str(dest))

        if had_vault and vault_path.exists():
            vault_path.unlink(missing_ok=True)
            removed_artifacts.append(vault.VAULT_FILENAME)

        for sub in ("prepared", "translated", "debug_ocr"):
            sub_dir = target_dir / sub
            if sub_dir.exists():
                shutil.rmtree(sub_dir, ignore_errors=True)
                removed_artifacts.append(f"{sub}/")

        for jf in ("ocr_bubbles.json", "translated_bubbles.json", "prev_translated_bubbles.json"):
            jp = target_dir / jf
            if jp.exists():
                jp.unlink(missing_ok=True)
                removed_artifacts.append(jf)

        meta_path = target_dir / "chapter_info.json"
        if meta_path.exists():
            meta = read_capture_json(meta_path, {}, raise_on_error=False) or {}
            if isinstance(meta, dict):
                meta.pop("stitch_manifest", None)
                meta.pop("auto_stitch", None)
                atomic_write_json(meta_path, meta)

        remaining_root_imgs = [
            p
            for p in target_dir.iterdir()
            if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS
        ]
        preserved_cover = any(p.stem.lower() == "cover" for p in remaining_root_imgs)
        preserved_images = sum(1 for p in remaining_root_imgs if p.stem.lower() != "cover")

        if had_vault and remaining_root_imgs:
            vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS, drop_root_raw_if_prepared=False)

        invalidate_captures_cache(target_dir.name, CAPTURES_DIR)

    return {
        "ok": True,
        "folder": target_dir.name,
        "pipeline_state": "clean",
        "removed_artifacts": removed_artifacts,
        "preserved_images": preserved_images,
        "preserved_cover": preserved_cover,
    }
