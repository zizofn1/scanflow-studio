import argparse
import http.client
import json
import os
import re
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

# Fix Unicode printing on Windows CMD/PowerShell
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    import psutil
except ImportError:
    psutil = None

DEFAULT_SERVER = "http://127.0.0.1:8080"
NON_TRANSLATABLE_RE = re.compile(r"^[\s\d\.\,\!\?\-\—\–\…\~\*\(\)\[\]\"\'\/\\:;+=#@%©]+$")
ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF]")


class ThreadLocalHTTPPool:
    def __init__(self, base_url: str):
        parsed = urlparse(base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 8080
        self._local = threading.local()

    def _get_conn(self) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=180)
            self._local.conn = conn
        return conn

    def get_json(self, path: str) -> Optional[dict]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None
        finally:
            conn.close()
        return None

    def post_json(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
        for attempt in range(2):
            conn = self._get_conn()
            try:
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8")
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}: {raw[:200]}")
                return json.loads(raw)
            except (http.client.HTTPException, ConnectionError, OSError):
                try:
                    conn.close()
                except Exception:
                    pass
                self._local.conn = None
                if attempt == 1:
                    raise


def fetch_server_info(pool: ThreadLocalHTTPPool) -> dict:
    """Kay-jib ma3loumat llama-server (model, n_ctx, total_slots)."""
    info = {"model": "unknown", "n_ctx_total": None, "total_slots": None, "slot_ctx": None}
    props = pool.get_json("/props")
    if props:
        info["model"] = os.path.basename(props.get("model_path", "unknown"))
        info["total_slots"] = props.get("total_slots")
        gen_cfg = props.get("default_generation_settings", {})
        slot_ctx = gen_cfg.get("n_ctx")
        info["slot_ctx"] = slot_ctx
        if slot_ctx and info["total_slots"]:
            info["n_ctx_total"] = slot_ctx * info["total_slots"]
    models = pool.get_json("/v1/models")
    if models and models.get("data"):
        info["model"] = models["data"][0].get("id", info["model"])
    return info


def segment_text(raw_text: str, lang: str, max_chars: int = 180) -> List[str]:
    """
    Kay-9sem fichier .txt l-segments b7al speech bubbles dial Webtoon:
    - cn: kay-jme3 hard line-breaks dial cn.txt w kay-9sem 3la 3alamat tar9im Siniya.
    - en: kay-9sem paragraphs twal l-1..2 sentences (<= max_chars).
    - kr: kay-9sem b stor/paragraphs m3a tna9iya dial blanks.
    """
    text = raw_text.replace("\r\n", "\n").strip()
    segments: List[str] = []

    if lang == "cn":
        # cn.txt fih fullwidth spaces (U+3000) l-bidaya dial kol paragraph + hard wraps
        paragraphs = re.split(r"\n\s*\n|\u3000+", text)
        for p in paragraphs:
            clean_p = re.sub(r"\s*\n\s*", "", p).strip()
            if not clean_p:
                continue
            # 9sem b 。 ． ！ ？ bach n-7akio bubbles dial Manhua
            parts = re.split(r"(?<=[。．！？])", clean_p)
            buf = ""
            for part in parts:
                part = part.strip()
                if not part:
                    continue
                if buf and len(buf) + len(part) > max_chars:
                    segments.append(buf)
                    buf = part
                else:
                    buf += part
            if buf:
                segments.append(buf)

    elif lang == "en":
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        for p in paragraphs:
            clean_p = " ".join(p.split())
            if len(clean_p) <= max_chars:
                segments.append(clean_p)
                continue
            sents = re.split(r"(?<=[.!?\"”])\s+", clean_p)
            buf = ""
            for s in sents:
                if buf and len(buf) + len(s) + 1 > max_chars:
                    segments.append(buf)
                    buf = s
                else:
                    buf = f"{buf} {s}".strip() if buf else s
            if buf:
                segments.append(buf)

    else:  # kr
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        for ln in lines:
            if len(ln) <= max_chars:
                segments.append(ln)
            else:
                sents = re.split(r"(?<=[.!?])\s+", ln)
                for s in sents:
                    if s.strip():
                        segments.append(s.strip())

    return segments


def build_hy_mt_prompt(text: str, prev_context: List[str], max_ctx_chars: int = 120) -> str:
    ctx_clean = ""
    if prev_context:
        joined = " ".join(prev_context)
        ctx_clean = joined[-max_ctx_chars:].strip()

    if ctx_clean:
        return (
            f"{ctx_clean}\n"
            f"参考上面的信息，把下面的文本翻译成阿拉伯语，注意不需要翻译上文，也不要额外解释：\n"
            f"{text}"
        )
    return f"将以下文本翻译为阿拉伯语，注意只需要输出翻译后的结果，不要额外解释：\n{text}"


def clean_output(text: str) -> str:
    t = re.sub(r"\s*\n+\s*", " ", text.strip())
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'«»":
        t = t[1:-1].strip()
    return t


def arabic_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 1.0
    ar = len(ARABIC_CHAR_RE.findall(text))
    return ar / len(letters)


