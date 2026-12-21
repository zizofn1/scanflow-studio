"""OCR Dataset & Auto Multi-Manhwa Collector Router."""

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response

import dataset_manager as dm
import gdrive_sync
from core.categories import normalize_category
from core.config import AUTO_DATASET_DIR, CAPTURES_DIR, DEFAULT_UA, VALID_IMG_EXTS
from core.http_images import fetch_image_bytes_smart, infer_referer
from core.models import (
    AutoCollectChapterRequest,
    AutoSeriesCategoryUpdateRequest,
    DatasetCollectRequest,
    DatasetSampleUpdateRequest,
    OCRRequest,
    to_ocr_lang,
)
from core.pipeline_runtime import get_ocr_engine, ocr_lock, run_ocr_sync
from core.settings import load_settings
from core.storage import (
    StorageReadError,
    atomic_write_json,
    folder_lock,
    natural_sort_key,
    read_capture_json,
    resolve_capture_dir,
    safe_segment,
)

router = APIRouter()

_OFFLOAD_LOCK = threading.Lock()
_offload_running = False

_GENERIC_SERIES_SLUGS = frozenset({
    "list",
    "index",
    "webtoon",
    "comic",
    "manga",
    "manhwa",
    "series",
    "title",
    "chapters",
    "chapter",
    "detail",
    "episode",
})

_QUERY_ID_KEYS = (
    "titleId",
    "title_id",
    "title_no",
    "id",
    "comic_id",
    "manga_id",
    "series_id",
    "book_id",
)

_CHAPTER_QUERY_KEYS = frozenset({"no", "episode_no", "ch", "chapter", "page"})


def resolve_auto_collector_series_slug(series: str, url: str = "", title: str = "") -> str:
    """Return a collision-safe series folder slug, deriving a unique name from URL if series is generic."""
    cand = safe_segment((series or "").strip().lower().replace(" ", "_"), "")
    if cand and cand not in _GENERIC_SERIES_SLUGS:
        return cand

    raw_url = (url or "").strip()
    if raw_url:
        try:
            parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
            hostname = (parsed.hostname or "").lower()
            qs = parse_qs(parsed.query)
            parts = [p for p in parsed.path.split("/") if p]

            if "comic.naver.com" in hostname:
                tid = (qs.get("titleId") or qs.get("title_id") or [""])[0].strip()
                if tid:
                    return safe_segment(f"naver_{tid}", "naver")
            elif "mihumh.com" in hostname:
                for i, seg in enumerate(parts):
                    if seg.lower() == "comic" and i + 1 < len(parts):
                        cid = parts[i + 1].strip()
                        if cid:
                            return safe_segment(f"mihumh_{cid}", "mihumh")
            elif "webtoons.com" in hostname:
                if len(parts) >= 3:
                    wslug = safe_segment(parts[2].lower().replace("-", "_"), "")
                    if wslug and wslug not in _GENERIC_SERIES_SLUGS:
                        return wslug
                tno = (qs.get("title_no") or [""])[0].strip()
                if tno:
                    return safe_segment(f"webtoons_{tno}", "webtoons")

            if hostname:
                host_raw = hostname.removeprefix("www.").split(".")[0]
                host_prefix = re.sub(r"[^a-z0-9]", "", host_raw) or "site"
                for key in _QUERY_ID_KEYS:
                    val = (qs.get(key) or [""])[0].strip()
                    if val:
                        return safe_segment(f"{host_prefix}_{val}", host_prefix)
                kept_params = []
                for k in sorted(qs.keys()):
                    if k.lower() not in _CHAPTER_QUERY_KEYS:
                        kept_params.append(f"{k}={qs[k][0]}")
                hash_input = f"{hostname}{parsed.path}"
                if kept_params:
                    hash_input += f"?{'&'.join(kept_params)}"
                digest = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()[:8]
                return safe_segment(f"{host_prefix}_{digest}", host_prefix)
        except Exception:
            pass

    title_cand = safe_segment((title or "").strip().lower().replace(" ", "_"), "")
    if title_cand and title_cand not in _GENERIC_SERIES_SLUGS:
        return title_cand
    return "manga"


