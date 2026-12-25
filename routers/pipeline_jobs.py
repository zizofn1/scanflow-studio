"""OCR, Translation, Typesetting, Streaming Pipeline Jobs, SSE, Pause/Resume & Overnight Queue Router."""

import asyncio
import inspect
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

import dataset_manager as dm
from core.captures_cache import invalidate_captures_cache
from core.config import CAPTURES_DIR
from core.http_images import detect_image_ext, infer_referer
from core.models import (
    OCRBatchRequest,
    OCRRequest,
    OvernightQueueRequest,
    PipelineJobRequest,
    SeriesGlossaryJobRequest,
    SeriesPipelineRequest,
    TranslateRequest,
    TypesetRequest,
    resolve_glossary_mode,
    resolve_lang,
    to_ocr_lang,
)
from core.pipeline_runtime import (
    _jobs_lock,
    cancel_job_state,
    get_active_job_for_folder,
    get_job_cancel_event,
    get_jobs_persistence_status,
    is_any_pipeline_job_active,
    is_job_cancelled,
    jobs,
    mark_job_finished,
    mark_job_started,
    ocr_lock,
    parse_ch_num_simple,
    record_step_timing,
    run_ocr_sync,
    run_streaming_pipeline_sync,
    run_translate_sync,
    run_typeset_sync,
    save_jobs_state,
    serialize_job_snapshot,
    series_queue_lock,
    snapshot_all_jobs,
    track_job_step,
    translate_lock,
    update_job_progress,
)
from core.storage import (
    atomic_write_json,
    read_capture_json,
    reset_chapter_pipeline_sync,
    resolve_capture_dir,
    safe_segment,
)
from routers.catalog import extract_chapter, list_series_chapters

router = APIRouter()


@router.post("/api/ocr")
async def run_ocr_endpoint(req: OCRRequest):
    target_dir = await asyncio.to_thread(resolve_capture_dir, req.folder)
    async with ocr_lock:
        try:
            return await asyncio.to_thread(run_ocr_sync, target_dir, req)
        except ImportError as e:
            raise HTTPException(status_code=500, detail=f"OCR dependencies missing: {e}")
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"OCR error: {e}")


@router.post("/api/translate")
async def run_translate_endpoint(req: TranslateRequest):
    target_dir = await asyncio.to_thread(resolve_capture_dir, req.folder)
    async with translate_lock:
        try:
            return await asyncio.to_thread(run_translate_sync, target_dir, req)
        except FileNotFoundError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Translation failed (is llama-server running?): {e}")


@router.post("/api/typeset")
async def run_typeset_endpoint(req: TypesetRequest):
    target_dir = await asyncio.to_thread(resolve_capture_dir, req.folder)
    try:
        return await asyncio.to_thread(run_typeset_sync, target_dir, None)
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Typeset error: {e}")


@router.post("/api/typeset/{folder}/page/{page_idx}")
async def run_typeset_single_page(folder: str, page_idx: int):
    target_dir = await asyncio.to_thread(resolve_capture_dir, folder)
    try:
        return await asyncio.to_thread(run_typeset_sync, target_dir, page_idx)
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Typeset page error: {e}")


@router.post("/api/ocr/batch")
async def start_ocr_batch_job(req: OCRBatchRequest):
    if not req.folders:
        raise HTTPException(status_code=400, detail="No folders provided")
    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "status": "running",
        "stage": "ocr_batch",
        "message": f"Batch OCR: 0/{len(req.folders)} chapters",
        "current": 0,
        "total": len(req.folders),
        "started_at": None,
        "finished_at": None,
        "elapsed_s": 0.0,
        "elapsed_sec": 0.0,
        "step_timings": {},
        "cancelled": False,
        "_alive": True,
        "_cancel_event": threading.Event(),
        "error": None,
    }
    with _jobs_lock:
        jobs[job_id] = job

    async def _runner():
        try:
            mark_job_started(job)
            workers = min(3, max(1, req.workers), max(1, len(req.folders)))
            slot_queue: asyncio.Queue = asyncio.Queue()
            for s_id in range(workers):
                slot_queue.put_nowait(s_id)

            done_count = 0
            active_names: Dict[int, str] = {}

            async def _run_one(folder: str):
                nonlocal done_count
                if job["cancelled"]:
                    return
                slot_id = await slot_queue.get()
                try:
                    if job["cancelled"]:
                        return
                    active_names[slot_id] = folder[:24]
                    with _jobs_lock:
                        job["message"] = f"Batch OCR ({workers}x parallel): {done_count}/{len(req.folders)} ({', '.join(active_names.values())})"
                    target_dir = await asyncio.to_thread(resolve_capture_dir, folder)
                    await asyncio.to_thread(
                        run_ocr_sync,
                        target_dir,
                        OCRRequest(
                            folder=folder,
                            lang=req.lang,
                            auto_stitch=req.auto_stitch,
                            overwrite_manual_edits=req.overwrite_manual_edits,
                        ),
                        None,
                        slot_id,
                        get_job_cancel_event(job),
                        1 if workers > 1 else None,
                    )
                    done_count += 1
                    with _jobs_lock:
                        job["current"] = done_count
                        job["message"] = f"Batch OCR ({workers}x parallel): {done_count}/{len(req.folders)} done"
                finally:
                    active_names.pop(slot_id, None)
                    slot_queue.put_nowait(slot_id)

            with track_job_step(job, "ocr"):
                await asyncio.gather(*(_run_one(f) for f in req.folders))
            mark_job_finished(
                job,
                "cancelled" if job["cancelled"] else "done",
                "Cancelled" if job["cancelled"] else f"Batch OCR complete ({done_count}/{len(req.folders)} chapters, {workers}x parallel)!",
            )
        except Exception as e:
            mark_job_finished(job, "error", f"Error: {e}", error=str(e))
        finally:
            with _jobs_lock:
                job["_alive"] = False
            await asyncio.to_thread(save_jobs_state, True)

    asyncio.create_task(_runner())
    return {"ok": True, "job_id": job_id}


@router.get("/api/jobs/active")
async def list_active_jobs(
    folder: Optional[str] = Query(None),
    include_recent: bool = Query(False),
):
    """Return currently running (and optionally recently finished/paused/interrupted) background pipeline jobs."""
    all_jobs = snapshot_all_jobs()
    persistence = get_jobs_persistence_status()
    if folder:
        matched = [j for j in all_jobs if j.get("status") == "running" and j.get("folder") == folder]
        return {"ok": True, "jobs": matched, "persistence": persistence}
    if include_recent:
        active = [j for j in all_jobs if j.get("status") in ("running", "queued", "paused", "interrupted")]
        others = [j for j in all_jobs if j.get("status") not in ("running", "queued", "paused", "interrupted")][-20:]
        return {"ok": True, "jobs": active + list(reversed(others)), "persistence": persistence}
    active = [j for j in all_jobs if j.get("status") in ("running", "queued", "paused")]
    return {"ok": True, "jobs": active, "persistence": persistence}


