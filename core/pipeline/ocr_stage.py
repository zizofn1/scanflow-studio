"""OCR engine pool, language detection, raw-image cleanup, and manual-edit merging."""

import gc
import logging
import os
import queue
import re
import shutil
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import vault
from core.captures_cache import invalidate_captures_cache
from core.config import VALID_IMG_EXTS
from core.models import LangEnum, OCRRequest, resolve_lang, to_ocr_lang
from core.storage import (
    StorageReadError,
    atomic_write_json,
    folder_lock,
    natural_sort_key,
    read_capture_json,
)

logger = logging.getLogger(__name__)

_ocr_engines: Dict[tuple, Any] = {}
_ocr_engine_init_lock = threading.Lock()


def get_loaded_ocr_count() -> int:
    """Return the number of currently loaded OCR engine instances."""
    with _ocr_engine_init_lock:
        return len(_ocr_engines)


def unload_ocr_engines() -> int:
    """Release cached RapidOCR/OpenVINO engine instances to reclaim RAM."""
    with _ocr_engine_init_lock:
        count = len(_ocr_engines)
        _ocr_engines.clear()
    ov_mod = sys.modules.get("ocr_engine")
    if ov_mod is not None and hasattr(ov_mod, "clear_openvino_caches"):
        try:
            ov_mod.clear_openvino_caches()
        except Exception as exc:
            logger.warning("clear_openvino_caches failed: %s", exc)
    gc.collect()
    return count


def prune_dead_ov_gpu_cache(models_dir: str = "models_ov") -> Dict[str, Any]:
    """Remove unused Intel GPU OpenCL kernel cache files (*.cl_cache) from ov_cache."""
    from ocr_engine import prune_dead_ov_gpu_cache as _prune

    return _prune(models_dir=models_dir)


def get_ocr_engine(
    ocr_lang: str,
    slice_height: int = 2500,
    overlap: int = 200,
    min_score: float = 0.65,
    slot_id: int = 0,
    num_threads: int = 0,
    *,
    device: Optional[str] = None,
    det_device: Optional[str] = None,
    rec_device: Optional[str] = None,
    num_streams: int = 0,
):
    from ocr_engine import OCRConfig, WebtoonOCREngine, resolve_ocr_runtime_plan

    if device is None and det_device is None and rec_device is None:
        plan = resolve_ocr_runtime_plan(total_images=0, llm_active=None)
        eff_det_dev = plan["det_device"]
        eff_rec_dev = plan["rec_device"]
        eff_threads = num_threads if num_threads > 0 else plan["num_threads"]
        eff_streams = num_streams if num_streams > 0 else plan["num_streams"]
    else:
        base_dev = (device or "CPU").upper()
        eff_det_dev = (det_device or base_dev).upper()
        eff_rec_dev = (rec_device or base_dev).upper()
        eff_threads = num_threads
        eff_streams = num_streams if num_streams > 0 else 1

    key = (ocr_lang, eff_det_dev, eff_rec_dev, "f16", slot_id, eff_threads, eff_streams)
    with _ocr_engine_init_lock:
        eng = _ocr_engines.get(key)
        if eng is None:
            eng = WebtoonOCREngine(OCRConfig(
                lang=ocr_lang,
                device=eff_rec_dev,
                det_device=eff_det_dev,
                rec_device=eff_rec_dev,
                precision="f16",
                slice_height=slice_height,
                overlap=overlap,
                min_score=min_score,
                num_threads=eff_threads,
                num_streams=eff_streams,
            ))
            _ocr_engines[key] = eng
    return eng


def build_ocr_engine_pool(
    ocr_lang: str,
    total_pages: int,
    *,
    slice_height: int = 2500,
    overlap: int = 200,
    min_score: float = 0.65,
    slot_id: int = 0,
    max_internal_workers: Optional[int] = None,
    llm_active: Optional[bool] = None,
) -> List[Any]:
    """Build hardware- and LLM-aware pool of WebtoonOCREngine slots sharing compiled OV models."""
    from ocr_engine import resolve_ocr_runtime_plan

    cap = 1 if (slot_id != 0 or max_internal_workers == 1 or total_pages <= 1) else max_internal_workers
    plan = resolve_ocr_runtime_plan(
        total_images=max(1, total_pages),
        llm_active=llm_active,
        max_workers_cap=cap,
    )
    workers = 1 if cap == 1 else plan["workers"]
    num_streams = 1 if workers <= 1 else plan["num_streams"]
    if workers <= 1:
        return [
            get_ocr_engine(
                ocr_lang,
                slice_height=slice_height,
                overlap=overlap,
                min_score=min_score,
                slot_id=slot_id,
                num_threads=plan["num_threads"],
                det_device=plan["det_device"],
                rec_device=plan["rec_device"],
                num_streams=1,
            )
        ]
    return [
        get_ocr_engine(
            ocr_lang,
            slice_height=slice_height,
            overlap=overlap,
            min_score=min_score,
            slot_id=s,
            num_threads=plan["num_threads"],
            det_device=plan["det_device"],
            rec_device=plan["rec_device"],
            num_streams=num_streams,
        )
        for s in range(workers)
    ]


def run_ocr_pages_parallel(
    files: List[Path],
    engines: List[Any],
    *,
    slice_height: int = 2500,
    overlap: int = 200,
    min_score: float = 0.65,
    progress_cb=None,
    cancel_event: Optional[threading.Event] = None,
) -> List[dict]:
    """Run OCR across `files` using `engines` pool, preserving deterministic page order."""
    def _cancelled() -> bool:
        return bool(cancel_event is not None and cancel_event.is_set())

    n_files = len(files)
    if n_files == 0:
        return []

    pages: List[Optional[dict]] = [None] * n_files
    if len(engines) > 1 and n_files > 1:
        eng_q: queue.Queue = queue.Queue()
        for e in engines:
            eng_q.put(e)

        def _ocr_one(path_str: str) -> dict:
            if _cancelled():
                raise RuntimeError("Job cancelled by user")
            eng_item = eng_q.get()
            try:
                if _cancelled():
                    raise RuntimeError("Job cancelled by user")
                return eng_item.process_image(
                    path_str,
                    None,
                    slice_height=slice_height,
                    overlap=overlap,
                    min_score=min_score,
                )
            finally:
                eng_q.put(eng_item)

        ex = ThreadPoolExecutor(max_workers=len(engines))
        fut_map: Dict[Future, int] = {}
        try:
            for idx, f in enumerate(files):
                if _cancelled():
                    break
                fut_map[ex.submit(_ocr_one, str(f))] = idx
            done_ocr = 0
            for fut in as_completed(fut_map):
                if _cancelled():
                    for pending in fut_map:
                        pending.cancel()
                    raise RuntimeError("Job cancelled by user")
                idx = fut_map[fut]
                pages[idx] = fut.result()
                done_ocr += 1
                if progress_cb:
                    progress_cb(done_ocr, n_files, "ocr")
            if _cancelled():
                raise RuntimeError("Job cancelled by user")
        finally:
            for pending in fut_map:
                pending.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
    else:
        for idx, f in enumerate(files):
            if _cancelled():
                raise RuntimeError("Job cancelled by user")
            if progress_cb:
                progress_cb(idx + 1, n_files, "ocr")
            pages[idx] = engines[0].process_image(
                str(f),
                debug_out_path=None,
                slice_height=slice_height,
                overlap=overlap,
                min_score=min_score,
            )

    return [p for p in pages if p is not None]


