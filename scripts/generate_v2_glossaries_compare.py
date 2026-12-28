#!/usr/bin/env python3
"""Generate v2 glossaries for all local series in data/captures/ using the fine-tuned GLiNER v2 model
and produce a comprehensive v1 vs v2 comparison report in glossaries/v2/comparison_v1_vs_v2.md.

Non-destructive: does NOT modify existing glossaries/*.json or glossaries/private/*.json.
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import vault
from core.glossary_extractor import normalize_dedupe_key
from core.storage import natural_sort_key, safe_segment
from gliner_ner import (
    GlinerConfig,
    GlinerGlossaryExtractor,
    consolidate_official_entries,
    infer_character_genders_cumulative,
    resolve_model_for_lang,
)
from gliner_ner.engine import detect_bubbles_lang

CAPTURES_DIR = ROOT_DIR / "data" / "captures"
GLOSS_DIR = ROOT_DIR / "glossaries"
PRIV_GLOSS_DIR = GLOSS_DIR / "private"
OUT_V2_DIR = GLOSS_DIR / "v2"
MODELS_GLINER_DIR = ROOT_DIR / "models" / "gliner"
GOLD_PATRON_PATH = ROOT_DIR / "benchmarks" / "reports" / "patron_ep01_10_gold_glossary.json"

V2_LABELS = ("character", "place", "organization", "title", "skill", "item")


def load_existing_v1_glossary(series_name: str) -> Tuple[Dict[str, Any], str]:
    slug = safe_segment(series_name, "")
    for label, p in (("public", GLOSS_DIR / f"{slug}.json"), ("private", PRIV_GLOSS_DIR / f"{slug}.json")):
        if p.exists():
            try:
                raw = vault.read_json_locked(p, {}) or {}
                if isinstance(raw, dict):
                    return raw, label
            except Exception:
                pass
    return {}, "none"


def discover_local_series() -> Dict[str, List[Tuple[str, Path]]]:
    """Group all capture dirs with ocr_bubbles.json by canonical series name."""
    by_series: Dict[str, List[Tuple[str, Path]]] = defaultdict(list)
    for d in sorted(CAPTURES_DIR.iterdir(), key=lambda p: natural_sort_key(p.name)):
        if not d.is_dir():
            continue
        ocr_p = d / "ocr_bubbles.json"
        if not ocr_p.exists():
            continue
        info_p = d / "chapter_info.json"
        meta = vault.read_json_locked(info_p, {}) or {} if info_p.exists() else {}
        series = str(meta.get("series") or "").strip()
        if not series:
            series = d.name.split("_—_")[0].replace("_", " ").strip()
        # Skip noisy single-chapter dump names that look like raw episode titles
        if re.match(r"^(?:第\d+話|Ep\.\s*\d+|Drunken Maniac Chapter)", series):
            continue
        ch_label = str(meta.get("chapter") or d.name)
        by_series[series].append((ch_label, ocr_p))
    return dict(by_series)


def load_chapter_bubbles(ocr_p: Path) -> List[Dict[str, Any]]:
    pages = vault.read_json_locked(ocr_p, []) or []
    out: List[Dict[str, Any]] = []
    if isinstance(pages, list):
        for p in pages:
            if isinstance(p, dict) and isinstance(p.get("bubbles"), list):
                out.extend(b for b in p["bubbles"] if isinstance(b, dict))
    return out


def eval_against_gold(entries: Dict[str, Any], gold_path: Path) -> Dict[str, Any]:
    if not gold_path.exists():
        return {}
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    core = gold.get("core_entities") or []
    gold_sets: List[Set[str]] = []
    for ge in core:
        s = {normalize_dedupe_key(ge["term"])}
        for a in ge.get("aliases", []):
            s.add(normalize_dedupe_key(a))
        gold_sets.append(s)

    pred_keys: Set[str] = set()
    for term, val in entries.items():
        pred_keys.add(normalize_dedupe_key(term))
        if isinstance(val, dict):
            for a in val.get("aliases", []) or []:
                pred_keys.add(normalize_dedupe_key(a))

    matched_gold = 0
    for gs in gold_sets:
        if gs & pred_keys:
            matched_gold += 1
    n_pred = len(entries)
    n_gold = len(gold_sets)
    prec = matched_gold / max(1, n_pred)
    rec = matched_gold / max(1, n_gold)
    f1 = 2 * prec * rec / max(1e-9, prec + rec)
    return {
        "matched": matched_gold,
        "gold_total": n_gold,
        "pred_total": n_pred,
        "precision": round(prec, 3),
        "recall": round(rec, 3),
        "f1": round(f1, 3),
    }


def main() -> None:
    OUT_V2_DIR.mkdir(parents=True, exist_ok=True)
    series_map = discover_local_series()
    print(f"Discovered {len(series_map)} local series with OCR chapters.", flush=True)

    # Cache extractors per model_key so we only load ONNX once!
    extractors: Dict[str, GlinerGlossaryExtractor] = {}

    def _get_extractor(model_key: str) -> GlinerGlossaryExtractor:
        if model_key not in extractors:
            cfg = GlinerConfig(
                model_key=model_key,
                model_dir=MODELS_GLINER_DIR / model_key,
                labels=V2_LABELS if model_key == "gliner_large-v2.1" else GlinerConfig().labels,
            )
            extractors[model_key] = GlinerGlossaryExtractor(cfg)
            print(f"[MODEL] Loaded {model_key} in {extractors[model_key].engine.load_ms}ms", flush=True)
        return extractors[model_key]

    summary_rows: List[Dict[str, Any]] = []
    detailed_diffs: List[str] = []
    t_all = time.perf_counter()

    for s_idx, (series_name, ch_list) in enumerate(sorted(series_map.items(), key=lambda kv: -len(kv[1])), start=1):
        t0 = time.perf_counter()
        slug = safe_segment(series_name, "series")
        chapter_batches: List[Tuple[str, List[Dict[str, Any]]]] = []
        sample_bubbles: List[Dict[str, Any]] = []
        for ch_lbl, ocr_p in ch_list:
            bs = load_chapter_bubbles(ocr_p)
            if bs:
                chapter_batches.append((ch_lbl, bs))
                if len(sample_bubbles) < 60:
                    sample_bubbles.extend(bs[:20])
        if not chapter_batches:
            continue

        eff_lang = detect_bubbles_lang(sample_bubbles, fallback="en")
        model_key = resolve_model_for_lang("gliner_large-v2.1", eff_lang, base_dir=MODELS_GLINER_DIR)
        ext = _get_extractor(model_key)

        official: Dict[str, Dict[str, Any]] = {}
        candidates: Dict[str, Dict[str, Any]] = {}
        score_acc: Dict[str, float] = {}
        bw_acc: Dict[str, int] = {}
        all_lines: List[str] = []

        for ch_lbl, bs in chapter_batches:
            ext.extract_chapter(
                ch_lbl,
                bs,
                official,
                candidates,
                lang=eff_lang,
                score_accumulator=score_acc,
                bw_accumulator=bw_acc,
                line_accumulator=all_lines,
            )
        consolidate_official_entries(official, lang=eff_lang, bubble_width_map=bw_acc)
        infer_character_genders_cumulative(official, all_lines, lang=eff_lang)

        # Load old v1 glossary for comparison (and carry over existing Arabic translations where matched)
        v1_gloss, v1_scope = load_existing_v1_glossary(series_name)
        v1_norm_map: Dict[str, Tuple[str, Any]] = {}
        for k, v in v1_gloss.items():
            v1_norm_map[normalize_dedupe_key(k)] = (k, v)

        v2_out: Dict[str, Dict[str, Any]] = {}
        for _k, e in official.items():
            term = e["term"]
            nk = normalize_dedupe_key(term)
            existing_ar = ""
            if nk in v1_norm_map:
                old_v = v1_norm_map[nk][1]
                existing_ar = old_v.get("ar", "") if isinstance(old_v, dict) else str(old_v or "")
            v2_out[term] = {
                "ar": existing_ar,
                "type": e.get("type", "title"),
                "gender": e.get("gender", "N/A"),
                "aliases": list(e.get("aliases", [])),
                "hits": int(e.get("hits", 1)),
            }

        out_path = OUT_V2_DIR / f"{slug}_v2.json"
        out_path.write_text(json.dumps(v2_out, ensure_ascii=False, indent=2), encoding="utf-8")

        v1_keys = {normalize_dedupe_key(k): k for k in v1_gloss.keys()}
        v2_keys = {normalize_dedupe_key(k): k for k in v2_out.keys()}
        kept = sorted(v2_keys[k] for k in (set(v1_keys) & set(v2_keys)))
        removed = sorted(v1_keys[k] for k in (set(v1_keys) - set(v2_keys)))
        added = sorted(v2_keys[k] for k in (set(v2_keys) - set(v1_keys)))

        dt = round(time.perf_counter() - t0, 1)
        row = {
            "series": series_name,
            "slug": slug,
            "lang": eff_lang,
            "model": model_key,
            "chapters": len(chapter_batches),
            "v1_scope": v1_scope,
            "v1_count": len(v1_gloss),
            "v2_count": len(v2_out),
            "kept": len(kept),
            "removed": len(removed),
            "added": len(added),
            "elapsed_s": dt,
        }
        summary_rows.append(row)
        print(
            f"[{s_idx:02d}/{len(series_map)}] {series_name:40s} ({eff_lang}/{model_key}) "
            f"ch={len(chapter_batches):2d} | v1={len(v1_gloss):3d} -> v2={len(v2_out):3d} "
            f"(kept={len(kept)}, -rem={len(removed)}, +add={len(added)}) [{dt}s]",
            flush=True,
        )

        if v1_gloss or len(v2_out) > 0:
            detailed_diffs.append(f"### {series_name} (`{eff_lang}` · `{model_key}` · {len(chapter_batches)} ch)")
            detailed_diffs.append(f"- **Counts:** v1 = `{len(v1_gloss)}` → v2 = `{len(v2_out)}` (kept `{len(kept)}`, removed `{len(removed)}`, added `{len(added)}`)")
            if removed:
                detailed_diffs.append(f"- **Removed by v2 ({len(removed)}):** " + ", ".join(f"`{x}`" for x in removed[:25]) + (" ..." if len(removed) > 25 else ""))
            if added:
                detailed_diffs.append(f"- **Added by v2 ({len(added)}):** " + ", ".join(f"`{x}`" for x in added[:25]) + (" ..." if len(added) > 25 else ""))
            if series_name.lower() == "the patron of villains":
                g_v1 = eval_against_gold(v1_gloss, GOLD_PATRON_PATH)
                g_v2 = eval_against_gold(v2_out, GOLD_PATRON_PATH)
                detailed_diffs.append(f"- **Gold Benchmark (Patron Ep 1–10, 64 core):** v1 = `{g_v1}` | v2 = `{g_v2}`")
            detailed_diffs.append("")

    for ext in extractors.values():
        ext.unload()

    total_dt = round(time.perf_counter() - t_all, 1)
    md = [
        "# Glossary Extraction Comparison — Old (v1) vs Fine-Tuned GLiNER (v2)",
        "",
        f"- **Series processed:** {len(summary_rows)} | **Total wall time:** {total_dt}s",
        "- **EN model:** Fine-tuned `gliner_large-v2.1` (FP32 `model.onnx`, 6 canonical labels)",
        "- **KR/ZH model:** Existing `gliner_multi-v2.1` (not yet fine-tuned)",
        f"- **Output folder:** `glossaries/v2/*_v2.json` (non-destructive)",
        "",
        "## Summary Table",
        "",
        "| Series | Lang | Ch | v1 Terms | v2 Terms | Kept | Removed | Added | Time |",
        "| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in summary_rows:
        md.append(
            f"| {r['series']} | `{r['lang']}` | {r['chapters']} | {r['v1_count']} | {r['v2_count']} "
            f"| {r['kept']} | -{r['removed']} | +{r['added']} | {r['elapsed_s']}s |"
        )
    md.extend(["", "## Detailed Diffs (v1 → v2)", ""])
    md.extend(detailed_diffs)

    rep_path = OUT_V2_DIR / "comparison_v1_vs_v2.md"
    rep_path.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\n[DONE] Saved {len(summary_rows)} v2 glossaries and report to {rep_path} ({total_dt}s)", flush=True)


if __name__ == "__main__":
    main()
