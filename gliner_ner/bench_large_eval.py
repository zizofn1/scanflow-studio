"""Evaluate calibrated generalizable gliner_ner across speed, accuracy, and multilingual suites (idle CPU):
  1. Dev benchmark: The Patron Of Villains Ep 01-10 (vs 64-entity Gold Glossary)
     - gliner_large-v2.1 ORT (c=160, prefilter=False, num_threads=6 vs 8)
     - gliner_medium-v2.1 ORT (c=160, prefilter=False, num_threads=6)
  2. Blind EN #1: The Lazy Lord Masters The Sword Ep 01-05 (from data/captures/)
  3. Blind EN #2: Veteran of the Apocalypse (from bench2_unseen_corpus.json)
  4. Multilingual KR/ZH: 3 KR + 3 ZH chapters via resolve_model_for_lang -> gliner_multi-v2.1

Strictly read-only against live data/ and glossaries/.
"""

from __future__ import annotations

import gc
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import vault
from benchmarks.bench_ner_10ch_gold import load_episode, score_against_gold
from gliner_ner import GlinerConfig, GlinerGlossaryExtractor, resolve_model_for_lang

GOLD_PATH = REPO_ROOT / "benchmarks" / "reports" / "patron_ep01_10_gold_glossary.json"
CORPUS_PATH = REPO_ROOT / "benchmarks" / "reports" / "bench2_unseen_corpus.json"
CAPTURES_DIR = REPO_ROOT / "data" / "captures"
OUT_JSON = REPO_ROOT / "benchmarks" / "reports" / "gliner_large_v3_eval.json"


def _normalize_bubbles(raw: List[Any]) -> List[Dict[str, Any]]:
    return [{"text": b} if isinstance(b, str) else b for b in raw if b]


def load_lazy_lord_episodes(max_ep: int = 5) -> List[Tuple[str, List[Dict[str, Any]]]]:
    batches: List[Tuple[str, List[Dict[str, Any]]]] = []
    for ep in range(1, max_ep + 1):
        matches = sorted(CAPTURES_DIR.glob(f"The_Lazy_Lord_Masters_The_Sword_—_Episode_{ep}_*"))
        if not matches:
            continue
        d = matches[0]
        pages = vault.read_json_locked(d / "translated_bubbles.json") or vault.read_json_locked(d / "ocr_bubbles.json") or []
        bubbles = [
            b
            for pg in pages
            if isinstance(pg, dict)
            for b in (pg.get("bubbles") or [])
            if isinstance(b, dict)
        ]
        if bubbles:
            batches.append((f"LazyLord Ep {ep:02d}", bubbles))
    return batches