def looks_like_leak(src: str, out: str, used_ctx: bool) -> bool:
    if not used_ctx:
        return False
    s_len = max(1, len(src.strip()))
    o_len = len(out.strip())
    return s_len <= 18 and o_len > max(45, s_len * 4.5)


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def translate_one_instrumented(
    pool: ThreadLocalHTTPPool,
    idx: int,
    src_text: str,
    prev_ctx: List[str],
    use_context: bool,
    max_ctx_chars: int,
) -> dict:
    t0 = time.perf_counter()

    if not src_text.strip() or NON_TRANSLATABLE_RE.match(src_text.strip()):
        return {
            "id": idx,
            "src": src_text,
            "ar": src_text,
            "bypassed": True,
            "latency_ms": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_tokens": 0,
            "prompt_tps": 0.0,
            "gen_tps": 0.0,
            "leak_retried": False,
            "error": None,
        }

    ctx_active = use_context and bool(prev_ctx) and len(src_text.strip()) > 10
    prompt = build_hy_mt_prompt(src_text, prev_ctx if ctx_active else [], max_ctx_chars)
    max_tok = min(448, max(64, len(src_text) * 4))

    def call(p_text: str):
        payload = {
            "messages": [{"role": "user", "content": p_text}],
            "temperature": 0.25,
            "top_p": 0.6,
            "top_k": 20,
            "repeat_penalty": 1.05,
            "max_tokens": max_tok,
        }
        return pool.post_json("/v1/chat/completions", payload)

    leak_retried = False
    try:
        data = call(prompt)
        ar = clean_output(data["choices"][0]["message"]["content"])

        if looks_like_leak(src_text, ar, ctx_active):
            leak_retried = True
            data = call(build_hy_mt_prompt(src_text, [], max_ctx_chars))
            ar = clean_output(data["choices"][0]["message"]["content"])

        usage = data.get("usage", {})
        timings = data.get("timings", {})

        return {
            "id": idx,
            "src": src_text,
            "ar": ar,
            "bypassed": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": int(usage.get("prompt_tokens", timings.get("prompt_n", 0))),
            "completion_tokens": int(usage.get("completion_tokens", timings.get("predicted_n", 0))),
            "cache_tokens": int(timings.get("cache_n", 0)),
            "prompt_tps": round(float(timings.get("prompt_per_second", 0.0)), 2),
            "gen_tps": round(float(timings.get("predicted_per_second", 0.0)), 2),
            "leak_retried": leak_retried,
            "error": None,
        }
    except Exception as e:
        return {
            "id": idx,
            "src": src_text,
            "ar": "",
            "bypassed": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_tokens": 0,
            "prompt_tps": 0.0,
            "gen_tps": 0.0,
            "leak_retried": leak_retried,
            "error": str(e),
        }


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
) -> dict:
    raw = Path(file_path).read_text(encoding="utf-8", errors="replace")
    all_segments = segment_text(raw, lang=lang)
    total_available = len(all_segments)
    segments = all_segments[:max_segments] if max_segments > 0 else all_segments
    n = len(segments)

    # Check ch7al men jomla m-3awda (TM cache potential)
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

    with ThreadPoolExecutor(max_workers=min(workers, max(1, n))) as ex:
        fut_map = {
            ex.submit(
                translate_one_instrumented,
                pool, i, seg, prev_ctx, use_context, max_ctx_chars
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

    wall_sec = time.perf_counter() - t_start

    # Aggregate metrics
    llm_items = [r for r in results if not r["bypassed"] and r["error"] is None]
    bypassed_count = sum(1 for r in results if r["bypassed"])
    errors = [r for r in results if r["error"] is not None]
    leak_retries = sum(1 for r in results if r["leak_retried"])

    latencies = [r["latency_ms"] for r in llm_items]
    p_toks = [r["prompt_tokens"] for r in llm_items]
    c_toks = [r["completion_tokens"] for r in llm_items]
    cache_toks = [r["cache_tokens"] for r in llm_items]
    p_tps = [r["prompt_tps"] for r in llm_items if r["prompt_tps"] > 0]
    g_tps = [r["gen_tps"] for r in llm_items if r["gen_tps"] > 0]

    # Context Drift check (First 10 vs Last 10)
    first_10_ctx = round(statistics.mean(p_toks[:10]), 1) if p_toks else 0.0
    last_10_ctx = round(statistics.mean(p_toks[-10:]), 1) if p_toks else 0.0
    max_p_tok = max(p_toks) if p_toks else 0
    ctx_usage_pct = round((max_p_tok / slot_ctx) * 100, 1) if (slot_ctx and max_p_tok) else None

    # Quality & Anomaly heuristics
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

    # Save translated text file for manual reading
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
    parser.add_argument("--workers", type=int, default=4, help="Parallel threads (match llama-server -np)")
    parser.add_argument("--max-segments", type=int, default=40, help="Max segments per file (0 = ALL)")
    parser.add_argument("--no-context", action="store_true", help="Disable sliding context window")
    parser.add_argument("--ctx-window", type=int, default=2, help="Previous bubbles in context")
    parser.add_argument("--max-ctx-chars", type=int, default=120, help="Max chars in context")
    parser.add_argument("--out-dir", default="bench_out", help="Folder for Arabic output texts")
    args = parser.parse_args()

    pool = ThreadLocalHTTPPool(args.server)
    server_info = fetch_server_info(pool)
    print(f"Connected to {args.server} -> {server_info}")

    test_files = [
        ("cn", "cn.txt"),
        ("en", "en.txt"),
        ("kr", "KR.txt"),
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
        )
        reports.append(rep)

    print_summary_table(reports, server_info, args)

    full_report = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "server_info": server_info,
        "config": vars(args),
        "reports": reports,
    }
    report_path = "benchmark_translation_report.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(full_report, f, ensure_ascii=False, indent=2)

    print(f"\nFull JSON report -> {report_path}")
    print(f"Arabic outputs   -> {args.out_dir}/ (9rahom bach t-9ayem jawdat tarjama)")


if __name__ == "__main__":
    main()
