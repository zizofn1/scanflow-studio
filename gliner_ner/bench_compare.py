"""10-chapter benchmark comparing GLiNER medium, large, and multi FP16 with full gliner_ner pipeline
against our 64-entity Gold Glossary and Qwen3-4B v3.1 reference.
"""

from __future__ import annotations

import gc
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.bench_ner_10ch_gold import load_episode, score_against_gold
from gliner_ner import GlinerConfig, GlinerGlossaryExtractor, get_model_dir, is_model_installed

GOLD_PATH = REPO_ROOT / "benchmarks" / "reports" / "patron_ep01_10_gold_glossary.json"
QWEN4B_REF_PATH = REPO_ROOT / "decrypted_patron_of_villains" / "glossary_v3_1_ep01_10.json"
MULTILANG_CORPUS = REPO_ROOT / "benchmarks" / "reports" / "bench2_unseen_corpus.json"
OUT_JSON = REPO_ROOT / "benchmarks" / "reports" / "gliner_ner_full_eval.json"


def eval_model(
    model_key: str,
    gold: Dict[str, Any],
    batches: List[Tuple[str, List[Dict[str, Any]]]],
    *,
    backend: str = "ort",
    threshold: float = 0.50,
    enable_boosters: bool = True,
) -> Dict[str, Any]:
    if not is_model_installed(model_key):
        print(f"[SKIP] {model_key} not installed at {get_model_dir(model_key)}")
        return {"skipped": True, "model_key": model_key}

    print(f"\n================ {model_key} ({backend}, thr={threshold}) ================")
    proc = psutil.Process(os.getpid())
    rss_before = proc.memory_info().rss / (1024 * 1024)
    ext = GlinerGlossaryExtractor(
        GlinerConfig(
            model_key=model_key,
            backend=backend,
            num_threads=6,
            max_chunk_words=160,
            threshold=threshold,
            flat_ner=True,
            restore_casing=True,
        )
    )
    rss_after = proc.memory_info().rss / (1024 * 1024)
    res = ext.extract_chapters(batches, lang="en", threshold=threshold, enable_boosters=enable_boosters, infer_gender=True)
    score = score_against_gold(res["entries"], gold)

    print(
        f"Load: {ext.engine.load_ms:.1f} ms | RAM delta: +{rss_after - rss_before:.1f} MB "
        f"| 10-ch Total: {res['total_elapsed_s']:.2f}s ({res['total_elapsed_s']/10:.2f}s/ch)"
    )
    print(
        f"Recall: {score['core_found']}/{score['core_total']} ({score['recall_pct']}%) "
        f"| Precision: {score['precision_pct']}% | Extracted: {score['extracted_total']} "
        f"| Bonus: {score['bonus_matched']} | FP: {score['false_positives_count']} "
        f"| Gender: {score['gender_correct']}/{score['gender_total']} ({score['gender_pct']}%)"
    )
    print(f"By cat: {score['by_category']}")
    print(f"FPs ({len(score['false_positives'])}): {score['false_positives']}")

    out = {
        "model_key": model_key,
        "backend": backend,
        "threshold": threshold,
        "enable_boosters": enable_boosters,
        "load_ms": ext.engine.load_ms,
        "rss_delta_mb": round(rss_after - rss_before, 1),
        "total_elapsed_s": res["total_elapsed_s"],
        "avg_s_per_ep": round(res["total_elapsed_s"] / 10.0, 2),
        "score": score,
    }

    # Multilingual smoke test for gliner_multi-v2.1
    if "multi" in model_key and MULTILANG_CORPUS.exists():
        raw_ml = json.loads(MULTILANG_CORPUS.read_text(encoding="utf-8"))
        ml_out: Dict[str, Any] = {}
        for lk in ("kr", "zh"):
            items = [x for x in raw_ml if isinstance(x, dict) and str(x.get("lang", "")).lower().startswith(lk)]
            if not items:
                continue
            texts = [str(x.get("text") or x.get("src") or "") for x in items[:60] if x.get("text") or x.get("src")]
            if not texts:
                continue
            sp, meta = ext.engine.predict_lines(texts, min_threshold=0.45, restore_casing=False)
            seen = []
            for s in sorted(sp, key=lambda z: -z["score"]):
                if s["text"] not in seen:
                    seen.append(f"{s['text']} ({s['type']}:{s['score']:.2f})")
                if len(seen) >= 15:
                    break
            ml_out[lk] = {"lines": len(texts), "elapsed_ms": meta["elapsed_ms"], "top": seen}
            print(f"  Multilang [{lk.upper()}]: {len(texts)} lines in {meta['elapsed_ms']:.1f} ms -> {seen[:10]}")
        out["multilang"] = ml_out

    ext.unload()
    del ext
    gc.collect()
    return out


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    batches = [(f"Ep {ep:02d}", load_episode(ep)) for ep in range(1, 11)]

    v31 = json.loads(QWEN4B_REF_PATH.read_text(encoding="utf-8"))
    q4_score = score_against_gold(v31.get("entries", []), gold)
    print("\n================ Qwen3-4B (v3.1 Reference) ================")
    print(
        f"Total: {v31.get('total_elapsed_s')}s ({float(v31.get('total_elapsed_s', 921.9))/10:.1f}s/ch) "
        f"| RAM: 3209.7 MB | Recall: {q4_score['core_found']}/64 ({q4_score['recall_pct']}%) "
        f"| Prec: {q4_score['precision_pct']}% | FP: {q4_score['false_positives_count']} "
        f"| Gender: {q4_score['gender_pct']}%"
    )

    results: Dict[str, Any] = {
        "qwen3_4b_ref": {
            "total_elapsed_s": v31.get("total_elapsed_s"),
            "avg_s_per_ep": round(float(v31.get("total_elapsed_s", 921.9)) / 10.0, 2),
            "rss_delta_mb": 3209.7,
            "score": q4_score,
        },
        "models": [],
    }

    for key, backend, thr in (
        ("gliner_medium-v2.1", "ort", 0.50),
        ("gliner_medium-v2.1", "openvino", 0.50),
        ("gliner_large-v2.1", "ort", 0.50),
        ("gliner_multi-v2.1", "ort", 0.45),
    ):
        results["models"].append(eval_model(key, gold, batches, backend=backend, threshold=thr, enable_boosters=True))

    # Also record pure GLiNER-medium (no boosters) for ablation transparency
    results["ablation_medium_no_boosters"] = eval_model(
        "gliner_medium-v2.1", gold, batches, backend="ort", threshold=0.50, enable_boosters=False
    )

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved full evaluation -> {OUT_JSON}")


if __name__ == "__main__":
    main()
