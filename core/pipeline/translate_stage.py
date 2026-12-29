"""Batch translation stage for chapter OCR bubbles."""

import inspect
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import vault
from core.captures_cache import invalidate_captures_cache
from core.config import LLAMA_SERVER_URL, VALID_IMG_EXTS
from core.llama_manager import ensure_llm_running
from core.models import LangEnum, TranslateRequest, resolve_lang, to_translator_lang
from core.pipeline.ocr_stage import _merge_manual_edits_into_pages
from core.settings import load_settings
from core.storage import atomic_write_json, folder_lock, read_capture_json
from routers.glossaries import resolve_series_glossary


def _accepts_kwarg(fn: Any, kw: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if kw in sig.parameters:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def _call_translate_one(fn: Any, *args: Any, model: str = "", chapter_card: Any = None) -> dict:
    """Invoke translator.translate_one_instrumented safely even when monkeypatched in unit tests."""
    kwargs: Dict[str, Any] = {"model": model}
    if chapter_card is not None and _accepts_kwarg(fn, "chapter_card"):
        kwargs["chapter_card"] = chapter_card
    if chapter_card is not None and _accepts_kwarg(fn, "force_unified_prefix"):
        kwargs["force_unified_prefix"] = True
    return fn(*args, **kwargs)


def load_sibling_series_context_card(target_dir: Path, series_name: Optional[str]) -> Optional[dict]:
    """Load context_card entities from this chapter or up to 8 recent sibling chapters of the same series."""
    merged_entities: Dict[str, Any] = {}
    own_meta = read_capture_json(target_dir / "chapter_info.json", {}) or {}
    own_card = own_meta.get("context_card") if isinstance(own_meta, dict) else None
    if isinstance(own_card, dict) and isinstance(own_card.get("entities"), dict):
        merged_entities.update(own_card["entities"])

    clean_series = (series_name or "").strip().lower()
    if clean_series and target_dir.parent.exists():
        try:
            siblings = [
                d for d in target_dir.parent.iterdir()
                if d.is_dir() and d.resolve() != target_dir.resolve()
            ]
            siblings.sort(key=lambda d: d.stat().st_mtime, reverse=True)
            for sib in siblings[:8]:
                try:
                    sib_meta = read_capture_json(sib / "chapter_info.json", {}) or {}
                except Exception:
                    continue
                if not isinstance(sib_meta, dict):
                    continue
                if str(sib_meta.get("series") or "").strip().lower() != clean_series:
                    continue
                sib_card = sib_meta.get("context_card")
                if isinstance(sib_card, dict) and isinstance(sib_card.get("entities"), dict):
                    for k, v in sib_card["entities"].items():
                        if k and k not in merged_entities:
                            merged_entities[k] = v
        except Exception:
            pass

    if not merged_entities:
        return None
    return {"version": 1, "entities": merged_entities}


def run_translate_sync(
    target_dir: Path,
    req: TranslateRequest,
    progress_cb=None,
    cancel_check=None,
    cancel_event: Optional[threading.Event] = None,
    *,
    pack_vault: bool = True,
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
    out_json = target_dir / "translated_bubbles.json"
    if req.flagged_only:
        if out_json.exists():
            pages = read_capture_json(out_json, [])
        elif ocr_path.exists():
            pages = read_capture_json(ocr_path, [])
        else:
            raise FileNotFoundError("translated_bubbles.json and ocr_bubbles.json missing — run OCR/Translate first.")
    else:
        if not ocr_path.exists():
            raise FileNotFoundError("ocr_bubbles.json missing — run OCR first.")
        pages = read_capture_json(ocr_path, [])

    meta = read_capture_json(target_dir / "chapter_info.json", {}) or {}
    resolved = resolve_lang(req.lang, allow_auto=True)
    if resolved is LangEnum.AUTO:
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
    series_name = req.series or meta.get("series")
    glossary = resolve_series_glossary(series_name, req.glossary_path)
    if not req.flagged_only and not req.overwrite_manual_edits:
        existing_tr = read_capture_json(out_json, None)
        if isinstance(existing_tr, list):
            _merge_manual_edits_into_pages(pages, existing_tr)

    eff_ctx_window = tr.resolve_effective_ctx_window(req.ctx_window)
    max_ctx_chars = tr.DEFAULT_MAX_CTX_CHARS

    all_bubble_texts: List[str] = []
    existing_pairs: List[Tuple[str, str]] = []
    for page in pages:
        for bubble in page.get("bubbles", []):
            b_txt = (bubble.get("text") or "").strip()
            if b_txt:
                all_bubble_texts.append(b_txt)
            b_ar = (bubble.get("translation") or "").strip()
            if b_txt and b_ar and (bubble.get("edited_by") == "user" or bubble.get("reused_from_prev")):
                existing_pairs.append((b_txt, b_ar))

    inherited_card = load_sibling_series_context_card(target_dir, series_name)
    chapter_card = tr.build_chapter_context_card(
        all_bubble_texts,
        glossary,
        prev_card_meta=inherited_card,
        existing_pairs=existing_pairs,
    )
    glossary_ar_phrases = tr.extract_glossary_ar_phrases(glossary, chapter_card)

    tasks = []
    dialogue_history: List[str] = []
    flat_idx = 0
    for p_idx, page in enumerate(pages):
        for b_idx, bubble in enumerate(page.get("bubbles", [])):
            txt = (bubble.get("text") or "").strip()
            raw_script = (bubble.get("script") or "").strip()
            b_lang = to_translator_lang(raw_script) if raw_script else tr_lang
            prev_ctx = dialogue_history[-eff_ctx_window:] if eff_ctx_window > 0 else []
            keep_for_ctx = tr.is_dialogue_context_worthy(txt)
            if req.flagged_only:
                is_eligible = (
                    bool(bubble.get("needs_review"))
                    and bubble.get("edited_by") != "user"
                    and not bool(bubble.get("skip"))
                )
                if not is_eligible:
                    if keep_for_ctx:
                        dialogue_history.append(txt)
                    flat_idx += 1
                    continue
            elif bubble.get("reused_from_prev") and (
                str(bubble.get("translation") or "").strip() or bool(bubble.get("skip"))
            ):
                if keep_for_ctx:
                    dialogue_history.append(txt)
                flat_idx += 1
                continue
            elif not req.overwrite_manual_edits and bubble.get("edited_by") == "user":
                if keep_for_ctx:
                    dialogue_history.append(txt)
                flat_idx += 1
                continue
            tasks.append((flat_idx, p_idx, b_idx, txt, prev_ctx, b_lang))
            if keep_for_ctx:
                dialogue_history.append(txt)
            flat_idx += 1

    if req.flagged_only and not tasks:
        return {
            "ok": True,
            "folder": target_dir.name,
            "pages": pages,
            "total_bubbles": sum(p.get("num_bubbles", len(p.get("bubbles", []))) for p in pages),
            "retranslated_bubbles": 0,
            "modified_page_indices": [],
            "flagged_only": True,
        }

    bypass_tm = bool(req.bypass_tm_cache or req.flagged_only)
    modified_page_indices = sorted({p_idx for (_g_idx, p_idx, _b_idx, _, _, _) in tasks})

    srv_url = (req.server or LLAMA_SERVER_URL).rstrip("/")
    if srv_url in (LLAMA_SERVER_URL.rstrip("/"), "http://127.0.0.1:8080", "http://localhost:8080"):
        ensure_llm_running()

    pool = tr.ThreadLocalHTTPPool(req.server)
    try:
        srv_info = tr.fetch_server_info(pool)
        model_id = str(srv_info.get("model") or "")
        total_slots = max(1, int(srv_info.get("total_slots") or load_settings().get("llm_slots", 2)))
        eff_llm_workers = max(1, min(int(req.workers), total_slots)) if req.workers else total_slots
        tm_cache_path = tr.ensure_tm_cache_path(tr.DEFAULT_TM_CACHE_PATH)
        tm_cache = tr.load_json_dict(tm_cache_path)
        tm_lock = threading.Lock()

        if tasks:
            results: List[Optional[dict]] = [None] * len(tasks)
            unique_groups: Dict[tuple, List[int]] = {}
            unique_reps: Dict[tuple, tuple] = {}
            for task_idx, (_g_idx, _p, _b, txt, prev_ctx, b_lang) in enumerate(tasks):
                eff_ctx = tuple(prev_ctx) if (eff_ctx_window > 0 and prev_ctx) else ()
                key = (b_lang, txt.strip(), eff_ctx)
                if key not in unique_groups:
                    unique_groups[key] = [task_idx]
                    unique_reps[key] = (task_idx, txt, list(eff_ctx), b_lang)
                else:
                    unique_groups[key].append(task_idx)

            def _run_one(rep: tuple):
                if _cancelled():
                    raise RuntimeError("Job cancelled by user")
                return _call_translate_one(
                    tr.translate_one_instrumented,
                    pool,
                    rep[0],
                    rep[1],
                    rep[2],
                    rep[3],
                    bool(rep[2]),
                    max_ctx_chars,
                    glossary,
                    None if bypass_tm else tm_cache,
                    None if bypass_tm else tm_lock,
                    model=model_id,
                    chapter_card=chapter_card,
                )

            ex = ThreadPoolExecutor(max_workers=min(eff_llm_workers, max(1, len(unique_reps))))
            fut_map = {}
            try:
                for key, rep in unique_reps.items():
                    if _cancelled():
                        raise RuntimeError("Job cancelled by user")
                    fut_map[ex.submit(_run_one, rep)] = key
                done = 0
                for fut in as_completed(fut_map):
                    if _cancelled():
                        raise RuntimeError("Job cancelled by user")
                    key = fut_map[fut]
                    base_res = fut.result()
                    if bypass_tm and base_res and base_res.get("ar", "").strip() and not base_res.get("needs_review"):
                        rep_b_lang = key[0]
                        with tm_lock:
                            tm_cache[tr.tm_key(rep_b_lang, base_res["src"], model=model_id)] = tr.make_tm_entry(
                                base_res["src"], base_res["ar"], lang=rep_b_lang, model=model_id
                            )
                    for idx_copy in unique_groups[key]:
                        r_copy = dict(base_res)
                        r_copy["id"] = idx_copy
                        results[idx_copy] = r_copy
                        done += 1
                    if progress_cb:
                        progress_cb(done, len(tasks))
            finally:
                for pending in fut_map:
                    pending.cancel()
                ex.shutdown(wait=False, cancel_futures=True)

            if not req.flagged_only and eff_ctx_window > 0 and len(results) > 1:
                if _cancelled():
                    raise RuntimeError("Job cancelled by user")
                bleed_indices = []
                for i in range(1, len(results)):
                    cur = results[i]
                    if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                        continue
                    for j in range(max(0, i - eff_ctx_window), i):
                        if tasks[i][0] - tasks[j][0] > eff_ctx_window + 2:
                            continue
                        prev = results[j]
                        if prev and tr.has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"], glossary_ar_phrases):
                            bleed_indices.append(i)
                            break
                if bleed_indices:
                    def _fix_one(idx_i: int):
                        if _cancelled():
                            raise RuntimeError("Job cancelled by user")
                        return _call_translate_one(
                            tr.translate_one_instrumented,
                            pool, idx_i, results[idx_i]["src"], [], tasks[idx_i][5],
                            False, max_ctx_chars, glossary, None, None,
                            model=model_id, chapter_card=chapter_card,
                        )

                    ex_fix = ThreadPoolExecutor(max_workers=min(eff_llm_workers, len(bleed_indices)))
                    fix_map = {}
                    try:
                        for i in bleed_indices:
                            if _cancelled():
                                raise RuntimeError("Job cancelled by user")
                            fix_map[ex_fix.submit(_fix_one, i)] = i
                        for fut in as_completed(fix_map):
                            if _cancelled():
                                raise RuntimeError("Job cancelled by user")
                            i = fix_map[fut]
                            fixed = fut.result()
                            results[i] = fixed
                            if fixed["ar"].strip() and not fixed["needs_review"]:
                                with tm_lock:
                                    tm_cache[tr.tm_key(tasks[i][5], fixed["src"], model=model_id)] = tr.make_tm_entry(
                                        fixed["src"], fixed["ar"], lang=tasks[i][5], model=model_id
                                    )
                    finally:
                        for pending in fix_map:
                            pending.cancel()
                        ex_fix.shutdown(wait=False, cancel_futures=True)

            for task_idx, (_g_idx, p_idx, b_idx, _, _, _) in enumerate(tasks):
                res = results[task_idx]
                bubble = pages[p_idx]["bubbles"][b_idx]
                bubble["translation"] = res["ar"] if res else ""
                bubble["needs_review"] = bool(res.get("needs_review")) if res else True
                bubble["is_sfx"] = bool(res.get("is_sfx")) if res else False
                if bubble["needs_review"] and res and res.get("review_reason"):
                    bubble["review_reason"] = str(res["review_reason"])
                elif not bubble["needs_review"]:
                    bubble.pop("review_reason", None)
                if req.overwrite_manual_edits and not req.flagged_only:
                    bubble.pop("edited_by", None)
                tr.apply_glossary_compliance_guard(bubble, glossary)

        atomic_write_json(out_json, pages)
        info_path = target_dir / "chapter_info.json"
        if (not req.flagged_only or info_path.exists()) and chapter_card.entity_map:
            with folder_lock(target_dir):
                cur_meta = read_capture_json(info_path, {}) or {}
                if isinstance(cur_meta, dict):
                    cur_meta["context_card"] = chapter_card.to_metadata_dict()
                    atomic_write_json(info_path, cur_meta)
        tr.save_json_dict(tm_cache_path, tm_cache)
    finally:
        pool.close()
    if pack_vault:
        vault.pack_chapter_vault(target_dir, VALID_IMG_EXTS)
    invalidate_captures_cache(target_dir.name)
    return {
        "ok": True,
        "folder": target_dir.name,
        "pages": pages,
        "total_bubbles": sum(p.get("num_bubbles", len(p.get("bubbles", []))) for p in pages),
        "retranslated_bubbles": len(tasks),
        "modified_page_indices": modified_page_indices,
        "flagged_only": bool(req.flagged_only),
    }
