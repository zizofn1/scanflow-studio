"""Turbo overlapped streaming pipeline: OCR + LLM translation + live typesetting."""

import gc
import json
import os
import queue
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from pathlib import Path
from typing import Dict, List, Optional

import gdrive_sync
import vault
from core.captures_cache import invalidate_captures_cache
from core.config import LLAMA_SERVER_URL, VALID_IMG_EXTS
from core.llama_manager import ensure_llm_running
from core.models import PipelineJobRequest, to_translator_lang
from core.pipeline.ocr_stage import (
    _merge_manual_edits_into_page,
    _resolve_ocr_and_canonical_lang,
    cleanup_redundant_raw_images,
    get_ocr_engine,
)
from core.pipeline.progress import _jobs_lock, get_job_cancel_event, record_step_timing, update_job_progress
from core.pipeline.repair_merge import (
    make_engine_crop_ocr_fn,
    match_and_reuse_translations,
    recover_missed_ocr_bubbles,
)
from core.pipeline.translate_stage import _call_translate_one, load_sibling_series_context_card
from core.pipeline.typeset_stage import sync_chapter_to_drive_sync
from core.settings import load_settings
from core.storage import atomic_write_json, folder_lock, natural_sort_key, read_capture_json
from routers.glossaries import resolve_series_glossary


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

    from ocr_engine import resolve_ocr_runtime_plan

    ocr_plan = resolve_ocr_runtime_plan(total_images=0, llm_active=True)
    per_slot_threads = ocr_plan["num_threads"]
    eng0 = get_ocr_engine(
        ocr_lang,
        2500,
        200,
        0.65,
        slot_id=0,
        num_threads=per_slot_threads,
        det_device=ocr_plan["det_device"],
        rec_device=ocr_plan["rec_device"],
        num_streams=ocr_plan["num_streams"],
    )

    ocr_input_dir = target_dir
    stitch_manifest = None
    pct_offset = 0
    ocr_dur_s = 0.0
    typeset_dur_s = 0.0
    ocr_wall_t0: Optional[float] = None
    ocr_wall_counted = False
    translate_t0: Optional[float] = None
    translate_t1: Optional[float] = None
    prep_dir = target_dir / "prepared"
    existing_prep = sorted(
        (p for p in prep_dir.iterdir()
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS),
        key=natural_sort_key,
    ) if prep_dir.exists() else []

    prev_tr_path = target_dir / "prev_translated_bubbles.json"
    is_repair_mode = bool(req.repair_from_prev and prev_tr_path.exists())
    repair_stats: Optional[dict] = None

    if req.resume and existing_prep and not is_repair_mode:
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
        ocr_dur_s += max(0.0, time.time() - stitch_t0)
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
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS and p.stem.lower() != "cover"),
        key=natural_sort_key,
    )
    total_pages = len(files)
    if total_pages == 0:
        return {"ok": True, "total_pages": 0, "total_bubbles": 0}

    out_dir = target_dir / "translated"
    out_dir.mkdir(parents=True, exist_ok=True)
    font_path = find_arabic_font()

    tr_lang = to_translator_lang(resolved_lang)
    series_name = req.series or meta.get("series")
    glossary = resolve_series_glossary(series_name, None)
    eff_ctx_window = tr.resolve_effective_ctx_window(req.ctx_window)
    max_ctx_chars = tr.DEFAULT_MAX_CTX_CHARS
    inherited_card = load_sibling_series_context_card(target_dir, series_name)
    ensure_llm_running()
    pool = tr.ThreadLocalHTTPPool(LLAMA_SERVER_URL)
    srv_info = tr.fetch_server_info(pool)
    model_id = str(srv_info.get("model") or "")
    total_slots = max(1, int(srv_info.get("total_slots") or load_settings().get("llm_slots", 2)))
    eff_llm_workers = max(1, min(int(req.workers), total_slots)) if req.workers else total_slots
    tm_cache_path = tr.ensure_tm_cache_path(tr.DEFAULT_TM_CACHE_PATH)
    tm_cache = tr.load_json_dict(tm_cache_path)
    tm_lock = threading.Lock()

    existing_ocr = read_capture_json(target_dir / "ocr_bubbles.json", None) if (req.resume and not is_repair_mode) else None
    has_resumed_ocr = bool(req.resume and not is_repair_mode and isinstance(existing_ocr, list) and len(existing_ocr) == total_pages)
    existing_tr = read_capture_json(target_dir / "translated_bubbles.json", None) if not is_repair_mode else None
    prev_manual_pages = (
        existing_tr
        if isinstance(existing_tr, list)
        else (read_capture_json(prev_tr_path, None) if is_repair_mode else read_capture_json(target_dir / "ocr_bubbles.json", None))
    )

    seed_texts: List[str] = []
    if has_resumed_ocr and isinstance(existing_ocr, list):
        for pg in existing_ocr:
            for b in pg.get("bubbles", []):
                bt = (b.get("text") or "").strip()
                if bt:
                    seed_texts.append(bt)
    chapter_card = tr.build_chapter_context_card(
        seed_texts,
        glossary,
        prev_card_meta=inherited_card,
    )
    glossary_ar_phrases = tr.extract_glossary_ar_phrases(glossary, chapter_card)

    stream_t0 = time.time()
    pct_span = 100 - pct_offset

    if is_repair_mode and not _cancelled():
        from ocr_engine import load_image_safe

        rep_plan = resolve_ocr_runtime_plan(total_images=total_pages, llm_active=True)
        repair_engines = [eng0]
        for s_id in range(1, rep_plan["workers"]):
            repair_engines.append(
                get_ocr_engine(
                    ocr_lang,
                    2500,
                    200,
                    0.65,
                    slot_id=s_id,
                    num_threads=rep_plan["num_threads"],
                    det_device=rep_plan["det_device"],
                    rec_device=rep_plan["rec_device"],
                    num_streams=rep_plan["num_streams"],
                )
            )
        rep_q: queue.Queue = queue.Queue()
        for e in repair_engines:
            rep_q.put(e)

        def _rep_ocr_one(path_str: str) -> dict:
            if _cancelled():
                raise RuntimeError("Job cancelled by user")
            eng_item = rep_q.get()
            try:
                if _cancelled():
                    raise RuntimeError("Job cancelled by user")
                return eng_item.process_image(path_str, None)
            finally:
                rep_q.put(eng_item)

        all_ocr_pages: List[Optional[dict]] = [None] * total_pages
        repair_ocr_t0 = time.time()
        with ThreadPoolExecutor(max_workers=len(repair_engines)) as rep_ex:
            rep_futs = [rep_ex.submit(_rep_ocr_one, str(f_path)) for f_path in files]
            for i, rf in enumerate(rep_futs):
                if _cancelled():
                    break
                update_job_progress(
                    job, "ocr", i, total_pages,
                    f"Réparation OCR Page {i + 1}/{total_pages}...",
                    stream_t0, pct_offset, max(10, pct_span // 2),
                )
                p_res = rf.result()
                p_res["image"] = str(files[i])
                all_ocr_pages[i] = p_res
        ocr_dur_s += max(0.0, time.time() - repair_ocr_t0)

        if not _cancelled() and all(p is not None for p in all_ocr_pages):
            prev_pages = read_capture_json(prev_tr_path, []) or []
            update_job_progress(
                job, "repair", total_pages, total_pages,
                "Alignement & récupération OCR des bulles manquantes...",
                stream_t0, pct_offset, max(10, pct_span // 2),
            )
            alignment = match_and_reuse_translations(prev_pages, all_ocr_pages)  # type: ignore[arg-type]
            repair_stats = recover_missed_ocr_bubbles(
                prev_pages,
                all_ocr_pages,  # type: ignore[arg-type]
                alignment,
                lambda p_idx: load_image_safe(str(files[p_idx])),
                make_engine_crop_ocr_fn(eng0),
            )
            atomic_write_json(target_dir / "ocr_bubbles.json", all_ocr_pages)
            if ocr_input_dir != target_dir:
                cleanup_redundant_raw_images(target_dir)
            existing_ocr = all_ocr_pages
            has_resumed_ocr = True
            with _jobs_lock:
                job["repair_stats"] = repair_stats

    ocr_pages_snapshot: List[Optional[dict]] = [None] * total_pages
    ocr_saved_to_disk = has_resumed_ocr
    translated_pages: List[dict] = []
    dialogue_history: List[str] = []
    flat_idx = 0
    flat_results: List[dict] = []
    card_seeded_from_p0 = bool(seed_texts)

    enqueued_pages: Dict[int, tuple] = {}
    dedup_futs: Dict[tuple, Future] = {}
    next_enq_idx = 0

    ocr_engines = [eng0]
    if not has_resumed_ocr and total_pages >= 2:
        stream_plan = resolve_ocr_runtime_plan(total_images=total_pages, llm_active=True)
        for s_id in range(1, stream_plan["workers"]):
            ocr_engines.append(
                get_ocr_engine(
                    ocr_lang,
                    2500,
                    200,
                    0.65,
                    slot_id=s_id,
                    num_threads=stream_plan["num_threads"],
                    det_device=stream_plan["det_device"],
                    rec_device=stream_plan["rec_device"],
                    num_streams=stream_plan["num_streams"],
                )
            )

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

            ocr_wall_t0 = time.time()
            for i, f_path in enumerate(files):
                if _cancelled():
                    break
                ocr_futs[i] = ocr_ex.submit(_ocr_worker, str(f_path))

        def _llm_worker(g_idx: int, txt: str, eff_ctx: list, b_lang: str, use_ctx: bool):
            if _cancelled():
                raise RuntimeError("Job cancelled by user")
            return _call_translate_one(
                tr.translate_one_instrumented,
                pool, g_idx, txt, eff_ctx, b_lang, use_ctx, max_ctx_chars,
                glossary, tm_cache, tm_lock, model=model_id, chapter_card=chapter_card,
            )

        def _enqueue_page_for_llm(p_idx: int, page_ocr_raw: dict) -> None:
            nonlocal ocr_saved_to_disk, flat_idx, chapter_card, glossary_ar_phrases, card_seeded_from_p0, ocr_wall_counted, translate_t0
            if _cancelled():
                return
            f_path = files[p_idx]
            page_ocr = json.loads(json.dumps(page_ocr_raw))
            page_ocr["image"] = str(f_path)
            if not req.overwrite_manual_edits and isinstance(prev_manual_pages, list) and p_idx < len(prev_manual_pages):
                _merge_manual_edits_into_page(page_ocr, prev_manual_pages[p_idx])
            ocr_pages_snapshot[p_idx] = json.loads(json.dumps(page_ocr))

            if not card_seeded_from_p0:
                p0_texts = [(b.get("text") or "").strip() for b in page_ocr.get("bubbles", []) if (b.get("text") or "").strip()]
                if p0_texts:
                    chapter_card = tr.build_chapter_context_card(p0_texts, glossary, prev_card_meta=inherited_card)
                    glossary_ar_phrases = tr.extract_glossary_ar_phrases(glossary, chapter_card)
                    card_seeded_from_p0 = True

            if not ocr_saved_to_disk and all(x is not None for x in ocr_pages_snapshot):
                atomic_write_json(target_dir / "ocr_bubbles.json", ocr_pages_snapshot)
                ocr_saved_to_disk = True
                if ocr_wall_t0 is not None and not ocr_wall_counted:
                    ocr_dur_s += max(0.0, time.time() - ocr_wall_t0)
                    ocr_wall_counted = True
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
                    pt = (pb.get("text") or "").strip()
                    if tr.is_dialogue_context_worthy(pt):
                        dialogue_history.append(pt)
                    flat_idx += 1
                enqueued_pages[p_idx] = (f_path, prev_page, True, [], [])
                return

            bubbles = page_ocr.get("bubbles", [])
            page_tasks = []
            bubble_futs: List[Future] = []
            for b_idx, bubble in enumerate(bubbles):
                txt = (bubble.get("text") or "").strip()
                raw_script = (bubble.get("script") or "").strip()
                b_lang = to_translator_lang(raw_script) if raw_script else tr_lang
                prev_ctx = dialogue_history[-eff_ctx_window:] if eff_ctx_window > 0 else []
                use_ctx = bool(prev_ctx) and eff_ctx_window > 0
                eff_ctx = tuple(prev_ctx) if use_ctx else ()
                g_idx = flat_idx
                flat_idx += 1
                if tr.is_dialogue_context_worthy(txt):
                    dialogue_history.append(txt)

                if bubble.get("reused_from_prev") and (
                    str(bubble.get("translation") or "").strip() or bool(bubble.get("skip"))
                ):
                    continue
                if not req.overwrite_manual_edits and bubble.get("edited_by") == "user":
                    continue

                dedup_key = (b_lang, txt, eff_ctx)
                fut = dedup_futs.get(dedup_key)
                if fut is None:
                    if _cancelled():
                        break
                    if translate_t0 is None:
                        translate_t0 = time.time()
                    fut = llm_ex.submit(_llm_worker, g_idx, txt, list(eff_ctx), b_lang, use_ctx)
                    dedup_futs[dedup_key] = fut
                page_tasks.append((g_idx, b_idx, txt, list(eff_ctx), b_lang, use_ctx))
                bubble_futs.append(fut)

            enqueued_pages[p_idx] = (f_path, page_ocr, False, page_tasks, bubble_futs)

        def _drain_ready_ocr(block_until_idx: int = -1) -> None:
            nonlocal next_enq_idx
            while next_enq_idx < total_pages and not _cancelled():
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
            while job.get("paused") and not _cancelled():
                with _jobs_lock:
                    job["status"] = "paused"
                time.sleep(0.4)
            if _cancelled():
                break
            with _jobs_lock:
                if job.get("status") == "paused":
                    job["status"] = "running"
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
                with _jobs_lock:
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

            while bubble_futs and not _cancelled():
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

            if _cancelled():
                break

            task_by_bidx = {
                b_idx: ((g_idx, b_idx, txt, p_ctx, b_lang, use_ctx), bf)
                for (g_idx, b_idx, txt, p_ctx, b_lang, use_ctx), bf in zip(page_tasks, bubble_futs)
            }
            for b_idx, bubble in enumerate(bubbles):
                if _cancelled():
                    break
                entry = task_by_bidx.get(b_idx)
                if entry is None:
                    flat_results.append({
                        "src": (bubble.get("text") or "").strip(),
                        "ar": (bubble.get("translation") or "").strip(),
                    })
                    continue
                (g_idx, _b_idx, txt, _p_ctx, b_lang, use_ctx), bf = entry
                base_res = bf.result()
                res = dict(base_res) if base_res else None
                if use_ctx and res and not res.get("bypassed") and not res.get("cache_hit") and res.get("error") is None:
                    for prev_r in flat_results[max(0, len(flat_results) - eff_ctx_window):]:
                        if prev_r and tr.has_context_bleed(prev_r["ar"], res["ar"], prev_r["src"], res["src"], glossary_ar_phrases):
                            res = _call_translate_one(
                                tr.translate_one_instrumented,
                                pool, g_idx, txt, [], b_lang, False, max_ctx_chars,
                                glossary, None, None, model=model_id, chapter_card=chapter_card,
                            )
                            if res["ar"].strip() and not res.get("needs_review"):
                                with tm_lock:
                                    tm_cache[tr.tm_key(b_lang, txt, model=model_id)] = tr.make_tm_entry(
                                        txt, res["ar"], lang=b_lang, model=model_id
                                    )
                            break
                bubble["translation"] = res["ar"] if res else ""
                bubble["needs_review"] = bool(res.get("needs_review")) if res else True
                bubble["is_sfx"] = bool(res.get("is_sfx")) if res else False
                if req.overwrite_manual_edits:
                    bubble.pop("edited_by", None)
                tr.apply_glossary_compliance_guard(bubble, glossary)
                flat_results.append(res or {"src": txt, "ar": ""})
            if translate_t0 is not None:
                translate_t1 = time.time()

            if _cancelled():
                break

            _drain_ready_ocr(block_until_idx=-1)
            t_ts = time.time()
            render_translated_image(page_ocr, str(out_file), font_path)
            typeset_dur_s += max(0.0, time.time() - t_ts)
            translated_pages.append(page_ocr)

            atomic_write_json(target_dir / "translated_bubbles.json", translated_pages)

            with _jobs_lock:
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

        if not ocr_saved_to_disk and not _cancelled():
            ready_ocr = [p for p in ocr_pages_snapshot if p is not None]
            if len(ready_ocr) == total_pages:
                atomic_write_json(target_dir / "ocr_bubbles.json", ready_ocr)
                if ocr_input_dir != target_dir:
                    cleanup_redundant_raw_images(target_dir)
    finally:
        if ocr_wall_t0 is not None and not ocr_wall_counted:
            ocr_dur_s += max(0.0, time.time() - ocr_wall_t0)
            ocr_wall_counted = True
        if ocr_dur_s > 0:
            record_step_timing(job, "ocr", ocr_dur_s)
        if translate_t0 is not None and translate_t1 is not None:
            record_step_timing(job, "translate", max(0.0, translate_t1 - translate_t0))
        if typeset_dur_s > 0:
            record_step_timing(job, "typeset", typeset_dur_s)
        for f_ocr in ocr_futs:
            if f_ocr is not None:
                f_ocr.cancel()
        for f_llm in dedup_futs.values():
            f_llm.cancel()
        if ocr_ex is not None:
            ocr_ex.shutdown(wait=False, cancel_futures=True)
        llm_ex.shutdown(wait=False, cancel_futures=True)
        pool.close()
        gc.collect()

    tr.save_json_dict(tm_cache_path, tm_cache)
    if not _cancelled() and len(translated_pages) == total_pages:
        final_texts = [
            (b.get("text") or "").strip()
            for pg in translated_pages
            for b in pg.get("bubbles", [])
            if (b.get("text") or "").strip()
        ]
        final_card = tr.build_chapter_context_card(final_texts, glossary, prev_card_meta=inherited_card)
        if final_card.entity_map:
            with folder_lock(target_dir):
                cur_meta = read_capture_json(meta_path, {}) or {}
                if isinstance(cur_meta, dict):
                    cur_meta["context_card"] = final_card.to_metadata_dict()
                    atomic_write_json(meta_path, cur_meta)
    if is_repair_mode and not _cancelled() and len(translated_pages) == total_pages:
        try:
            prev_tr_path.unlink(missing_ok=True)
        except OSError:
            pass
    vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    invalidate_captures_cache(target_dir.name)
    if not _cancelled() and len(translated_pages) == total_pages and gdrive_sync.is_authorized():
        try:
            with _jobs_lock:
                job["message"] = "Vérification OCR (AR) & envoi Google Drive..."
            d_res = sync_chapter_to_drive_sync(target_dir, expect_translated=True, force=False)
            if not d_res.get("ok"):
                with _jobs_lock:
                    job["message"] = f"Traduction terminée · Drive bloqué ({d_res.get('reason', 'vérif. échouée')})"
        except Exception:
            pass
    return {
        "ok": True,
        "total_pages": len(translated_pages),
        "total_bubbles": sum(p.get("num_bubbles", 0) for p in translated_pages),
        **({"repair_stats": repair_stats} if repair_stats is not None else {}),
    }