def _spawn_background_glossary_job(
    series_name: str,
    folder_names: List[str],
    lang_hint: str = "en",
) -> Optional[str]:
    """Schedule a non-blocking background glossary extraction job (serialized under translate_lock)."""
    from core.glossary_extractor import (
        extract_glossary_for_chapters,
        merge_glossary_entries_preserving_existing,
    )
    from core.llama_manager import is_ner_model_available
    from routers.glossaries import _glossary_file_for, is_private_site
    import vault

    if not folder_names or not is_ner_model_available():
        return None

    valid_dirs: List[Path] = []
    for fname in folder_names:
        try:
            d = resolve_capture_dir(fname)
            if d not in valid_dirs:
                valid_dirs.append(d)
        except Exception:
            continue
    if not valid_dirs:
        return None

    valid_dirs.sort(key=lambda d: (parse_ch_num_simple("", "", d.name), d.name.lower()))
    job_id = uuid.uuid4().hex[:12]
    total_ch = len(valid_dirs)
    job = {
        "job_id": job_id,
        "category": "translation",
        "kind": "chapter_glossary",
        "series": series_name or valid_dirs[0].name,
        "folder": valid_dirs[0].name,
        "folders": [d.name for d in valid_dirs],
        "status": "queued",
        "stage": "glossary",
        "message": f"Auto-Glossaire arrière-plan ({total_ch} ch.)...",
        "current": 0,
        "total": total_ch,
        "pct": 0,
        "started_at": None,
        "finished_at": None,
        "elapsed_s": 0.0,
        "elapsed_sec": 0.0,
        "step_timings": {},
        "eta_sec": None,
        "cancelled": False,
        "paused": False,
        "_alive": True,
        "_cancel_event": threading.Event(),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": None,
    }
    with _jobs_lock:
        jobs[job_id] = job

    async def _bg_runner():
        t0 = time.time()
        try:
            async with translate_lock:
                if is_job_cancelled(job_id):
                    mark_job_finished(job, "cancelled", "Annulé")
                    return
                mark_job_started(job)
                with _jobs_lock:
                    job["status"] = "running"

                def _exec_sync() -> int:
                    chapter_batches = []
                    is_priv_s = False
                    primary_lang = (lang_hint or "en").strip().lower()
                    if primary_lang == "auto":
                        primary_lang = "en"
                    for d in valid_dirs:
                        meta = read_capture_json(d / "chapter_info.json", {}) or {}
                        if is_private_site(meta.get("url", ""), meta.get("title", "") + " " + d.name):
                            is_priv_s = True
                        pages = read_capture_json(d / "translated_bubbles.json") or read_capture_json(
                            d / "ocr_bubbles.json"
                        ) or []
                        bubbles = [
                            b
                            for pg in pages
                            if isinstance(pg, dict)
                            for b in (pg.get("bubbles") or [])
                            if isinstance(b, dict)
                        ]
                        if bubbles:
                            if len(chapter_batches) == 0 and meta.get("lang"):
                                ml = str(meta.get("lang")).strip().lower()
                                if ml and ml != "auto":
                                    primary_lang = ml
                            chapter_batches.append((d.name, bubbles))
                    if not chapter_batches:
                        return 0
                    s_name = series_name or valid_dirs[0].name
                    g_path, is_priv = _glossary_file_for(s_name, force_private=is_priv_s)
                    existing_g = vault.read_json_locked(g_path, {}) or {}

                    def _gl_progress(stage: str, cur: int, tot: int, msg: str) -> None:
                        if stage == "glossary_ner":
                            update_job_progress(job, "glossary", cur, max(1, tot), msg, t0, 0, 75)
                        else:
                            update_job_progress(job, "glossary", cur, max(1, tot), msg, t0, 75, 25)

                    ext_res = extract_glossary_for_chapters(
                        s_name,
                        chapter_batches,
                        existing_g,
                        lang=primary_lang,
                        persist_quarantine=True,
                        cancel_check=lambda: is_job_cancelled(job_id),
                        progress_cb=_gl_progress,
                    )
                    new_entries = ext_res.get("draft_entries") or {}
                    if not new_entries:
                        return 0
                    merged_g, added_count = merge_glossary_entries_preserving_existing(
                        existing_g, new_entries
                    )
                    if added_count > 0:
                        if is_priv:
                            vault.write_json_locked(g_path, merged_g)
                        else:
                            atomic_write_json(g_path, merged_g)
                    return added_count

                with track_job_step(job, "glossary"):
                    added_g = await asyncio.to_thread(_exec_sync)
                mark_job_finished(
                    job,
                    "cancelled" if is_job_cancelled(job_id) else "done",
                    (
                        "Annulé"
                        if is_job_cancelled(job_id)
                        else (
                            f"Auto-Glossaire terminé : +{added_g} terme(s) ajouté(s)"
                            if added_g > 0
                            else "Auto-Glossaire terminé : aucun nouveau terme"
                        )
                    ),
                )
        except Exception as exc:
            mark_job_finished(
                job,
                "cancelled" if is_job_cancelled(job_id) else "error",
                f"Erreur Auto-Glossaire: {exc}",
                error=str(exc),
            )
        finally:
            with _jobs_lock:
                job["_alive"] = False
            await asyncio.to_thread(save_jobs_state, True)

    try:
        asyncio.get_running_loop().create_task(_bg_runner())
    except RuntimeError:
        with _jobs_lock:
            job["_alive"] = False
        return None
    return job_id


