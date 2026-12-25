"""Captures, Vault, Import, Read Confirmation, Purge, and Series ZIP Export Router."""

import asyncio
import base64
import hashlib
import io
import json
import logging
import mimetypes
import os
import re
import shutil
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import List
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from PIL import Image
from starlette.background import BackgroundTask

import dataset_manager as dm
import gdrive_sync
import vault
from core.captures_cache import get_captures_list, invalidate_captures_cache
from core.events import publish_event
from core.categories import normalize_category
from core.config import CAPTURES_DIR, DEFAULT_UA, THUMBS_CACHE_DIR, VALID_IMG_EXTS
from core.http_images import fetch_image_bytes_smart, infer_referer
from core.library_series import (
    get_series_category,
    get_series_cover_url,
    resolve_series_cover_path,
    upsert_series_from_chapter_dir,
)
from core.models import (
    BubblesUpdateRequest,
    CapturePayload,
    ChapterCategoryUpdateRequest,
    ImportChapterRequest,
    ImportImageItem,
    ReimportChapterImagesRequest,
)
from core.pipeline_runtime import (
    archive_jsons_and_purge_images,
    get_active_job_for_folder,
    parse_ch_num_simple,
    purge_expired_local_images_sync,
    sync_chapter_to_drive_sync,
)
from core.reading_state import (
    is_explicitly_unread,
    remove_reading_state_entry,
    set_read_override,
)
from core.settings import load_settings
from core.storage import (
    StorageReadError,
    atomic_write_json,
    compute_chapter_pipeline_state,
    folder_lock,
    natural_sort_key,
    read_capture_json,
    record_chapter_link,
    record_discover_source,
    reset_chapter_pipeline_sync,
    resolve_capture_dir,
    safe_segment,
    verify_chapter_images_integrity,
)

logger = logging.getLogger(__name__)
router = APIRouter()
_bg_tasks: set[asyncio.Task] = set()


def _spawn_bg_task(coro, label: str) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)

    def _on_done(t: asyncio.Task) -> None:
        _bg_tasks.discard(t)
        try:
            exc = t.exception()
            if exc is not None:
                logger.error("Background task %s failed: %s", label, exc)
        except asyncio.CancelledError:
            pass

    task.add_done_callback(_on_done)
    return task


_LOCAL_ORIGIN_PREFIXES = (
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:3000",
    "http://localhost:3000",
)


def _normalize_capture_cover_url(raw_url: str) -> str:
    clean = (raw_url or "").strip()
    if not clean:
        return ""
    for prefix in _LOCAL_ORIGIN_PREFIXES:
        if clean.startswith(prefix + "/proxy-img?") or clean.startswith(prefix + "/api/library/series-cover/"):
            return clean[len(prefix):]
    return clean


def _ensure_capture_cover_file(target_dir: Path, cover_url: str, page_url: str) -> bool:
    for cname in ("cover.webp", "cover.jpg", "cover.jpeg", "cover.png"):
        if (target_dir / cname).is_file():
            return True
    clean = _normalize_capture_cover_url(cover_url)
    if not clean:
        return False
    if clean.startswith("/api/library/series-cover/"):
        fname = clean.removeprefix("/api/library/series-cover/").split("?", 1)[0].strip()
        src_path = resolve_series_cover_path(fname)
        if src_path is not None:
            try:
                (target_dir / f"cover{src_path.suffix.lower()}").write_bytes(src_path.read_bytes())
                return True
            except OSError:
                return False
        return False
    real_u = clean
    real_ref = ""
    if "/proxy-img?" in clean:
        qs = parse_qs(urlparse(clean).query)
        real_u = (qs.get("url") or [""])[0]
        real_ref = (qs.get("referer") or [""])[0]
    if not real_u.startswith(("http://", "https://")):
        return False
    eff_ref = real_ref or infer_referer(real_u, page_url)
    headers = {"User-Agent": DEFAULT_UA}
    if eff_ref:
        headers["Referer"] = eff_ref
    try:
        with httpx.Client(follow_redirects=True, timeout=6.0) as client:
            r = client.get(real_u, headers=headers)
            ct = (r.headers.get("content-type") or "").lower()
            if r.status_code == 200 and len(r.content) >= 500 and ct.startswith("image/"):
                if "webp" in ct or real_u.lower().split("?", 1)[0].endswith(".webp"):
                    ext = ".webp"
                elif "png" in ct or real_u.lower().split("?", 1)[0].endswith(".png"):
                    ext = ".png"
                else:
                    ext = ".jpg"
                (target_dir / f"cover{ext}").write_bytes(r.content)
                return True
    except Exception:
        pass
    return False


@router.post("/api/capture")
def receive_capture(payload: CapturePayload):
    """Receives images/slices from WebtoonSnap extension safely with per-folder lock."""
    effective_source_url = payload.source_url or payload.url
    if effective_source_url:
        record_discover_source(effective_source_url)
    data_url = payload.image_data_url
    if "," not in data_url or not data_url.startswith("data:"):
        raise HTTPException(status_code=400, detail="Invalid image_data_url")
    _, b64_part = data_url.split(",", 1)
    try:
        img_bytes = base64.b64decode(b64_part)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid base64 image: {e}")

    folder = safe_segment(payload.chapter_folder, "chapter")
    filename = safe_segment(os.path.basename(payload.filename), f"{payload.slice_index:03d}.png")
    target_dir = CAPTURES_DIR / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / filename
    out_path.write_bytes(img_bytes)

    norm_cover = _normalize_capture_cover_url(payload.cover_url)
    should_fetch_cover = False
    with folder_lock(folder):
        meta_path = target_dir / "chapter_info.json"
        meta = read_capture_json(meta_path, {}, raise_on_error=False) or {}
        meta.setdefault("title", payload.title)
        meta.setdefault("url", payload.url)
        meta.setdefault("lang", payload.lang.value)
        if payload.series and not meta.get("series"):
            meta["series"] = payload.series
        if payload.chapter and not meta.get("chapter"):
            meta["chapter"] = payload.chapter
        eff_cat = (
            payload.category
            or normalize_category(meta.get("category"), strict=False)
            or get_series_category(payload.series or str(meta.get("series") or payload.title or ""))
        )
        if eff_cat:
            meta["category"] = eff_cat
        if norm_cover and not meta.get("cover_url"):
            meta["cover_url"] = norm_cover
        if norm_cover and not meta.get("_cover_attempted"):
            should_fetch_cover = True
            meta["_cover_attempted"] = True
        files = meta.setdefault("files", [])
        if filename not in [f.get("file") if isinstance(f, dict) else f for f in files]:
            files.append({
                "file": filename,
                "slice_index": payload.slice_index,
                "width": payload.width,
                "height": payload.height,
            })
        expected = payload.expected_count or payload.total_images
        if expected and expected > 0:
            meta["images_integrity"] = verify_chapter_images_integrity(
                target_dir, requested_count=expected
            )
        atomic_write_json(meta_path, meta)

    if should_fetch_cover:
        _ensure_capture_cover_file(target_dir, norm_cover, payload.url)

    try:
        upsert_series_from_chapter_dir(target_dir, meta, fallback_cover_url=norm_cover)
    except Exception as exc:
        logger.warning("Failed to upsert library series for %s: %s", folder, exc)
    invalidate_captures_cache(folder, CAPTURES_DIR)
    publish_event("captures_changed", {"action": "updated", "folder": folder})
    return {"ok": True, "folder": folder, "saved": str(out_path), "bytes": len(img_bytes)}