def _auto_collect_ocr_and_compress(
    work_dir: Path,
    zip_out: Path,
    req: AutoCollectChapterRequest,
    series_slug: str,
    ch_tag: str,
) -> dict:
    from concurrent.futures import ThreadPoolExecutor

    import cv2
    import smart_stitcher as ss
    from core.pipeline.ocr_stage import build_ocr_engine_pool, run_ocr_pages_parallel

    ocr_lang = to_ocr_lang(req.lang)
    eff_quality = max(40, min(95, req.webp_quality))
    eng = get_ocr_engine(ocr_lang, 2500, 200, 0.65)

    ocr_input_dir = work_dir
    if req.auto_stitch:
        prep_dir = work_dir / "prepared"
        det_fn = ss.make_rapidocr_text_det_fn(eng)
        manifest = ss.stitch_and_slice_chapter(
            str(work_dir),
            str(prep_dir),
            text_det_fn=det_fn,
            webp_quality=eff_quality,
        )
        if manifest.get("prepared_count", 0) > 0:
            ocr_input_dir = prep_dir

    files = sorted(
        (p for p in ocr_input_dir.iterdir() if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
    engines = build_ocr_engine_pool(
        ocr_lang,
        len(files),
        slice_height=2500,
        overlap=200,
        min_score=0.65,
        llm_active=None,
    )
    pages = run_ocr_pages_parallel(
        files,
        engines,
        slice_height=2500,
        overlap=200,
        min_score=0.65,
    )

    total_bubbles = sum(p.get("num_bubbles", 0) for p in pages)
    raw_series_slug = safe_segment((req.series or "").strip().lower().replace(" ", "_"), "")
    meta_series = req.series if (raw_series_slug and raw_series_slug not in _GENERIC_SERIES_SLUGS) else series_slug
    meta = {
        "title": req.title,
        "url": req.url,
        "series": meta_series,
        "chapter": req.chapter,
        "lang": ocr_lang,
        "category": req.category,
        "total_pages": len(pages),
        "total_bubbles": total_bubbles,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    already_encoded_webp = (ocr_input_dir != work_dir)

    def _load_or_encode_webp(f_path: Path) -> bytes | None:
        if already_encoded_webp and f_path.suffix.lower() == ".webp":
            return f_path.read_bytes()
        img = ss.load_image_safe(str(f_path))
        ok, buf = cv2.imencode(".webp", img, [cv2.IMWRITE_WEBP_QUALITY, eff_quality])
        return buf.tobytes() if ok else None

    enc_workers = 1 if already_encoded_webp else min(4, max(1, (os.cpu_count() or 2) // 3))
    if enc_workers > 1 and len(files) > 1:
        with ThreadPoolExecutor(max_workers=enc_workers) as ex:
            webp_payloads = list(ex.map(_load_or_encode_webp, files))
    else:
        webp_payloads = [_load_or_encode_webp(f) for f in files]

    zip_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = zip_out.with_name(f"{zip_out.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.zip.tmp")
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, (webp_bytes, p_data) in enumerate(zip(webp_payloads, pages), 1):
                webp_name = f"images/{idx:03d}.webp"
                p_data["image"] = webp_name
                if webp_bytes is not None:
                    zf.writestr(webp_name, webp_bytes)
            zf.writestr("ocr_bubbles.json", json.dumps(pages, ensure_ascii=False, indent=2))
            zf.writestr("chapter_info.json", json.dumps(meta, ensure_ascii=False, indent=2))

        for _attempt in range(6):
            try:
                os.replace(tmp_zip, zip_out)
                break
            except PermissionError:
                if _attempt == 5:
                    raise
                time.sleep(0.5)
    finally:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
    shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "ok": True,
        "skipped": False,
        "series": series_slug,
        "filename": zip_out.name,
        "category": req.category,
        "total_pages": len(pages),
        "total_bubbles": total_bubbles,
        "zip_bytes": zip_out.stat().st_size,
        "download_url": f"/api/auto-collector/download/{series_slug}/{zip_out.name}",
    }


def _inspect_existing_archive(zip_out: Path, series_slug: str, fallback_category: str = "") -> dict | None:
    if not zip_out.is_file():
        return None
    try:
        sz = zip_out.stat().st_size
    except OSError:
        return None
    if sz <= 0:
        return None
    meta: dict = {}
    try:
        with zipfile.ZipFile(zip_out, "r") as zf:
            if "chapter_info.json" in zf.namelist():
                meta = json.loads(zf.read("chapter_info.json").decode("utf-8"))
    except Exception:
        pass
    return {
        "ok": True,
        "skipped": True,
        "series": series_slug,
        "filename": zip_out.name,
        "category": meta.get("category", fallback_category),
        "total_pages": int(meta.get("total_pages", 0) or 0),
        "total_bubbles": int(meta.get("total_bubbles", 0) or 0),
        "zip_bytes": sz,
        "download_url": f"/api/auto-collector/download/{series_slug}/{zip_out.name}",
    }


@router.post("/api/auto-collector/process-chapter")
async def auto_collect_process_chapter(req: AutoCollectChapterRequest):
    effective_url = req.url or (req.images[0].url if req.images else "")
    series_slug = resolve_auto_collector_series_slug(req.series, effective_url, req.title)
    ch_clean = req.chapter.strip()
    ch_tag = f"ch{int(ch_clean):02d}" if ch_clean.isdigit() else safe_segment(ch_clean, "ch01")
    zip_out = AUTO_DATASET_DIR / series_slug / f"{ch_tag}.zip"

    if req.skip_existing:
        existing = await asyncio.to_thread(
            dm.auto_dataset_chapter_exists,
            AUTO_DATASET_DIR,
            series_slug,
            ch_tag,
            fallback_category=req.category,
        )
        if existing is not None:
            return existing

    if not req.images:
        raise HTTPException(status_code=400, detail="No images provided")

    work_dir = AUTO_DATASET_DIR / series_slug / f"_work_{ch_tag}_{uuid.uuid4().hex[:6]}"
    await asyncio.to_thread(work_dir.mkdir, parents=True, exist_ok=True)

    eff_referer = infer_referer(req.images[0].url, req.url) if req.images[0].url else ""
    sem = asyncio.Semaphore(8)

    async def _fetch_auto_item(client: httpx.AsyncClient, idx: int, item):
        img_bytes = None
        ext = ".png"
        if item.data_url and "," in item.data_url:
            hdr, b64 = item.data_url.split(",", 1)
            if "jpeg" in hdr or "jpg" in hdr:
                ext = ".jpg"
            elif "webp" in hdr:
                ext = ".webp"
            img_bytes = await asyncio.to_thread(base64.b64decode, b64)
        elif item.url:
            ref = eff_referer or infer_referer(item.url, req.url)
            async with sem:
                fetched = await fetch_image_bytes_smart(client, item.url, referer=ref, min_bytes=200)
                if fetched:
                    img_bytes, _ct, ext = fetched
        if img_bytes:
            await asyncio.to_thread((work_dir / f"{idx:03d}{ext}").write_bytes, img_bytes)
            return True
        return False

    saved_count = 0
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=25.0) as client:
            results = await asyncio.gather(
                *(_fetch_auto_item(client, idx, item) for idx, item in enumerate(req.images, 1))
            )
            saved_count = sum(1 for ok in results if ok)

        if saved_count == 0:
            await asyncio.to_thread(shutil.rmtree, work_dir, True)
            raise HTTPException(status_code=502, detail="Failed to download any images for chapter")

        async with ocr_lock:
            result = await asyncio.to_thread(
                _auto_collect_ocr_and_compress, work_dir, zip_out, req, series_slug, ch_tag
            )

        settings = await asyncio.to_thread(load_settings)
        auto_offload = (
            req.offload_to_drive
            if req.offload_to_drive is not None
            else bool(settings.get("auto_dataset_drive_offload", True))
        )
        if auto_offload:
            authorized = await asyncio.to_thread(gdrive_sync.is_authorized)
            if authorized:
                offload_res = await asyncio.to_thread(
                    dm.offload_single_archive_to_drive,
                    zip_out,
                    AUTO_DATASET_DIR,
                    delete_local=True,
                    delete_local_v1=False,
                )
                result["drive_status"] = offload_res.get("drive_status", "error")
                result["local_status"] = offload_res.get("local_status", "full")
                if offload_res.get("ok"):
                    result["drive_file_id"] = offload_res.get("drive_file_id", "")
                    result["reclaimed_bytes"] = int(offload_res.get("reclaimed_bytes") or 0)
                else:
                    result["drive_error"] = offload_res.get("error", "Upload failed")
            else:
                result["drive_status"] = "pending"
                result["local_status"] = "full"
        else:
            result["drive_status"] = "disabled"
            result["local_status"] = "full"
        return result
    except HTTPException:
        raise
    except Exception as e:
        await asyncio.to_thread(shutil.rmtree, work_dir, True)
        raise HTTPException(status_code=500, detail=f"Auto-collector error: {e}")


@router.get("/api/auto-collector/list")
def auto_collect_list():
    AUTO_DATASET_DIR.mkdir(parents=True, exist_ok=True)
    drive_entries = dm.load_auto_dataset_drive_index(auto_dataset_dir=AUTO_DATASET_DIR).get("entries", {})
    items = []
    seen_rel: set = set()
    total_bytes = 0
    drive_synced_count = 0
    offloaded_count = 0

    for s_dir in sorted(AUTO_DATASET_DIR.iterdir()):
        if not s_dir.is_dir() or s_dir.name == "v1":
            continue
        for zf_path in sorted(s_dir.glob("*.zip")):
            sz = zf_path.stat().st_size
            total_bytes += sz
            rel_posix = dm.normalize_auto_rel_path(f"{s_dir.name}/{zf_path.name}")
            seen_rel.add(rel_posix)
            d_entry = drive_entries.get(rel_posix)
            d_fid = str(d_entry.get("drive_file_id") or "").strip() if isinstance(d_entry, dict) else ""
            is_synced = bool(d_fid)
            if is_synced:
                drive_synced_count += 1
            meta = {}
            try:
                with zipfile.ZipFile(zf_path, "r") as zf:
                    if "chapter_info.json" in zf.namelist():
                        meta = json.loads(zf.read("chapter_info.json").decode("utf-8"))
            except Exception:
                pass
            items.append({
                "series": s_dir.name,
                "filename": zf_path.name,
                "title": meta.get("title", zf_path.stem),
                "chapter": meta.get("chapter", zf_path.stem),
                "lang": meta.get("lang", "?"),
                "category": normalize_category(meta.get("category"), strict=False),
                "total_pages": meta.get("total_pages", 0),
                "total_bubbles": meta.get("total_bubbles", 0),
                "size_mb": round(sz / (1024 * 1024), 2),
                "download_url": f"/api/auto-collector/download/{s_dir.name}/{zf_path.name}",
                "drive_synced": is_synced,
                "drive_file_id": d_fid,
                "local_status": "full",
            })

    # Include offloaded direct archives so Auto-Collector stays aware of them (0 MB local)
    for raw_rel, entry in sorted(drive_entries.items(), key=lambda kv: kv[0]):
        if not isinstance(entry, dict):
            continue
        norm_rel = dm.normalize_auto_rel_path(raw_rel)
        if not norm_rel or norm_rel in seen_rel:
            continue
        if bool(entry.get("is_v1")) or dm._is_under_v1(norm_rel):
            continue
        d_fid = str(entry.get("drive_file_id") or "").strip()
        if not d_fid:
            continue
        rel_p = Path(norm_rel)
        ser_name = rel_p.parent.name or str(entry.get("series") or "misc")
        fname = rel_p.name
        drive_synced_count += 1
        offloaded_count += 1
        items.append({
            "series": ser_name,
            "filename": fname,
            "title": entry.get("title", rel_p.stem),
            "chapter": entry.get("chapter", rel_p.stem),
            "lang": entry.get("lang", "?"),
            "category": normalize_category(entry.get("category"), strict=False),
            "total_pages": int(entry.get("total_pages", 0) or 0),
            "total_bubbles": int(entry.get("bubble_count", 0) or 0),
            "size_mb": round(int(entry.get("size_bytes", 0) or 0) / (1024 * 1024), 2),
            "download_url": f"/api/auto-collector/download/{ser_name}/{fname}",
            "drive_synced": True,
            "drive_file_id": d_fid,
            "local_status": str(entry.get("local_status") or "offloaded_deleted"),
        })

    return {
        "ok": True,
        "total_archives": len(items),
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "drive_synced_count": drive_synced_count,
        "offloaded_count": offloaded_count,
        "items": items,
    }


@router.get("/api/auto-collector/download/{series}/{filename}")
def auto_collect_download(series: str, filename: str):
    target = (AUTO_DATASET_DIR / safe_segment(series, "") / safe_segment(filename, "")).resolve()
    if AUTO_DATASET_DIR.resolve() not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Archive not found")
    return FileResponse(str(target), media_type="application/zip", filename=f"{series}_{filename}")


@router.delete("/api/auto-collector/{series}/{filename}")
def auto_collect_delete(series: str, filename: str):
    target = (AUTO_DATASET_DIR / safe_segment(series, "") / safe_segment(filename, "")).resolve()
    if AUTO_DATASET_DIR.resolve() not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Archive not found")
    target.unlink()
    return {"ok": True}


@router.get("/api/dataset/stats")
async def dataset_stats(
    limit: int = 120,
    script: str = "all",
    series: str = "all",
    chapter_folder: str = "all",
    category: str = "all",
):
    return await asyncio.to_thread(dm.get_dataset_summary, limit, script, series, chapter_folder, category)


@router.get("/api/dataset/category-progress")
async def dataset_category_progress():
    return await asyncio.to_thread(dm.get_category_progress, CAPTURES_DIR, AUTO_DATASET_DIR)


@router.get("/api/dataset/drive-status")
async def dataset_drive_status():
    status = await asyncio.to_thread(dm.get_auto_dataset_drive_status, AUTO_DATASET_DIR)
    settings = await asyncio.to_thread(load_settings)
    with _OFFLOAD_LOCK:
        running = _offload_running
    return {
        **status,
        "auto_offload_enabled": bool(settings.get("auto_dataset_drive_offload", True)),
        "running": running,
    }


@router.post("/api/dataset/offload-to-drive")
async def dataset_offload_to_drive(
    dry_run: bool = Query(default=True),
    include_v1: bool = Query(default=True),
    delete_local: bool = Query(default=False),
    delete_local_v1: bool = Query(default=False),
    limit: Optional[int] = Query(default=None, ge=1),
):
    global _offload_running
    if dry_run:
        res = await asyncio.to_thread(
            dm.offload_auto_dataset_batch,
            AUTO_DATASET_DIR,
            dry_run=True,
            include_v1=include_v1,
            delete_local=delete_local,
            delete_local_v1=delete_local_v1,
            limit=limit,
        )
        return res

    authorized = await asyncio.to_thread(gdrive_sync.is_authorized)
    if not authorized:
        raise HTTPException(
            status_code=400,
            detail="Google Drive non connecté — cliquez sur 'Connecter Drive' d'abord.",
        )

    with _OFFLOAD_LOCK:
        if _offload_running:
            raise HTTPException(status_code=409, detail="Un envoi vers Google Drive est déjà en cours.")
        _offload_running = True

    try:
        res = await asyncio.to_thread(
            dm.offload_auto_dataset_batch,
            AUTO_DATASET_DIR,
            dry_run=False,
            include_v1=include_v1,
            delete_local=delete_local,
            delete_local_v1=delete_local_v1,
            limit=limit,
        )
        status = await asyncio.to_thread(dm.get_auto_dataset_drive_status, AUTO_DATASET_DIR)
        return {**res, "status": status}
    finally:
        with _OFFLOAD_LOCK:
            _offload_running = False


@router.put("/api/dataset/auto-series/category")
async def dataset_update_auto_series_category(req: AutoSeriesCategoryUpdateRequest):
    if not req.dir_rels and not req.series_keys:
        raise HTTPException(status_code=400, detail="dir_rels or series_keys is required")
    try:
        return await asyncio.to_thread(
            dm.update_auto_series_category,
            AUTO_DATASET_DIR,
            CAPTURES_DIR,
            req.dir_rels,
            req.series_keys,
            req.category,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _write_collect_pages_sync(target_dir: Path, save_target: Path, pages: list) -> None:
    with folder_lock(target_dir.name):
        atomic_write_json(save_target, pages)


def _read_collect_pages_sync(target_dir: Path, path: Path):
    with folder_lock(target_dir.name):
        return read_capture_json(path, None)


@router.post("/api/dataset/collect")
async def dataset_collect(req: DatasetCollectRequest):
    target_dir = await asyncio.to_thread(resolve_capture_dir, req.folder)
    tr_path = target_dir / "translated_bubbles.json"
    ocr_path = target_dir / "ocr_bubbles.json"

    if req.pages is not None:
        save_target = tr_path if tr_path.exists() else ocr_path
        await asyncio.to_thread(_write_collect_pages_sync, target_dir, save_target, req.pages)
        pages = req.pages
    elif tr_path.exists():
        try:
            pages = await asyncio.to_thread(_read_collect_pages_sync, target_dir, tr_path)
        except StorageReadError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
    elif ocr_path.exists():
        try:
            pages = await asyncio.to_thread(_read_collect_pages_sync, target_dir, ocr_path)
        except StorageReadError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
    elif req.auto_ocr:
        async with ocr_lock:
            ocr_res = await asyncio.to_thread(
                run_ocr_sync,
                target_dir,
                OCRRequest(folder=req.folder, lang=req.lang, auto_stitch=req.auto_stitch),
            )
            pages = ocr_res["pages"]
    else:
        raise HTTPException(status_code=400, detail="Run OCR first on this chapter before collecting dataset samples.")

    return await asyncio.to_thread(
        dm.collect_from_chapter, target_dir, pages, req.page_idx, req.bubble_idx
    )


@router.post("/api/dataset/collect-all")
async def dataset_collect_all():
    return await asyncio.to_thread(dm.collect_all_chapters, CAPTURES_DIR)


@router.post("/api/dataset/sync-edits")
async def dataset_sync_manual_edits():
    return await asyncio.to_thread(dm.sync_manual_edits_to_dataset, CAPTURES_DIR)


@router.delete("/api/dataset/chapters/{folder}")
async def dataset_delete_chapter(folder: str):
    return await asyncio.to_thread(dm.delete_chapter_from_dataset, safe_segment(folder, ""))


@router.put("/api/dataset/samples/{sample_id}")
async def dataset_update_sample(sample_id: str, req: DatasetSampleUpdateRequest):
    effective_text = (req.text if req.text is not None else req.ground_truth)
    if effective_text is None or not effective_text.strip():
        raise HTTPException(status_code=400, detail="Sample text/ground_truth is required")
    try:
        return await asyncio.to_thread(
            dm.update_sample,
            sample_id,
            effective_text,
            req.translation,
            True if req.verified is None else req.verified,
        )
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete("/api/dataset/samples/{sample_id}")
async def dataset_delete_sample(sample_id: str):
    try:
        return await asyncio.to_thread(dm.delete_sample, sample_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/api/dataset/export")
async def dataset_export_zip(script: str = "all"):
    zip_bytes = await asyncio.to_thread(dm.build_dataset_zip_bytes, script)
    sc_tag = dm.normalize_script_filter(script)
    fname = f"scanflow_ocr_dataset_{sc_tag}_{time.strftime('%Y%m%d_%H%M')}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )
