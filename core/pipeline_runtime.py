"""Shared OCR, Translation, Typesetting, Drive Sync, Purge & Background Job Runtime."""

import asyncio
import copy
import gc
import json
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed, wait as wait_futures
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

import gdrive_sync
import vault
from core.config import (
    ARCHIVED_JSON_DIR,
    CAPTURES_DIR,
    LLAMA_SERVER_URL,
    PURGE_AFTER_SECONDS,
    VALID_IMG_EXTS,
)
from core.models import (
    LangEnum,
    OCRRequest,
    PipelineJobRequest,
    TranslateRequest,
    resolve_lang,
    to_ocr_lang,
    to_translator_lang,
)
from core.settings import load_settings
from core.storage import (
    StorageReadError,
    atomic_write_json,
    folder_lock,
    natural_sort_key,
    read_capture_json,
)
from routers.glossaries import resolve_series_glossary

logger = logging.getLogger(__name__)

_ocr_engines: Dict[Tuple[str, str, str, int], Any] = {}
_ocr_engine_init_lock = threading.Lock()
ocr_lock = asyncio.Lock()
translate_lock = asyncio.Lock()
series_queue_lock = asyncio.Lock()

jobs: Dict[str, dict] = {}
JOBS_STATE_PATH = Path("data") / "jobs_state.json"
_jobs_lock = threading.RLock()
_jobs_persist_lock = threading.Lock()
_last_jobs_save_ts = 0.0
jobs_persistence_status: Dict[str, Any] = {
    "ok": True,
    "last_error": None,
    "last_failed_at": None,
    "last_saved_at": None,
}


def get_jobs_persistence_status() -> Dict[str, Any]:
    """Return a copy of the latest jobs_state.json persistence health status."""
    with _jobs_persist_lock:
        return dict(jobs_persistence_status)


def get_job_cancel_event(job: dict) -> threading.Event:
    """Get or create the unified threading.Event cancellation token for a job."""
    with _jobs_lock:
        ev = job.get("_cancel_event")
        if not isinstance(ev, threading.Event):
            ev = threading.Event()
            job["_cancel_event"] = ev
        if job.get("cancelled"):
            ev.set()
        return ev


def cancel_job_state(job: dict) -> None:
    """Mark a job cancelled under lock and signal its cancellation event immediately."""
    with _jobs_lock:
        job["cancelled"] = True
        job["paused"] = False
        ev = job.get("_cancel_event")
        if not isinstance(ev, threading.Event):
            ev = threading.Event()
            job["_cancel_event"] = ev
        ev.set()


def snapshot_job(job_id: str) -> Optional[dict]:
    """Return a deep-copied, JSON-safe snapshot of a job dict under lock."""
    with _jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            return None
        return copy.deepcopy({k: v for k, v in job.items() if not k.startswith("_")})


def serialize_job_snapshot(job_id: str) -> Tuple[Optional[str], Optional[str]]:
    """Serialize a clean snapshot of a job under lock for SSE streaming."""
    with _jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            return None, None
        clean = copy.deepcopy({k: v for k, v in job.items() if not k.startswith("_")})
        return json.dumps(clean, ensure_ascii=False), clean.get("status")


def snapshot_all_jobs() -> List[dict]:
    """Return deep-copied, JSON-safe snapshots of all jobs under lock."""
    with _jobs_lock:
        return [
            copy.deepcopy({k: v for k, v in j.items() if not k.startswith("_")})
            for j in jobs.values()
        ]


