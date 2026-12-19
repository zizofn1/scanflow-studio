"""Benchmark suite and CLI extracted from translator.py."""

import argparse
import json
import os
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional

# Ensure project root is importable when executed directly as a script
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# Fix Unicode printing on Windows CMD/PowerShell
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    import psutil
except ImportError:
    psutil = None

from translator import (
    DEFAULT_SERVER,
    NON_TRANSLATABLE_RE,
    ThreadLocalHTTPPool,
    arabic_ratio,
    fetch_server_info,
    has_context_bleed,
    load_json_dict,
    match_sfx,
    save_json_dict,
    segment_text,
    tm_key,
    translate_batch_instrumented,
    translate_one_instrumented,
)


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def benchmark_file(
    pool: ThreadLocalHTTPPool,
    file_path: str,
    lang: str,
    workers: int,
    use_context: bool,
    ctx_window: int,
    max_ctx_chars: int,
    max_segments: int,
    slot_ctx: Optional[int],
    out_dir: str,
    glossary: Optional[Dict[str, str]] = None,
    tm_cache: Optional[Dict[str, str]] = None,
    tm_lock: Optional[threading.Lock] = None,
    batch_size: int = 1,
    model: str = "",
) -> dict:
    raw = Path(file_path).read_text(encoding="utf-8", errors="replace")
    all_segments = segment_text(raw, lang=lang)
    total_available = len(all_segments)
    segments = all_segments[:max_segments] if max_segments > 0 else all_segments
    n = len(segments)

    unique_segs = len(set(segments))
    duplicate_src_count = n - unique_segs

    ram_before_mb = psutil.virtual_memory().used / (1024 * 1024) if psutil else None
    peak_ram_mb = ram_before_mb

    tasks = []
    for i, seg in enumerate(segments):
        prev_ctx = segments[max(0, i - ctx_window):i]
        tasks.append((i, seg, prev_ctx))

    results: List[Optional[dict]] = [None] * n
    t_start = time.perf_counter()

    if batch_size > 1:
        # Pre-filter bypassed/SFX/cached items so batches only hold real LLM items
        llm_queue = []
        done_count = 0
        for i, seg, prev_ctx in tasks:
            if not seg.strip() or NON_TRANSLATABLE_RE.match(seg.strip()) or match_sfx(seg) is not None:
                results[i] = translate_one_instrumented(
                    pool, i, seg, prev_ctx, lang, False, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                )
                done_count += 1
                continue
            if tm_cache is not None:
                cache_k = tm_key(lang, seg, model=model)
                if cache_k in tm_cache:
                    results[i] = translate_one_instrumented(
                        pool, i, seg, prev_ctx, lang, False, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                    )
                    done_count += 1
                    continue
            llm_queue.append((i, seg, prev_ctx))

        batches = [llm_queue[k:k + batch_size] for k in range(0, len(llm_queue), batch_size)]
        with ThreadPoolExecutor(max_workers=min(workers, max(1, len(batches)))) as ex:
            fut_map = {
                ex.submit(
                    translate_batch_instrumented,
                    pool, b, lang, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                ): b
                for b in batches
            }
            for fut in as_completed(fut_map):
                for res in fut.result():
                    results[res["id"]] = res
                    done_count += 1
                if psutil:
                    cur_ram = psutil.virtual_memory().used / (1024 * 1024)
                    peak_ram_mb = max(peak_ram_mb, cur_ram)
                elapsed_now = time.perf_counter() - t_start
                print(f"  [{lang.upper()}] Progress: {done_count}/{n} ({elapsed_now:.1f}s)", flush=True)
    else:
        with ThreadPoolExecutor(max_workers=min(workers, max(1, n))) as ex:
            fut_map = {
                ex.submit(
                    translate_one_instrumented,
                    pool, i, seg, prev_ctx, lang, use_context, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                ): i
                for i, seg, prev_ctx in tasks
            }
            done_count = 0
            for fut in as_completed(fut_map):
                res = fut.result()
                results[res["id"]] = res
                done_count += 1
                if psutil and done_count % 5 == 0:
                    cur_ram = psutil.virtual_memory().used / (1024 * 1024)
                    peak_ram_mb = max(peak_ram_mb, cur_ram)
                if done_count % 10 == 0 or done_count == n:
                    elapsed_now = time.perf_counter() - t_start
                    print(f"  [{lang.upper()}] Progress: {done_count}/{n} ({elapsed_now:.1f}s)", flush=True)

    # Post-pass: check overlap bleed m3a s-stoura li qbel w retry bla context b temp=0.0
    bleed_retries = 0
    if use_context and batch_size <= 1 and n > 1:
        for i in range(1, n):
            cur = results[i]
            if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                continue
            bleed_found = False
            for j in range(max(0, i - ctx_window), i):
                prev = results[j]
                if prev and has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"]):
                    bleed_found = True
                    break
            if bleed_found:
                bleed_retries += 1
                fixed = translate_one_instrumented(
                    pool, i, cur["src"], [], lang, False, max_ctx_chars, glossary, None, None
                )
                fixed["leak_retried"] = True
                results[i] = fixed
                if tm_cache is not None and fixed["ar"].strip() and not fixed["needs_review"]:
                    cache_k = tm_key(lang, fixed["src"], model=model)
                    if tm_lock:
                        with tm_lock:
                            tm_cache[cache_k] = fixed["ar"]
                    else:
                        tm_cache[cache_k] = fixed["ar"]

    wall_sec = time.perf_counter() - t_start

    llm_items = [r for r in results if not r["bypassed"] and not r["cache_hit"] and r["error"] is None]
    bypassed_count = sum(1 for r in results if r["bypassed"])
    cache_hits = sum(1 for r in results if r["cache_hit"])
    errors = [r for r in results if r["error"] is not None]
    leak_retries = sum(1 for r in results if r["leak_retried"])
    batch_fallbacks = sum(1 for r in results if r.get("batch_fallback"))
    needs_review_count = sum(1 for r in results if r.get("needs_review"))

    latencies = [r["latency_ms"] for r in llm_items]
    p_toks = [r["prompt_tokens"] for r in llm_items]
    c_toks = [r["completion_tokens"] for r in llm_items]
    cache_toks = [r["cache_tokens"] for r in llm_items]
    p_tps = [r["prompt_tps"] for r in llm_items if r["prompt_tps"] > 0]
    g_tps = [r["gen_tps"] for r in llm_items if r["gen_tps"] > 0]

    first_10_ctx = round(statistics.mean(p_toks[:10]), 1) if p_toks else 0.0
    last_10_ctx = round(statistics.mean(p_toks[-10:]), 1) if p_toks else 0.0
    max_p_tok = max(p_toks) if p_toks else 0
    ctx_usage_pct = round((max_p_tok / slot_ctx) * 100, 1) if (slot_ctx and max_p_tok) else None

    ar_ratios = [arabic_ratio(r["ar"]) for r in llm_items]
    low_arabic_items = [
        {"id": r["id"], "src": r["src"][:60], "ar": r["ar"][:60], "ar_ratio": round(arabic_ratio(r["ar"]), 2)}
        for r in llm_items if arabic_ratio(r["ar"]) < 0.50 and len(r["ar"]) > 4
    ]
    empty_count = sum(1 for r in llm_items if not r["ar"].strip())
    adj_dup_count = sum(
        1 for i in range(1, n)
        if results[i]["ar"] == results[i - 1]["ar"]
        and results[i]["src"] != results[i - 1]["src"]
        and not results[i]["bypassed"]
    )

    total_p_tok = sum(p_toks)
    total_c_tok = sum(c_toks)
    eff_gen_tps = round(total_c_tok / wall_sec, 2) if wall_sec > 0 else 0.0

    os.makedirs(out_dir, exist_ok=True)
    out_txt = os.path.join(out_dir, f"{Path(file_path).stem}_ar.txt")
    with open(out_txt, "w", encoding="utf-8") as f:
        for r in results:
            f.write(f"[{r['id']:03d}] SRC: {r['src']}\n")
            f.write(f"      AR : {r['ar']}\n\n")

    return {
        "file": file_path,
        "lang": lang,
        "segments_available": total_available,
        "segments_tested": n,
        "bypassed_non_translatable": bypassed_count,
        "duplicate_src_potential_cache": duplicate_src_count,
        "timing": {
            "wall_time_sec": round(wall_sec, 3),
            "sec_per_segment": round(wall_sec / max(1, n), 3),
            "latency_avg_ms": round(statistics.mean(latencies), 1) if latencies else 0.0,
            "latency_p50_ms": round(percentile(latencies, 50), 1),
            "latency_p95_ms": round(percentile(latencies, 95), 1),
            "prompt_tok_per_sec_avg": round(statistics.mean(p_tps), 1) if p_tps else 0.0,
            "gen_tok_per_sec_avg": round(statistics.mean(g_tps), 1) if g_tps else 0.0,
            "effective_parallel_gen_tps": eff_gen_tps,
        },
        "context": {
            "total_prompt_tokens": total_p_tok,
            "total_completion_tokens": total_c_tok,
            "total_kv_cached_tokens": sum(cache_toks),
            "prompt_tokens_min": min(p_toks) if p_toks else 0,
            "prompt_tokens_avg": round(statistics.mean(p_toks), 1) if p_toks else 0.0,
            "prompt_tokens_max": max_p_tok,
            "slot_ctx_limit": slot_ctx,
            "slot_ctx_peak_pct": ctx_usage_pct,
            "drift_first10_vs_last10": f"{first_10_ctx} -> {last_10_ctx} tok",
        },
        "quality_audit": {
            "avg_arabic_ratio": round(statistics.mean(ar_ratios), 3) if ar_ratios else 0.0,
            "low_arabic_count": len(low_arabic_items),
            "empty_outputs": empty_count,
            "leak_guard_retries": leak_retries,
            "bleed_postpass_retries": bleed_retries,
            "batch_fallbacks": batch_fallbacks,
            "needs_review_count": needs_review_count,
            "tm_cache_hits": cache_hits,
            "adjacent_duplicate_outputs": adj_dup_count,
            "http_errors": len(errors),
            "flagged_samples": low_arabic_items[:5],
        },
        "system": {
            "ram_before_mb": round(ram_before_mb, 1) if ram_before_mb else None,
            "ram_peak_mb": round(peak_ram_mb, 1) if peak_ram_mb else None,
        },
        "output_txt": out_txt,
        "samples": [
            {"id": r["id"], "src": r["src"], "ar": r["ar"], "ms": r["latency_ms"], "p_tok": r["prompt_tokens"]}
            for r in results[:3]
        ],
    }


