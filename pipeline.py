"""
pipeline.py — End-to-end Webtoon/Manhwa chapter pipeline:
  OCR (OpenVINO) -> Translate (llama-server + glossary + TM cache) -> Review HTML -> Typeset (Arabic)

Examples:
  python pipeline.py --folder data/captures/My_Manhwa_Ch01 --lang korean --series my_manhwa
  python pipeline.py --folder data/captures/My_Manhwa_Ch01 --skip-ocr --skip-translate
"""

import argparse
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional

import translator as tr
from core.models import resolve_lang, to_ocr_lang, to_translator_lang
from typesetter import find_arabic_font, render_translated_image


def _translator_glossary(raw: Dict[str, object]) -> Dict[str, object]:
    flat = raw.get("flat_map")
    if not isinstance(flat, dict):
        return raw
    result: Dict[str, object] = dict(flat)
    terms = raw.get("terms")
    if isinstance(terms, dict):
        result.update(terms)
    characters = raw.get("characters")
    if isinstance(characters, dict):
        for source, value in characters.items():
            if isinstance(value, dict) and value.get("ar"):
                result[str(source)] = {
                    "ar": value["ar"],
                    "gender": value.get("gender", "unknown"),
                }
    return result


def resolve_glossary(series: Optional[str], glossary_path: Optional[str]) -> Dict[str, object]:
    if glossary_path:
        return _translator_glossary(tr.load_json_dict(glossary_path))
    if series:
        p = Path("glossaries") / f"{series}.json"
        if p.exists():
            print(f"[Glossary] Loaded series glossary: {p}")
            return _translator_glossary(tr.load_json_dict(str(p)))
    if Path("glossary.json").exists():
        print("[Glossary] Loaded default glossary: glossary.json")
        return _translator_glossary(tr.load_json_dict("glossary.json"))
    return {}


def run_ocr_stage(
    folder: str,
    ocr_lang: str,
    debug_dir: str,
    out_json: Path,
    auto_stitch: bool = True,
    prepared_dir: Optional[str] = None,
) -> List[dict]:
    from ocr_engine import OCRConfig, WebtoonOCREngine
    import smart_stitcher as ss

    print(f"\n[1/3] OCR ({ocr_lang}) -> {folder} (auto_stitch={auto_stitch})")
    t0 = time.perf_counter()
    eng = WebtoonOCREngine(OCRConfig(lang=ocr_lang, device="CPU"))

    ocr_input_dir = folder
    if auto_stitch:
        prep_dir = prepared_dir or str(Path(folder) / "prepared")
        det_fn = ss.make_rapidocr_text_det_fn(eng)
        manifest = ss.stitch_and_slice_chapter(folder, prep_dir, text_det_fn=det_fn)
        if manifest.get("prepared_count", 0) > 0:
            ocr_input_dir = prep_dir
            print(f"  [Stitch] {manifest['source_count']} raw -> {manifest['prepared_count']} seamless slices (w={manifest['dominant_width']}px)")

    pages = eng.process_folder(ocr_input_dir, debug_dir=debug_dir)
    out_json.write_text(json.dumps(pages, ensure_ascii=False, indent=2), encoding="utf-8")
    total_b = sum(p.get("num_bubbles", 0) for p in pages)
    print(f"  Done: {len(pages)} pages, {total_b} bubbles ({time.perf_counter() - t0:.1f}s) -> {out_json}")
    return pages