def _call_with_optional_kwarg(fn, *args, **kwargs):
    """Pass keyword arguments only when `fn` accepts them (keeps monkeypatched test stubs compatible)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args)
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    filtered = {k: v for k, v in kwargs.items() if has_var_kw or k in sig.parameters}
    return fn(*args, **filtered)


@router.post("/api/jobs/series-pipeline")
async def start_series_pipeline_job(req: SeriesPipelineRequest):
    """Run Auto All sequentially across multiple chapters of a manhwa (ascending order) in background."""
    if not req.folders:
        raise HTTPException(status_code=400, detail="No chapter folders provided")
    valid_dirs = []
    for f in req.folders:
        try:
            valid_dirs.append(resolve_capture_dir(f))
        except Exception:
            continue
    if not valid_dirs:
        raise HTTPException(status_code=404, detail="No valid chapter folders found")

    eff_glossary_mode = resolve_glossary_mode(req.auto_glossary, req.glossary_mode)

    job_id = uuid.uuid4().hex[:12]
    total_ch = len(valid_dirs)
    job = {
        "job_id": job_id,
        "category": "translation",
        "kind": "series_auto_all",
        "series": req.series or valid_dirs[0].name,
        "folder": valid_dirs[0].name,
        "folders": [d.name for d in valid_dirs],
        "chapters_done": [],
        "queue_index": 0,
        "queue_total": total_ch,
        "status": "queued" if series_queue_lock.locked() else "running",
        "stage": "queued" if series_queue_lock.locked() else "starting",
        "message": f"En attente dans la file ({total_ch} chapitres)..." if series_queue_lock.locked() else f"Auto All Série: 0/{total_ch} chapitres...",
        "current": 0,
        "total": total_ch,
        "pct": 0,
        "started_at": None,
        "finished_at": None,
        "elapsed_s": 0.0,
        "elapsed_sec": 0.0,
        "step_timings": {},
        "eta_sec": None,
        "completed_pages": [],
        "cancelled": False,
        "paused": False,
        "_alive": True,
        "_cancel_event": threading.Event(),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": None,
    }
    with _jobs_lock:
        jobs[job_id] = job
    await asyncio.to_thread(save_jobs_state, True)

    async def _run_series_inner():
        t_series = time.time()
        try:
            if eff_glossary_mode == "before":
                from core.glossary_extractor import (
                    extract_glossary_for_chapters,
                    merge_glossary_entries_preserving_existing,
                )
                from core.llama_manager import is_ner_model_available
                from routers.glossaries import _glossary_file_for, is_private_site
                import vault

                # Phase 1: Ensure OCR exists for all chapters in batch
                for ch_idx, target_dir in enumerate(valid_dirs):
                    while job.get("paused") and not is_job_cancelled(job_id):
                        with _jobs_lock:
                            job["status"] = "paused"
                        await asyncio.sleep(0.4)
                    if is_job_cancelled(job_id):
                        break
                    existing_pages = read_capture_json(target_dir / "ocr_bubbles.json") or read_capture_json(
                        target_dir / "translated_bubbles.json"
                    )
                    if existing_pages:
                        continue
                    with _jobs_lock:
                        job["status"] = "running"
                        job["queue_index"] = ch_idx + 1
                        job["folder"] = target_dir.name
                        job["stage"] = f"Ch {ch_idx + 1}/{total_ch} · ocr"
                        job["message"] = f"[{ch_idx + 1}/{total_ch}] OCR {target_dir.name[:32]}..."
                        job["pct"] = min(30, int(((ch_idx) / max(1, total_ch)) * 30))
                    async with ocr_lock:
                        with track_job_step(job, "ocr", accumulate=True):
                            await asyncio.to_thread(
                                run_ocr_sync,
                                target_dir,
                                OCRRequest(
                                    folder=target_dir.name,
                                    lang=req.lang,
                                    auto_stitch=req.auto_stitch,
                                    overwrite_manual_edits=req.overwrite_manual_edits,
                                ),
                                None,
                                0,
                                get_job_cancel_event(job),
                            )

                # Phase 2: ONE single-swap multi-chapter glossary extraction (ascending order)
                if not is_job_cancelled(job_id) and is_ner_model_available():
                    sorted_dirs = sorted(
                        valid_dirs,
                        key=lambda d: (parse_ch_num_simple("", "", d.name), d.name.lower()),
                    )
                    chapter_batches = []
                    for d in sorted_dirs:
                        pages = read_capture_json(d / "ocr_bubbles.json") or read_capture_json(
                            d / "translated_bubbles.json"
                        ) or []
                        bubbles = [
                            b
                            for pg in pages
                            if isinstance(pg, dict)
                            for b in (pg.get("bubbles") or [])
                            if isinstance(b, dict)
                        ]
                        if bubbles:
                            chapter_batches.append((d.name, bubbles))
                    if chapter_batches:
                        from core.settings import resolve_active_ner_config

                        _ner_cfg = resolve_active_ner_config()
                        _ner_lbl = (
                            "GLiNER + Hy-MT3"
                            if (_ner_cfg and _ner_cfg.get("engine") == "gliner")
                            else "Qwen3-4B + Hy-MT3"
                        )
                        with _jobs_lock:
                            job["stage"] = "glossary"
                            job["pct"] = 35
                            job["message"] = (
                                f"Auto-Glossaire batch ({len(chapter_batches)} ch.) — {_ner_lbl}..."
                            )

                        def _run_batch_glossary() -> int:
                            first_meta = read_capture_json(sorted_dirs[0] / "chapter_info.json", {}) or {}
                            s_name = req.series or first_meta.get("series") or sorted_dirs[0].name
                            is_priv_s = is_private_site(
                                first_meta.get("url", ""),
                                first_meta.get("title", "") + " " + sorted_dirs[0].name,
                            )
                            g_path, is_priv = _glossary_file_for(s_name, force_private=is_priv_s)
                            existing_g = vault.read_json_locked(g_path, {}) or {}
                            g_lang = str(first_meta.get("lang") or req.lang.value or "en").strip().lower()
                            if g_lang == "auto":
                                g_lang = "en"

                            def _gl_progress(stage: str, cur: int, tot: int, msg: str) -> None:
                                update_job_progress(job, stage, cur, max(1, tot), msg, t_series, 35, 15)

                            ext_res = extract_glossary_for_chapters(
                                s_name,
                                chapter_batches,
                                existing_g,
                                lang=g_lang,
                                persist_quarantine=True,
                                cancel_check=lambda: is_job_cancelled(job_id),
                                progress_cb=_gl_progress,
                            )
                            new_entries = ext_res.get("draft_entries") or {}
                            if not new_entries:
                                return 0
                            merged_g, added_count = merge_glossary_entries_preserving_existing(
                                existing_g, new_entries
                            )
                            if added_count > 0:
                                if is_priv:
                                    vault.write_json_locked(g_path, merged_g)
                                else:
                                    atomic_write_json(g_path, merged_g)
                            return added_count

                        try:
                            async with translate_lock:
                                with track_job_step(job, "glossary", accumulate=True):
                                    added_g = await asyncio.to_thread(_run_batch_glossary)
                            with _jobs_lock:
                                job["message"] = (
                                    f"Auto-Glossaire : +{added_g} terme(s) ajouté(s)"
                                    if added_g > 0
                                    else "Auto-Glossaire : aucun nouveau terme"
                                )
                        except Exception as exc:
                            with _jobs_lock:
                                job["message"] = f"Auto-Glossaire ignoré ({exc})"

                # Phase 3: Translate & typeset all chapters with updated glossary
                for ch_idx, target_dir in enumerate(valid_dirs):
                    while job.get("paused") and not is_job_cancelled(job_id):
                        with _jobs_lock:
                            job["status"] = "paused"
                        await asyncio.sleep(0.4)
                    if is_job_cancelled(job_id):
                        break
                    with _jobs_lock:
                        job["status"] = "running"
                        job["queue_index"] = ch_idx + 1
                        job["folder"] = target_dir.name
                        job["stage"] = f"Ch {ch_idx + 1}/{total_ch} · translate"
                        job["message"] = f"[{ch_idx + 1}/{total_ch}] Traduction {target_dir.name[:32]}..."
                        job["pct"] = min(98, 50 + int(((ch_idx) / max(1, total_ch)) * 48))
                    async with translate_lock:
                        with track_job_step(job, "translate", accumulate=True):
                            await asyncio.to_thread(
                                _call_with_optional_kwarg,
                                run_translate_sync,
                                target_dir,
                                TranslateRequest(
                                    folder=target_dir.name,
                                    lang=req.lang,
                                    series=req.series,
                                    workers=req.workers,
                                    ctx_window=req.ctx_window,
                                    overwrite_manual_edits=req.overwrite_manual_edits,
                                ),
                                None,
                                lambda: is_job_cancelled(job_id),
                                get_job_cancel_event(job),
                                pack_vault=False,
                            )
                    if not is_job_cancelled(job_id):
                        with track_job_step(job, "typeset", accumulate=True):
                            await asyncio.to_thread(
                                _call_with_optional_kwarg,
                                run_typeset_sync,
                                target_dir,
                                None,
                                None,
                                get_job_cancel_event(job),
                                None,
                                async_drive_sync=True,
                            )
                        with _jobs_lock:
                            job["chapters_done"].append(target_dir.name)
                        await asyncio.to_thread(save_jobs_state, True)

                mark_job_finished(
                    job,
                    "cancelled" if is_job_cancelled(job_id) else "done",
                    (
                        f"Annulé ({len(job['chapters_done'])}/{total_ch} chapitres terminés)"
                        if is_job_cancelled(job_id)
                        else f"Terminé ! {len(job['chapters_done'])}/{total_ch} chapitres traduits (AR ✓)"
                    ),
                )
                await asyncio.to_thread(save_jobs_state, True)
                return

            for ch_idx, target_dir in enumerate(valid_dirs):
                while job.get("paused") and not job["cancelled"]:
                    with _jobs_lock:
                        job["status"] = "paused"
                    await asyncio.sleep(0.4)
                if job["cancelled"]:
                    break
                with _jobs_lock:
                    job["status"] = "running"
                    job["queue_index"] = ch_idx + 1
                    job["folder"] = target_dir.name
                    job["completed_pages"] = []
                ch_req = PipelineJobRequest(
                    folder=target_dir.name,
                    lang=req.lang,
                    series=req.series,
                    auto_stitch=req.auto_stitch,
                    run_ocr=True,
                    run_translate=True,
                    run_typeset=True,
                    stream_pages=True,
                    resume=req.resume,
                    ctx_window=req.ctx_window,
                    workers=req.workers,
                    overwrite_manual_edits=req.overwrite_manual_edits,
                    auto_glossary=False,
                    glossary_mode="off",
                )
                sub_job = {
                    "job_id": f"{job_id}_c{ch_idx}",
                    "folder": target_dir.name,
                    "status": "running",
                    "stage": "starting",
                    "message": "",
                    "current": 0,
                    "total": 1,
                    "pct": 0,
                    "started_at": round(time.time(), 3),
                    "finished_at": None,
                    "elapsed_s": 0.0,
                    "elapsed_sec": 0.0,
                    "step_timings": {},
                    "eta_sec": None,
                    "completed_pages": [],
                    "cancelled": False,
                    "paused": False,
                    "_cancel_event": get_job_cancel_event(job),
                    "error": None,
                }

                async def _sync_progress():
                    while sub_job["status"] == "running":
                        with _jobs_lock:
                            if job["cancelled"]:
                                sub_job["cancelled"] = True
                            sub_job["paused"] = bool(job.get("paused"))
                            base_pct = (ch_idx / total_ch) * 100.0
                            cur_pct = (sub_job.get("pct", 0) / 100.0) * (100.0 / total_ch)
                            job["pct"] = min(99, int(base_pct + cur_pct))
                            job["stage"] = f"Ch {ch_idx + 1}/{total_ch} · {sub_job.get('stage', '')}"
                            job["message"] = f"[{ch_idx + 1}/{total_ch}] {target_dir.name[:32]} — {sub_job.get('message', '')}"
                            started_at = job.get("started_at")
                            cur_elapsed = round(
                                time.time() - (float(started_at) if isinstance(started_at, (int, float)) and started_at > 0 else t_series),
                                1,
                            )
                            job["elapsed_s"] = cur_elapsed
                            job["elapsed_sec"] = cur_elapsed
                        await asyncio.to_thread(save_jobs_state, False)
                        await asyncio.sleep(0.4)

                sync_task = asyncio.create_task(_sync_progress())
                try:
                    async with ocr_lock:
                        async with translate_lock:
                            await asyncio.to_thread(
                                run_streaming_pipeline_sync,
                                target_dir,
                                ch_req,
                                sub_job,
                                get_job_cancel_event(job),
                            )
                finally:
                    with _jobs_lock:
                        sub_job["status"] = "cancelled" if job["cancelled"] else "done"
                        sub_timings = dict(sub_job.get("step_timings") or {})
                    for step_k, step_v in sub_timings.items():
                        record_step_timing(job, step_k, float(step_v), accumulate=True)
                    sync_task.cancel()
                    try:
                        await sync_task
                    except asyncio.CancelledError:
                        pass

                if not job["cancelled"]:
                    with _jobs_lock:
                        job["chapters_done"].append(target_dir.name)
                    await asyncio.to_thread(save_jobs_state, True)

            mark_job_finished(
                job,
                "cancelled" if job["cancelled"] else "done",
                (
                    f"Annulé ({len(job['chapters_done'])}/{total_ch} chapitres terminés)"
                    if job["cancelled"]
                    else f"Terminé ! {len(job['chapters_done'])}/{total_ch} chapitres traduits (AR ✓)"
                ),
            )
            await asyncio.to_thread(save_jobs_state, True)
            if eff_glossary_mode == "after" and not job["cancelled"] and job["chapters_done"]:
                _spawn_background_glossary_job(
                    req.series or valid_dirs[0].name,
                    list(job["chapters_done"]),
                    req.lang.value if req.lang else "en",
                )
        except Exception as e:
            mark_job_finished(
                job,
                "cancelled" if job["cancelled"] else "error",
                f"Erreur: {e}",
                error=str(e),
            )
            await asyncio.to_thread(save_jobs_state, True)

    async def _runner():
        try:
            async with series_queue_lock:
                if job["cancelled"]:
                    mark_job_finished(job, "cancelled", "Annulé")
                    await asyncio.to_thread(save_jobs_state, True)
                    return
                mark_job_started(job)
                with _jobs_lock:
                    job["status"] = "running"
                    job["stage"] = "starting"
                await _run_series_inner()
        finally:
            with _jobs_lock:
                job["_alive"] = False
            await asyncio.to_thread(save_jobs_state, True)

    asyncio.create_task(_runner())
    return {"ok": True, "job_id": job_id, "total_chapters": total_ch}


@router.post("/api/jobs/glossary-series")
async def start_series_glossary_job(req: SeriesGlossaryJobRequest):
    """Generate/update a series glossary from already-OCR'd chapters in one single model swap."""
    from core.glossary_extractor import (
        extract_glossary_for_chapters,
        merge_glossary_entries_preserving_existing,
    )
    from core.llama_manager import is_ner_model_available
    from routers.glossaries import _glossary_file_for, is_private_site
    import vault

    if is_any_pipeline_job_active():
        raise HTTPException(
            status_code=409,
            detail="Un pipeline ou job de glossaire est déjà en cours — patientez ou annulez-le avant de continuer.",
        )

    if not req.folders:
        raise HTTPException(status_code=400, detail="Aucun chapitre fourni.")

    if not is_ner_model_available():
        raise HTTPException(
            status_code=400,
            detail="Aucun modèle NER installé (GLiNER ou Qwen3-4B). Sélectionnez un modèle dans Paramètres.",
        )

    seen_dirs = set()
    valid_dirs: List[Path] = []
    for f in req.folders:
        try:
            d = resolve_capture_dir(f)
        except Exception:
            continue
        if d.name in seen_dirs:
            continue
        seen_dirs.add(d.name)
        valid_dirs.append(d)

    valid_dirs.sort(key=lambda d: (parse_ch_num_simple("", "", d.name), d.name.lower()))

    eligible_batches = []
    chapters_skipped = 0
    is_priv_site = False
    primary_lang = "en"
    for d in valid_dirs:
        meta = read_capture_json(d / "chapter_info.json", {}) or {}
        if is_private_site(meta.get("url", ""), meta.get("title", "") + " " + d.name):
            is_priv_site = True
        pages = read_capture_json(d / "translated_bubbles.json") or read_capture_json(
            d / "ocr_bubbles.json"
        )
        if not pages:
            chapters_skipped += 1
            continue
        bubbles = [
            b
            for pg in pages
            if isinstance(pg, dict)
            for b in (pg.get("bubbles") or [])
            if isinstance(b, dict)
        ]
        if not bubbles:
            chapters_skipped += 1
            continue
        if not eligible_batches and meta.get("lang"):
            cand_lang = str(meta.get("lang")).strip().lower()
            if cand_lang and cand_lang != "auto":
                primary_lang = cand_lang
        eligible_batches.append((d.name, bubbles))

    if not eligible_batches:
        raise HTTPException(
            status_code=400,
            detail="Aucun chapitre avec OCR/traduction disponible pour générer le glossaire.",
        )

    job_id = uuid.uuid4().hex[:12]
    total_eligible = len(eligible_batches)
    job = {
        "job_id": job_id,
        "category": "translation",
        "kind": "series_glossary",
        "series": req.series,
        "folder": eligible_batches[0][0],
        "folders": [name for name, _ in eligible_batches],
        "chapters_done": [],
        "queue_index": 0,
        "queue_total": total_eligible,
        "status": "running",
        "stage": "glossary",
        "message": f"Auto-Glossaire Série ({total_eligible} ch.) — démarrage...",
        "current": 0,
        "total": total_eligible,
        "pct": 0,
        "started_at": None,
        "finished_at": None,
        "elapsed_s": 0.0,
        "elapsed_sec": 0.0,
        "step_timings": {},
        "eta_sec": None,
        "cancelled": False,
        "paused": False,
        "_alive": True,
        "_cancel_event": threading.Event(),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": None,
        "summary": None,
    }
    with _jobs_lock:
        jobs[job_id] = job
    await asyncio.to_thread(save_jobs_state, True)

    async def _runner():
        t0 = time.time()
        try:
            async with series_queue_lock:
                async with translate_lock:
                    if is_job_cancelled(job_id):
                        mark_job_finished(job, "cancelled", "Annulé")
                        return
                    mark_job_started(job)

                    def _exec_sync() -> dict:
                        g_path, is_priv = _glossary_file_for(req.series, force_private=is_priv_site)
                        existing_g = vault.read_json_locked(g_path, {}) or {}
                        existing_count = len(existing_g) if isinstance(existing_g, dict) else 0

                        def _progress(stage: str, cur: int, tot: int, msg: str) -> None:
                            if stage == "glossary_ner":
                                with _jobs_lock:
                                    job["queue_index"] = min(total_eligible, max(1, int(cur)))
                                update_job_progress(job, "glossary", cur, max(1, tot), msg, t0, 0, 75)
                            else:
                                with _jobs_lock:
                                    job["queue_index"] = total_eligible
                                update_job_progress(job, "glossary", cur, max(1, tot), msg, t0, 75, 25)

                        ext_res = extract_glossary_for_chapters(
                            req.series,
                            eligible_batches,
                            existing_g,
                            lang=primary_lang,
                            persist_quarantine=True,
                            cancel_check=lambda: is_job_cancelled(job_id),
                            progress_cb=_progress,
                        )
                        if is_job_cancelled(job_id) or ext_res.get("cancelled"):
                            return {
                                "cancelled": True,
                                "added": 0,
                                "existing_preserved": existing_count,
                                "quarantined": int(ext_res.get("quarantined_count") or 0),
                                "chapters_processed": len(ext_res.get("chapters") or []),
                                "chapters_skipped": chapters_skipped,
                            }
                        new_entries = ext_res.get("draft_entries") or {}
                        added_count = 0
                        if req.auto_merge and new_entries:
                            merged_g, added_count = merge_glossary_entries_preserving_existing(
                                existing_g, new_entries
                            )
                            if added_count > 0:
                                if is_priv:
                                    vault.write_json_locked(g_path, merged_g)
                                else:
                                    atomic_write_json(g_path, merged_g)
                        return {
                            "cancelled": False,
                            "added": added_count,
                            "existing_preserved": existing_count,
                            "quarantined": int(ext_res.get("quarantined_count") or 0),
                            "chapters_processed": len(ext_res.get("chapters") or []),
                            "chapters_skipped": chapters_skipped,
                        }

                    with track_job_step(job, "glossary"):
                        summary = await asyncio.to_thread(_exec_sync)

                    with _jobs_lock:
                        job["summary"] = {
                            "added": summary["added"],
                            "existing_preserved": summary["existing_preserved"],
                            "quarantined": summary["quarantined"],
                            "chapters_processed": summary["chapters_processed"],
                            "chapters_skipped": summary["chapters_skipped"],
                        }

                    if summary.get("cancelled") or is_job_cancelled(job_id):
                        mark_job_finished(job, "cancelled", "Auto-Glossaire annulé.")
                    else:
                        msg = (
                            f"Glossaire mis à jour : +{summary['added']} terme(s), "
                            f"{summary['existing_preserved']} préservé(s), "
                            f"{summary['quarantined']} en quarantaine "
                            f"({summary['chapters_processed']} ch. traités"
                            + (f", {summary['chapters_skipped']} ignorés" if summary["chapters_skipped"] else "")
                            + ")."
                        )
                        mark_job_finished(job, "done", msg)
        except Exception as exc:
            mark_job_finished(
                job,
                "cancelled" if is_job_cancelled(job_id) else "error",
                f"Erreur Auto-Glossaire: {exc}",
                error=str(exc),
            )
        finally:
            with _jobs_lock:
                job["_alive"] = False
            await asyncio.to_thread(save_jobs_state, True)

    asyncio.create_task(_runner())
    return {
        "ok": True,
        "job_id": job_id,
        "series": req.series,
        "eligible_chapters": total_eligible,
        "chapters_skipped": chapters_skipped,
    }