def print_summary_table(reports: List[dict], server_info: dict, args):
    print("\n" + "=" * 95)
    print(f"BENCHMARK SUMMARY | Model: {server_info['model']} | Workers: {args.workers} | "
          f"Context: {'ON' if not args.no_context else 'OFF'} | SlotCtx: {server_info['slot_ctx']}")
    print("=" * 95)
    header = (
        f"{'File':<10} | {'Segs':>5} | {'Wall(s)':>7} | {'P95(ms)':>7} | "
        f"{'Eff t/s':>7} | {'Ctx Avg/Max':>11} | {'Drift(10->10)':>14} | {'AR%':>5} | {'Leak/Err':>8}"
    )
    print(header)
    print("-" * 95)
    for r in reports:
        t = r["timing"]
        c = r["context"]
        q = r["quality_audit"]
        ctx_str = f"{c['prompt_tokens_avg']:.0f}/{c['prompt_tokens_max']}"
        drift_str = c["drift_first10_vs_last10"].replace(" tok", "")
        leak_err = f"{q['leak_guard_retries']}/{q['http_errors']}"
        print(
            f"{os.path.basename(r['file']):<10} | {r['segments_tested']:>5} | "
            f"{t['wall_time_sec']:>7.2f} | {t['latency_p95_ms']:>7.0f} | "
            f"{t['effective_parallel_gen_tps']:>7.1f} | {ctx_str:>11} | "
            f"{drift_str:>14} | {q['avg_arabic_ratio']*100:>4.1f}% | {leak_err:>8}"
        )
    print("=" * 95)