def run_translate_stage(
    pages: List[dict],
    tr_lang: str,
    server: str,
    workers: int,
    ctx_window: int,
    max_ctx_chars: int,
    glossary: Dict[str, object],
    tm_cache_path: Optional[str],
    out_json: Path,
) -> List[dict]:
    tr_lang = to_translator_lang(tr_lang)
    print(f"\n[2/3] Translate ({tr_lang}) -> {server} (workers={workers})")
    t0 = time.perf_counter()
    pool = tr.ThreadLocalHTTPPool(server)
    try:
        info = tr.fetch_server_info(pool)
        model_id = info.get("model", "")
        print(f"  Server: {info}")

        resolved_tm_path = tr.ensure_tm_cache_path(tm_cache_path) if tm_cache_path else None
        tm_cache = tr.load_json_dict(resolved_tm_path) if resolved_tm_path else None
        tm_lock = threading.Lock() if tm_cache is not None else None

        eff_ctx_window = tr.resolve_effective_ctx_window(ctx_window)
        all_texts = [
            (b.get("text") or "").strip()
            for page in pages
            for b in page.get("bubbles", [])
            if (b.get("text") or "").strip()
        ]
        chapter_card = tr.build_chapter_context_card(all_texts, glossary)
        glossary_ar_phrases = tr.extract_glossary_ar_phrases(glossary, chapter_card)

        # Flatten all bubbles with (global_idx, page_idx, bubble_idx, text, prev_ctx, bubble_lang)
        tasks = []
        dialogue_history: List[str] = []
        flat_idx = 0
        for p_idx, page in enumerate(pages):
            for b_idx, bubble in enumerate(page.get("bubbles", [])):
                txt = (bubble.get("text") or "").strip()
                raw_script = (bubble.get("script") or "").strip()
                b_lang = to_translator_lang(raw_script) if raw_script else tr_lang
                prev_ctx = dialogue_history[-eff_ctx_window:] if eff_ctx_window > 0 else []
                tasks.append((flat_idx, p_idx, b_idx, txt, prev_ctx, b_lang))
                if tr.is_dialogue_context_worthy(txt):
                    dialogue_history.append(txt)
                flat_idx += 1

        if not tasks:
            print("  No bubbles to translate.")
            out_json.write_text(json.dumps(pages, ensure_ascii=False, indent=2), encoding="utf-8")
            return pages

        results: List[Optional[dict]] = [None] * len(tasks)
        unique_groups: Dict[tuple, List[int]] = {}
        unique_reps: Dict[tuple, tuple] = {}
        for g_idx, _p_idx, _b_idx, txt, prev_ctx, b_lang in tasks:
            eff_ctx = tuple(prev_ctx) if (eff_ctx_window > 0 and prev_ctx) else ()
            key = (b_lang, txt.strip(), eff_ctx)
            if key not in unique_groups:
                unique_groups[key] = [g_idx]
                unique_reps[key] = (g_idx, txt, list(eff_ctx), b_lang)
            else:
                unique_groups[key].append(g_idx)

        with ThreadPoolExecutor(max_workers=min(workers, max(1, len(unique_reps)))) as ex:
            fut_map = {
                ex.submit(
                    tr.translate_one_instrumented,
                    pool, rep[0], rep[1], rep[2], rep[3], bool(rep[2]), max_ctx_chars,
                    glossary, tm_cache, tm_lock, model=model_id,
                    chapter_card=chapter_card, force_unified_prefix=True,
                ): key
                for key, rep in unique_reps.items()
            }
            done = 0
            for fut in as_completed(fut_map):
                key = fut_map[fut]
                base_res = fut.result()
                for idx_copy in unique_groups[key]:
                    r_copy = dict(base_res)
                    r_copy["id"] = idx_copy
                    results[idx_copy] = r_copy
                    done += 1
                if done % 15 == 0 or done == len(tasks):
                    print(f"  Progress: {done}/{len(tasks)} ({time.perf_counter() - t0:.1f}s)", flush=True)

        # Post-pass context bleed check (parallel + visible logging)
        bleed_fixes = 0
        if eff_ctx_window > 0 and len(results) > 1:
            bleed_indices = []
            for i in range(1, len(results)):
                cur = results[i]
                if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                    continue
                for j in range(max(0, i - eff_ctx_window), i):
                    prev = results[j]
                    if prev and tr.has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"], glossary_ar_phrases):
                        bleed_indices.append(i)
                        break
            if bleed_indices:
                bleed_fixes = len(bleed_indices)
                print(f"  [Bleed-fix] Retrying {bleed_fixes} flagged bubble(s) in parallel...", flush=True)
                with ThreadPoolExecutor(max_workers=min(workers, bleed_fixes)) as ex:
                    fix_map = {
                        ex.submit(
                            tr.translate_one_instrumented,
                            pool, i, results[i]["src"], [], tasks[i][5], False, max_ctx_chars,
                            glossary, None, None, model=model_id,
                            chapter_card=chapter_card, force_unified_prefix=True,
                        ): i
                        for i in bleed_indices
                    }
                    for fut in as_completed(fix_map):
                        i = fix_map[fut]
                        fixed = fut.result()
                        results[i] = fixed
                        if tm_cache is not None and fixed["ar"].strip() and not fixed["needs_review"]:
                            with tm_lock:
                                tm_cache[tr.tm_key(tasks[i][5], fixed["src"], model=model_id)] = tr.make_tm_entry(
                                    fixed["src"], fixed["ar"], lang=tasks[i][5], model=model_id
                                )

        for g_idx, p_idx, b_idx, _, _, _ in tasks:
            res = results[g_idx]
            bubble = pages[p_idx]["bubbles"][b_idx]
            bubble["translation"] = res["ar"] if res else ""
            bubble["needs_review"] = bool(res.get("needs_review")) if res else True
            bubble["is_sfx"] = bool(res.get("is_sfx")) if res else False
            if not bubble["needs_review"]:
                bubble.pop("review_reason", None)
            tr.apply_glossary_compliance_guard(bubble, glossary)

        tmp_out = out_json.with_suffix(".json.tmp")
        tmp_out.write_text(json.dumps(pages, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_out, out_json)
        if resolved_tm_path and tm_cache is not None:
            tr.save_json_dict(resolved_tm_path, tm_cache)

        hits = sum(1 for r in results if r and r["cache_hit"])
        review = sum(1 for r in results if r and r.get("needs_review"))
        print(f"  Done ({time.perf_counter() - t0:.1f}s) | cache_hits={hits} | bleed_fixes={bleed_fixes} | needs_review={review}")
        return pages
    finally:
        pool.close()


def generate_review_html(pages: List[dict], out_path: Path, title: str) -> None:
    """Generates a lightweight standalone side-by-side HTML editor to fix typos before typesetting."""
    payload = json.dumps(pages, ensure_ascii=False)
    html = f"""<!DOCTYPE html>
<html lang="ar">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Review — {title}</title>
<style>
  body {{ font-family: system-ui, 'Noto Sans Arabic', sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 20px; }}
  header {{ position: sticky; top: 0; background: #0f172aee; padding: 12px 16px; border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; gap: 12px; z-index: 10; }}
  button {{ background: #10b981; color: #052e16; border: 0; padding: 8px 16px; border-radius: 10px; font-weight: 700; cursor: pointer; }}
  button:hover {{ background: #34d399; }}
  .page {{ margin-top: 20px; background: #1e293b; border: 1px solid #334155; border-radius: 14px; padding: 14px; }}
  .page h3 {{ margin: 0 0 10px; color: #93c5fd; font-size: 14px; }}
  .row {{ display: grid; grid-template-columns: 1fr 1.2fr; gap: 12px; padding: 8px 0; border-top: 1px solid #334155; align-items: start; }}
  .row.flagged {{ background: #78350f33; border-radius: 8px; padding: 8px; }}
  .src {{ font-size: 13px; color: #cbd5e1; white-space: pre-wrap; }}
  textarea {{ width: 100%; min-height: 48px; direction: rtl; background: #020617; color: #f8fafc; border: 1px solid #475569; border-radius: 8px; padding: 8px; font-size: 14px; box-sizing: border-box; resize: vertical; }}
</style>
</head>
<body>
<header>
  <div><strong>Review: {title}</strong> — Edit Arabic lines, then save JSON &amp; re-run <code>--skip-ocr --skip-translate</code></div>
  <button id="btnSave">Save translated_bubbles.json</button>
</header>
<div id="root"></div>
<script>
const PAGES = {payload};
const root = document.getElementById('root');
PAGES.forEach((p, pi) => {{
  const card = document.createElement('div');
  card.className = 'page';
  card.innerHTML = `<h3>Page ${{pi + 1}}: ${{p.image}} (${{(p.bubbles||[]).length}} bubbles)</h3>`;
  (p.bubbles || []).forEach((b, bi) => {{
    const row = document.createElement('div');
    row.className = 'row' + (b.needs_review ? ' flagged' : '');
    const src = document.createElement('div');
    src.className = 'src';
    src.textContent = `#${{b.id ?? bi + 1}}  ${{b.text || ''}}`;
    const ta = document.createElement('textarea');
    ta.value = b.translation || '';
    ta.addEventListener('input', () => {{ b.translation = ta.value; b.needs_review = false; row.classList.remove('flagged'); }});
    row.appendChild(src);
    row.appendChild(ta);
    card.appendChild(row);
  }});
  root.appendChild(card);
}});
document.getElementById('btnSave').onclick = () => {{
  const blob = new Blob([JSON.stringify(PAGES, null, 2)], {{ type: 'application/json' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'translated_bubbles.json';
  a.click();
}};
</script>
</body>
</html>"""
    out_path.write_text(html, encoding="utf-8")


def run_typeset_stage(pages: List[dict], out_dir: Path) -> None:
    print(f"\n[3/3] Typeset -> {out_dir}")
    font_path = find_arabic_font()
    print(f"  Font: {font_path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    for idx, page in enumerate(pages):
        img_path = page["image"]
        if not os.path.exists(img_path):
            print(f"  [SKIP] missing image: {img_path}")
            continue
        out_file = out_dir / f"{idx + 1:03d}_{Path(img_path).stem}_ar.png"
        dt = render_translated_image(page, str(out_file), font_path)
        print(f"  [{idx + 1}/{len(pages)}] {out_file.name} ({dt}s)")


def main():
    parser = argparse.ArgumentParser(description="End-to-end Webtoon/Manhwa Translation Pipeline")
    parser.add_argument("--folder", required=True, help="Folder with chapter images")
    parser.add_argument("--lang", default="kr", help="Source language (kr/korean, zh/cn/ch, en/english)")
    parser.add_argument("--series", default=None, help="Series name (loads glossaries/<series>.json)")
    parser.add_argument("--glossary", default=None, help="Explicit glossary JSON path")
    parser.add_argument("--server", default=tr.DEFAULT_SERVER, help="llama-server base URL")
    parser.add_argument("--workers", type=int, default=8, help="Parallel translation slots")
    parser.add_argument("--ctx-window", type=int, default=tr.DEFAULT_CTX_WINDOW, help="Previous dialogue bubbles context (0 = off)")
    parser.add_argument("--max-ctx-chars", type=int, default=tr.DEFAULT_MAX_CTX_CHARS)
    parser.add_argument("--tm-cache", default=tr.DEFAULT_TM_CACHE_PATH, help="TM cache JSON path ('' to disable)")
    parser.add_argument("--out-dir", default=None, help="Output folder (default: output/chapters/<folder_name>)")
    parser.add_argument("--no-stitch", action="store_true", help="Disable Smart Stitch & Safe-Cut before OCR")
    parser.add_argument("--skip-ocr", action="store_true")
    parser.add_argument("--skip-translate", action="store_true")
    parser.add_argument("--skip-typeset", action="store_true")
    args = parser.parse_args()

    chapter_dir = Path(args.folder)
    if not chapter_dir.is_dir():
        raise SystemExit(f"Folder not found: {chapter_dir}")

    # Unify directory convention: if inside data/captures/<folder>, write artifacts there directly
    if args.out_dir:
        out_root = Path(args.out_dir)
    elif chapter_dir.parent.name == "captures":
        out_root = chapter_dir
    else:
        out_root = Path("output") / "chapters" / chapter_dir.name
    out_root.mkdir(parents=True, exist_ok=True)
    ocr_json = out_root / "ocr_bubbles.json"
    tr_json = out_root / "translated_bubbles.json"
    debug_dir = str(out_root / "debug_ocr")
    typeset_dir = out_root / "translated"
    review_html = out_root / "review.html"

    try:
        resolved_lang = resolve_lang(args.lang, allow_auto=False)
    except ValueError as e:
        parser.error(str(e))
    ocr_lang = to_ocr_lang(resolved_lang)
    tr_lang = to_translator_lang(resolved_lang)
    glossary = resolve_glossary(args.series, args.glossary)
    tm_path = args.tm_cache or None

    # Stage 1: OCR
    if args.skip_ocr:
        src_json = tr_json if (args.skip_translate and tr_json.exists()) else ocr_json
        if not src_json.exists():
            raise SystemExit(f"Cannot --skip-ocr: missing {src_json}")
        pages = json.loads(src_json.read_text(encoding="utf-8"))
        print(f"[1/3] Skipped OCR, loaded {len(pages)} pages from {src_json}")
    else:
        pages = run_ocr_stage(
            str(chapter_dir),
            ocr_lang,
            debug_dir,
            ocr_json,
            auto_stitch=not args.no_stitch,
            prepared_dir=str(out_root / "prepared"),
        )

    # Stage 2: Translate
    if args.skip_translate:
        if tr_json.exists():
            pages = json.loads(tr_json.read_text(encoding="utf-8"))
            print(f"[2/3] Skipped Translate, loaded {len(pages)} pages from {tr_json}")
        else:
            print("[2/3] Skipped Translate (no translated_bubbles.json found)")
    else:
        pages = run_translate_stage(
            pages, tr_lang, args.server, args.workers, args.ctx_window, args.max_ctx_chars, glossary, tm_path, tr_json
        )
        generate_review_html(pages, review_html, chapter_dir.name)
        print(f"  Review editor -> {review_html}")

    # Stage 3: Typeset
    if not args.skip_typeset:
        run_typeset_stage(pages, typeset_dir)
    else:
        print("[3/3] Skipped Typeset")

    print(f"\nDONE! Output folder: {out_root}")


if __name__ == "__main__":
    main()
