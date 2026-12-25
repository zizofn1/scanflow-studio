"""10-chapter Gold-Glossary benchmark comparing:
  1. GLiNER-medium-v2.1 (ONNX FP16, CPU)
  2. Qwen3-1.7B-Q4_K_M (llama-server Vulkan)
  3. Reference Qwen3-4B-Q4_K_M (existing v3.1 Ep 01-10 results)

Strictly read-only against live data (glossaries/, data/).
Saves report to benchmarks/reports/ner_10ch_gold_eval.json.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import onnxruntime as ort
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.bench_gliner_ner import (
    DEFAULT_LABELS,
    OnnxGlinerEngine,
    _sigmoid,
)
from benchmarks.bench_glossary_speed import (
    NER_PORT,
    NER_URL,
    _cleanup_all_spawned,
    spawn_llama_server,
    stop_llama_proc,
)
from core.glossary_extractor import (
    apply_quarantine,
    call_qwen3_ner,
    clean_bubbles_for_ner,
    normalize_dedupe_key,
)

CORPUS_DIR = REPO_ROOT / "decrypted_patron_of_villains"
GOLD_PATH = REPO_ROOT / "benchmarks" / "reports" / "patron_ep01_10_gold_glossary.json"
QWEN4B_REF_PATH = CORPUS_DIR / "glossary_v3_1_ep01_10.json"
GLINER_DIR = REPO_ROOT / "models" / "gliner_bench" / "gliner_medium-v2.1"
QWEN17B_MODEL = REPO_ROOT / "models" / "ner_bench" / "Qwen3-1.7B-Q4_K_M.gguf"
OUT_JSON = REPO_ROOT / "benchmarks" / "reports" / "ner_10ch_gold_eval.json"

atexit.register(_cleanup_all_spawned)

TITLE_PREFIX_RE = re.compile(
    r"^(?:lord|lady|master|count|duke|duchess|prince|princess|king|queen|archbishop|sir)\s+",
    re.IGNORECASE,
)


def load_episode(ep_num: int) -> List[Dict[str, Any]]:
    path = CORPUS_DIR / f"The_Patron_Of_Villains_Episode_{ep_num:02d}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def score_against_gold(
    extracted_entries: List[Dict[str, Any]],
    gold: Dict[str, Any],
) -> Dict[str, Any]:
    core_list: List[Dict[str, Any]] = gold["core_entities"]
    bonus_keys = {normalize_dedupe_key(b) for b in gold.get("bonus_minor", [])}

    # Build lookup: normalized alias/canonical -> index in core_list
    gold_lookup: Dict[str, int] = {}
    for idx, g in enumerate(core_list):
        gold_lookup[normalize_dedupe_key(g["term"])] = idx
        for al in g.get("aliases", []):
            gold_lookup[normalize_dedupe_key(al)] = idx

    def _match_gold_idx(raw_name: str) -> Optional[int]:
        k = normalize_dedupe_key(raw_name)
        if not k:
            return None
        if k in gold_lookup:
            return gold_lookup[k]
        stripped = normalize_dedupe_key(TITLE_PREFIX_RE.sub("", k))
        if stripped and stripped in gold_lookup:
            return gold_lookup[stripped]
        return None

    matched_gold_idxs: set[int] = set()
    matched_bonus: List[str] = []
    false_positives: List[str] = []
    gender_total = 0
    gender_correct = 0
    gender_seen_idx: set[int] = set()

    for ext in extracted_entries:
        term = str(ext.get("term") or "").strip()
        if not term:
            continue
        names = [term] + [str(a).strip() for a in (ext.get("aliases") or []) if a]
        found_idx: Optional[int] = None
        for nm in names:
            gi = _match_gold_idx(nm)
            if gi is not None:
                found_idx = gi
                break
        if found_idx is not None:
            matched_gold_idxs.add(found_idx)
            g = core_list[found_idx]
            if (
                g.get("type") == "character"
                and g.get("gender") in ("M", "F")
                and found_idx not in gender_seen_idx
            ):
                gender_seen_idx.add(found_idx)
                gender_total += 1
                if str(ext.get("gender") or "").upper() == g["gender"]:
                    gender_correct += 1
            continue

        tk = normalize_dedupe_key(term)
        tk_stripped = normalize_dedupe_key(TITLE_PREFIX_RE.sub("", tk))
        if tk in bonus_keys or tk_stripped in bonus_keys:
            matched_bonus.append(term)
        else:
            false_positives.append(term)

    by_cat: Dict[str, Dict[str, int]] = {}
    missed_by_cat: Dict[str, List[str]] = {}
    for idx, g in enumerate(core_list):
        t = g["type"]
        by_cat.setdefault(t, {"found": 0, "total": 0})
        by_cat[t]["total"] += 1
        if idx in matched_gold_idxs:
            by_cat[t]["found"] += 1
        else:
            missed_by_cat.setdefault(t, []).append(g["term"])

    total_ext = len(extracted_entries)
    tp = len(matched_gold_idxs) + len(matched_bonus)
    recall_pct = round(100.0 * len(matched_gold_idxs) / max(1, len(core_list)), 1)
    prec_pct = round(100.0 * min(total_ext, tp) / max(1, total_ext), 1)
    gender_pct = round(100.0 * gender_correct / max(1, gender_total), 1) if gender_total else 0.0

    return {
        "core_found": len(matched_gold_idxs),
        "core_total": len(core_list),
        "recall_pct": recall_pct,
        "extracted_total": total_ext,
        "bonus_matched": len(matched_bonus),
        "false_positives_count": len(false_positives),
        "precision_pct": prec_pct,
        "gender_correct": gender_correct,
        "gender_total": gender_total,
        "gender_pct": gender_pct,
        "by_category": by_cat,
        "missed_by_category": missed_by_cat,
        "false_positives": false_positives,
    }


def make_fp16_gliner_engine(model_dir: Path, intra_op_threads: int = 6) -> OnnxGlinerEngine:
    eng = object.__new__(OnnxGlinerEngine)
    eng.model_dir = Path(model_dir)
    cfg_path = eng.model_dir / "gliner_config.json"
    tok_path = eng.model_dir / "tokenizer.json"
    onnx_path = eng.model_dir / "onnx" / "model_fp16.onnx"

    t0 = time.perf_counter()
    eng.cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    eng.max_width = int(eng.cfg.get("max_width", 12))
    eng.max_len = int(eng.cfg.get("max_len", 384))
    eng.ent_token = eng.cfg.get("ent_token", "<<ENT>>")
    eng.sep_token = eng.cfg.get("sep_token", "<<SEP>>")

    from tokenizers import Tokenizer
    raw_tok = Tokenizer.from_file(str(tok_path))
    eng.tokenizer = raw_tok.compile() if hasattr(raw_tok, "compile") else raw_tok
    eng.cls_id = eng._tok_id("[CLS]", 1)
    eng.sep_id = eng._tok_id("[SEP]", 2)
    eng.unk_id = eng._tok_id("[UNK]", 3)
    eng.ent_tok_id = eng._tok_id(eng.ent_token, int(eng.cfg.get("class_token_index", 128002)))
    eng.sep_tok_id = eng._tok_id(eng.sep_token, eng.ent_tok_id + 1)

    so = ort.SessionOptions()
    so.intra_op_num_threads = intra_op_threads
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    eng.sess = ort.InferenceSession(str(onnx_path), sess_options=so, providers=["CPUExecutionProvider"])
    from benchmarks.bench_gliner_ner import _ort_dtype_to_np
    eng.input_meta = {inp.name: (inp.shape, _ort_dtype_to_np(inp.type)) for inp in eng.sess.get_inputs()}
    eng.output_names = [o.name for o in eng.sess.get_outputs()]
    eng.load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return eng


def run_gliner_fp16(gold: Dict[str, Any], ep_lines_list: List[Tuple[int, List[str]]]) -> Dict[str, Any]:
    print("\n================ GLiNER-medium-v2.1 (FP16 ONNX) ================")
    proc = psutil.Process(os.getpid())
    rss_before = proc.memory_info().rss / (1024 * 1024)
    eng = make_fp16_gliner_engine(GLINER_DIR, intra_op_threads=6)
    rss_after = proc.memory_info().rss / (1024 * 1024)
    print(f"Load: {eng.load_ms:.1f} ms | RAM delta: {rss_after - rss_before:+.1f} MB (RSS={rss_after:.1f} MB)")

    t_all = time.perf_counter()
    raw_by_ep: List[Tuple[int, List[str], List[Dict[str, Any]]]] = []
    max_prob_seen = 0.0
    for ep, lines in ep_lines_list:
        spans, meta = eng.predict_lines(lines, DEFAULT_LABELS, min_threshold=0.20)
        ep_max = max((s["score"] for s in spans), default=0.0)
        max_prob_seen = max(max_prob_seen, ep_max)
        raw_by_ep.append((ep, lines, spans))
        print(f"  Ep {ep:02d}: {meta['elapsed_ms']:.1f} ms | spans>=0.20: {len(spans)} | max_prob={ep_max:.3f}")
    infer_total_s = round(time.perf_counter() - t_all, 2)

    thr_results: Dict[str, Any] = {}
    for thr in (0.45, 0.55):
        official: Dict[str, Dict[str, Any]] = {}
        candidates: Dict[str, Dict[str, Any]] = {}
        for ep, lines, spans in raw_by_ep:
            llm_res = eng.filter_and_format(spans, thr)
            apply_quarantine(f"Ep {ep:02d}", lines, llm_res, official, candidates)
        score = score_against_gold(list(official.values()), gold)
        thr_results[str(thr)] = score
        print(
            f"  [thr={thr:.2f}] Recall={score['core_found']}/{score['core_total']} ({score['recall_pct']}%) "
            f"| Prec={score['precision_pct']}% | Extracted={score['extracted_total']} "
            f"| FP={score['false_positives_count']} | Gender={score['gender_pct']}%"
        )

    return {
        "model": "GLiNER-medium-v2.1 (FP16 ONNX)",
        "load_ms": eng.load_ms,
        "rss_mb": round(rss_after - rss_before, 1),
        "total_elapsed_s": infer_total_s,
        "avg_s_per_ep": round(infer_total_s / 10.0, 2),
        "max_prob_seen": round(max_prob_seen, 4),
        "thresholds": thr_results,
    }


def run_qwen17b(gold: Dict[str, Any], ep_lines_list: List[Tuple[int, List[str]]]) -> Dict[str, Any]:
    print("\n================ Qwen3-1.7B-Q4_K_M (Vulkan llama-server) ================")
    args = [
        "-m", str(QWEN17B_MODEL),
        "-ngl", "99",
        "-t", "2",
        "-b", "256",
        "-ub", "256",
        "-c", "4096",
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "--reasoning-budget", "0",
        "--port", str(NER_PORT),
    ]
    srv = spawn_llama_server(args, port=NER_PORT, label="qwen3-1.7b")
    try:
        print(f"Boot: {srv['spawn_to_health_ms']:.1f} ms | Server RSS: {srv['ram']['server_rss_mb']:.1f} MB")
        official: Dict[str, Dict[str, Any]] = {}
        candidates: Dict[str, Dict[str, Any]] = {}
        per_ep = []
        t0 = time.perf_counter()
        for ep, lines in ep_lines_list:
            ep_text = "\n".join(lines)
            known_terms = [e["term"] for e in official.values()]
            ner_res = call_qwen3_ner(
                NER_URL,
                f"Episode {ep:02d}",
                ep_text,
                known_terms,
                series_name="The Patron of Villains",
            )
            qs = apply_quarantine(f"Ep {ep:02d}", lines, ner_res["result"], official, candidates)
            per_ep.append({
                "ep": ep,
                "elapsed_s": round(ner_res["elapsed_s"], 2),
                "predicted_n": ner_res.get("predicted_n", 0),
                "aborted_loop": ner_res.get("aborted_loop", False),
                "added": qs["added"],
                "quarantined": qs["quarantined"],
            })
            print(
                f"  Ep {ep:02d}: {ner_res['elapsed_s']:.1f}s | pred_n={ner_res.get('predicted_n', 0)} "
                f"| loop_abort={ner_res.get('aborted_loop', False)} | +{qs['added']} official ({qs['quarantined']} Q)"
            )
        total_s = round(time.perf_counter() - t0, 2)
        score = score_against_gold(list(official.values()), gold)
        print(
            f"  [TOTAL {total_s:.1f}s | {total_s/10:.1f}s/ep] Recall={score['core_found']}/{score['core_total']} ({score['recall_pct']}%) "
            f"| Prec={score['precision_pct']}% | Extracted={score['extracted_total']} "
            f"| FP={score['false_positives_count']} | Gender={score['gender_pct']}%"
        )
        return {
            "model": "Qwen3-1.7B-Q4_K_M",
            "spawn_ms": srv["spawn_to_health_ms"],
            "rss_mb": srv["ram"]["server_rss_mb"],
            "total_elapsed_s": total_s,
            "avg_s_per_ep": round(total_s / 10.0, 2),
            "per_ep": per_ep,
            "score": score,
            "entries": list(official.values()),
        }
    finally:
        stop_llama_proc(srv["proc"], NER_PORT)


def run_qwen4b_ref(gold: Dict[str, Any]) -> Dict[str, Any]:
    print("\n================ Qwen3-4B-Q4_K_M (v3.1 Reference) ================")
    v31 = json.loads(QWEN4B_REF_PATH.read_text(encoding="utf-8"))
    entries = v31.get("entries", [])
    score = score_against_gold(entries, gold)
    total_s = float(v31.get("total_elapsed_s") or 921.92)
    print(
        f"  [REF {total_s:.1f}s | {total_s/10:.1f}s/ep] Recall={score['core_found']}/{score['core_total']} ({score['recall_pct']}%) "
        f"| Prec={score['precision_pct']}% | Extracted={score['extracted_total']} "
        f"| FP={score['false_positives_count']} | Gender={score['gender_pct']}%"
    )
    return {
        "model": "Qwen3-4B-Q4_K_M (v3.1 ref)",
        "rss_mb": 3209.7,
        "total_elapsed_s": round(total_s, 2),
        "avg_s_per_ep": round(total_s / 10.0, 2),
        "score": score,
    }


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    ep_lines_list: List[Tuple[int, List[str]]] = []
    for ep in range(1, 11):
        lines, _ = clean_bubbles_for_ner(load_episode(ep), lang="en")
        ep_lines_list.append((ep, lines))

    results: Dict[str, Any] = {"gold_core_count": len(gold["core_entities"])}
    results["qwen3_4b_ref"] = run_qwen4b_ref(gold)
    results["gliner_fp16"] = run_gliner_fp16(gold, ep_lines_list)
    if QWEN17B_MODEL.exists():
        results["qwen3_1_7b"] = run_qwen17b(gold, ep_lines_list)
    else:
        print(f"[SKIP] Missing {QWEN17B_MODEL}")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved full evaluation -> {OUT_JSON}")


if __name__ == "__main__":
    main()