def _prepare_import_sync(req: ImportChapterRequest, folder: str) -> Path:
    if req.url:
        record_discover_source(req.url)
        record_chapter_link(req.url, title=req.title, series=req.series, chapter=req.chapter, folder=folder)
    target_dir = CAPTURES_DIR / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def _unwrap_proxy_url(raw_u: str) -> tuple[str, str]:
    if not raw_u:
        return "", ""
    if "/proxy-img?" in raw_u:
        qs = parse_qs(urlparse(raw_u).query)
        real_u = (qs.get("url") or [""])[0]
        real_ref = (qs.get("referer") or [""])[0]
        return real_u, real_ref
    return raw_u, ""


async def _download_images_to_dir(
    target_dir: Path,
    images: List[ImportImageItem],
    *,
    req_referer: str = "",
    page_url: str = "",
    cover_url: str = "",
) -> tuple[list, int, int, int, int]:
    """Download chapter images in parallel with retries into target_dir.

    Returns (saved_files, requested_count, saved_count, failed_count, url_items_count).
    """
    req_ref = (req_referer or "").strip()
    first_url, first_ref = _unwrap_proxy_url(images[0].url or "")
    eff_referer = first_ref or req_ref or (infer_referer(first_url, page_url) if first_url else "")
    url_items_count = sum(
        1 for item in images if item.url and not (item.data_url and "," in item.data_url)
    )
    sem = asyncio.Semaphore(6)
    retry_delays = (0.5, 1.2)

    async def _fetch_with_retry(client: httpx.AsyncClient, target_url: str, ref: str):
        for attempt in range(len(retry_delays) + 1):
            try:
                fetched = await fetch_image_bytes_smart(client, target_url, referer=ref, min_bytes=200)
                if fetched:
                    return fetched
            except (httpx.TimeoutException, httpx.TransportError, OSError) as exc:
                logger.warning("Transient error fetching %s (attempt %d): %s", target_url, attempt + 1, exc)
            if attempt < len(retry_delays):
                await asyncio.sleep(retry_delays[attempt])
        return None

    async def _fetch_one(client: httpx.AsyncClient, idx: int, item: ImportImageItem):
        img_bytes = None
        ext = ".png"
        if item.data_url and "," in item.data_url:
            header_part, b64 = item.data_url.split(",", 1)
            if "jpeg" in header_part or "jpg" in header_part:
                ext = ".jpg"
            elif "webp" in header_part:
                ext = ".webp"
            img_bytes = await asyncio.to_thread(base64.b64decode, b64)
        elif item.url:
            target_url, item_ref = _unwrap_proxy_url(item.url)
            if not target_url:
                return None
            ref = item_ref or req_ref or eff_referer or infer_referer(target_url, page_url)
            async with sem:
                fetched = await _fetch_with_retry(client, target_url, ref)
                if fetched:
                    img_bytes, _ct, ext = fetched
        if img_bytes:
            fname = f"{idx:03d}{ext}"
            await asyncio.to_thread((target_dir / fname).write_bytes, img_bytes)
            return {"file": fname, "slice_index": idx}
        return None

    async with httpx.AsyncClient(follow_redirects=True, timeout=25.0) as client:
        results = await asyncio.gather(*(_fetch_one(client, idx, item) for idx, item in enumerate(images, 1)))
        if cover_url:
            try:
                c_url, c_ref = _unwrap_proxy_url(cover_url)
                if c_url and c_url.startswith("http"):
                    fetched_cov = await fetch_image_bytes_smart(
                        client, c_url, referer=c_ref or req_ref or eff_referer, min_bytes=500
                    )
                    if fetched_cov:
                        c_bytes, _ct, c_ext = fetched_cov
                        await asyncio.to_thread((target_dir / f"cover{c_ext}").write_bytes, c_bytes)
            except Exception:
                pass

    saved_files = [r for r in results if r is not None]
    requested_count = len(images)
    saved_count = len(saved_files)
    failed_count = requested_count - saved_count
    return saved_files, requested_count, saved_count, failed_count, url_items_count


def _finalize_import_sync(
    target_dir: Path,
    folder: str,
    req: ImportChapterRequest,
    saved_files: list,
    images_integrity: dict,
) -> tuple[str | None, bool, bool, str]:
    eff_cat = req.category or get_series_category(req.series or req.title)
    meta_out = {
        "title": req.title,
        "url": req.url,
        "lang": req.lang,
        "series": req.series,
        "chapter": req.chapter,
        "category": eff_cat,
        "files": saved_files,
        "images_integrity": images_integrity,
    }
    atomic_write_json(target_dir / "chapter_info.json", meta_out)
    vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    try:
        upsert_series_from_chapter_dir(target_dir, meta_out, fallback_cover_url=req.cover_url or "")
    except Exception as exc:
        logger.warning("Failed to upsert library series for %s: %s", folder, exc)
    all_files = vault.list_vault_files(target_dir)
    custom_cover = next((c for c in ("cover.webp", "cover.jpg", "cover.png") if c in all_files), None)
    cover_url_out = f"/captures/{folder}/{custom_cover}" if custom_cover else (
        f"/captures/{folder}/{saved_files[0]['file']}" if saved_files else None
    )
    is_locked = (target_dir / vault.VAULT_FILENAME).exists()
    gdrive_ok = gdrive_sync.is_authorized()
    invalidate_captures_cache(folder, CAPTURES_DIR)
    return cover_url_out, is_locked, gdrive_ok, eff_cat