@router.post("/api/jobs/pipeline")
async def start_pipeline_job(req: PipelineJobRequest):
    target_dir = await asyncio.to_thread(resolve_capture_dir, req.folder)
    if req.reset_existing:
        active_job_id = get_active_job_for_folder(target_dir.name)
        if active_job_id:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot reset and restart while job {active_job_id} is active for '{target_dir.name}'",
            )
        await asyncio.to_thread(reset_chapter_pipeline_sync, target_dir)
        req = req.model_copy(update={"resume": False})
    with _jobs_lock:
        for existing in jobs.values():
            if existing.get("folder") == target_dir.name and existing.get("status") == "running" and existing.get("_alive"):
                return {"ok": True, "job_id": existing["job_id"], "reattached": True}
    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "category": "translation",
        "kind": "chapter_pipeline",
        "series": req.series or target_dir.name,
        "folder": target_dir.name,
        "status": "queued" if series_queue_lock.locked() else "running",
        "stage": "queued" if series_queue_lock.locked() else "starting",
        "message": "En attente dans la file..." if series_queue_lock.locked() else "Démarrage...",
        "current": 0,
        "total": 1,
        "pct": 0,
        "started_at": None,
        "finished_at": None,
        "elapsed_s": 0.0,
        "elapsed_sec": 0.0,
        "step_timings": {},
        "eta_sec": None,
        "completed_pages": [],
        "cancelled": False,
        "paused": False,
        "_alive": True,
        "_cancel_event": threading.Event(),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": None,
    }
    with _jobs_lock:
        jobs[job_id] = job
    await asyncio.to_thread(save_jobs_state, True)

    async def _run_inner():
        try:
            done_message = "Terminé !"
            eff_glossary_mode = resolve_glossary_mode(req.auto_glossary, req.glossary_mode)
            if (
                req.stream_pages
                and req.run_ocr
                and req.run_translate
                and req.run_typeset
                and not req.flagged_only
                and eff_glossary_mode != "before"
            ):
                async with ocr_lock:
                    async with translate_lock:
                        stream_res = await asyncio.to_thread(
                            run_streaming_pipeline_sync,
                            target_dir,
                            req,
                            job,
                            get_job_cancel_event(job),
                        )
                if isinstance(stream_res, dict) and stream_res.get("repair_stats"):
                    rs = stream_res["repair_stats"]
                    with _jobs_lock:
                        job["repair_stats"] = rs
                    done_message = (
                        f"Réparé : {rs['reused_count']} réutilisées, "
                        f"{rs['newly_translated_needed']} nouvelles traduites, "
                        f"{rs['recovered_ocr_count']} récupérées par OCR"
                    )
            else:
                modified_page_indices: Optional[List[int]] = None
                retranslated_bubbles = 0
                prev_tr_path = target_dir / "prev_translated_bubbles.json"
                is_repair_nonstream = bool(req.repair_from_prev and prev_tr_path.exists())
                repair_stats_ns: Optional[dict] = None

                if req.run_ocr and not req.flagged_only and not job["cancelled"]:
                    with track_job_step(job, "ocr"):
                        t0 = time.time()
                        job["stage"] = "ocr"
                        job["message"] = "Smart Stitching & OCR..."

                        def ocr_cb(cur, tot, phase="stitch"):
                            label = f"Smart Stitch {cur}/{tot}" if phase == "stitch" else f"OCR {cur}/{tot}"
                            update_job_progress(job, phase, cur, tot, label, t0)

                        async with ocr_lock:
                            ocr_res = await asyncio.to_thread(
                                run_ocr_sync,
                                target_dir,
                                OCRRequest(
                                    folder=req.folder,
                                    lang=req.lang,
                                    auto_stitch=req.auto_stitch,
                                    overwrite_manual_edits=req.overwrite_manual_edits,
                                ),
                                ocr_cb,
                                0,
                                get_job_cancel_event(job),
                            )
                            if is_repair_nonstream and not job["cancelled"]:
                                from core.pipeline.ocr_stage import get_ocr_engine
                                from core.pipeline.repair_merge import (
                                    make_engine_crop_ocr_fn,
                                    match_and_reuse_translations,
                                    recover_missed_ocr_bubbles,
                                )
                                from ocr_engine import load_image_safe

                                def _apply_repair_merge():
                                    prev_pages = read_capture_json(prev_tr_path, []) or []
                                    new_pages = ocr_res.get("pages") or read_capture_json(target_dir / "ocr_bubbles.json", []) or []
                                    alignment = match_and_reuse_translations(prev_pages, new_pages)
                                    ocr_lang_code = to_ocr_lang(resolve_lang(ocr_res.get("lang") or "kr", allow_auto=False))
                                    eng = get_ocr_engine(ocr_lang_code, slot_id=0)
                                    rs = recover_missed_ocr_bubbles(
                                        prev_pages,
                                        new_pages,
                                        alignment,
                                        lambda p_idx: load_image_safe(str(new_pages[p_idx]["image"])),
                                        make_engine_crop_ocr_fn(eng),
                                    )
                                    atomic_write_json(target_dir / "ocr_bubbles.json", new_pages)
                                    return rs

                                repair_stats_ns = await asyncio.to_thread(_apply_repair_merge)
                                with _jobs_lock:
                                    job["repair_stats"] = repair_stats_ns

                if eff_glossary_mode == "before" and req.run_translate and not req.flagged_only and not job["cancelled"]:
                    from core.glossary_extractor import (
                        extract_glossary_for_chapters,
                        merge_glossary_entries_preserving_existing,
                    )
                    from core.llama_manager import is_ner_model_available
                    from routers.glossaries import _glossary_file_for, is_private_site
                    import vault

                    if is_ner_model_available():
                        from core.settings import resolve_active_ner_config

                        _ner_cfg = resolve_active_ner_config()
                        _ner_lbl = (
                            "GLiNER + Hy-MT3"
                            if (_ner_cfg and _ner_cfg.get("engine") == "gliner")
                            else "Qwen3-4B + Hy-MT3"
                        )
                        with _jobs_lock:
                            job["stage"] = "glossary"
                            job["message"] = f"Auto-Glossaire ({_ner_lbl})..."

                        def _run_auto_glossary_step() -> int:
                            meta = read_capture_json(target_dir / "chapter_info.json", {}) or {}
                            ocr_pages = read_capture_json(target_dir / "ocr_bubbles.json", []) or []
                            bubbles = [
                                b
                                for pg in ocr_pages
                                if isinstance(pg, dict)
                                for b in (pg.get("bubbles") or [])
                                if isinstance(b, dict)
                            ]
                            if not bubbles:
                                return 0
                            s_name = req.series or meta.get("series") or target_dir.name
                            is_priv_s = is_private_site(meta.get("url", ""), meta.get("title", "") + " " + target_dir.name)
                            g_path, is_priv = _glossary_file_for(s_name, force_private=is_priv_s)
                            existing_g = vault.read_json_locked(g_path, {}) or {}
                            g_lang = str(meta.get("lang") or req.lang.value or "en").strip().lower()
                            if g_lang == "auto":
                                g_lang = "en"
                            ext_res = extract_glossary_for_chapters(
                                s_name,
                                [(target_dir.name, bubbles)],
                                existing_g,
                                lang=g_lang,
                                persist_quarantine=True,
                            )
                            new_entries = ext_res.get("draft_entries") or {}
                            if not new_entries:
                                return 0
                            merged_g, added_count = merge_glossary_entries_preserving_existing(existing_g, new_entries)
                            if added_count > 0:
                                if is_priv:
                                    vault.write_json_locked(g_path, merged_g)
                                else:
                                    atomic_write_json(g_path, merged_g)
                            return added_count

                        try:
                            with track_job_step(job, "glossary"):
                                added_g = await asyncio.to_thread(_run_auto_glossary_step)
                            with _jobs_lock:
                                job["message"] = (
                                    f"Auto-Glossaire : +{added_g} terme(s) ajouté(s)"
                                    if added_g > 0
                                    else "Auto-Glossaire : aucun nouveau terme"
                                )
                        except Exception as exc:
                            with _jobs_lock:
                                job["message"] = f"Auto-Glossaire ignoré ({exc})"
                    else:
                        with _jobs_lock:
                            job["stage"] = "glossary"
                            job["message"] = "Auto-Glossaire ignoré (aucun modèle NER installé)"

                if req.run_translate and not job["cancelled"]:
                    with track_job_step(job, "translate"):
                        t0 = time.time()
                        job["stage"] = "translate"
                        job["message"] = (
                            "Retraduction des bulles signalées..."
                            if req.flagged_only
                            else "Traduction des bulles..."
                        )

                        def tr_cb(cur, tot):
                            update_job_progress(job, "translate", cur, tot, f"Traduction {cur}/{tot} bulles", t0)

                        async with translate_lock:
                            tr_res = await asyncio.to_thread(
                                _call_with_optional_kwarg,
                                run_translate_sync,
                                target_dir,
                                TranslateRequest(
                                    folder=req.folder,
                                    lang=req.lang,
                                    series=req.series,
                                    workers=req.workers,
                                    ctx_window=req.ctx_window,
                                    overwrite_manual_edits=req.overwrite_manual_edits,
                                    flagged_only=req.flagged_only,
                                    bypass_tm_cache=bool(req.bypass_tm_cache or req.flagged_only),
                                    repair_from_prev=is_repair_nonstream,
                                ),
                                tr_cb,
                                lambda: job["cancelled"],
                                get_job_cancel_event(job),
                                pack_vault=not req.run_typeset,
                            )
                        if req.flagged_only:
                            modified_page_indices = list(tr_res.get("modified_page_indices") or [])
                            retranslated_bubbles = int(tr_res.get("retranslated_bubbles") or 0)
                            if retranslated_bubbles == 0 or not modified_page_indices:
                                done_message = (
                                    "Aucune bulle signalée éligible à retraduire "
                                    "(les éditions manuelles sont préservées)."
                                )

                if req.run_typeset and not job["cancelled"]:
                    if req.flagged_only and not modified_page_indices:
                        pass
                    else:
                        with track_job_step(job, "typeset"):
                            t0 = time.time()
                            job["stage"] = "typeset"
                            job["message"] = "Typesetting arabe..."

                            def ts_cb(cur, tot):
                                update_job_progress(job, "typeset", cur, tot, f"Typeset {cur}/{tot} pages", t0)

                            ts_res = await asyncio.to_thread(
                                _call_with_optional_kwarg,
                                run_typeset_sync,
                                target_dir,
                                None,
                                ts_cb,
                                get_job_cancel_event(job),
                                modified_page_indices,
                                async_drive_sync=True,
                            )
                            rendered = ts_res.get("rendered") or []
                            if rendered:
                                with _jobs_lock:
                                    job["completed_pages"].extend(rendered)
                            if req.flagged_only:
                                done_message = (
                                    f"Retraduit {retranslated_bubbles} bulle(s) signalée(s) "
                                    f"sur {len(modified_page_indices or [])} page(s) !"
                                )
                            elif repair_stats_ns is not None:
                                try:
                                    prev_tr_path.unlink(missing_ok=True)
                                except OSError:
                                    pass
                                done_message = (
                                    f"Réparé : {repair_stats_ns['reused_count']} réutilisées, "
                                    f"{repair_stats_ns['newly_translated_needed']} nouvelles traduites, "
                                    f"{repair_stats_ns['recovered_ocr_count']} récupérées par OCR"
                                )

            mark_job_finished(
                job,
                "cancelled" if job["cancelled"] else "done",
                "Annulé" if job["cancelled"] else done_message,
            )
            await asyncio.to_thread(save_jobs_state, True)
            if (
                eff_glossary_mode == "after"
                and req.run_translate
                and not req.flagged_only
                and not job["cancelled"]
            ):
                _spawn_background_glossary_job(
                    req.series or target_dir.name,
                    [target_dir.name],
                    req.lang.value if req.lang else "en",
                )
        except Exception as e:
            mark_job_finished(
                job,
                "cancelled" if job["cancelled"] else "error",
                f"Erreur: {e}",
                error=str(e),
            )
            await asyncio.to_thread(save_jobs_state, True)

    async def _runner():
        try:
            async with series_queue_lock:
                if job["cancelled"]:
                    mark_job_finished(job, "cancelled", "Annulé")
                    await asyncio.to_thread(save_jobs_state, True)
                    return
                mark_job_started(job)
                with _jobs_lock:
                    job["status"] = "running"
                    job["stage"] = "starting"
                await _run_inner()
        finally:
            with _jobs_lock:
                job["_alive"] = False
            await asyncio.to_thread(save_jobs_state, True)

    asyncio.create_task(_runner())
    return {"ok": True, "job_id": job_id}