def main():
    parser = argparse.ArgumentParser(description="Full Benchmark Suite for Local Webtoon Translation")
    parser.add_argument("--server", default=DEFAULT_SERVER, help="llama-server base URL")
    parser.add_argument("--workers", type=int, default=2, help="Parallel threads (match llama-server -np)")
    parser.add_argument("--max-segments", type=int, default=40, help="Max segments per file (0 = ALL)")
    parser.add_argument("--no-context", action="store_true", help="Disable sliding context window")
    parser.add_argument("--ctx-window", type=int, default=2, help="Previous bubbles in context")
    parser.add_argument("--max-ctx-chars", type=int, default=120, help="Max chars in context")
    parser.add_argument("--out-dir", default="benchmarks/bench_out_latest", help="Folder for Arabic output texts")
    parser.add_argument("--glossary", default=None, help="Optional JSON glossary file (src -> ar)")
    parser.add_argument("--tm-cache", default=None, help="Optional JSON TM cache file to read/write (e.g. data/cache/tm_cache.json)")
    parser.add_argument("--batch-size", type=int, default=1, help="Number of bubbles per LLM request (e.g. 5)")
    args = parser.parse_args()

    glossary = load_json_dict(args.glossary)
    if glossary:
        print(f"Loaded glossary: {len(glossary)} entries from {args.glossary}")

    tm_cache = load_json_dict(args.tm_cache) if args.tm_cache else None
    tm_lock = threading.Lock() if tm_cache is not None else None
    if tm_cache is not None:
        print(f"Loaded TM cache: {len(tm_cache)} entries from {args.tm_cache}")

    pool = ThreadLocalHTTPPool(args.server)
    server_info = fetch_server_info(pool)
    print(f"Connected to {args.server} -> {server_info}")

    test_files = [
        ("cn", "samples/cn.txt"),
        ("en", "samples/en.txt"),
        ("kr", "samples/KR.txt"),
    ]

    reports = []
    for lang, path in test_files:
        if not os.path.exists(path):
            print(f"[SKIP] {path} not found")
            continue
        print(f"\n>>> Benchmarking {path} (lang={lang}, workers={args.workers}, max_segments={args.max_segments})...")
        rep = benchmark_file(
            pool=pool,
            file_path=path,
            lang=lang,
            workers=args.workers,
            use_context=not args.no_context,
            ctx_window=args.ctx_window,
            max_ctx_chars=args.max_ctx_chars,
            max_segments=args.max_segments,
            slot_ctx=server_info["slot_ctx"],
            out_dir=args.out_dir,
            glossary=glossary,
            tm_cache=tm_cache,
            tm_lock=tm_lock,
            batch_size=args.batch_size,
            model=server_info.get("model", ""),
        )
        reports.append(rep)

    if args.tm_cache and tm_cache is not None:
        save_json_dict(args.tm_cache, tm_cache)
        print(f"Saved TM cache   -> {args.tm_cache} ({len(tm_cache)} entries)")

    print_summary_table(reports, server_info, args)

    full_report = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "server_info": server_info,
        "config": vars(args),
        "reports": reports,
    }
    os.makedirs("benchmarks/reports", exist_ok=True)
    report_name = Path(args.out_dir).name
    report_path = os.path.join("benchmarks", "reports", f"benchmark_report_{report_name}.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(full_report, f, ensure_ascii=False, indent=2)

    print(f"\nFull JSON report -> {report_path}")
    print(f"Arabic outputs   -> {args.out_dir}/")


if __name__ == "__main__":
    main()