def save_jobs_state(force: bool = False) -> bool:
    """Persist all jobs to data/jobs_state.json so progress survives crashes/restarts."""
    global _last_jobs_save_ts
    now = time.time()
    if not force and (now - _last_jobs_save_ts) < 2.0:
        return bool(jobs_persistence_status.get("ok", True))
    with _jobs_persist_lock:
        _last_jobs_save_ts = now
        with _jobs_lock:
            snapshot = {}
            for jid, j in list(jobs.items())[-80:]:
                clean = copy.deepcopy({k: v for k, v in j.items() if not k.startswith("_")})
                clean.setdefault("category", "translation")
                clean.setdefault("updated_at", time.strftime("%Y-%m-%d %H:%M:%S"))
                snapshot[jid] = clean
        try:
            atomic_write_json(JOBS_STATE_PATH, snapshot)
            jobs_persistence_status["ok"] = True
            jobs_persistence_status["last_error"] = None
            jobs_persistence_status["last_saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            return True
        except Exception as exc:
            logger.exception("Failed to save jobs state to %s", JOBS_STATE_PATH)
            jobs_persistence_status["ok"] = False
            jobs_persistence_status["last_error"] = f"{type(exc).__name__}: {exc}"
            jobs_persistence_status["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            return False


def load_jobs_state() -> bool:
    """Load persisted jobs on startup and mark any interrupted running/queued jobs."""
    if not JOBS_STATE_PATH.exists():
        return True
    try:
        data = json.loads(JOBS_STATE_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.exception("Failed to load jobs state from %s", JOBS_STATE_PATH)
        with _jobs_persist_lock:
            jobs_persistence_status["ok"] = False
            jobs_persistence_status["last_error"] = f"{type(exc).__name__}: {exc}"
            jobs_persistence_status["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return False
    if not isinstance(data, dict):
        msg = f"Invalid jobs_state.json root type: expected dict, got {type(data).__name__}"
        logger.error(msg)
        with _jobs_persist_lock:
            jobs_persistence_status["ok"] = False
            jobs_persistence_status["last_error"] = msg
            jobs_persistence_status["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return False
    changed = False
    with _jobs_lock:
        for jid, j in data.items():
            if not isinstance(j, dict):
                continue
            if j.get("status") in ("running", "queued"):
                j["status"] = "interrupted"
                j["message"] = "Interrompu (coupure/redémarrage) — cliquez Resume pour reprendre"
                changed = True
            j["_alive"] = False
            j["_cancel_event"] = threading.Event()
            jobs[jid] = j
    if changed:
        save_jobs_state(force=True)
    return True


load_jobs_state()


def update_job_progress(
    job: dict,
    stage: str,
    cur: int,
    tot: int,
    message: str,
    stage_start_ts: float,
    pct_offset: int = 0,
    pct_span: int = 100,
) -> None:
    tot = max(1, tot)
    frac = min(1.0, max(0.0, cur / tot))
    elapsed = time.time() - stage_start_ts
    with _jobs_lock:
        job["stage"] = stage
        job["current"] = cur
        job["total"] = tot
        job["pct"] = min(100, max(0, int(round(pct_offset + frac * pct_span))))
        job["message"] = message
        job["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        job["elapsed_sec"] = round(elapsed, 1)
        if cur > 0 and cur < tot and elapsed > 0.3:
            job["eta_sec"] = max(1, int(round((elapsed / cur) * (tot - cur))))
        elif cur >= tot:
            job["eta_sec"] = 0
    save_jobs_state(force=False)


def get_ocr_engine(
    ocr_lang: str,
    slice_height: int = 2500,
    overlap: int = 200,
    min_score: float = 0.65,
    slot_id: int = 0,
    num_threads: int = 0,
):
    from ocr_engine import OCRConfig, WebtoonOCREngine

    key = (ocr_lang, "CPU", "f16", slot_id)
    with _ocr_engine_init_lock:
        eng = _ocr_engines.get(key)
        if eng is None:
            eng = WebtoonOCREngine(OCRConfig(
                lang=ocr_lang,
                device="CPU",
                precision="f16",
                slice_height=slice_height,
                overlap=overlap,
                min_score=min_score,
                num_threads=num_threads,
            ))
            _ocr_engines[key] = eng
        else:
            eng.cfg.slice_height = slice_height
            eng.cfg.overlap = overlap
            eng.cfg.min_score = min_score
    return eng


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
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS),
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
                if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS:
                    try:
                        p.unlink()
                        removed += 1
                    except Exception:
                        pass
    dbg_dir = target_dir / "debug_ocr"
    if dbg_dir.exists():
        shutil.rmtree(dbg_dir, ignore_errors=True)
    return removed


def parse_ch_num_simple(chapter_str: str, title_str: str, folder_name: str) -> float:
    for s in (str(chapter_str or ""), str(title_str or ""), str(folder_name or "")):
        m = re.search(r"(?:ch(?:apter)?|ep(?:isode)?|第)\s*\.?\s*(\d+(?:\.\d+)?)", s, re.I) or re.search(r"(\d+(?:\.\d+)?)", s)
        if m:
            try:
                return float(m.group(1))
            except Exception:
                pass
    return -1.0


def archive_jsons_and_purge_images(target_dir: Path, remove_from_library: bool = False) -> Dict[str, Any]:
    """Rule 1: Preserve all JSON training data while removing heavy local images & vault."""
    ARCHIVED_JSON_DIR.mkdir(parents=True, exist_ok=True)
    arch_dir = ARCHIVED_JSON_DIR / target_dir.name
    arch_dir.mkdir(parents=True, exist_ok=True)

    archived_jsons: List[str] = []
    for jf in ("chapter_info.json", "ocr_bubbles.json", "translated_bubbles.json"):
        src_p = target_dir / jf
        if src_p.exists():
            data = read_capture_json(src_p, None)
            if data is not None:
                vault.write_json_locked(arch_dir / jf, data)
                archived_jsons.append(jf)

    cover_bytes = None
    cover_name = None
    if not remove_from_library:
        for cname in ("cover.webp", "cover.jpg", "cover.png"):
            b = vault.read_vault_file(target_dir, cname)
            if b:
                cover_bytes = b
                cover_name = cname
                break

    vault_p = target_dir / vault.VAULT_FILENAME
    if vault_p.exists():
        try:
            vault_p.unlink()
        except Exception:
            pass
    for sub in ("prepared", "translated", "debug_ocr"):
        sub_p = target_dir / sub
        if sub_p.exists() and sub_p.is_dir():
            shutil.rmtree(sub_p, ignore_errors=True)
    for p in list(target_dir.iterdir()):
        if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS:
            if not remove_from_library and p.stem == "cover":
                continue
            try:
                p.unlink()
            except Exception:
                pass

    if remove_from_library:
        shutil.rmtree(target_dir, ignore_errors=True)
    else:
        if cover_bytes and cover_name and not (target_dir / cover_name).exists():
            try:
                (target_dir / cover_name).write_bytes(cover_bytes)
            except Exception:
                pass
        meta_path = target_dir / "chapter_info.json"
        meta = read_capture_json(meta_path, {}) or {}
        meta["local_images_purged"] = True
        meta["purged_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        atomic_write_json(meta_path, meta)

    return {"ok": True, "archived_jsons": archived_jsons, "removed_from_library": remove_from_library}


def verify_translated_chapter_for_drive(target_dir: Path) -> Tuple[bool, str]:
    """Fast verification (JSON + OpenVINO OCR sample on rendered translated images) to ensure genuine AR translation."""
    import translator as tr

    tr_pages = read_capture_json(target_dir / "translated_bubbles.json", None)
    if not isinstance(tr_pages, list) or len(tr_pages) == 0:
        return False, "translated_bubbles.json manquant ou vide"

    all_files = set(vault.list_vault_files(target_dir))
    tr_files = sorted(f for f in all_files if f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS)
    if len(tr_files) < len(tr_pages):
        return False, f"Pages traduites incomplètes ({len(tr_files)}/{len(tr_pages)})"

    total_translatable = 0
    bad_bubbles = 0
    pages_with_bubbles: List[int] = []
    for p_idx, page in enumerate(tr_pages):
        bubbles = page.get("bubbles") or []
        if bubbles:
            pages_with_bubbles.append(p_idx)
        for b in bubbles:
            src = (b.get("text") or "").strip()
            ar = (b.get("translation") or "").strip()
            if not src or tr.NON_TRANSLATABLE_RE.match(src):
                continue
            total_translatable += 1
            if not ar or tr.arabic_ratio(ar) < 0.45 or tr.has_foreign_leak(ar, src):
                bad_bubbles += 1

    if total_translatable > 0 and bad_bubbles > max(2, int(total_translatable * 0.12)):
        return False, f"Traduction incomplète dans JSON ({bad_bubbles}/{total_translatable} bulles non-AR)"

    if pages_with_bubbles and tr_files:
        sample_indices = sorted({
            pages_with_bubbles[0],
            pages_with_bubbles[len(pages_with_bubbles) // 2],
            pages_with_bubbles[-1],
        })
        meta = read_capture_json(target_dir / "chapter_info.json", {}) or {}
        raw_meta_lang = (meta.get("lang") or "").strip()
        ocr_lang = to_ocr_lang(raw_meta_lang) if raw_meta_lang else to_ocr_lang(LangEnum.ZH)
        eng = get_ocr_engine(ocr_lang, 2500, 200, 0.72, slot_id=0)

        for p_idx in sample_indices:
            if p_idx >= len(tr_files):
                continue
            rel = tr_files[p_idx]
            raw_bytes = vault.read_vault_file(target_dir, rel)
            if not raw_bytes:
                continue
            with tempfile.NamedTemporaryFile(suffix=Path(rel).suffix or ".webp", delete=False) as tf:
                tf.write(raw_bytes)
                tmp_img = tf.name
            try:
                res = eng.process_image(tmp_img, debug_out_path=None)
            finally:
                try:
                    os.unlink(tmp_img)
                except Exception:
                    pass
            foreign_hits = []
            for b in res.get("bubbles") or []:
                txt = (b.get("text") or "").strip()
                score = float(b.get("avg_score") or 0.0)
                if score < 0.78 or len(txt) < 3:
                    continue
                has_latin_word = bool(re.search(r"[A-Za-z]{4,}", txt))
                has_cjk_or_kr = bool(re.search(r"[\uAC00-\uD7AF]{2,}|[\u4E00-\u9FFF]{2,}", txt))
                if has_latin_word or has_cjk_or_kr:
                    foreign_hits.append(txt[:24])
            if len(foreign_hits) >= 2:
                return False, f"OCR check: texte non-AR détecté page {p_idx + 1} ({', '.join(foreign_hits[:3])})"

    return True, "AR vérifié (OCR ✓)"


def sync_chapter_to_drive_sync(
    target_dir: Path,
    expect_translated: bool = False,
    force: bool = False,
) -> Dict[str, Any]:
    """Upload or replace chapter_vault.sflow on Google Drive (with OCR verification for AR)."""
    meta_path = target_dir / "chapter_info.json"
    meta = read_capture_json(meta_path, {}) or {}

    if not gdrive_sync.is_authorized():
        return {"ok": False, "reason": "Google Drive non connecté", "drive_status": meta.get("drive_status", "")}

    vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    vault_path = target_dir / vault.VAULT_FILENAME
    if not vault_path.exists():
        return {"ok": False, "reason": "Aucun fichier d'images local (vault manquant)"}

    if expect_translated and not force:
        ok_ver, reason = verify_translated_chapter_for_drive(target_dir)
        if not ok_ver:
            meta["drive_status"] = "verify_failed"
            meta["drive_verify_reason"] = reason
            atomic_write_json(meta_path, meta)
            return {"ok": False, "verified": False, "reason": reason, "drive_status": "verify_failed"}
        verify_msg = reason
    else:
        verify_msg = "Forcé manuellement" if force else "Raw synchronisé"

    series_name = meta.get("series") or meta.get("title") or target_dir.name
    res = gdrive_sync.upload_or_replace_vault(
        vault_path=vault_path,
        series_name=series_name,
        chapter_folder_name=target_dir.name,
        existing_file_id=meta.get("drive_file_id"),
    )
    all_files = vault.list_vault_files(target_dir)
    has_ar = any(f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS for f in all_files)
    new_status = "synced_ar" if (expect_translated or has_ar) else "synced_raw"
    meta["drive_file_id"] = res["file_id"]
    meta["drive_status"] = new_status
    meta["drive_verify_reason"] = verify_msg
    meta["drive_synced_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    atomic_write_json(meta_path, meta)
    return {
        "ok": True,
        "verified": True,
        "replaced": res["replaced"],
        "file_id": res["file_id"],
        "drive_status": new_status,
        "reason": verify_msg,
    }


def _measure_chapter_storage(target_dir: Path) -> Dict[str, int]:
    """Measure disk usage breakdown for a single capture directory."""
    total_bytes = 0
    vault_bytes = 0
    json_bytes = 0
    images_bytes = 0

    for root, _dirs, files in os.walk(target_dir):
        root_path = Path(root)
        in_sub_purge = root_path != target_dir and root_path.relative_to(target_dir).parts[0] in (
            "prepared",
            "translated",
            "debug_ocr",
        )
        for fname in files:
            fpath = root_path / fname
            try:
                sz = fpath.stat().st_size
            except OSError:
                continue
            total_bytes += sz
            if root_path == target_dir:
                if fname == vault.VAULT_FILENAME:
                    vault_bytes += sz
                elif fpath.suffix.lower() == ".json":
                    json_bytes += sz
                elif fpath.suffix.lower() in VALID_IMG_EXTS and fpath.stem != "cover":
                    images_bytes += sz
            elif in_sub_purge:
                images_bytes += sz

    reclaimable_bytes = vault_bytes + images_bytes
    kept_bytes = max(0, total_bytes - reclaimable_bytes)
    return {
        "total_bytes": total_bytes,
        "vault_bytes": vault_bytes,
        "json_bytes": json_bytes,
        "images_bytes": images_bytes,
        "reclaimable_bytes": reclaimable_bytes,
        "kept_bytes": kept_bytes,
    }


def get_captures_disk_usage_sync(purge_after_days: Optional[int] = None) -> Dict[str, Any]:
    """Return disk usage stats for data/captures/ and eligible purge totals."""
    settings = load_settings()
    days = max(1, int(purge_after_days if purge_after_days is not None else settings.get("purge_after_days", 3)))
    threshold_sec = days * 86400
    now = time.time()

    total_bytes = 0
    vault_bytes = 0
    images_bytes = 0
    json_bytes = 0
    total_chapters = 0
    purged_chapters = 0
    active_chapters = 0
    eligible_count = 0
    eligible_reclaimable = 0

    if CAPTURES_DIR.exists():
        for d in CAPTURES_DIR.iterdir():
            if not d.is_dir():
                continue
            total_chapters += 1
            stats = _measure_chapter_storage(d)
            total_bytes += stats["total_bytes"]
            vault_bytes += stats["vault_bytes"]
            images_bytes += stats["images_bytes"]
            json_bytes += stats["json_bytes"]

            meta = read_capture_json(d / "chapter_info.json", {}) or {}
            if meta.get("local_images_purged"):
                purged_chapters += 1
                continue
            active_chapters += 1
            confirmed_ts = meta.get("read_confirmed_at")
            if isinstance(confirmed_ts, (int, float)) and confirmed_ts > 0 and (now - float(confirmed_ts)) >= threshold_sec:
                eligible_count += 1
                eligible_reclaimable += stats["reclaimable_bytes"]

    return {
        "captures_dir": str(CAPTURES_DIR),
        "purge_after_days": days,
        "auto_purge_enabled": bool(settings.get("auto_purge_enabled", False)),
        "total_bytes": total_bytes,
        "vault_bytes": vault_bytes,
        "images_bytes": images_bytes,
        "json_bytes": json_bytes,
        "total_chapters": total_chapters,
        "purged_chapters": purged_chapters,
        "active_chapters": active_chapters,
        "eligible_for_purge_count": eligible_count,
        "eligible_reclaimable_bytes": eligible_reclaimable,
    }


def preview_purge_local_images_sync(purge_after_days: Optional[int] = None) -> Dict[str, Any]:
    """Dry-run preview classifying chapters into to_purge vs to_keep before deleting local images."""
    settings = load_settings()
    days = max(1, int(purge_after_days if purge_after_days is not None else settings.get("purge_after_days", 3)))
    threshold_sec = days * 86400
    now = time.time()

    to_purge: List[Dict[str, Any]] = []
    to_keep: List[Dict[str, Any]] = []
    reclaimable_total = 0
    kept_total = 0
    total_bytes = 0

    if CAPTURES_DIR.exists():
        for d in CAPTURES_DIR.iterdir():
            if not d.is_dir():
                continue
            stats = _measure_chapter_storage(d)
            total_bytes += stats["total_bytes"]
            meta = read_capture_json(d / "chapter_info.json", {}) or {}
            title = str(meta.get("title") or d.name)
            series = str(meta.get("series") or "")
            chapter = str(meta.get("chapter") or "")

            if meta.get("local_images_purged"):
                kept_total += stats["total_bytes"]
                to_keep.append({
                    "folder": d.name,
                    "title": title,
                    "series": series,
                    "chapter": chapter,
                    "total_bytes": stats["total_bytes"],
                    "reason": "already_purged",
                    "days_remaining": None,
                })
                continue

            confirmed_ts = meta.get("read_confirmed_at")
            if not isinstance(confirmed_ts, (int, float)) or confirmed_ts <= 0:
                kept_total += stats["total_bytes"]
                to_keep.append({
                    "folder": d.name,
                    "title": title,
                    "series": series,
                    "chapter": chapter,
                    "total_bytes": stats["total_bytes"],
                    "reason": "not_confirmed_read",
                    "days_remaining": None,
                })
                continue

            elapsed_sec = now - float(confirmed_ts)
            if elapsed_sec >= threshold_sec:
                reclaimable_total += stats["reclaimable_bytes"]
                kept_total += stats["kept_bytes"]
                to_purge.append({
                    "folder": d.name,
                    "title": title,
                    "series": series,
                    "chapter": chapter,
                    "read_confirmed_at": float(confirmed_ts),
                    "age_days": round(elapsed_sec / 86400.0, 1),
                    "reclaimable_bytes": stats["reclaimable_bytes"],
                    "kept_bytes": stats["kept_bytes"],
                    "drive_synced": bool(meta.get("drive_file_id")),
                })
            else:
                kept_total += stats["total_bytes"]
                remaining_days = max(0.0, (threshold_sec - elapsed_sec) / 86400.0)
                to_keep.append({
                    "folder": d.name,
                    "title": title,
                    "series": series,
                    "chapter": chapter,
                    "total_bytes": stats["total_bytes"],
                    "reason": "within_retention_window",
                    "days_remaining": round(remaining_days, 1),
                })

    to_purge.sort(key=lambda x: x["reclaimable_bytes"], reverse=True)
    to_keep.sort(key=lambda x: x["total_bytes"], reverse=True)

    return {
        "purge_after_days": days,
        "auto_purge_enabled": bool(settings.get("auto_purge_enabled", False)),
        "to_purge_count": len(to_purge),
        "to_keep_count": len(to_keep),
        "reclaimable_bytes": reclaimable_total,
        "kept_bytes": kept_total,
        "total_bytes": total_bytes,
        "to_purge": to_purge,
        "to_keep": to_keep,
    }


def purge_expired_local_images_sync(
    force: bool = False,
    purge_after_days: Optional[int] = None,
) -> Dict[str, Any]:
    """Purge local images for chapters confirmed read >= configured days ago (keeping JSONs & covers)."""
    settings = load_settings()
    if not force and not settings.get("auto_purge_enabled", False):
        return {
            "ok": True,
            "skipped": True,
            "reason": "auto_purge_disabled",
            "purged": [],
            "count": 0,
            "freed_bytes": 0,
        }
    days = max(1, int(purge_after_days if purge_after_days is not None else settings.get("purge_after_days", 3)))
    threshold_sec = days * 86400
    if not CAPTURES_DIR.exists():
        return {"ok": True, "skipped": False, "purged": [], "count": 0, "freed_bytes": 0, "purge_after_days": days}
    now = time.time()
    purged: List[str] = []
    freed_bytes = 0
    for d in CAPTURES_DIR.iterdir():
        if not d.is_dir():
            continue
        meta = read_capture_json(d / "chapter_info.json", {}) or {}
        if meta.get("local_images_purged"):
            continue
        confirmed_ts = meta.get("read_confirmed_at")
        if not isinstance(confirmed_ts, (int, float)) or confirmed_ts <= 0:
            continue
        if (now - float(confirmed_ts)) < threshold_sec:
            continue
        stats = _measure_chapter_storage(d)
        if gdrive_sync.is_authorized() and not meta.get("drive_file_id"):
            try:
                sync_chapter_to_drive_sync(d, expect_translated=False, force=True)
            except Exception:
                pass
        archive_jsons_and_purge_images(d, remove_from_library=False)
        freed_bytes += stats["reclaimable_bytes"]
        purged.append(d.name)
    return {
        "ok": True,
        "skipped": False,
        "purged": purged,
        "count": len(purged),
        "freed_bytes": freed_bytes,
        "purge_after_days": days,
    }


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
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
    ocr_workers = 2 if len(files) >= 3 else 1
    per_slot_threads = max(2, (os.cpu_count() or 8) // 3) if ocr_workers > 1 else 0
    engines = [
        get_ocr_engine(ocr_lang, req.slice_height, req.overlap, req.min_score, slot_id=s, num_threads=per_slot_threads)
        for s in range(ocr_workers)
    ]
    pages: List[Optional[dict]] = [None] * len(files)
    if ocr_workers > 1:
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
                return eng_item.process_image(path_str, None)
            finally:
                eng_q.put(eng_item)

        ex = ThreadPoolExecutor(max_workers=ocr_workers)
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
                    progress_cb(done_ocr, len(files), "ocr")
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
                progress_cb(idx + 1, len(files), "ocr")
            pages[idx] = engines[0].process_image(str(f), debug_out_path=None)

    if _cancelled():
        raise RuntimeError("Job cancelled by user")

    with folder_lock(target_dir):
        if not req.overwrite_manual_edits:
            prev_pages = read_capture_json(target_dir / "translated_bubbles.json", None) or read_capture_json(target_dir / "ocr_bubbles.json", None)
            _merge_manual_edits_into_pages(pages, prev_pages)
        atomic_write_json(target_dir / "ocr_bubbles.json", pages)
    if ocr_input_dir != target_dir:
        cleanup_redundant_raw_images(target_dir)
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


def run_translate_sync(
    target_dir: Path,
    req: TranslateRequest,
    progress_cb=None,
    cancel_check=None,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    import translator as tr

    def _cancelled() -> bool:
        return bool(
            (cancel_event is not None and cancel_event.is_set())
            or (cancel_check is not None and cancel_check())
        )

    if _cancelled():
        raise RuntimeError("Job cancelled by user")

    ocr_path = target_dir / "ocr_bubbles.json"
    if not ocr_path.exists():
        raise FileNotFoundError("ocr_bubbles.json missing — run OCR first.")

    pages = read_capture_json(ocr_path, [])
    resolved = resolve_lang(req.lang, allow_auto=True)
    if resolved is LangEnum.AUTO:
        meta = read_capture_json(target_dir / "chapter_info.json", {}) or {}
        meta_lang = (meta.get("lang") or "").strip()
        if meta_lang:
            resolved = resolve_lang(meta_lang, allow_auto=True)
        if resolved is LangEnum.AUTO:
            script_counts: Dict[LangEnum, int] = {}
            for page in pages:
                for b in page.get("bubbles", []):
                    s = (b.get("script") or "").strip()
                    if s:
                        try:
                            sl = resolve_lang(s, allow_auto=False)
                            script_counts[sl] = script_counts.get(sl, 0) + 1
                        except ValueError:
                            pass
            if script_counts:
                resolved = max(script_counts.items(), key=lambda kv: kv[1])[0]
            else:
                raise ValueError(
                    f"Cannot resolve 'auto' translation language for {target_dir.name}: "
                    "no valid language in chapter_info.json or OCR bubble scripts"
                )
    tr_lang = to_translator_lang(resolved)
    glossary = resolve_series_glossary(req.series, req.glossary_path)
    out_json = target_dir / "translated_bubbles.json"
    if not req.overwrite_manual_edits:
        existing_tr = read_capture_json(out_json, None)
        if isinstance(existing_tr, list):
            _merge_manual_edits_into_pages(pages, existing_tr)

    pool = tr.ThreadLocalHTTPPool(req.server)
    tm_cache_path = "tm_cache.json"
    tm_cache = tr.load_json_dict(tm_cache_path)
    tm_lock = threading.Lock()

    tasks = []
    flat_texts: List[str] = []
    for p_idx, page in enumerate(pages):
        for b_idx, bubble in enumerate(page.get("bubbles", [])):
            txt = (bubble.get("text") or "").strip()
            raw_script = (bubble.get("script") or "").strip()
            b_lang = to_translator_lang(raw_script) if raw_script else tr_lang
            prev_ctx = flat_texts[max(0, len(flat_texts) - req.ctx_window):] if req.ctx_window > 0 else []
            if not req.overwrite_manual_edits and bubble.get("edited_by") == "user":
                flat_texts.append(txt)
                continue
            tasks.append((len(flat_texts), p_idx, b_idx, txt, prev_ctx, b_lang))
            flat_texts.append(txt)

    if tasks:
        results: List[Optional[dict]] = [None] * len(tasks)
        unique_groups: Dict[tuple, List[int]] = {}
        unique_reps: Dict[tuple, tuple] = {}
        for task_idx, (_g_idx, _p, _b, txt, prev_ctx, b_lang) in enumerate(tasks):
            eff_ctx = tuple(prev_ctx) if (req.ctx_window > 0 and len(txt.strip()) > 10) else ()
            key = (b_lang, txt.strip(), eff_ctx)
            if key not in unique_groups:
                unique_groups[key] = [task_idx]
                unique_reps[key] = (task_idx, txt, list(eff_ctx), b_lang)
            else:
                unique_groups[key].append(task_idx)

        with ThreadPoolExecutor(max_workers=min(req.workers, max(1, len(unique_reps)))) as ex:
            fut_map = {
                ex.submit(
                    tr.translate_one_instrumented,
                    pool, rep[0], rep[1], rep[2], rep[3], bool(rep[2]), 120, glossary, tm_cache, tm_lock,
                ): key
                for key, rep in unique_reps.items()
            }
            done = 0
            for fut in as_completed(fut_map):
                if cancel_check and cancel_check():
                    raise RuntimeError("Job cancelled by user")
                key = fut_map[fut]
                base_res = fut.result()
                for idx_copy in unique_groups[key]:
                    r_copy = dict(base_res)
                    r_copy["id"] = idx_copy
                    results[idx_copy] = r_copy
                    done += 1
                if progress_cb:
                    progress_cb(done, len(tasks))

        if req.ctx_window > 0 and len(results) > 1:
            bleed_indices = []
            for i in range(1, len(results)):
                cur = results[i]
                if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                    continue
                for j in range(max(0, i - req.ctx_window), i):
                    prev = results[j]
                    if prev and tr.has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"]):
                        bleed_indices.append(i)
                        break
            if bleed_indices:
                with ThreadPoolExecutor(max_workers=min(req.workers, len(bleed_indices))) as ex:
                    fix_map = {
                        ex.submit(
                            tr.translate_one_instrumented,
                            pool, i, results[i]["src"], [], tasks[i][5], False, 120, glossary, None, None,
                        ): i
                        for i in bleed_indices
                    }
                    for fut in as_completed(fix_map):
                        i = fix_map[fut]
                        fixed = fut.result()
                        results[i] = fixed
                        if fixed["ar"].strip() and not fixed["needs_review"]:
                            with tm_lock:
                                tm_cache[tr.tm_key(tasks[i][5], fixed["src"])] = fixed["ar"]

        for task_idx, (_g_idx, p_idx, b_idx, _, _, _) in enumerate(tasks):
            res = results[task_idx]
            bubble = pages[p_idx]["bubbles"][b_idx]
            bubble["translation"] = res["ar"] if res else ""
            bubble["needs_review"] = bool(res.get("needs_review")) if res else True
            if req.overwrite_manual_edits:
                bubble.pop("edited_by", None)

    atomic_write_json(out_json, pages)
    tr.save_json_dict(tm_cache_path, tm_cache)
    vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    return {
        "ok": True,
        "folder": target_dir.name,
        "pages": pages,
        "total_bubbles": sum(p.get("num_bubbles", 0) for p in pages),
    }


def run_typeset_sync(
    target_dir: Path,
    page_idx: Optional[int] = None,
    progress_cb=None,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    from typesetter import find_arabic_font, render_translated_image

    tr_path = target_dir / "translated_bubbles.json"
    if not tr_path.exists():
        raise FileNotFoundError("translated_bubbles.json missing — run Translate first.")

    pages = read_capture_json(tr_path, [])
    font_path = find_arabic_font()
    out_dir = target_dir / "translated"
    out_dir.mkdir(parents=True, exist_ok=True)

    indices = [page_idx] if page_idx is not None else list(range(len(pages)))
    rendered = []
    for step_i, idx in enumerate(indices):
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Job cancelled by user")
        if idx < 0 or idx >= len(pages):
            raise HTTPException(status_code=404, detail=f"Page index out of range: {idx}")
        page = pages[idx]
        img_path = page["image"]
        if not os.path.exists(img_path):
            try:
                rel = Path(img_path).resolve().relative_to(target_dir.resolve()).as_posix()
            except Exception:
                rel = f"prepared/{Path(img_path).name}" if (target_dir / "prepared").exists() or "prepared" in str(img_path) else Path(img_path).name
            raw_bytes = vault.read_vault_file(target_dir, rel)
            if raw_bytes is None:
                raw_bytes = vault.read_vault_file(target_dir, Path(img_path).name)
            if raw_bytes is None:
                raise FileNotFoundError(f"Source image not found: {img_path}")
            restore_p = Path(img_path)
            restore_p.parent.mkdir(parents=True, exist_ok=True)
            restore_p.write_bytes(raw_bytes)
        out_name = f"{Path(img_path).stem}_ar.webp"
        out_file = out_dir / out_name
        dt = render_translated_image(page, str(out_file), font_path)
        rendered.append({
            "page_idx": idx,
            "file": out_name,
            "url": f"/captures/{target_dir.name}/translated/{out_name}",
            "time_sec": dt,
        })
        if progress_cb:
            progress_cb(step_i + 1, len(indices))

    vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    if page_idx is None and gdrive_sync.is_authorized():
        try:
            sync_chapter_to_drive_sync(target_dir, expect_translated=True, force=False)
        except Exception:
            pass
    return {"ok": True, "folder": target_dir.name, "rendered": rendered, "font": font_path}


def run_streaming_pipeline_sync(
    target_dir: Path,
    req: PipelineJobRequest,
    job: dict,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Turbo Overlapped Pipeline: 2-slot OpenVINO OCR overlapped with Vulkan LLM & live typesetting."""
    import smart_stitcher as ss
    import translator as tr
    from typesetter import find_arabic_font, render_translated_image

    ev = cancel_event if cancel_event is not None else get_job_cancel_event(job)

    def _cancelled() -> bool:
        return ev.is_set() or bool(job.get("cancelled"))

    if _cancelled():
        return {"ok": False, "cancelled": True, "total_pages": 0, "total_bubbles": 0}

    vault.unpack_chapter_vault(target_dir)
    meta_path = target_dir / "chapter_info.json"
    with folder_lock(target_dir):
        meta = read_capture_json(meta_path, {}) or {}

    resolved_lang, ocr_lang = _resolve_ocr_and_canonical_lang(req.lang, target_dir, meta, slot_id=0)

    per_slot_threads = max(2, (os.cpu_count() or 8) // 3)
    eng0 = get_ocr_engine(ocr_lang, 2500, 200, 0.65, slot_id=0, num_threads=per_slot_threads)

    ocr_input_dir = target_dir
    stitch_manifest = None
    pct_offset = 0
    prep_dir = target_dir / "prepared"
    existing_prep = sorted(
        (p for p in prep_dir.iterdir()
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    ) if prep_dir.exists() else []

    if req.resume and existing_prep:
        ocr_input_dir = prep_dir
        pct_offset = 6
    elif req.auto_stitch:
        stitch_t0 = time.time()
        det_fn = ss.make_rapidocr_text_det_fn(eng0)

        def _stitch_cb(cur, tot, phase="stitch"):
            update_job_progress(job, "stitch", cur, tot, f"Smart Stitch {cur}/{tot}", stitch_t0, 0, 6)

        stitch_manifest = ss.stitch_and_slice_chapter(
            str(target_dir),
            str(prep_dir),
            text_det_fn=det_fn,
            progress_cb=_stitch_cb,
            cancel_event=ev,
        )
        if stitch_manifest.get("prepared_count", 0) > 0:
            ocr_input_dir = prep_dir
        pct_offset = 6

    with folder_lock(target_dir):
        meta = read_capture_json(meta_path, {}) or {}
        meta["lang"] = resolved_lang.value
        meta["auto_stitch"] = bool(req.auto_stitch and stitch_manifest)
        if stitch_manifest:
            meta["stitch_manifest"] = stitch_manifest
        atomic_write_json(meta_path, meta)

    files = sorted(
        (p for p in ocr_input_dir.iterdir()
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
    total_pages = len(files)
    if total_pages == 0:
        return {"ok": True, "total_pages": 0, "total_bubbles": 0}

    out_dir = target_dir / "translated"
    out_dir.mkdir(parents=True, exist_ok=True)
    font_path = find_arabic_font()

    tr_lang = to_translator_lang(resolved_lang)
    glossary = resolve_series_glossary(req.series, None)
    pool = tr.ThreadLocalHTTPPool(LLAMA_SERVER_URL)
    srv_info = tr.fetch_server_info(pool)
    total_slots = max(1, int(srv_info.get("total_slots") or 6))
    eff_llm_workers = max(1, min(int(req.workers or total_slots), total_slots))
    tm_cache_path = "tm_cache.json"
    tm_cache = tr.load_json_dict(tm_cache_path)
    tm_lock = threading.Lock()

    existing_ocr = read_capture_json(target_dir / "ocr_bubbles.json", None) if req.resume else None
    has_resumed_ocr = bool(req.resume and isinstance(existing_ocr, list) and len(existing_ocr) == total_pages)
    existing_tr = read_capture_json(target_dir / "translated_bubbles.json", None)
    prev_manual_pages = (
        existing_tr
        if isinstance(existing_tr, list)
        else read_capture_json(target_dir / "ocr_bubbles.json", None)
    )

    stream_t0 = time.time()
    pct_span = 100 - pct_offset

    ocr_pages_snapshot: List[Optional[dict]] = [None] * total_pages
    ocr_saved_to_disk = has_resumed_ocr
    translated_pages: List[dict] = []
    flat_texts: List[str] = []
    flat_results: List[dict] = []

    enqueued_pages: Dict[int, tuple] = {}
    dedup_futs: Dict[tuple, Future] = {}
    next_enq_idx = 0

    ocr_engines = [eng0]
    if not has_resumed_ocr and total_pages >= 2:
        ocr_engines.append(get_ocr_engine(ocr_lang, 2500, 200, 0.65, slot_id=1, num_threads=per_slot_threads))

    ocr_ex = ThreadPoolExecutor(max_workers=len(ocr_engines)) if not has_resumed_ocr else None
    llm_ex = ThreadPoolExecutor(max_workers=eff_llm_workers)

    try:
        ocr_futs: List[Optional[Future]] = [None] * total_pages
        if not has_resumed_ocr and ocr_ex is not None:
            ocr_q: queue.Queue = queue.Queue()
            for e in ocr_engines:
                ocr_q.put(e)

            def _ocr_worker(path_str: str) -> dict:
                if _cancelled():
                    raise RuntimeError("Job cancelled by user")
                eng_item = ocr_q.get()
                try:
                    if _cancelled():
                        raise RuntimeError("Job cancelled by user")
                    return eng_item.process_image(path_str, None)
                finally:
                    ocr_q.put(eng_item)

            for i, f_path in enumerate(files):
                if _cancelled():
                    break
                ocr_futs[i] = ocr_ex.submit(_ocr_worker, str(f_path))

        def _llm_worker(g_idx: int, txt: str, eff_ctx: list, b_lang: str, use_ctx: bool):
            if _cancelled():
                raise RuntimeError("Job cancelled by user")
            return tr.translate_one_instrumented(
                pool, g_idx, txt, eff_ctx, b_lang, use_ctx, 120, glossary, tm_cache, tm_lock,
            )

        def _enqueue_page_for_llm(p_idx: int, page_ocr_raw: dict) -> None:
            nonlocal ocr_saved_to_disk
            if _cancelled():
                return
            f_path = files[p_idx]
            page_ocr = json.loads(json.dumps(page_ocr_raw))
            page_ocr["image"] = str(f_path)
            if not req.overwrite_manual_edits and isinstance(prev_manual_pages, list) and p_idx < len(prev_manual_pages):
                _merge_manual_edits_into_page(page_ocr, prev_manual_pages[p_idx])
            ocr_pages_snapshot[p_idx] = json.loads(json.dumps(page_ocr))

            if not ocr_saved_to_disk and all(x is not None for x in ocr_pages_snapshot):
                atomic_write_json(target_dir / "ocr_bubbles.json", ocr_pages_snapshot)
                ocr_saved_to_disk = True
                if ocr_input_dir != target_dir:
                    cleanup_redundant_raw_images(target_dir)

            out_name = f"{f_path.stem}_ar.webp"
            out_file = out_dir / out_name
            if (
                req.resume
                and isinstance(existing_tr, list)
                and p_idx < len(existing_tr)
                and out_file.exists()
            ):
                prev_page = existing_tr[p_idx]
                for pb in prev_page.get("bubbles", []):
                    flat_texts.append((pb.get("text") or "").strip())
                enqueued_pages[p_idx] = (f_path, prev_page, True, [], [])
                return

            bubbles = page_ocr.get("bubbles", [])
            page_tasks = []
            bubble_futs: List[Future] = []
            for b_idx, bubble in enumerate(bubbles):
                txt = (bubble.get("text") or "").strip()
                raw_script = (bubble.get("script") or "").strip()
                b_lang = to_translator_lang(raw_script) if raw_script else tr_lang
                prev_ctx = flat_texts[max(0, len(flat_texts) - req.ctx_window):] if req.ctx_window > 0 else []
                use_ctx = bool(prev_ctx) and len(txt) > 12
                eff_ctx = tuple(prev_ctx) if use_ctx else ()
                g_idx = len(flat_texts)
                flat_texts.append(txt)

                if not req.overwrite_manual_edits and bubble.get("edited_by") == "user":
                    continue

                dedup_key = (b_lang, txt, eff_ctx)
                fut = dedup_futs.get(dedup_key)
                if fut is None:
                    if _cancelled():
                        break
                    fut = llm_ex.submit(_llm_worker, g_idx, txt, list(eff_ctx), b_lang, use_ctx)
                    dedup_futs[dedup_key] = fut
                page_tasks.append((g_idx, b_idx, txt, list(eff_ctx), b_lang, use_ctx))
                bubble_futs.append(fut)

            enqueued_pages[p_idx] = (f_path, page_ocr, False, page_tasks, bubble_futs)

        def _drain_ready_ocr(block_until_idx: int = -1) -> None:
            nonlocal next_enq_idx
            while next_enq_idx < total_pages and not job["cancelled"]:
                if has_resumed_ocr:
                    _enqueue_page_for_llm(next_enq_idx, existing_ocr[next_enq_idx])
                    next_enq_idx += 1
                    continue
                fut = ocr_futs[next_enq_idx]
                if fut is None:
                    break
                if next_enq_idx <= block_until_idx or fut.done():
                    if not fut.done():
                        update_job_progress(
                            job, "ocr", next_enq_idx, total_pages,
                            f"Turbo OCR Page {next_enq_idx + 1}/{total_pages}...",
                            stream_t0, pct_offset, pct_span,
                        )
                    res_ocr = fut.result()
                    _enqueue_page_for_llm(next_enq_idx, res_ocr)
                    next_enq_idx += 1
                else:
                    break

        _drain_ready_ocr(block_until_idx=0)

        for idx in range(total_pages):
            while job.get("paused") and not job["cancelled"]:
                job["status"] = "paused"
                time.sleep(0.4)
            if job["cancelled"]:
                break
            _drain_ready_ocr(block_until_idx=idx)
            if idx not in enqueued_pages:
                break

            f, page_ocr, is_resumed_done, page_tasks, bubble_futs = enqueued_pages.pop(idx)
            out_name = f"{f.stem}_ar.webp"
            out_file = out_dir / out_name

            if is_resumed_done:
                prev_bubbles = page_ocr.get("bubbles", [])
                for pb in prev_bubbles:
                    flat_results.append({
                        "src": (pb.get("text") or "").strip(),
                        "ar": (pb.get("translation") or "").strip(),
                    })
                translated_pages.append(page_ocr)
                job["completed_pages"].append({
                    "page_idx": idx,
                    "file": out_name,
                    "url": f"/captures/{target_dir.name}/translated/{out_name}",
                    "bubbles": len(prev_bubbles),
                })
                update_job_progress(
                    job, "stream", idx + 1, total_pages,
                    f"Reprise: Page {idx + 1}/{total_pages} déjà prête ✓",
                    stream_t0, pct_offset, pct_span,
                )
                continue

            bubbles = page_ocr.get("bubbles", [])
            n_b = len(bubbles)

            while bubble_futs and not job["cancelled"]:
                _drain_ready_ocr(block_until_idx=-1)
                pending = [bf for bf in bubble_futs if not bf.done()]
                done_b = n_b - len(pending)
                ocr_tag = f" · OCR {next_enq_idx}/{total_pages}" if next_enq_idx < total_pages else ""
                update_job_progress(
                    job, "stream", idx + (done_b / max(1, n_b)) * 0.88, total_pages,
                    f"Page {idx + 1}/{total_pages} — Bulle {done_b}/{n_b}{ocr_tag}",
                    stream_t0, pct_offset, pct_span,
                )
                if not pending:
                    break
                wait_futures(pending, timeout=0.08)

            if job["cancelled"]:
                break

            for (g_idx, b_idx, txt, _p_ctx, b_lang, use_ctx), bf in zip(page_tasks, bubble_futs):
                base_res = bf.result()
                res = dict(base_res) if base_res else None
                if use_ctx and res and not res.get("bypassed") and not res.get("cache_hit") and res.get("error") is None:
                    for prev_r in flat_results[max(0, len(flat_results) - req.ctx_window):]:
                        if prev_r and tr.has_context_bleed(prev_r["ar"], res["ar"], prev_r["src"], res["src"]):
                            res = tr.translate_one_instrumented(
                                pool, g_idx, txt, [], b_lang, False, 120, glossary, None, None
                            )
                            if res["ar"].strip() and not res.get("needs_review"):
                                with tm_lock:
                                    tm_cache[tr.tm_key(b_lang, txt)] = res["ar"]
                            break
                bubble = bubbles[b_idx]
                bubble["translation"] = res["ar"] if res else ""
                bubble["needs_review"] = bool(res.get("needs_review")) if res else True
                bubble["is_sfx"] = bool(res.get("is_sfx")) if res else False
                if req.overwrite_manual_edits:
                    bubble.pop("edited_by", None)
                flat_results.append(res or {"src": txt, "ar": ""})

            _drain_ready_ocr(block_until_idx=-1)
            render_translated_image(page_ocr, str(out_file), font_path)
            translated_pages.append(page_ocr)

            atomic_write_json(target_dir / "translated_bubbles.json", translated_pages)

            job["completed_pages"].append({
                "page_idx": idx,
                "file": out_name,
                "url": f"/captures/{target_dir.name}/translated/{out_name}",
                "bubbles": n_b,
            })
            update_job_progress(
                job, "stream", idx + 1, total_pages,
                f"Page {idx + 1}/{total_pages} prête (AR ✓)",
                stream_t0, pct_offset, pct_span,
            )

        if not ocr_saved_to_disk:
            ready_ocr = [p for p in ocr_pages_snapshot if p is not None]
            if ready_ocr:
                atomic_write_json(target_dir / "ocr_bubbles.json", ready_ocr)
                if not _cancelled() and ocr_input_dir != target_dir:
                    cleanup_redundant_raw_images(target_dir)
    finally:
        for f_ocr in ocr_futs:
            if f_ocr is not None:
                f_ocr.cancel()
        for f_llm in dedup_futs.values():
            f_llm.cancel()
        if ocr_ex is not None:
            ocr_ex.shutdown(wait=False, cancel_futures=True)
        llm_ex.shutdown(wait=False, cancel_futures=True)
        gc.collect()

    tr.save_json_dict(tm_cache_path, tm_cache)
    vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    if not job["cancelled"] and len(translated_pages) == total_pages and gdrive_sync.is_authorized():
        try:
            job["message"] = "Vérification OCR (AR) & envoi Google Drive..."
            d_res = sync_chapter_to_drive_sync(target_dir, expect_translated=True, force=False)
            if not d_res.get("ok"):
                job["message"] = f"Traduction terminée · Drive bloqué ({d_res.get('reason', 'vérif. échouée')})"
        except Exception:
            pass
    return {
        "ok": True,
        "total_pages": len(translated_pages),
        "total_bubbles": sum(p.get("num_bubbles", 0) for p in translated_pages),
    }