@router.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str, request: Request):
    initial_payload, _ = serialize_job_snapshot(job_id)
    if initial_payload is None:
        raise HTTPException(status_code=404, detail="Job not found")

    async def _gen():
        while True:
            if await request.is_disconnected():
                break
            payload_str, status = serialize_job_snapshot(job_id)
            if payload_str is None:
                break
            yield f"data: {payload_str}\n\n"
            if status in ("done", "error", "cancelled", "interrupted"):
                break
            await asyncio.sleep(0.4)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    with _jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        cancel_job_state(job)
        if not job.get("_alive"):
            mark_job_finished(job, "cancelled", "Annulé")
    save_jobs_state(force=True)
    return {"ok": True}


@router.post("/api/jobs/{job_id}/pause")
def pause_job(job_id: str):
    with _jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.get("status") not in ("running", "queued"):
            return {"ok": True, "status": job.get("status")}
        job["paused"] = True
        job["status"] = "paused"
        job["message"] = f"En pause — {job.get('message', '')}"
        job["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_jobs_state(force=True)
    return {"ok": True, "status": "paused"}


@router.post("/api/jobs/{job_id}/resume")
async def resume_job(job_id: str):
    with _jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.get("_alive") and job.get("paused"):
            job["paused"] = False
            job["status"] = "running"
            job["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            resumed_in_place = True
        else:
            resumed_in_place = False
            kind = job.get("kind")
            done_set = set(job.get("chapters_done") or [])
            remaining = [f for f in (job.get("folders") or []) if f not in done_set]
            series_val = job.get("series")
            folder_val = job.get("folder")
    if resumed_in_place:
        await asyncio.to_thread(save_jobs_state, True)
        return {"ok": True, "status": "running", "restarted": False}

    if kind == "series_auto_all":
        if not remaining:
            with _jobs_lock:
                if job_id in jobs:
                    jobs[job_id]["status"] = "done"
                    jobs[job_id]["pct"] = 100
                    jobs[job_id]["message"] = "Terminé !"
            await asyncio.to_thread(save_jobs_state, True)
            return {"ok": True, "status": "done", "restarted": False}
        res = await start_series_pipeline_job(
            SeriesPipelineRequest(
                folders=remaining,
                series=series_val,
                lang="auto",
                auto_stitch=True,
                resume=True,
            )
        )
        with _jobs_lock:
            jobs.pop(job_id, None)
        await asyncio.to_thread(save_jobs_state, True)
        return {"ok": True, "status": "running", "restarted": True, "new_job_id": res["job_id"]}

    if folder_val:
        res = await start_pipeline_job(
            PipelineJobRequest(
                folder=folder_val,
                lang="auto",
                series=series_val,
                auto_stitch=True,
                run_ocr=True,
                run_translate=True,
                run_typeset=True,
                stream_pages=True,
                resume=True,
            )
        )
        with _jobs_lock:
            jobs.pop(job_id, None)
        await asyncio.to_thread(save_jobs_state, True)
        return {"ok": True, "status": "running", "restarted": True, "new_job_id": res["job_id"]}

    raise HTTPException(status_code=400, detail="Cannot resume this job")


@router.post("/api/jobs/clear-done")
def clear_done_jobs():
    with _jobs_lock:
        for jid in list(jobs.keys()):
            if jobs[jid].get("status") in ("done", "error", "cancelled"):
                jobs.pop(jid, None)
    save_jobs_state(force=True)
    return {"ok": True}


@router.post("/api/jobs/download-track")
def track_download_job(payload: dict):
    """Create or update a persistent download/installation job for the Jobs tab."""
    jid = (payload.get("job_id") or "").strip() or uuid.uuid4().hex[:12]
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    with _jobs_lock:
        existing = jobs.get(jid)
        if existing is None:
            existing = {
                "job_id": jid,
                "category": "download",
                "kind": "download",
                "series": payload.get("series") or "Téléchargement",
                "folder": payload.get("folder") or "",
                "status": payload.get("status") or "running",
                "stage": "download",
                "message": payload.get("message") or "Téléchargement en cours...",
                "current": int(payload.get("current") or 0),
                "total": max(1, int(payload.get("total") or 1)),
                "pct": int(payload.get("pct") or 0),
                "started_at": round(time.time(), 3),
                "finished_at": None,
                "elapsed_s": 0.0,
                "elapsed_sec": 0.0,
                "step_timings": {},
                "created_at": now_str,
                "updated_at": now_str,
                "cancelled": False,
                "paused": False,
                "_alive": True,
            }
            jobs[jid] = existing
        else:
            for k in ("status", "message", "current", "total", "pct", "series", "folder"):
                if k in payload and payload[k] is not None:
                    existing[k] = payload[k]
            existing["updated_at"] = now_str
            if existing.get("status") in ("done", "error", "cancelled"):
                existing["_alive"] = False
                el = mark_job_finished(existing, str(existing["status"]))
                record_step_timing(existing, "download", el, accumulate=False)
            elif isinstance(existing.get("started_at"), (int, float)) and float(existing["started_at"]) > 0:
                el = max(0.0, round(time.time() - float(existing["started_at"]), 1))
                existing["elapsed_s"] = el
                existing["elapsed_sec"] = el
        job_copy = {k: v for k, v in existing.items() if not k.startswith("_")}
    save_jobs_state(force=True)
    return {"ok": True, "job_id": jid, "job": job_copy}


def _index_existing_captures_sync() -> Dict[str, Path]:
    existing_by_url: Dict[str, Path] = {}
    if CAPTURES_DIR.exists():
        for d in CAPTURES_DIR.iterdir():
            if not d.is_dir():
                continue
            mp = d / "chapter_info.json"
            if mp.exists():
                m = read_capture_json(mp, {}, raise_on_error=False) or {}
                if m.get("url"):
                    existing_by_url[m["url"]] = d
    return existing_by_url


@router.post("/api/jobs/overnight")
async def start_overnight_job(req: OvernightQueueRequest):
    """Overnight multi-series auto-pipeline: discover chapters -> download -> 3x parallel OCR -> collect dataset."""
    urls = [u.strip() for u in req.series_urls if u and u.strip()]
    if not urls:
        raise HTTPException(status_code=400, detail="No series URLs provided")

    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "folder": "overnight_queue",
        "status": "running",
        "stage": "discover",
        "message": f"Discovering chapters for {len(urls)} series...",
        "current": 0,
        "total": len(urls),
        "started_at": None,
        "finished_at": None,
        "elapsed_s": 0.0,
        "elapsed_sec": 0.0,
        "step_timings": {},
        "cancelled": False,
        "paused": False,
        "_alive": True,
        "_cancel_event": threading.Event(),
        "created_at": now_str,
        "updated_at": now_str,
        "error": None,
    }
    with _jobs_lock:
        jobs[job_id] = job
    await asyncio.to_thread(save_jobs_state, True)

    async def _runner():
        try:
            mark_job_started(job)
            existing_by_url = await asyncio.to_thread(_index_existing_captures_sync)

            chapter_tasks: List[dict] = []
            for s_idx, s_url in enumerate(urls):
                if job["cancelled"]:
                    break
                with _jobs_lock:
                    job["message"] = f"Discovering {s_idx + 1}/{len(urls)}: {s_url[:45]}"
                try:
                    res = await list_series_chapters(s_url)
                    chs = res.get("chapters") or []
                    if req.chapters_per_series > 0:
                        chs = chs[:req.chapters_per_series]
                    for ch in chs:
                        chapter_tasks.append({"url": ch["url"], "title": ch.get("title") or "Chapter"})
                except Exception:
                    chapter_tasks.append({"url": s_url, "title": "Chapter"})

            if not chapter_tasks:
                with _jobs_lock:
                    job["status"] = "error"
                    job["message"] = "No chapters found from provided URLs."
                return

            with _jobs_lock:
                job["total"] = len(chapter_tasks)
                job["current"] = 0
                job["stage"] = "download_ocr"

            workers = min(3, max(1, req.ocr_workers), len(chapter_tasks))
            slot_queue: asyncio.Queue = asyncio.Queue()
            for s_id in range(workers):
                slot_queue.put_nowait(s_id)

            done_count = 0
            dl_sem = asyncio.Semaphore(2)

            async def _process_chapter(ch_item: dict):
                nonlocal done_count
                if job["cancelled"]:
                    return
                ch_url = ch_item["url"]
                ch_title = ch_item["title"]

                target_dir = existing_by_url.get(ch_url)
                if target_dir and req.skip_existing and (target_dir / "ocr_bubbles.json").exists():
                    if req.collect_dataset:
                        try:
                            pages = await asyncio.to_thread(
                                read_capture_json, target_dir / "ocr_bubbles.json", None, raise_on_error=False
                            )
                            if pages:
                                await asyncio.to_thread(dm.collect_from_chapter, target_dir, pages)
                        except Exception:
                            pass
                    done_count += 1
                    with _jobs_lock:
                        job["current"] = done_count
                        job["message"] = f"Overnight: {done_count}/{len(chapter_tasks)} (skipped existing)"
                    return

                if not target_dir:
                    async with dl_sem:
                        if job["cancelled"]:
                            return
                        ext_res = await extract_chapter(ch_url)
                        img_urls = ext_res.get("images") or []
                        if not img_urls:
                            done_count += 1
                            with _jobs_lock:
                                job["current"] = done_count
                            return
                        slug = safe_segment(re.sub(r"\s+", "_", ch_title)[:60], "chapter")
                        ts = time.strftime("%Y-%m-%d-%H-%M")
                        folder_name = f"{slug}_{ts}_{uuid.uuid4().hex[:4]}"
                        target_dir = CAPTURES_DIR / folder_name
                        await asyncio.to_thread(target_dir.mkdir, parents=True, exist_ok=True)
                        async with httpx.AsyncClient(follow_redirects=True, timeout=25.0) as client:
                            for idx, im_u in enumerate(img_urls):
                                if job["cancelled"]:
                                    return
                                hdrs = {"Referer": infer_referer(im_u, ch_url)} if infer_referer(im_u, ch_url) else {}
                                try:
                                    r = await client.get(im_u, headers=hdrs)
                                    if r.status_code == 200 and r.content:
                                        img_ext = detect_image_ext(r.content, r.headers.get("content-type", ""), im_u)
                                        await asyncio.to_thread((target_dir / f"{idx + 1:03d}{img_ext}").write_bytes, r.content)
                                except Exception:
                                    pass
                        await asyncio.to_thread(
                            atomic_write_json,
                            target_dir / "chapter_info.json",
                            {
                                "title": ch_title,
                                "url": ch_url,
                                "lang": req.lang,
                                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            },
                        )
                        invalidate_captures_cache(target_dir.name, CAPTURES_DIR)

                slot_id = await slot_queue.get()
                try:
                    if job["cancelled"]:
                        return
                    with _jobs_lock:
                        job["message"] = f"Overnight ({workers}x OCR): {done_count}/{len(chapter_tasks)} — {target_dir.name[:28]}"
                    await asyncio.to_thread(
                        run_ocr_sync,
                        target_dir,
                        OCRRequest(folder=target_dir.name, lang=req.lang, auto_stitch=req.auto_stitch),
                        None,
                        slot_id,
                        get_job_cancel_event(job),
                        1 if workers > 1 else None,
                    )
                    if req.collect_dataset and (target_dir / "ocr_bubbles.json").exists():
                        pages = await asyncio.to_thread(
                            read_capture_json, target_dir / "ocr_bubbles.json", None, raise_on_error=False
                        )
                        if pages:
                            await asyncio.to_thread(dm.collect_from_chapter, target_dir, pages)
                    done_count += 1
                    with _jobs_lock:
                        job["current"] = done_count
                        job["message"] = f"Overnight ({workers}x OCR): {done_count}/{len(chapter_tasks)} done"
                finally:
                    slot_queue.put_nowait(slot_id)

            await asyncio.gather(*(_process_chapter(c) for c in chapter_tasks))
            mark_job_finished(
                job,
                "cancelled" if job["cancelled"] else "done",
                "Cancelled" if job["cancelled"] else f"Overnight queue complete ({done_count}/{len(chapter_tasks)} chapters)!",
            )
        except Exception as e:
            mark_job_finished(
                job,
                "cancelled" if job["cancelled"] else "error",
                f"Error: {e}",
                error=str(e),
            )
        finally:
            with _jobs_lock:
                job["_alive"] = False
            await asyncio.to_thread(save_jobs_state, True)

    asyncio.create_task(_runner())
    return {"ok": True, "job_id": job_id}
