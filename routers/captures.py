"""Captures, Vault, Import, Read Confirmation, Purge, and Series ZIP Export Router."""

import asyncio
import base64
import io
import json
import logging
import mimetypes
import os
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from typing import List
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response, StreamingResponse

import dataset_manager as dm
import gdrive_sync
import vault
from core.captures_cache import get_captures_list, invalidate_captures_cache
from core.config import CAPTURES_DIR, DEFAULT_UA, VALID_IMG_EXTS
from core.http_images import fetch_image_bytes_smart, infer_referer
from core.library_series import upsert_series_from_chapter_dir
from core.models import BubblesUpdateRequest, CapturePayload, ImportChapterRequest, ImportImageItem
from core.pipeline_runtime import (
    archive_jsons_and_purge_images,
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
    folder_lock,
    natural_sort_key,
    read_capture_json,
    record_chapter_link,
    record_discover_source,
    resolve_capture_dir,
    safe_segment,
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

    with folder_lock(folder):
        meta_path = target_dir / "chapter_info.json"
        meta = read_capture_json(meta_path, {}, raise_on_error=False) or {}
        meta.setdefault("title", payload.title)
        meta.setdefault("url", payload.url)
        meta.setdefault("lang", payload.lang.value)
        files = meta.setdefault("files", [])
        if filename not in [f.get("file") if isinstance(f, dict) else f for f in files]:
            files.append({
                "file": filename,
                "slice_index": payload.slice_index,
                "width": payload.width,
                "height": payload.height,
            })
        atomic_write_json(meta_path, meta)

    try:
        upsert_series_from_chapter_dir(target_dir, meta)
    except Exception as exc:
        logger.warning("Failed to upsert library series for %s: %s", folder, exc)
    invalidate_captures_cache(folder, CAPTURES_DIR)
    return {"ok": True, "saved": str(out_path), "bytes": len(img_bytes)}


def _prepare_import_sync(req: ImportChapterRequest, folder: str) -> Path:
    if req.url:
        record_discover_source(req.url)
        record_chapter_link(req.url, title=req.title, series=req.series, chapter=req.chapter, folder=folder)
    target_dir = CAPTURES_DIR / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def _finalize_import_sync(
    target_dir: Path,
    folder: str,
    req: ImportChapterRequest,
    saved_files: list,
) -> tuple[str | None, bool, bool]:
    meta_out = {
        "title": req.title,
        "url": req.url,
        "lang": req.lang,
        "series": req.series,
        "chapter": req.chapter,
        "files": saved_files,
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
    return cover_url_out, is_locked, gdrive_ok


@router.post("/api/chapters/import")
async def import_chapter(req: ImportChapterRequest):
    """Imports images from URL/HTML/Local into data/captures/<folder>/ so any source can run OCR/Translate/Typeset."""
    if not req.images:
        raise HTTPException(status_code=400, detail="No images provided")

    ts = time.strftime("%Y-%m-%d_%H-%M")
    folder = f"{safe_segment(req.title, 'chapter')}_{ts}_{uuid.uuid4().hex[:6]}"
    target_dir = await asyncio.to_thread(_prepare_import_sync, req, folder)

    def _unwrap_proxy_url(raw_u: str) -> tuple[str, str]:
        if not raw_u:
            return "", ""
        if "/proxy-img?" in raw_u:
            qs = parse_qs(urlparse(raw_u).query)
            real_u = (qs.get("url") or [""])[0]
            real_ref = (qs.get("referer") or [""])[0]
            return real_u, real_ref
        return raw_u, ""

    first_url, first_ref = _unwrap_proxy_url(req.images[0].url or "")
    eff_referer = first_ref or (infer_referer(first_url, req.url) if first_url else "")
    sem = asyncio.Semaphore(10)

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
            ref = item_ref or eff_referer or infer_referer(target_url, req.url)
            async with sem:
                fetched = await fetch_image_bytes_smart(client, target_url, referer=ref, min_bytes=200)
                if fetched:
                    img_bytes, _ct, ext = fetched
        if img_bytes:
            fname = f"{idx:03d}{ext}"
            await asyncio.to_thread((target_dir / fname).write_bytes, img_bytes)
            return {"file": fname, "slice_index": idx}
        return None

    async with httpx.AsyncClient(follow_redirects=True, timeout=25.0) as client:
        results = await asyncio.gather(*(_fetch_one(client, idx, item) for idx, item in enumerate(req.images, 1)))
        if req.cover_url:
            try:
                c_url, c_ref = _unwrap_proxy_url(req.cover_url)
                if c_url and c_url.startswith("http"):
                    fetched_cov = await fetch_image_bytes_smart(
                        client, c_url, referer=c_ref or eff_referer, min_bytes=500
                    )
                    if fetched_cov:
                        c_bytes, _ct, c_ext = fetched_cov
                        await asyncio.to_thread((target_dir / f"cover{c_ext}").write_bytes, c_bytes)
            except Exception:
                pass
    saved_files = [r for r in results if r is not None]

    if not saved_files:
        await asyncio.to_thread(shutil.rmtree, target_dir, True)
        raise HTTPException(status_code=502, detail="Failed to download/decode any images")

    cover_url_out, is_locked, gdrive_ok = await asyncio.to_thread(
        _finalize_import_sync, target_dir, folder, req, saved_files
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
        "url": req.url or "",
        "lang": req.lang.value,
        "image_count": len(saved_files),
        "raw_count": len(saved_files),
        "has_prepared": False,
        "has_ocr": False,
        "has_translation": False,
        "has_typeset": False,
        "is_locked": is_locked,
        "in_dataset": False,
        "cover_url": cover_url_out,
        "drive_status": "uploading" if gdrive_ok else "",
    }
    return {"ok": True, "folder": folder, "saved_count": len(saved_files), "capture": capture_summary}


def _build_capture_summary(d: Path) -> dict:
    all_files = vault.list_vault_files(d)
    imgs = sorted((Path(f).name for f in all_files if "/" not in f and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)
    prep_imgs = sorted((Path(f).name for f in all_files if f.startswith("prepared/") and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)
    has_typeset = any(f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS for f in all_files)
    storage_error = None
    try:
        meta = read_capture_json(d / "chapter_info.json", {}) or {}
    except StorageReadError as exc:
        meta = {}
        storage_error = str(exc)
    custom_cover = next((c for c in ("cover.webp", "cover.jpg", "cover.png") if c in all_files), None)
    if custom_cover:
        cover_url = f"/captures/{d.name}/{custom_cover}"
    elif prep_imgs:
        pick = prep_imgs[min(3, len(prep_imgs) - 1)] if len(prep_imgs) >= 4 else prep_imgs[len(prep_imgs) // 2]
        cover_url = f"/captures/{d.name}/prepared/{pick}"
    elif imgs:
        pick = imgs[min(3, len(imgs) - 1)] if len(imgs) >= 4 else imgs[len(imgs) // 2]
        cover_url = f"/captures/{d.name}/{pick}"
    else:
        cover_url = None
    return {
        "folder": d.name,
        "path": str(d),
        "title": meta.get("title", d.name),
        "series": meta.get("series", ""),
        "chapter": meta.get("chapter", ""),
        "url": meta.get("url", ""),
        "lang": meta.get("lang", "korean"),
        "image_count": len(prep_imgs) if prep_imgs else len(imgs),
        "raw_count": len(imgs),
        "has_prepared": bool(prep_imgs),
        "has_ocr": (d / "ocr_bubbles.json").exists(),
        "has_translation": (d / "translated_bubbles.json").exists(),
        "has_typeset": has_typeset,
        "is_locked": (d / vault.VAULT_FILENAME).exists(),
        "cover_url": cover_url,
        "drive_status": meta.get("drive_status", ""),
        "drive_file_id": meta.get("drive_file_id", ""),
        "drive_verify_reason": meta.get("drive_verify_reason", ""),
        "local_images_purged": bool(meta.get("local_images_purged")),
        "read_confirmed_at": meta.get("read_confirmed_at"),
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

    return {
        "ok": True,
        "folder": target_dir.name,
        "title": meta.get("title", target_dir.name),
        "url": meta.get("url", ""),
        "lang": meta.get("lang", "korean"),
        "using_prepared": use_prep,
        "is_locked": (target_dir / vault.VAULT_FILENAME).exists(),
        "images": images_out,
        "ocr_pages": ocr_pages,
        "translated_pages": translated_pages,
    }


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
                    or any(bubble.get(k) != prev_b.get(k) for k in ("text", "translation", "needs_review", "skip", "is_sfx"))
                ):
                    bubble["edited_by"] = "user"
        atomic_write_json(target_file, req.pages)
    invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
    return {"ok": True, "saved": str(target_file)}


@router.get("/api/series/export-zip")
def export_series_zip(
    folders: str = Query(..., description="Comma-separated chapter folders"),
    series: str = Query("manhwa", description="Series name for zip filename"),
    mode: str = Query("translated", description="translated | raw"),
):
    """Export an entire manhwa series as a single ZIP ordered from largest chapter to smallest."""
    raw_list = [f.strip() for f in folders.split(",") if f.strip()]
    if not raw_list:
        raise HTTPException(status_code=400, detail="No folders provided")

    resolved = []
    for f in raw_list:
        try:
            d = resolve_capture_dir(f)
            meta = read_capture_json(d / "chapter_info.json", {}) or {}
            num = parse_ch_num_simple(meta.get("chapter", ""), meta.get("title", ""), d.name)
            resolved.append((max(0.0, num), d))
        except Exception:
            continue
    resolved.sort(key=lambda x: x[0], reverse=True)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for ch_idx, (num, d) in enumerate(resolved, 1):
            all_files = vault.list_vault_files(d)
            tr_files = sorted((f for f in all_files if f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)
            prep_files = sorted((f for f in all_files if f.startswith("prepared/") and Path(f).suffix.lower() in VALID_IMG_EXTS), key=natural_sort_key)
            raw_files = sorted(
                (f for f in all_files
                 if "/" not in f and Path(f).suffix.lower() in VALID_IMG_EXTS and Path(f).stem.lower() != "cover"),
                key=natural_sort_key,
            )
            chosen = tr_files if (mode == "translated" and tr_files) else (prep_files or raw_files)
            ch_label = f"Ch_{int(num)}" if num == int(num) and num > 0 else f"Ch_{num}" if num > 0 else d.name[:30]
            prefix = f"{ch_idx:03d}_{safe_segment(ch_label, 'ch')}"
            for p_idx, rel in enumerate(chosen, 1):
                data = vault.read_vault_file(d, rel)
                if data:
                    ext = Path(rel).suffix or ".webp"
                    zf.writestr(f"{prefix}/{p_idx:03d}{ext}", data)

    buf.seek(0)
    fname = f"{safe_segment(series, 'manhwa')}_AR.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/captures/{folder}/{subpath:path}")
def serve_capture_file(folder: str, subpath: str):
    """Serve chapter images transparently from either disk or encrypted chapter_vault.sflow."""
    target_dir = resolve_capture_dir(folder)
    data = vault.read_vault_file(target_dir, subpath)
    if data is None:
        raise HTTPException(status_code=404, detail="Capture file not found")
    mime, _ = mimetypes.guess_type(subpath)
    return Response(content=data, media_type=mime or "application/octet-stream")