@router.post("/api/chapters/import")
async def import_chapter(req: ImportChapterRequest):
    """Imports images from URL/HTML/Local into data/captures/<folder>/ so any source can run OCR/Translate/Typeset."""
    if not req.images:
        raise HTTPException(status_code=400, detail="No images provided")

    ts = time.strftime("%Y-%m-%d_%H-%M")
    folder = f"{safe_segment(req.title, 'chapter')}_{ts}_{uuid.uuid4().hex[:6]}"
    target_dir = await asyncio.to_thread(_prepare_import_sync, req, folder)

    saved_files, requested_count, saved_count, failed_count, url_items_count = await _download_images_to_dir(
        target_dir,
        req.images,
        req_referer=req.referer,
        page_url=req.url,
        cover_url=req.cover_url,
    )

    if failed_count > 0:
        logger.warning(
            "Chapter import %s partial failure: %d/%d saved (%d failed)",
            folder, saved_count, requested_count, failed_count,
        )

    if not saved_files or (url_items_count >= 2 and saved_count < url_items_count * 0.5):
        await asyncio.to_thread(shutil.rmtree, target_dir, True)
        raise HTTPException(
            status_code=502,
            detail=f"CDN_BLOCKED: Failed to download/decode images ({saved_count}/{requested_count} saved)",
            headers={"X-Import-Error-Code": "cdn_blocked"},
        )

    images_integrity = await asyncio.to_thread(
        verify_chapter_images_integrity, target_dir, requested_count, failed_count
    )

    cover_url_out, is_locked, gdrive_ok, eff_cat = await asyncio.to_thread(
        _finalize_import_sync, target_dir, folder, req, saved_files, images_integrity
    )

    if gdrive_ok:
        _spawn_bg_task(
            asyncio.to_thread(sync_chapter_to_drive_sync, target_dir, False, False),
            f"drive_sync:{folder}",
        )

    capture_summary = {
        "folder": folder,
        "path": str(target_dir),
        "title": req.title or folder,
        "series": req.series or "",
        "chapter": req.chapter or "",
        "category": eff_cat,
        "url": req.url or "",
        "lang": req.lang.value,
        "image_count": saved_count,
        "raw_count": saved_count,
        "has_prepared": False,
        "has_ocr": False,
        "has_translation": False,
        "has_typeset": False,
        "has_translated_vault": False,
        "has_prev_translations": False,
        "translated_pages_count": 0,
        "pipeline_state": "clean",
        "is_locked": is_locked,
        "in_dataset": False,
        "cover_url": cover_url_out,
        "drive_status": "uploading" if gdrive_ok else "",
        "images_integrity": images_integrity,
        "images_incomplete": not images_integrity["complete"],
    }
    publish_event("captures_changed", {"action": "added", "folder": folder, "capture": capture_summary})
    publish_event("library_changed", {"action": "updated"})
    return {
        "ok": True,
        "folder": folder,
        "requested_count": requested_count,
        "saved_count": saved_count,
        "failed_count": failed_count,
        "images_integrity": images_integrity,
        "capture": capture_summary,
    }


def _snapshot_prev_bubbles_sync(target_dir: Path) -> tuple[dict, bool]:
    with folder_lock(target_dir.name):
        meta = read_capture_json(target_dir / "chapter_info.json", {}, raise_on_error=False) or {}
        tr_path = target_dir / "translated_bubbles.json"
        ocr_path = target_dir / "ocr_bubbles.json"
        snapshot_pages = None
        if tr_path.exists():
            prev_tr = vault.read_json_locked(tr_path, None)
            if isinstance(prev_tr, list) and prev_tr:
                snapshot_pages = prev_tr
        if snapshot_pages is None and ocr_path.exists():
            prev_ocr = vault.read_json_locked(ocr_path, None)
            if isinstance(prev_ocr, list) and prev_ocr:
                snapshot_pages = prev_ocr
        has_prev = False
        if snapshot_pages is not None:
            vault.write_json_locked(target_dir / "prev_translated_bubbles.json", snapshot_pages)
            has_prev = True
        return meta, has_prev


def _replace_chapter_images_inplace_sync(
    target_dir: Path,
    staging_dir: Path,
    saved_files: list,
    images_integrity: dict,
    chapter_url: str = "",
) -> None:
    with folder_lock(target_dir.name):
        # 1. Preserve any existing cover.* (loose or inside vault) before deleting old vault
        has_loose_cover = any(
            p.is_file() and p.stem.lower() == "cover" and p.suffix.lower() in VALID_IMG_EXTS
            for p in target_dir.iterdir()
        )
        if not has_loose_cover and (target_dir / vault.VAULT_FILENAME).exists():
            try:
                with vault.open_chapter_vault(target_dir) as cv:
                    for rel in cv.list_files():
                        if "/" not in rel and Path(rel).stem.lower() == "cover" and Path(rel).suffix.lower() in VALID_IMG_EXTS:
                            raw = cv.read_file(rel)
                            if raw:
                                (target_dir / rel).write_bytes(raw)
                                has_loose_cover = True
                                break
            except Exception as exc:
                logger.warning("Failed extracting cover.* from vault %s: %s", target_dir.name, exc)

        # 2. Remove old loose root chapter images (strictly excluding cover.*)
        for p in list(target_dir.iterdir()):
            if (
                p.is_file()
                and p.suffix.lower() in VALID_IMG_EXTS
                and p.stem.lower() != "cover"
            ):
                p.unlink(missing_ok=True)

        # 3. Remove stale prepared/, translated/, debug_ocr/ directories
        for sub in ("prepared", "translated", "debug_ocr"):
            sub_dir = target_dir / sub
            if sub_dir.exists():
                shutil.rmtree(sub_dir, ignore_errors=True)

        # 4. Remove old vault so stale prepared/ and translated/ entries are not preserved
        vault_path = target_dir / vault.VAULT_FILENAME
        if vault_path.exists():
            vault_path.unlink(missing_ok=True)

        # 5. Move staged images into target_dir (never overwriting existing preserved cover.*)
        for staged in sorted(staging_dir.iterdir(), key=natural_sort_key):
            if not staged.is_file():
                continue
            dest = target_dir / staged.name
            if staged.stem.lower() == "cover" and has_loose_cover:
                continue
            shutil.move(str(staged), str(dest))

        # 6. Update chapter_info.json while strictly preserving existing metadata fields
        meta_path = target_dir / "chapter_info.json"
        meta = read_capture_json(meta_path, {}, raise_on_error=False) or {}
        meta["files"] = saved_files
        meta["images_integrity"] = images_integrity
        if chapter_url and not meta.get("url"):
            meta["url"] = chapter_url
        atomic_write_json(meta_path, meta)

        # 7. Repack clean vault with fresh images + preserved cover.*
        vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
        invalidate_captures_cache(target_dir.name, CAPTURES_DIR)


@router.post("/api/captures/{folder}/reimport-images")
async def reimport_chapter_images(folder: str, req: ReimportChapterImagesRequest):
    """In-place re-download of chapter images while snapshotting previous bubbles and preserving cover.*."""
    if not req.images:
        raise HTTPException(status_code=400, detail="No images provided")

    target_dir = await asyncio.to_thread(resolve_capture_dir, folder)
    meta, has_prev_translations = await asyncio.to_thread(_snapshot_prev_bubbles_sync, target_dir)

    eff_chapter_url = (req.chapter_url or meta.get("url") or "").strip()
    staging_dir = Path(
        await asyncio.to_thread(
            tempfile.mkdtemp,
            prefix=f"reimport_{target_dir.name}_",
            dir=str(target_dir.parent),
        )
    )
    try:
        saved_files, requested_count, saved_count, failed_count, url_items_count = await _download_images_to_dir(
            staging_dir,
            req.images,
            req_referer=req.referer,
            page_url=eff_chapter_url,
            cover_url=req.cover_url,
        )

        if failed_count > 0:
            logger.warning(
                "Chapter reimport %s partial failure: %d/%d saved (%d failed)",
                target_dir.name, saved_count, requested_count, failed_count,
            )

        if not saved_files or (url_items_count >= 2 and saved_count < url_items_count * 0.5):
            raise HTTPException(
                status_code=502,
                detail=f"CDN_BLOCKED: Failed to download/decode images ({saved_count}/{requested_count} saved)",
                headers={"X-Import-Error-Code": "cdn_blocked"},
            )

        images_integrity = await asyncio.to_thread(
            verify_chapter_images_integrity, staging_dir, requested_count, failed_count
        )

        await asyncio.to_thread(
            _replace_chapter_images_inplace_sync,
            target_dir,
            staging_dir,
            saved_files,
            images_integrity,
            eff_chapter_url,
        )
    finally:
        await asyncio.to_thread(shutil.rmtree, staging_dir, True)

    publish_event("captures_changed", {"action": "updated", "folder": target_dir.name})
    return {
        "ok": True,
        "folder": target_dir.name,
        "requested_count": requested_count,
        "saved_count": saved_count,
        "failed_count": failed_count,
        "images_integrity": images_integrity,
        "has_prev_translations": has_prev_translations,
    }


