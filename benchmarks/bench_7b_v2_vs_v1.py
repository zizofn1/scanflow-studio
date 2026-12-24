"""Benchmark: Hy-MT3-7B-MangaAR-v2-Q4_K_M vs 7B v1 baseline.

Reuses the exact same tests & seeds as bench_v2_eval.py so results can be compared
directly against 1.8B v2 and 1.8B v1:
  1. 90-segment corpus (kv_card/w3, x2 slots for 7B memory safety)
  2. 120 stratified held-out val_chat.jsonl samples (chrF++, seed=42)
  3. 40 stratified held-out dpo_val.jsonl samples (win-rate & margin, seed=42)
  4. 14 targeted Context Stress Suite tests (gender_ctx, bleed_resist, long_context)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(ROOT_DIR / "benchmarks") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "benchmarks"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import translator as tr  # noqa: E402
import bench_llm_matrix as bm  # noqa: E402
import bench_v2_eval as bv2  # noqa: E402

REPORT_DIR = ROOT_DIR / "benchmarks" / "reports"
OUT_JSON_PATH = REPORT_DIR / "benchmark_7b_v2_report.json"

V1_7B_PATH = str(ROOT_DIR / "models" / "Hy-MT3-7B-MangaAR-Q4_K_M.gguf")
V2_7B_GGUF = ROOT_DIR / "Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf"
V2_7B_CRDL = ROOT_DIR / "Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf.crdownload"
V2_7B_IN_MODELS = ROOT_DIR / "models" / "Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf"

# 7B optimal flags for 16GB RAM (x2 slots, 2048 ctx, q8_0 KV)
SERVER_FLAGS_7B_X2 = [
    "-ngl", "99", "-t", "4", "-fa", "on",
    "-ctk", "q8_0", "-ctv", "q8_0",
    "-b", "256", "-ub", "256",
    "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5",
    "-np", "2", "-c", "2048",
]


def resolve_v2_7b_path() -> str:
    for p in (V2_7B_IN_MODELS, V2_7B_GGUF, V2_7B_CRDL):
        if p.exists():
            return str(p)
    raise FileNotFoundError("Could not find Hy-MT3-7B-MangaAR-v2-Q4_K_M GGUF file")


def run_7b_model(
    label: str,
    model_path: str,
    val_samples: List[Dict[str, Any]],
    dpo_samples: List[Dict[str, Any]],
) -> Dict[str, Any]:
    print(f"\n==================== {label} ({Path(model_path).name}) ====================", flush=True)
    proc = None
    mon = None
    try:
        proc, load_s, sys_base_mb = bm.start_bench_server(model_path, SERVER_FLAGS_7B_X2, timeout=120.0)
        mon = bm.ServerRAMMonitor(proc.pid)
        mon.start()
        pool = tr.ThreadLocalHTTPPool(bm.BENCH_URL)
        try:
            srv_info = tr.fetch_server_info(pool)
            model_id = f"{label}:{srv_info.get('model') or Path(model_path).stem}"

            # 1. 90-segment Speed & Quality workload (kv_card/w3, x2)
            print(f"[{label}] Running 90-segment Speed & Quality workload (kv_card/w3, x2)...", flush=True)
            corpus_w3 = bm.run_benchmark_workload(
                pool, model_id, workers=2, mode="kv_card",
                ctx_window=3, max_ctx_chars=220, limit_per_lang=30, ram_monitor=mon,
            )
            print(
                f"  -> wall={corpus_w3['wall_sec']}s | eff={corpus_w3['eff_gen_tps']} t/s | "
                f"1x={corpus_w3['single_gen_tps_avg']} t/s | P={corpus_w3['prompt_tps_avg']} t/s | "
                f"KV={corpus_w3['kv_hit_pct']}% | P95={corpus_w3['latency_p95_ms']}ms | "
                f"AR={corpus_w3['avg_arabic_ratio']*100:.1f}% | Gloss={corpus_w3['glossary_adherence_pct']}% | "
                f"Gender={corpus_w3['gender_consistency_pct']}% | L/B={corpus_w3['leak_guard_retries']}/{corpus_w3['bleed_postpass_retries']} | "
                f"Rel={corpus_w3['religious_leaks']} FP={corpus_w3['false_positive_leaks']}",
                flush=True,
            )

            # 2. Held-out val_chat.jsonl (120 stratified samples)
            print(f"[{label}] Running held-out val_chat.jsonl ({len(val_samples)} samples)...", flush=True)
            val_res = bv2.eval_val_chat(pool, val_samples, workers=2)
            print(
                f"  -> chrF++={val_res['chrf_mean']} (ctx={val_res['chrf_with_ctx']}, std={val_res['chrf_standalone']}) | "
                f"AR={val_res['ar_ratio_mean']*100:.1f}% | Gloss={val_res['glossary_hit_pct']}% | "
                f"Leaks={val_res['cjk_leaks']} | Repeats={val_res['repeats']} | wall={val_res['wall_sec']}s",
                flush=True,
            )

            # 3. Held-out dpo_val.jsonl (40 stratified samples)
            print(f"[{label}] Running held-out dpo_val.jsonl ({len(dpo_samples)} samples)...", flush=True)
            dpo_res = bv2.eval_dpo_val(pool, dpo_samples, workers=2)
            print(
                f"  -> DPO win_rate={dpo_res['win_pct']}% ({dpo_res['wins']}/{dpo_res['n']}) | "
                f"chrF_chosen={dpo_res['chrf_chosen_mean']} vs rej={dpo_res['chrf_rejected_mean']} | "
                f"margin={dpo_res['avg_margin']:+.2f}",
                flush=True,
            )

            # 4. Context Stress Suite (14 targeted tests)
            print(f"[{label}] Running Context Stress Suite ({len(bv2.CONTEXT_STRESS_TESTS)} tests)...", flush=True)
            stress_res = bv2.eval_context_stress(pool)
            print(
                f"  -> Stress={stress_res['passed']}/{stress_res['total']} ({stress_res['pct']}%) | "
                f"gender={stress_res['by_kind']['gender_ctx']['passed']}/{stress_res['by_kind']['gender_ctx']['total']} | "
                f"bleed={stress_res['by_kind']['bleed_resist']['passed']}/{stress_res['by_kind']['bleed_resist']['total']} | "
                f"long={stress_res['by_kind']['long_context']['passed']}/{stress_res['by_kind']['long_context']['total']}",
                flush=True,
            )
        finally:
            pool.close()

        mon.stop()
        llm_delta_mb = max(0.0, mon.sys_peak_mb - sys_base_mb)
        return {
            "label": label,
            "model_file": Path(model_path).name,
            "size_mb": round(Path(model_path).stat().st_size / 1048576.0, 1),
            "load_sec": round(load_s, 2),
            "llm_peak_rss_mb": round(mon.llm_peak_rss_mb, 1),
            "llm_sys_delta_mb": round(llm_delta_mb, 1),
            "corpus_w3": corpus_w3,
            "val_chat": val_res,
            "dpo_val": dpo_res,
            "context_stress": stress_res,
        }
    finally:
        if mon is not None:
            mon.stop()
        bm.stop_bench_server(proc)


def main() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    v2_path = resolve_v2_7b_path()
    val_samples = bv2.sample_val_chat(per_bucket=30, seed=42)
    dpo_samples = bv2.sample_dpo_val(total=40, seed=42)
    print(f"7B v2 path: {v2_path}", flush=True)
    print(f"7B v1 path: {V1_7B_PATH}", flush=True)
    print(f"Prepared {len(val_samples)} val_chat & {len(dpo_samples)} dpo_val samples.", flush=True)

    results: Dict[str, Any] = {}
    for label, path in [("v2_7B_Q4_K_M", v2_path), ("v1_7B_Q4_K_M", V1_7B_PATH)]:
        results[label] = run_7b_model(label, path, val_samples, dpo_samples)
        report = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "flags": SERVER_FLAGS_7B_X2,
            **results,
        }
        OUT_JSON_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nSaved 7B benchmark JSON -> {OUT_JSON_PATH}", flush=True)


if __name__ == "__main__":
    main()