def _run_patron_eval(
    patron_batches: List[Tuple[str, List[Dict[str, Any]]]],
    gold: Dict[str, Any],
    cfg: GlinerConfig,
    tag: str,
) -> Dict[str, Any]:
    proc = psutil.Process(os.getpid())
    rss_0 = proc.memory_info().rss / (1024 * 1024)
    ext = GlinerGlossaryExtractor(cfg)
    rss_1 = proc.memory_info().rss / (1024 * 1024)

    p_res = ext.extract_chapters(patron_batches, lang="en")
    p_score = score_against_gold(p_res["entries"], gold)
    print(
        f"\n[{tag}] Load={ext.engine.load_ms:.0f}ms | RAM=+{rss_1-rss_0:.0f}MB "
        f"| Time={p_res['total_elapsed_s']:.2f}s ({p_res['total_elapsed_s']/10:.2f}s/ch)",
        flush=True,
    )
    print(
        f"  Recall={p_score['core_found']}/{p_score['core_total']} ({p_score['recall_pct']}%) "
        f"| Precision={p_score['precision_pct']}% | Ext={p_score['extracted_total']} "
        f"| Bonus={p_score['bonus_matched']} | FP={p_score['false_positives_count']} "
        f"| Gender={p_score['gender_correct']}/{p_score['gender_total']} ({p_score['gender_pct']}%)",
        flush=True,
    )
    print(f"  By cat: {p_score['by_category']}", flush=True)
    print(f"  Missed: {p_score['missed_by_category']}", flush=True)
    print(f"  FPs: {p_score['false_positives']}", flush=True)

    out = {
        "model_key": cfg.model_key,
        "backend": cfg.backend,
        "num_threads": cfg.num_threads,
        "max_chunk_words": cfg.max_chunk_words,
        "prefilter_lines": cfg.prefilter_lines,
        "load_ms": ext.engine.load_ms,
        "rss_delta_mb": round(rss_1 - rss_0, 1),
        "total_elapsed_s": p_res["total_elapsed_s"],
        "avg_s_per_ep": round(p_res["total_elapsed_s"] / 10.0, 2),
        "score": p_score,
    }
    ext.unload()
    del ext
    gc.collect()
    return out


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8")) if CORPUS_PATH.exists() else []
    patron_batches = [(f"Ep {ep:02d}", load_episode(ep)) for ep in range(1, 11)]
    lazy_batches = load_lazy_lord_episodes(5)
    results: Dict[str, Any] = {}

    # 1. Clean idle-CPU comparison on Patron 10ch
    results["large_ort_t6"] = _run_patron_eval(
        patron_batches,
        gold,
        GlinerConfig(model_key="gliner_large-v2.1", backend="ort", num_threads=6, max_chunk_words=160, prefilter_lines=False),
        "large ORT t=6 c=160 prefilter=False",
    )
    results["large_ort_t8"] = _run_patron_eval(
        patron_batches,
        gold,
        GlinerConfig(model_key="gliner_large-v2.1", backend="ort", num_threads=8, max_chunk_words=160, prefilter_lines=False),
        "large ORT t=8 c=160 prefilter=False",
    )
    results["medium_ort_t6"] = _run_patron_eval(
        patron_batches,
        gold,
        GlinerConfig(model_key="gliner_medium-v2.1", backend="ort", num_threads=6, max_chunk_words=160, prefilter_lines=False),
        "medium ORT t=6 c=160 prefilter=False",
    )

    # 2. Blind EN #1: Lazy Lord 5ch
    best_t = 8 if results["large_ort_t8"]["total_elapsed_s"] < results["large_ort_t6"]["total_elapsed_s"] else 6
    ext_en = GlinerGlossaryExtractor(
        GlinerConfig(model_key="gliner_large-v2.1", backend="ort", num_threads=best_t, max_chunk_words=160, prefilter_lines=False)
    )
    if lazy_batches:
        l_res = ext_en.extract_chapters(lazy_batches, lang="en")
        print(
            f"\n[BLIND EN #1 — Lazy Lord {len(lazy_batches)}ch] "
            f"Time={l_res['total_elapsed_s']:.2f}s ({l_res['total_elapsed_s']/len(lazy_batches):.2f}s/ch) "
            f"| Extracted={len(l_res['entries'])} | Q={l_res['quarantined_count']}",
            flush=True,
        )
        for e in l_res["entries"]:
            print(
                f"  - {e['term']:28s} | {e['type']:9s} | {e['gender']:3s} | hits={e.get('hits',0)} | aliases={e.get('aliases',[])}",
                flush=True,
            )
        results["blind_lazy_lord_5ch"] = {
            "chapters": len(lazy_batches),
            "total_elapsed_s": l_res["total_elapsed_s"],
            "avg_s_per_ep": round(l_res["total_elapsed_s"] / len(lazy_batches), 2),
            "extracted_count": len(l_res["entries"]),
            "entries": l_res["entries"],
        }

    # 3. Blind EN #2: Veteran of the Apocalypse (from bench2_unseen_corpus.json)
    vet_items = [x for x in corpus if x.get("lang") == "en" and "Veteran" in str(x.get("series", ""))]
    if vet_items:
        vet_batches = [(str(x["series"]), _normalize_bubbles(list(x["bubbles"]))) for x in vet_items]
        v_res = ext_en.extract_chapters(vet_batches, lang="en")
        print(
            f"\n[BLIND EN #2 — Veteran of the Apocalypse] "
            f"Time={v_res['total_elapsed_s']:.2f}s | Extracted={len(v_res['entries'])}",
            flush=True,
        )
        for e in v_res["entries"]:
            print(f"  - {e['term']:28s} | {e['type']:9s} | {e['gender']:3s} | hits={e.get('hits',0)}", flush=True)
        results["blind_veteran_en"] = {
            "total_elapsed_s": v_res["total_elapsed_s"],
            "extracted_count": len(v_res["entries"]),
            "entries": v_res["entries"],
        }
    ext_en.unload()
    del ext_en
    gc.collect()

    # 4. Multilingual KR & ZH routing test via resolve_model_for_lang -> gliner_multi-v2.1
    for lang_code in ("kr", "zh"):
        routed_key = resolve_model_for_lang("gliner_large-v2.1", lang_code)
        items = [x for x in corpus if x.get("lang") == lang_code]
        if not items:
            continue
        print(f"\n[MULTI ROUTING — lang={lang_code} -> {routed_key}] ({len(items)} chapters)", flush=True)
        ext_m = GlinerGlossaryExtractor(
            GlinerConfig(model_key=routed_key, backend="ort", num_threads=best_t, max_chunk_words=140, prefilter_lines=False)
        )
        lang_out: List[Dict[str, Any]] = []
        for item in items:
            b_list = _normalize_bubbles(list(item["bubbles"]))
            res = ext_m.extract_chapters([(str(item["series"]), b_list)], lang=lang_code)
            ents = res["entries"]
            empty_cnt = sum(1 for e in ents if not str(e.get("term") or "").strip())
            print(
                f"  [{item['series']}] Time={res['total_elapsed_s']:.2f}s | Extracted={len(ents)} | Empty={empty_cnt} "
                f"| Terms={[(e['term'], e['type'], e['gender']) for e in ents[:12]]}",
                flush=True,
            )
            lang_out.append({
                "series": item["series"],
                "elapsed_s": res["total_elapsed_s"],
                "extracted_count": len(ents),
                "empty_count": empty_cnt,
                "entries": ents,
            })
        results[f"multi_{lang_code}"] = {
            "routed_model": routed_key,
            "load_ms": ext_m.engine.load_ms,
            "samples": lang_out,
        }
        ext_m.unload()
        del ext_m
        gc.collect()

    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