def _resolve_effective_category(meta: dict, folder_name: str = "") -> str:
    ch_cat = normalize_category(meta.get("category"), strict=False)
    if ch_cat:
        return ch_cat
    series_name = str(meta.get("series") or meta.get("title") or folder_name).strip()
    return get_series_category(series_name)


def _build_capture_summary(d: Path) -> dict:
    all_files = vault.list_vault_files(d)
    imgs = sorted((Path(f).name for f in all_files if "/" not in f and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)
    prep_imgs = sorted((Path(f).name for f in all_files if f.startswith("prepared/") and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)
    translated_imgs = [f for f in all_files if f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS]
    has_typeset = bool(translated_imgs)
    has_ocr = (d / "ocr_bubbles.json").exists()
    has_translation = (d / "translated_bubbles.json").exists()
    has_prev_translations = (d / "prev_translated_bubbles.json").exists()
    root_page_count = sum(1 for f in imgs if Path(f).stem.lower() != "cover")
    total_pages = len(prep_imgs) if prep_imgs else root_page_count
    storage_error = None
    try:
        meta = read_capture_json(d / "chapter_info.json", {}) or {}
    except StorageReadError as exc:
        meta = {}
        storage_error = str(exc)
    custom_cover = next((c for c in ("cover.webp", "cover.jpg", "cover.jpeg", "cover.png") if c in all_files), None)
    meta_cover = str(meta.get("cover_url") or "").strip()
    series_name = str(meta.get("series") or meta.get("title") or d.name).strip()
    cached_series_cover = get_series_cover_url(series_name)
    if custom_cover:
        cover_url = f"/captures/{d.name}/{custom_cover}"
    elif meta_cover:
        cover_url = meta_cover
    elif cached_series_cover:
        cover_url = cached_series_cover
    elif prep_imgs:
        pick = prep_imgs[min(3, len(prep_imgs) - 1)] if len(prep_imgs) >= 4 else prep_imgs[len(prep_imgs) // 2]
        cover_url = f"/captures/{d.name}/prepared/{pick}"
    elif imgs:
        pick = imgs[min(3, len(imgs) - 1)] if len(imgs) >= 4 else imgs[len(imgs) // 2]
        cover_url = f"/captures/{d.name}/{pick}"
    else:
        cover_url = None
    images_integrity = meta.get("images_integrity")
    images_incomplete = bool(isinstance(images_integrity, dict) and images_integrity.get("complete") is False)
    pipeline_state = compute_chapter_pipeline_state(
        total_pages=total_pages,
        translated_pages_count=len(translated_imgs),
        has_ocr=has_ocr,
        has_translation=has_translation,
        has_prev_translations=has_prev_translations,
        read_confirmed_at=meta.get("read_confirmed_at"),
    )
    return {
        "folder": d.name,
        "path": str(d),
        "title": meta.get("title", d.name),
        "series": meta.get("series", ""),
        "chapter": meta.get("chapter", ""),
        "category": _resolve_effective_category(meta, d.name),
        "url": meta.get("url", ""),
        "lang": meta.get("lang", "korean"),
        "image_count": len(prep_imgs) if prep_imgs else len(imgs),
        "raw_count": len(imgs),
        "has_prepared": bool(prep_imgs),
        "has_ocr": has_ocr,
        "has_translation": has_translation,
        "has_typeset": has_typeset,
        "has_translated_vault": has_typeset,
        "has_prev_translations": has_prev_translations,
        "translated_pages_count": len(translated_imgs),
        "pipeline_state": pipeline_state,
        "is_locked": (d / vault.VAULT_FILENAME).exists(),
        "cover_url": cover_url,
        "drive_status": meta.get("drive_status", ""),
        "drive_file_id": meta.get("drive_file_id", ""),
        "drive_verify_reason": meta.get("drive_verify_reason", ""),
        "local_images_purged": bool(meta.get("local_images_purged")),
        "read_confirmed_at": meta.get("read_confirmed_at"),
        "images_integrity": images_integrity,
        "images_incomplete": images_incomplete,
        **({"storage_error": storage_error} if storage_error else {}),
    }


@router.get("/api/captures")
def list_captures():
    if not CAPTURES_DIR.exists():
        return {"chapters": []}
    dataset_folders = dm.get_dataset_folders_set()
    chapters = get_captures_list(CAPTURES_DIR, dataset_folders, _build_capture_summary)
    return {"chapters": chapters}


@router.post("/api/captures/lock-all")
def lock_all_captures():
    """Encrypt & pack all chapters in data/captures/ into locked vaults + locked JSONs."""
    if not CAPTURES_DIR.exists():
        return {"ok": True, "locked_chapters": 0}
    count = 0
    for d in CAPTURES_DIR.iterdir():
        if not d.is_dir():
            continue
        try:
            for jf in ("chapter_info.json", "ocr_bubbles.json", "translated_bubbles.json"):
                jp = d / jf
                if jp.exists():
                    data = read_capture_json(jp, None, raise_on_error=False)
                    if data is not None:
                        vault.write_json_locked(jp, data)
            res = vault.pack_chapter_vault(d, VALID_IMG_EXTS)
            if res.get("packed", 0) > 0:
                count += 1
        except Exception as exc:
            logger.warning("lock_all_captures skipped %s: %s", d.name, exc)
    invalidate_captures_cache(None, CAPTURES_DIR)
    if count > 0:
        publish_event("captures_changed", {"action": "bulk"})
    return {"ok": True, "locked_chapters": count}


@router.get("/api/captures/{folder}")
def get_capture_detail(folder: str):
    target_dir = resolve_capture_dir(folder)
    meta_path = target_dir / "chapter_info.json"
    try:
        meta = read_capture_json(meta_path, {}) or {}
    except StorageReadError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    all_files = set(vault.list_vault_files(target_dir))
    raw_imgs = sorted((Path(f).name for f in all_files if "/" not in f and Path(f).suffix.lower() in VALID_IMG_EXTS and Path(f).stem != "cover"), key=natural_sort_key)
    prep_imgs = sorted((Path(f).name for f in all_files if f.startswith("prepared/") and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)

    if not prep_imgs and not raw_imgs and meta.get("drive_file_id") and gdrive_sync.is_authorized():
        try:
            gdrive_sync.download_vault(
                str(meta["drive_file_id"]),
                target_dir / vault.VAULT_FILENAME,
            )
            with folder_lock(target_dir.name):
                meta = read_capture_json(meta_path, {}) or {}
                meta["local_images_purged"] = False
                atomic_write_json(meta_path, meta)
            invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
            all_files = set(vault.list_vault_files(target_dir))
            raw_imgs = sorted((Path(f).name for f in all_files if "/" not in f and Path(f).suffix.lower() in VALID_IMG_EXTS and Path(f).stem != "cover"), key=natural_sort_key)
            prep_imgs = sorted((Path(f).name for f in all_files if f.startswith("prepared/") and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)
        except Exception:
            pass

    use_prep = bool(prep_imgs)
    active_names = prep_imgs if use_prep else raw_imgs
    try:
        ocr_pages = read_capture_json(target_dir / "ocr_bubbles.json", None)
        translated_pages = read_capture_json(target_dir / "translated_bubbles.json", None)
    except StorageReadError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    images_out = []
    for name in active_names:
        stem = Path(name).stem
        base_url = f"/captures/{target_dir.name}/prepared/{name}" if use_prep else f"/captures/{target_dir.name}/{name}"
        dbg_rel = f"debug_ocr/debug_{stem}.jpg"
        tr_webp_rel = f"translated/{stem}_ar.webp"
        tr_png_rel = f"translated/{stem}_ar.png"
        tr_rel = tr_webp_rel if tr_webp_rel in all_files else (tr_png_rel if tr_png_rel in all_files else None)
        images_out.append({
            "filename": name,
            "url": base_url,
            "debug_url": f"/captures/{target_dir.name}/{dbg_rel}" if dbg_rel in all_files else None,
            "translated_url": f"/captures/{target_dir.name}/{tr_rel}" if tr_rel else None,
        })

    ocr_bubble_count = sum(
        len(p.get("bubbles") or [])
        for p in (ocr_pages if isinstance(ocr_pages, list) else [])
        if isinstance(p, dict)
    )
    translated_bubble_count = sum(
        1
        for p in (translated_pages if isinstance(translated_pages, list) else [])
        if isinstance(p, dict)
        for b in (p.get("bubbles") or [])
        if isinstance(b, dict) and (b.get("translation") or "").strip()
    )
    translated_pages_count = sum(1 for img in images_out if img.get("translated_url"))
    has_translated_vault = translated_pages_count > 0
    has_prev_translations = (target_dir / "prev_translated_bubbles.json").exists()
    has_ocr = bool(ocr_pages) or (target_dir / "ocr_bubbles.json").exists()
    has_translation = bool(translated_pages) or (target_dir / "translated_bubbles.json").exists()
    read_confirmed_at = meta.get("read_confirmed_at")
    pipeline_state = compute_chapter_pipeline_state(
        total_pages=len(images_out),
        translated_pages_count=translated_pages_count,
        has_ocr=has_ocr,
        has_translation=has_translation,
        has_prev_translations=has_prev_translations,
        ocr_bubble_count=ocr_bubble_count,
        translated_bubble_count=translated_bubble_count,
        read_confirmed_at=read_confirmed_at,
    )
    images_integrity = meta.get("images_integrity")
    images_incomplete = bool(isinstance(images_integrity, dict) and images_integrity.get("complete") is False)
    return {
        "ok": True,
        "folder": target_dir.name,
        "title": meta.get("title", target_dir.name),
        "series": meta.get("series", ""),
        "chapter": meta.get("chapter", ""),
        "category": _resolve_effective_category(meta, target_dir.name),
        "url": meta.get("url", ""),
        "lang": meta.get("lang", "korean"),
        "using_prepared": use_prep,
        "is_locked": (target_dir / vault.VAULT_FILENAME).exists(),
        "has_ocr": has_ocr,
        "has_translation": has_translation,
        "has_typeset": has_translated_vault,
        "has_translated_vault": has_translated_vault,
        "has_prev_translations": has_prev_translations,
        "ocr_bubble_count": ocr_bubble_count,
        "translated_bubble_count": translated_bubble_count,
        "translated_pages_count": translated_pages_count,
        "read_confirmed_at": read_confirmed_at,
        "pipeline_state": pipeline_state,
        "images_integrity": images_integrity,
        "images_incomplete": images_incomplete,
        "images": images_out,
        "ocr_pages": ocr_pages,
        "translated_pages": translated_pages,
    }


@router.post("/api/captures/{folder}/reset-pipeline")
async def reset_capture_pipeline(folder: str):
    """Clear stale OCR/translation/typeset artifacts while preserving raw images, cover.*, and metadata."""
    target_dir = await asyncio.to_thread(resolve_capture_dir, folder)
    active_job_id = get_active_job_for_folder(target_dir.name)
    if active_job_id:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot reset pipeline while job {active_job_id} is active for '{target_dir.name}'",
        )
    res = await asyncio.to_thread(reset_chapter_pipeline_sync, target_dir)
    publish_event("captures_changed", {"action": "updated", "folder": target_dir.name})
    return res


@router.put("/api/captures/{folder}/category")
def update_capture_category(folder: str, req: ChapterCategoryUpdateRequest):
    """Update the canonical dataset category for a single chapter."""
    target_dir = resolve_capture_dir(folder)
    meta_path = target_dir / "chapter_info.json"
    with folder_lock(target_dir.name):
        try:
            meta = read_capture_json(meta_path, {}, raise_on_error=True) or {}
        except StorageReadError as exc:
            raise HTTPException(status_code=500, detail=f"Failed to read chapter metadata: {exc}")
        if not isinstance(meta, dict):
            meta = {}
        meta["category"] = req.category
        vault.write_json_locked(meta_path, meta)
    invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
    publish_event("captures_changed", {"action": "updated", "folder": target_dir.name})
    return {"ok": True, "folder": target_dir.name, "category": req.category}


@router.delete("/api/captures/{folder}")
def delete_capture(folder: str):
    """Rule 1: Archive all JSONs for model training and delete only the heavy images."""
    target_dir = resolve_capture_dir(folder)
    try:
        upsert_series_from_chapter_dir(target_dir)
    except Exception as exc:
        logger.warning("Failed to preserve library series before deleting %s: %s", target_dir.name, exc)
    res = archive_jsons_and_purge_images(target_dir, True)
    remove_reading_state_entry(target_dir.name)
    invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
    publish_event("captures_changed", {"action": "deleted", "folder": target_dir.name})
    publish_event("reading_changed", {"folder": target_dir.name})
    return {"ok": True, "deleted": target_dir.name, "archived_jsons": res.get("archived_jsons", [])}


@router.post("/api/captures/{folder}/confirm-read")
def confirm_chapter_read(
    folder: str,
    mark_previous_only: bool = Query(False),
    read: bool = Query(True),
):
    """Rule 1: Record confirmed read timestamp (triggers 3-day local image auto-purge) or explicit unread."""
    target_dir = resolve_capture_dir(folder)
    meta_path = target_dir / "chapter_info.json"
    now = time.time()
    confirmed: List[str] = []

    if not read:
        with folder_lock(target_dir.name):
            try:
                meta = read_capture_json(meta_path, {}, raise_on_error=True) or {}
            except StorageReadError as exc:
                logger.error("confirm-read (unread) failed for %s: %s", target_dir.name, exc)
                raise HTTPException(status_code=500, detail=f"Failed to read chapter metadata: {exc}")
            if "read_confirmed_at" in meta:
                meta.pop("read_confirmed_at", None)
                atomic_write_json(meta_path, meta)
        set_read_override(target_dir.name, is_read=False)
        invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
        publish_event("captures_changed", {"action": "updated", "folder": target_dir.name})
        return {
            "ok": True,
            "read": False,
            "unmarked": [target_dir.name],
            "confirmed": [],
            "purge_after_days": load_settings()["purge_after_days"],
        }

    with folder_lock(target_dir.name):
        try:
            meta = read_capture_json(meta_path, {}, raise_on_error=True) or {}
        except StorageReadError as exc:
            logger.error("confirm-read failed for %s: %s", target_dir.name, exc)
            raise HTTPException(status_code=500, detail=f"Failed to read chapter metadata: {exc}")
        if not mark_previous_only:
            if not meta.get("read_confirmed_at"):
                meta["read_confirmed_at"] = now
                atomic_write_json(meta_path, meta)
            confirmed.append(target_dir.name)

    if not mark_previous_only:
        set_read_override(target_dir.name, is_read=True)

    series_key = (meta.get("series") or "").strip().lower()
    cur_num = parse_ch_num_simple(meta.get("chapter", ""), meta.get("title", ""), target_dir.name)
    if series_key and cur_num > 0 and CAPTURES_DIR.exists():
        for d in CAPTURES_DIR.iterdir():
            if not d.is_dir() or d.name == target_dir.name:
                continue
            if is_explicitly_unread(d.name):
                continue
            m_path = d / "chapter_info.json"
            with folder_lock(d.name):
                try:
                    m = read_capture_json(m_path, {}, raise_on_error=True) or {}
                except StorageReadError as exc:
                    logger.warning("confirm-read skipped corrupt sibling %s: %s", d.name, exc)
                    continue
                if (m.get("series") or "").strip().lower() != series_key:
                    continue
                other_num = parse_ch_num_simple(m.get("chapter", ""), m.get("title", ""), d.name)
                if 0 <= other_num < cur_num and not m.get("read_confirmed_at"):
                    m["read_confirmed_at"] = now
                    atomic_write_json(m_path, m)
                    confirmed.append(d.name)

    for c_folder in confirmed:
        invalidate_captures_cache(c_folder, CAPTURES_DIR)
    publish_event("captures_changed", {"action": "updated", "folder": target_dir.name})
    return {
        "ok": True,
        "read": True,
        "confirmed": confirmed,
        "purge_after_days": load_settings()["purge_after_days"],
    }


@router.post("/api/captures/purge-expired")
def purge_expired_captures(force: bool = Query(False)):
    res = purge_expired_local_images_sync(force=force)
    if res.get("count", 0) > 0:
        invalidate_captures_cache(None, CAPTURES_DIR)
        publish_event("captures_changed", {"action": "bulk"})
    return res


@router.put("/api/captures/{folder}/bubbles")
def update_capture_bubbles(folder: str, req: BubblesUpdateRequest):
    target_dir = resolve_capture_dir(folder)
    tr_path = target_dir / "translated_bubbles.json"
    ocr_path = target_dir / "ocr_bubbles.json"
    target_file = tr_path if tr_path.exists() else ocr_path
    with folder_lock(target_dir.name):
        try:
            existing_pages = read_capture_json(target_file, []) or []
        except StorageReadError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        for p_idx, page in enumerate(req.pages):
            if not isinstance(page, dict):
                continue
            existing_bubbles = (
                existing_pages[p_idx].get("bubbles", [])
                if p_idx < len(existing_pages) and isinstance(existing_pages[p_idx], dict)
                else []
            )
            for b_idx, bubble in enumerate(page.get("bubbles", [])):
                if not isinstance(bubble, dict):
                    continue
                if bubble.get("edited_by") == "user":
                    continue
                prev_b = existing_bubbles[b_idx] if b_idx < len(existing_bubbles) and isinstance(existing_bubbles[b_idx], dict) else None
                if (
                    prev_b is None
                    or prev_b.get("edited_by") == "user"
                    or any(bubble.get(k) != prev_b.get(k) for k in ("text", "translation", "skip", "is_sfx"))
                ):
                    bubble["edited_by"] = "user"
        atomic_write_json(target_file, req.pages)
    invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
    publish_event("captures_changed", {"action": "updated", "folder": target_dir.name})
    return {"ok": True, "saved": str(target_file)}


_LANG_TO_ISO = {
    "korean": "ko",
    "kr": "ko",
    "japanese": "ja",
    "jp": "ja",
    "chinese": "zh",
    "cn": "zh",
    "english": "en",
    "en": "en",
    "arabic": "ar",
    "ar": "ar",
}

CACHE_CONTROL_HEADER = "private, max-age=60, must-revalidate"


def _build_comic_info_xml(
    title: str,
    series: str,
    number: str,
    page_count: int,
    lang_iso: str = "ar",
) -> bytes:
    """Build valid Mihon/Tachiyomi-compatible ComicInfo.xml bytes."""
    root = ET.Element(
        "ComicInfo",
        {
            "xmlns:xsd": "http://www.w3.org/2001/XMLSchema",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
        },
    )
    ET.SubElement(root, "Title").text = title or ""
    ET.SubElement(root, "Series").text = series or ""
    if number:
        ET.SubElement(root, "Number").text = number
    ET.SubElement(root, "LanguageISO").text = lang_iso or "ar"
    ET.SubElement(root, "PageCount").text = str(max(0, int(page_count)))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _select_chapter_pages(cv: vault.ChapterVaultReader, mode: str) -> List[str]:
    """Choose translated or prepared/raw pages for export, excluding cover.* from raw pages."""
    all_files = cv.list_files()
    tr_files = sorted(
        (f for f in all_files if f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
    prep_files = sorted(
        (f for f in all_files if f.startswith("prepared/") and Path(f).suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
    raw_files = sorted(
        (
            f
            for f in all_files
            if "/" not in f
            and Path(f).suffix.lower() in VALID_IMG_EXTS
            and Path(f).stem.lower() != "cover"
        ),
        key=natural_sort_key,
    )
    return tr_files if (mode == "translated" and tr_files) else (prep_files or raw_files)


def _maybe_restore_purged_chapter(d: Path, meta: dict) -> dict:
    """Best-effort Drive restore for a purged chapter before skipping it during export."""
    if not (meta.get("local_images_purged") and meta.get("drive_file_id") and gdrive_sync.is_authorized()):
        return meta
    try:
        gdrive_sync.download_vault(str(meta["drive_file_id"]), d / vault.VAULT_FILENAME)
        meta_path = d / "chapter_info.json"
        with folder_lock(d.name):
            fresh = read_capture_json(meta_path, {}) or {}
            fresh["local_images_purged"] = False
            atomic_write_json(meta_path, fresh)
            meta = fresh
        invalidate_captures_cache(d.name, CAPTURES_DIR)
    except Exception as exc:
        logger.warning("Export Drive restore failed for %s: %s", d.name, exc)
    return meta


def _iter_spooled(spooled: tempfile.SpooledTemporaryFile, chunk_size: int = 256 * 1024):
    while True:
        chunk = spooled.read(chunk_size)
        if not chunk:
            break
        yield chunk


def _format_ch_label(num: float, fallback_name: str) -> tuple[str, str]:
    if num > 0 and num == int(num):
        return f"Ch_{int(num)}", str(int(num))
    if num > 0:
        return f"Ch_{num}", str(num)
    return fallback_name[:30], ""


def _build_export_response(
    chapters: List[tuple[float, Path, dict]],
    *,
    export_format: str,
    mode: str,
    series_name: str,
    single_chapter: bool,
) -> StreamingResponse:
    """Build a SpooledTemporaryFile-backed streaming export response (.cbz / .pdf / .zip)."""
    spooled = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
    skipped_purged: List[str] = []
    total_pages = 0

    try:
        if export_format in ("cbz", "zip"):
            with zipfile.ZipFile(spooled, "w", compression=zipfile.ZIP_STORED) as zf:
                for ch_idx, (num, d, meta) in enumerate(chapters, 1):
                    with vault.open_chapter_vault(d) as cv:
                        chosen = _select_chapter_pages(cv, mode)
                    if not chosen and meta.get("local_images_purged"):
                        meta = _maybe_restore_purged_chapter(d, meta)
                        with vault.open_chapter_vault(d) as cv:
                            chosen = _select_chapter_pages(cv, mode)
                    if not chosen:
                        if meta.get("local_images_purged"):
                            skipped_purged.append(d.name)
                        continue

                    ch_label, _ = _format_ch_label(num, d.name)
                    prefix = "" if single_chapter else f"{ch_idx:03d}_{safe_segment(ch_label, 'ch')}/"
                    with vault.open_chapter_vault(d) as cv:
                        for p_idx, rel in enumerate(chosen, 1):
                            data = cv.read_file(rel)
                            if data:
                                ext = Path(rel).suffix or ".webp"
                                zf.writestr(f"{prefix}{p_idx:03d}{ext}", data)
                                total_pages += 1

                if export_format == "cbz":
                    first_num, first_dir, first_meta = chapters[0]
                    _, num_str = _format_ch_label(first_num, first_dir.name)
                    title = str(first_meta.get("title") or first_dir.name) if single_chapter else series_name
                    series_val = str(first_meta.get("series") or series_name)
                    lang_iso = (
                        "ar"
                        if mode == "translated"
                        else _LANG_TO_ISO.get(str(first_meta.get("lang", "")).lower(), "ar")
                    )
                    comic_xml = _build_comic_info_xml(
                        title=title,
                        series=series_val,
                        number=num_str if single_chapter else "",
                        page_count=total_pages,
                        lang_iso=lang_iso,
                    )
                    zf.writestr("ComicInfo.xml", comic_xml)
        elif export_format == "pdf":
            pdf_images: List[Image.Image] = []
            try:
                for _num, d, meta in chapters:
                    with vault.open_chapter_vault(d) as cv:
                        chosen = _select_chapter_pages(cv, mode)
                    if not chosen and meta.get("local_images_purged"):
                        meta = _maybe_restore_purged_chapter(d, meta)
                        with vault.open_chapter_vault(d) as cv:
                            chosen = _select_chapter_pages(cv, mode)
                    if not chosen:
                        if meta.get("local_images_purged"):
                            skipped_purged.append(d.name)
                        continue

                    with vault.open_chapter_vault(d) as cv:
                        for rel in chosen:
                            data = cv.read_file(rel)
                            if not data:
                                continue
                            with Image.open(io.BytesIO(data)) as src_img:
                                rgb = src_img.convert("RGB")
                            pdf_images.append(rgb)
                            total_pages += 1

                if pdf_images:
                    pdf_images[0].save(
                        spooled,
                        format="PDF",
                        save_all=True,
                        append_images=pdf_images[1:],
                        resolution=100.0,
                    )
            finally:
                for img in pdf_images:
                    try:
                        img.close()
                    except Exception:
                        pass

        if total_pages == 0:
            if skipped_purged:
                raise HTTPException(
                    status_code=409,
                    detail=f"Local images were purged and could not be exported: {', '.join(skipped_purged)}",
                )
            raise HTTPException(status_code=404, detail="No exportable images found")

        spooled.seek(0)
        suffix = "AR" if mode == "translated" else "RAW"
        ext = export_format
        fname = f"{safe_segment(series_name, 'manhwa')}_{suffix}.{ext}"
        media_types = {
            "cbz": "application/vnd.comicbook+zip",
            "pdf": "application/pdf",
            "zip": "application/zip",
        }
        headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
        if skipped_purged:
            headers["X-ScanFlow-Skipped-Purged"] = ",".join(skipped_purged)
        return StreamingResponse(
            _iter_spooled(spooled),
            media_type=media_types[export_format],
            headers=headers,
            background=BackgroundTask(spooled.close),
        )
    except Exception:
        try:
            spooled.close()
        except Exception:
            pass
        raise


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag.strip()
    if target.startswith("W/"):
        target = target[2:].strip()
    for part in if_none_match.split(","):
        token = part.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == target:
            return True
    return False


def _pick_default_thumb_subpath(chapter_dir: Path) -> str | None:
    all_files = vault.list_vault_files(chapter_dir)
    for cov in ("cover.webp", "cover.jpg", "cover.jpeg", "cover.png"):
        if cov in all_files:
            return cov
    prep = sorted(
        (f for f in all_files if f.startswith("prepared/") and Path(f).suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
    if prep:
        return prep[0]
    raw = sorted(
        (
            f
            for f in all_files
            if "/" not in f
            and Path(f).suffix.lower() in VALID_IMG_EXTS
            and Path(f).stem.lower() != "cover"
        ),
        key=natural_sort_key,
    )
    if raw:
        return raw[0]
    tr = sorted(
        (f for f in all_files if f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
    if tr:
        return tr[0]
    return None


@router.get("/api/captures/{folder}/export")
def export_chapter(
    folder: str,
    format: str = Query("cbz", description="cbz | pdf"),
    mode: str = Query("translated", description="translated | raw"),
):
    """Export a single chapter as a Mihon-compatible .cbz or .pdf."""
    fmt = format.lower().strip()
    md = mode.lower().strip()
    if fmt not in ("cbz", "pdf"):
        raise HTTPException(status_code=400, detail="format must be 'cbz' or 'pdf'")
    if md not in ("translated", "raw"):
        raise HTTPException(status_code=400, detail="mode must be 'translated' or 'raw'")

    d = resolve_capture_dir(folder)
    meta = read_capture_json(d / "chapter_info.json", {}, raise_on_error=False) or {}
    num = parse_ch_num_simple(meta.get("chapter", ""), meta.get("title", ""), d.name)
    series_name = str(meta.get("title") or d.name)
    return _build_export_response(
        [(max(0.0, num), d, meta)],
        export_format=fmt,
        mode=md,
        series_name=series_name,
        single_chapter=True,
    )


@router.get("/api/series/flagged")
def get_series_flagged(
    folders: str = Query(..., description="Comma-separated chapter folders"),
):
    """Return per-chapter needs_review counts and first flagged page index without loading full details."""
    raw_list = [f.strip() for f in folders.split(",") if f.strip()]
    chapters_out: dict = {}
    total_flagged = 0

    for f in raw_list:
        try:
            d = resolve_capture_dir(f)
        except Exception:
            continue
        tr_p = d / "translated_bubbles.json"
        ocr_p = d / "ocr_bubbles.json"
        src_p = tr_p if tr_p.exists() else (ocr_p if ocr_p.exists() else None)
        flagged = 0
        manual_edits = 0
        first_idx = None
        if src_p is not None:
            try:
                pages = vault.read_json_locked(src_p, None)
            except Exception:
                pages = None
            if isinstance(pages, list):
                for p_idx, page in enumerate(pages):
                    if not isinstance(page, dict):
                        continue
                    for b in page.get("bubbles") or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("needs_review"):
                            flagged += 1
                            if first_idx is None:
                                first_idx = p_idx
                        if b.get("edited_by") == "user":
                            manual_edits += 1
        total_flagged += flagged
        chapters_out[d.name] = {
            "flagged": flagged,
            "first_flagged_page_idx": first_idx,
            "manual_edits": manual_edits,
        }

    return {
        "ok": True,
        "total_flagged": total_flagged,
        "chapters": chapters_out,
    }


@router.get("/api/series/export")
def export_series(
    folders: str = Query(..., description="Comma-separated chapter folders"),
    series: str = Query("manhwa", description="Series name for export filename"),
    format: str = Query("cbz", description="cbz | pdf | zip"),
    mode: str = Query("translated", description="translated | raw"),
    order: str = Query("asc", description="asc | desc"),
):
    """Export a manhwa series as .cbz, .pdf, or .zip (default ascending Ch 1 -> Ch N)."""
    fmt = format.lower().strip()
    md = mode.lower().strip()
    ord_dir = order.lower().strip()
    if fmt not in ("cbz", "pdf", "zip"):
        raise HTTPException(status_code=400, detail="format must be 'cbz', 'pdf', or 'zip'")
    if md not in ("translated", "raw"):
        raise HTTPException(status_code=400, detail="mode must be 'translated' or 'raw'")
    if ord_dir not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="order must be 'asc' or 'desc'")

    raw_list = [f.strip() for f in folders.split(",") if f.strip()]
    if not raw_list:
        raise HTTPException(status_code=400, detail="No folders provided")

    resolved: List[tuple[float, Path, dict]] = []
    for f in raw_list:
        try:
            d = resolve_capture_dir(f)
            meta = read_capture_json(d / "chapter_info.json", {}, raise_on_error=False) or {}
            num = parse_ch_num_simple(meta.get("chapter", ""), meta.get("title", ""), d.name)
            resolved.append((max(0.0, num), d, meta))
        except Exception:
            continue
    if not resolved:
        raise HTTPException(status_code=404, detail="No valid chapter folders found")

    resolved.sort(key=lambda x: (x[0], natural_sort_key(x[1].name)), reverse=(ord_dir == "desc"))
    return _build_export_response(
        resolved,
        export_format=fmt,
        mode=md,
        series_name=series,
        single_chapter=False,
    )


@router.get("/api/series/export-zip")
def export_series_zip(
    folders: str = Query(..., description="Comma-separated chapter folders"),
    series: str = Query("manhwa", description="Series name for zip filename"),
    mode: str = Query("translated", description="translated | raw"),
):
    """Export an entire manhwa series as a single ZIP ordered from largest chapter to smallest."""
    return export_series(folders=folders, series=series, format="zip", mode=mode, order="desc")


@router.get("/captures/{folder}/thumb")
def serve_capture_thumb(
    folder: str,
    request: Request,
    w: int = Query(360, description="Target thumbnail width in px (clamped 64..1200)"),
    subpath: str | None = Query(None, description="Optional relative image path inside chapter"),
):
    """Generate and serve a cached WebP thumbnail with ETag / 304 support."""
    width = max(64, min(1200, int(w)))
    target_dir = resolve_capture_dir(folder)

    if subpath:
        rel_clean = subpath.lstrip("/").replace("\\", "/")
        if ".." in Path(rel_clean).parts:
            raise HTTPException(status_code=400, detail="Invalid subpath")
    else:
        rel_clean = _pick_default_thumb_subpath(target_dir)
        if not rel_clean:
            raise HTTPException(status_code=404, detail="No image available for thumbnail")

    stat_info = vault.stat_vault_file(target_dir, rel_clean)
    if stat_info is None:
        raise HTTPException(status_code=404, detail="Capture file not found")

    src_mtime_ns, src_size = stat_info
    cache_key = hashlib.sha256(
        f"{target_dir.name}\0{rel_clean}\0{width}\0{src_mtime_ns}\0{src_size}".encode("utf-8")
    ).hexdigest()[:32]
    thumb_path = THUMBS_CACHE_DIR / f"{cache_key}.webp"

    if not thumb_path.exists():
        raw = vault.read_vault_file(target_dir, rel_clean)
        if raw is None:
            raise HTTPException(status_code=404, detail="Capture file not found")
        THUMBS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = THUMBS_CACHE_DIR / f"{cache_key}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
        try:
            with Image.open(io.BytesIO(raw)) as img:
                rgb = img.convert("RGB")
                if rgb.width > width:
                    ratio = width / float(rgb.width)
                    new_h = max(1, int(round(rgb.height * ratio)))
                    rgb = rgb.resize((width, new_h), Image.Resampling.LANCZOS)
                rgb.save(tmp_path, format="WEBP", quality=80, method=4)
            os.replace(tmp_path, thumb_path)
        except Exception as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise HTTPException(status_code=500, detail=f"Failed to generate thumbnail: {exc}")

    st = thumb_path.stat()
    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    headers = {"ETag": etag, "Cache-Control": CACHE_CONTROL_HEADER}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=thumb_path.read_bytes(), media_type="image/webp", headers=headers)


@router.get("/captures/{folder}/{subpath:path}")
def serve_capture_file(folder: str, subpath: str, request: Request):
    """Serve chapter images transparently from either disk or encrypted chapter_vault.sflow."""
    target_dir = resolve_capture_dir(folder)
    stat_info = vault.stat_vault_file(target_dir, subpath)
    if stat_info is None:
        raise HTTPException(status_code=404, detail="Capture file not found")
    etag = f'"{stat_info[0]:x}-{stat_info[1]:x}"'
    headers = {"ETag": etag, "Cache-Control": CACHE_CONTROL_HEADER}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    data = vault.read_vault_file(target_dir, subpath)
    if data is None:
        raise HTTPException(status_code=404, detail="Capture file not found")
    mime, _ = mimetypes.guess_type(subpath)
    return Response(content=data, media_type=mime or "application/octet-stream", headers=headers)
