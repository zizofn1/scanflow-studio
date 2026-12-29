"""Typesetting, Drive verification/sync, storage measurement, archiving, and purge helpers."""

import logging
import os
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)
_bg_drive_lock = threading.Lock()
_bg_drive_inflight: set[str] = set()

from fastapi import HTTPException

import gdrive_sync
import vault
from core.captures_cache import invalidate_captures_cache
from core.config import ARCHIVED_JSON_DIR, CAPTURES_DIR, VALID_IMG_EXTS
from core.models import LangEnum, to_ocr_lang
from core.pipeline.ocr_stage import get_ocr_engine
from core.settings import load_settings
from core.storage import atomic_write_json, folder_lock, natural_sort_key, read_capture_json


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

    invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
    return {"ok": True, "archived_jsons": archived_jsons, "removed_from_library": remove_from_library}


def verify_translated_chapter_for_drive(target_dir: Path) -> Tuple[bool, str]:
    """Fast verification (JSON + OpenVINO OCR sample on rendered translated images) to ensure genuine AR translation."""
    import translator as tr

    tr_pages = read_capture_json(target_dir / "translated_bubbles.json", None)
    if not isinstance(tr_pages, list) or len(tr_pages) == 0:
        return False, "translated_bubbles.json manquant ou vide"

    all_files = set(vault.list_vault_files(target_dir))
    tr_files = sorted(
        (f for f in all_files if f.startswith("translated/") and Path(f).suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    )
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
            if b.get("skip"):
                continue
            src = (b.get("text") or "").strip()
            ar = (b.get("translation") or "").strip()
            if not src or tr.NON_TRANSLATABLE_RE.match(src) or tr.is_isolated_ocr_noise(src):
                continue
            if b.get("is_sfx") and not ar:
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
                res = eng.process_image(
                    tmp_img,
                    debug_out_path=None,
                    slice_height=2500,
                    overlap=200,
                    min_score=0.72,
                )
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
    *,
    skip_pack: bool = False,
) -> Dict[str, Any]:
    """Upload or replace chapter_vault.sflow on Google Drive (with OCR verification for AR)."""
    meta_path = target_dir / "chapter_info.json"
    meta = read_capture_json(meta_path, {}) or {}

    if not gdrive_sync.is_authorized():
        return {"ok": False, "reason": "Google Drive non connecté", "drive_status": meta.get("drive_status", "")}

    vault_path = target_dir / vault.VAULT_FILENAME
    if not skip_pack or not vault_path.exists():
        vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    if not vault_path.exists():
        return {"ok": False, "reason": "Aucun fichier d'images local (vault manquant)"}

    if expect_translated and not force:
        ok_ver, reason = verify_translated_chapter_for_drive(target_dir)
        if not ok_ver:
            with folder_lock(target_dir):
                fresh_meta = read_capture_json(meta_path, {}) or {}
                fresh_meta["drive_status"] = "verify_failed"
                fresh_meta["drive_verify_reason"] = reason
                atomic_write_json(meta_path, fresh_meta)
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
    with folder_lock(target_dir):
        fresh_meta = read_capture_json(meta_path, {}) or {}
        fresh_meta["drive_file_id"] = res["file_id"]
        fresh_meta["drive_status"] = new_status
        fresh_meta["drive_verify_reason"] = verify_msg
        fresh_meta["drive_synced_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        atomic_write_json(meta_path, fresh_meta)
    invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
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
    if purged:
        invalidate_captures_cache(None, CAPTURES_DIR)
    return {
        "ok": True,
        "skipped": False,
        "purged": purged,
        "count": len(purged),
        "freed_bytes": freed_bytes,
        "purge_after_days": days,
    }


def schedule_background_drive_sync(
    target_dir: Path,
    expect_translated: bool = True,
) -> bool:
    """Fire-and-forget daemon Google Drive sync (deduplicated per chapter folder)."""
    key = str(target_dir.resolve())
    with _bg_drive_lock:
        if key in _bg_drive_inflight:
            return False
        _bg_drive_inflight.add(key)

    def _worker() -> None:
        try:
            sync_chapter_to_drive_sync(
                target_dir,
                expect_translated=expect_translated,
                force=False,
                skip_pack=True,
            )
        except Exception as exc:
            logger.warning("Background Drive sync failed for %s: %s", target_dir.name, exc)
        finally:
            with _bg_drive_lock:
                _bg_drive_inflight.discard(key)

    threading.Thread(
        target=_worker,
        name=f"drive-sync-{target_dir.name[:24]}",
        daemon=True,
    ).start()
    return True


def run_typeset_sync(
    target_dir: Path,
    page_idx: Optional[int] = None,
    progress_cb=None,
    cancel_event: Optional[threading.Event] = None,
    page_indices: Optional[List[int]] = None,
    *,
    async_drive_sync: bool = False,
) -> dict:
    from typesetter import find_arabic_font, render_translated_image

    tr_path = target_dir / "translated_bubbles.json"
    if not tr_path.exists():
        raise FileNotFoundError("translated_bubbles.json missing — run Translate first.")

    pages = read_capture_json(tr_path, [])
    font_path = find_arabic_font()

    if page_indices is not None:
        indices = sorted({int(i) for i in page_indices})
        if not indices:
            return {"ok": True, "folder": target_dir.name, "rendered": [], "font": font_path}
    elif page_idx is not None:
        indices = [page_idx]
    else:
        indices = list(range(len(pages)))

    for idx in indices:
        if idx < 0 or idx >= len(pages):
            raise HTTPException(status_code=404, detail=f"Page index out of range: {idx}")

    out_dir = target_dir / "translated"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Restore any missing source images from vault in a single ZIP open
    resolved_dir = target_dir.resolve()
    missing_indices = [idx for idx in indices if not os.path.exists(pages[idx]["image"])]
    if missing_indices:
        with vault.open_chapter_vault(target_dir) as vr:
            for idx in missing_indices:
                img_path = pages[idx]["image"]
                if os.path.exists(img_path):
                    continue
                try:
                    rel = Path(img_path).resolve().relative_to(resolved_dir).as_posix()
                except Exception:
                    rel = (
                        f"prepared/{Path(img_path).name}"
                        if (target_dir / "prepared").exists() or "prepared" in str(img_path)
                        else Path(img_path).name
                    )
                raw_bytes = vr.read_file(rel)
                if raw_bytes is None:
                    raw_bytes = vr.read_file(Path(img_path).name)
                if raw_bytes is None:
                    raise FileNotFoundError(f"Source image not found: {img_path}")
                restore_p = Path(img_path)
                restore_p.parent.mkdir(parents=True, exist_ok=True)
                restore_p.write_bytes(raw_bytes)

    def _render_one(idx: int) -> dict:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Job cancelled by user")
        page = pages[idx]
        img_path = page["image"]
        out_name = f"{Path(img_path).stem}_ar.webp"
        out_file = out_dir / out_name
        dt = render_translated_image(page, str(out_file), font_path)
        return {
            "page_idx": idx,
            "file": out_name,
            "url": f"/captures/{target_dir.name}/translated/{out_name}",
            "time_sec": dt,
        }

    total_indices = len(indices)
    rendered_by_idx: Dict[int, dict] = {}
    if total_indices > 1:
        max_workers = min(6, max(2, (os.cpu_count() or 4) // 2), total_indices)
        cb_lock = threading.Lock()
        done_count = 0
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            fut_map = {pool.submit(_render_one, idx): idx for idx in indices}
            for fut in as_completed(fut_map):
                if cancel_event is not None and cancel_event.is_set():
                    for pending in fut_map:
                        pending.cancel()
                    raise RuntimeError("Job cancelled by user")
                item = fut.result()
                rendered_by_idx[item["page_idx"]] = item
                if progress_cb:
                    with cb_lock:
                        done_count += 1
                        progress_cb(done_count, total_indices)
        rendered = [rendered_by_idx[idx] for idx in indices]
    else:
        rendered = []
        for step_i, idx in enumerate(indices):
            rendered.append(_render_one(idx))
            if progress_cb:
                progress_cb(step_i + 1, total_indices)

    vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    invalidate_captures_cache(target_dir.name, CAPTURES_DIR)
    if page_idx is None and rendered and gdrive_sync.is_authorized():
        if async_drive_sync:
            schedule_background_drive_sync(target_dir, expect_translated=True)
        else:
            try:
                sync_chapter_to_drive_sync(target_dir, expect_translated=True, force=False, skip_pack=True)
            except Exception:
                pass
    return {"ok": True, "folder": target_dir.name, "rendered": rendered, "font": font_path}