def auto_detect_chapter_lang(target_dir: Path, meta: dict, slot_id: int = 0) -> LangEnum:
    """Fast detection of canonical LangEnum from metadata, URL/title hints, or a single middle-page probe."""
    saved_lang = (meta.get("lang") or "").strip()
    if saved_lang:
        try:
            resolved_saved = resolve_lang(saved_lang, allow_auto=True)
            if resolved_saved is not LangEnum.AUTO:
                return resolved_saved
        except ValueError:
            pass
    hint = f"{meta.get('url', '')} {meta.get('title', '')} {target_dir.name}"
    if re.search(r"[\uAC00-\uD7AF]", hint) or re.search(r"webtoons\.com/ko/|naver\.com|kakaopage|ridibooks", hint, re.I):
        return LangEnum.KR
    if re.search(r"/zh(?:-hant|-hans)?/|webtoons\.com/zh|ac\.qq\.com|bilibili", hint, re.I):
        return LangEnum.ZH
    if re.search(r"[\u4E00-\u9FFF]", hint) and not re.search(r"[\uAC00-\uD7AF]", hint):
        return LangEnum.ZH
    if re.search(r"webtoons\.com/en/|mangadex\.org|comix\.li|vortexscans|asuracomic|flamecomics|reaperscans", hint, re.I):
        return LangEnum.EN

    all_imgs = sorted(
        (p for p in target_dir.iterdir()
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS and p.stem.lower() != "cover"),
        key=natural_sort_key,
    )
    if not all_imgs:
        prep_dir = target_dir / "prepared"
        if prep_dir.is_dir():
            all_imgs = sorted(
                (p for p in prep_dir.iterdir()
                 if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS and p.stem.lower() != "cover"),
                key=natural_sort_key,
            )
    if not all_imgs:
        raise ValueError(f"Cannot auto-detect language for empty chapter folder: {target_dir.name}")
    probe_img = all_imgs[min(len(all_imgs) // 2, len(all_imgs) - 1)]

    eng_kr = get_ocr_engine("korean", slot_id=slot_id)
    res_kr = eng_kr.process_image(str(probe_img))
    for b in res_kr.get("bubbles", []):
        txt = b.get("text", "")
        if any("\uac00" <= c <= "\ud7a3" for c in txt):
            return LangEnum.KR
    for b in res_kr.get("bubbles", []):
        txt = b.get("text", "")
        if any("\u4e00" <= c <= "\u9fff" for c in txt):
            return LangEnum.ZH
    ascii_letters = sum(
        1
        for b in res_kr.get("bubbles", [])
        for c in (b.get("text") or "")
        if c.isascii() and c.isalpha()
    )
    if ascii_letters >= 6:
        return LangEnum.EN
    return LangEnum.ZH


def _resolve_ocr_and_canonical_lang(
    req_lang: object,
    target_dir: Path,
    meta: dict,
    slot_id: int = 0,
) -> Tuple[LangEnum, str]:
    resolved = resolve_lang(req_lang, allow_auto=True)
    if resolved is LangEnum.AUTO:
        resolved = auto_detect_chapter_lang(target_dir, meta, slot_id=slot_id)
    elif resolved is LangEnum.KR:
        hint = f"{meta.get('url', '')} {meta.get('title', '')} {target_dir.name}"
        if (
            re.search(r"/zh(?:-hant|-hans)?/|webtoons\.com/zh|ac\.qq\.com|bilibili", hint, re.I)
            or (re.search(r"[\u4E00-\u9FFF]", hint) and not re.search(r"[\uAC00-\uD7AF]", hint))
        ):
            resolved = LangEnum.ZH
    return resolved, to_ocr_lang(resolved)


def cleanup_redundant_raw_images(target_dir: Path, require_ocr_verified: bool = True) -> int:
    """Remove redundant root raw images once prepared/ slices AND verified OCR results exist, and drop debug_ocr/."""
    prep_dir = target_dir / "prepared"
    removed = 0
    has_prepared = prep_dir.exists() and any(
        p.is_file() and p.suffix.lower() in VALID_IMG_EXTS for p in prep_dir.iterdir()
    )
    if has_prepared:
        ocr_verified = True
        if require_ocr_verified:
            ocr_path = target_dir / "ocr_bubbles.json"
            if not ocr_path.exists():
                logger.warning("Skipping raw image cleanup for %s: ocr_bubbles.json missing", target_dir.name)
                ocr_verified = False
            else:
                try:
                    ocr_data = read_capture_json(ocr_path, None, raise_on_error=True)
                    ocr_verified = (
                        isinstance(ocr_data, list)
                        and len(ocr_data) > 0
                        and all(isinstance(p, dict) and "image" in p and "bubbles" in p for p in ocr_data)
                    )
                    if not ocr_verified:
                        logger.warning(
                            "Skipping raw image cleanup for %s: ocr_bubbles.json failed structure check",
                            target_dir.name,
                        )
                except StorageReadError as exc:
                    logger.warning("Skipping raw image cleanup for %s: %s", target_dir.name, exc)
                    ocr_verified = False
        if ocr_verified:
            for p in target_dir.iterdir():
                if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS and p.stem.lower() != "cover":
                    try:
                        p.unlink()
                        removed += 1
                    except Exception:
                        pass
    dbg_dir = target_dir / "debug_ocr"
    if dbg_dir.exists():
        shutil.rmtree(dbg_dir, ignore_errors=True)
    return removed


def _bbox_iou(box_a: Any, box_b: Any) -> float:
    """Compute IoU between two [x1, y1, x2, y2] boxes, returning 0.0 if invalid."""
    if not (isinstance(box_a, (list, tuple)) and isinstance(box_b, (list, tuple)) and len(box_a) == 4 and len(box_b) == 4):
        return 0.0
    try:
        ax1, ay1, ax2, ay2 = (float(v) for v in box_a)
        bx1, by1, bx2, by2 = (float(v) for v in box_b)
    except (TypeError, ValueError):
        return 0.0
    inter_x1 = max(ax1, bx1)
    inter_y1 = max(ay1, by1)
    inter_x2 = min(ax2, bx2)
    inter_y2 = min(ay2, by2)
    if inter_x2 <= inter_x1 or inter_y2 <= inter_y1:
        return 0.0
    inter_area = (inter_x2 - inter_x1) * (inter_y2 - inter_y1)
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union_area = area_a + area_b - inter_area
    if union_area <= 0.0:
        return 0.0
    return inter_area / union_area


def _merge_manual_edits_into_page(new_page: dict, prev_page: Optional[dict]) -> int:
    """Preserve user-edited bubble fields from prev_page into new_page by bbox IoU (fallback: exact text)."""
    if not isinstance(new_page, dict) or not isinstance(prev_page, dict):
        return 0
    prev_manual = [
        b for b in (prev_page.get("bubbles") or [])
        if isinstance(b, dict) and b.get("edited_by") == "user"
    ]
    if not prev_manual:
        return 0
    used_prev: set[int] = set()
    preserved = 0
    for new_b in new_page.get("bubbles") or []:
        if not isinstance(new_b, dict):
            continue
        best_idx = -1
        best_iou = 0.0
        new_box = new_b.get("bubble_box")
        for idx, prev_b in enumerate(prev_manual):
            if idx in used_prev:
                continue
            iou = _bbox_iou(new_box, prev_b.get("bubble_box"))
            if iou >= 0.35 and iou > best_iou:
                best_iou = iou
                best_idx = idx
        if best_idx == -1:
            new_text = str(new_b.get("text") or "").strip()
            if new_text:
                for idx, prev_b in enumerate(prev_manual):
                    if idx in used_prev:
                        continue
                    if str(prev_b.get("text") or "").strip() == new_text:
                        best_idx = idx
                        break
        if best_idx != -1:
            used_prev.add(best_idx)
            prev_b = prev_manual[best_idx]
            new_b["edited_by"] = "user"
            if "translation" in prev_b:
                new_b["translation"] = prev_b["translation"]
            for field in ("needs_review", "skip", "is_sfx"):
                if field in prev_b:
                    new_b[field] = prev_b[field]
            preserved += 1
    return preserved


def _merge_manual_edits_into_pages(new_pages: List[dict], prev_pages: Optional[List[dict]]) -> int:
    """Match pages by index (fallback: filename stem) and preserve edited_by=='user' bubbles."""
    if not isinstance(new_pages, list) or not isinstance(prev_pages, list) or not prev_pages:
        return 0
    by_stem: Dict[str, dict] = {}
    for pp in prev_pages:
        if not isinstance(pp, dict):
            continue
        name = pp.get("filename") or pp.get("image") or ""
        if name:
            by_stem[Path(str(name)).stem] = pp
    total_preserved = 0
    same_len = len(new_pages) == len(prev_pages)
    for idx, np in enumerate(new_pages):
        if not isinstance(np, dict):
            continue
        prev_p = None
        if same_len and idx < len(prev_pages):
            prev_p = prev_pages[idx]
        else:
            name = np.get("filename") or np.get("image") or ""
            if name:
                prev_p = by_stem.get(Path(str(name)).stem)
            if prev_p is None and idx < len(prev_pages):
                prev_p = prev_pages[idx]
        total_preserved += _merge_manual_edits_into_page(np, prev_p)
    return total_preserved


def run_ocr_sync(
    target_dir: Path,
    req: OCRRequest,
    progress_cb=None,
    slot_id: int = 0,
    cancel_event: Optional[threading.Event] = None,
    max_internal_workers: Optional[int] = None,
) -> dict:
    import smart_stitcher as ss

    def _cancelled() -> bool:
        return bool(cancel_event is not None and cancel_event.is_set())

    if _cancelled():
        raise RuntimeError("Job cancelled by user")

    vault.unpack_chapter_vault(target_dir)
    meta_path = target_dir / "chapter_info.json"
    with folder_lock(target_dir):
        meta = read_capture_json(meta_path, {}) or {}

    resolved_lang, ocr_lang = _resolve_ocr_and_canonical_lang(req.lang, target_dir, meta, slot_id=slot_id)
    eng = get_ocr_engine(ocr_lang, req.slice_height, req.overlap, req.min_score, slot_id=slot_id)

    ocr_input_dir = target_dir
    stitch_manifest = None
    if req.auto_stitch:
        prep_dir = target_dir / "prepared"
        det_fn = ss.make_rapidocr_text_det_fn(eng)
        stitch_manifest = ss.stitch_and_slice_chapter(
            str(target_dir),
            str(prep_dir),
            text_det_fn=det_fn,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        if stitch_manifest.get("prepared_count", 0) > 0:
            ocr_input_dir = prep_dir

    if _cancelled():
        raise RuntimeError("Job cancelled by user")

    with folder_lock(target_dir):
        meta = read_capture_json(meta_path, {}) or {}
        meta["lang"] = resolved_lang.value
        meta["auto_stitch"] = bool(req.auto_stitch and stitch_manifest)
        if stitch_manifest:
            meta["stitch_manifest"] = stitch_manifest
        atomic_write_json(meta_path, meta)

    files = sorted(
        (p for p in ocr_input_dir.iterdir()
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS and p.stem.lower() != "cover"),
        key=natural_sort_key,
    )
    engines = build_ocr_engine_pool(
        ocr_lang,
        len(files),
        slice_height=req.slice_height,
        overlap=req.overlap,
        min_score=req.min_score,
        slot_id=slot_id,
        max_internal_workers=max_internal_workers,
        llm_active=None,
    )
    pages = run_ocr_pages_parallel(
        files,
        engines,
        slice_height=req.slice_height,
        overlap=req.overlap,
        min_score=req.min_score,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
    )

    if _cancelled():
        raise RuntimeError("Job cancelled by user")

    try:
        from core.settings import load_settings

        if load_settings().get("vlm_ocr_fallback", False):
            from core.vlm_ocr_fallback import is_vlm_ocr_available, refine_suspicious_bubbles_with_vlm

            if is_vlm_ocr_available():
                refine_suspicious_bubbles_with_vlm(pages, lang=resolved_lang.value)
    except Exception as exc:
        logger.warning("VLM OCR fallback skipped for %s: %s", target_dir.name, exc)

    with folder_lock(target_dir):
        if not req.overwrite_manual_edits:
            prev_pages = read_capture_json(target_dir / "translated_bubbles.json", None) or read_capture_json(target_dir / "ocr_bubbles.json", None)
            _merge_manual_edits_into_pages(pages, prev_pages)
        atomic_write_json(target_dir / "ocr_bubbles.json", pages)
    if ocr_input_dir != target_dir:
        cleanup_redundant_raw_images(target_dir)
    invalidate_captures_cache(target_dir.name)
    total_bubbles = sum(p.get("num_bubbles", 0) for p in pages)
    return {
        "ok": True,
        "folder": target_dir.name,
        "lang": resolved_lang.value,
        "auto_stitch": meta["auto_stitch"],
        "stitch_manifest": stitch_manifest,
        "pages": pages,
        "total_pages": len(pages),
        "total_bubbles": total_bubbles,
    }
