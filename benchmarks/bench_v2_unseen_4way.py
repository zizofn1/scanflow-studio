"""Benchmark 2: 4-Way 1.8B Comparison (v1-Q4, v1-Q8, v2-Q4, v2-Q8) on 9 Unseen Site Manhwa Chapters.

Compares all 4 local 1.8B GGUF models on 3 different unseen real manhwa chapters per language
(KR, ZH, EN = 9 chapters total, 40 sequential dialogue bubbles each = 360 unseen bubbles).

Read-only on data/captures/ and models/. Uses vault.py to decrypt locked JSONs and images.
"""

from __future__ import annotations

import gc
import json
import re
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(ROOT_DIR / "benchmarks") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "benchmarks"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import vault  # noqa: E402
import translator as tr  # noqa: E402
import bench_llm_matrix as bm  # noqa: E402

REPORT_DIR = ROOT_DIR / "benchmarks" / "reports"
CORPUS_CACHE_PATH = REPORT_DIR / "bench2_unseen_corpus.json"
OUT_JSON_PATH = REPORT_DIR / "benchmark_2_unseen_4way.json"

BUBBLES_PER_CHAPTER = 40
CTX_WINDOW = 2
MAX_CTX_CHARS = 180
WORKERS = 4

SERVER_FLAGS_X4 = [
    "-ngl", "99", "-t", "4", "-fa", "on",
    "-ctk", "q8_0", "-ctv", "q8_0",
    "-b", "256", "-ub", "256",
    "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5",
    "-np", "4", "-c", "4096",
]

MODELS_4WAY: List[Tuple[str, str]] = [
    ("v1_Q4_K_M", str(ROOT_DIR / "models" / "Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf")),
    ("v1_Q8_0", str(ROOT_DIR / "models" / "Hy-MT3-1.8B-MangaAR-Q8_0.gguf")),
    ("v2_Q4_K_M", str(ROOT_DIR / "Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf")),
    ("v2_Q8_0", str(ROOT_DIR / "Hy-MT3-1.8B-MangaAR-v2-Q8_0.gguf")),
]

CHAPTER_SPECS: List[Dict[str, str]] = [
    # Korean (3 distinct unseen series)
    {"lang": "kr", "series": "생존지상주의", "folder": "생존지상주의_—_1화_2026-12-18_01-10", "source": "ocr_json"},
    {"lang": "kr", "series": "천재 타자가 강속구를 숨김", "folder": "천재_타자가_강속구를_숨김_—_1화_2026-12-18_01-42", "source": "ocr_json"},
    {"lang": "kr", "series": "계속 써도 돈이 쌓임", "folder": "계속_써도_돈이_쌓임_—_1화_2026-12-19_08-51", "source": "vault_ocr"},
    # Chinese (3 distinct unseen series)
    {"lang": "zh", "series": "A Wimps Tower Strategy Guide", "folder": "A_Wimps_Tower_Strategy_Guide_—_Episode_10_2026-12-20_16-38", "source": "ocr_json"},
    {"lang": "zh", "series": "野蠻人的奇幻生存記", "folder": "第16話_-_16_野蠻人的奇幻生存記_2026-12-14-00-09", "source": "ocr_json"},
    {"lang": "zh", "series": "非官方校園戀人", "folder": "第10話_-_10_非官方校園戀人_2026-12-14-00-50", "source": "ocr_json"},
    # English (3 distinct unseen series)
    {"lang": "en", "series": "The Lazy Lord Masters The Sword", "folder": "The_Lazy_Lord_Masters_The_Sword_—_Episode_10_2026-12-19_21-42", "source": "ocr_json"},
    {"lang": "en", "series": "The Patron Of Villains", "folder": "The_Patron_Of_Villains_—_Episode_10_2026-12-18_14-34", "source": "ocr_json"},
    {"lang": "en", "series": "Veteran of the Apocalypse", "folder": "Veteran_of_the_Apocalypse_—_Chapter_1_2026-12-16_21-31", "source": "ocr_json"},
]

FOREIGN_LEAK_RE = re.compile(
    r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F]"
)
RELIGIOUS_LEAK_RE = re.compile(r"(?<![\u0621-\u064A])إله(?![\u0621-\u064A])|الجحيم")
URL_OR_CREDIT_RE = re.compile(r"(https?://|www\.|\.com|\.net|\.org|discord|scanlation|translated by)", re.I)


def _is_clean_bubble(text: str, lang: str) -> bool:
    t = text.strip()
    if len(t) < 2:
        return False
    if URL_OR_CREDIT_RE.search(t):
        return False
    if tr.NON_TRANSLATABLE_RE.match(t):
        return False
    if lang == "kr" and not re.search(r"[\uAC00-\uD7AF]", t):
        return False
    if lang == "zh" and not re.search(r"[\u4E00-\u9FFF]", t):
        return False
    if lang == "en" and not re.search(r"[A-Za-z]", t):
        return False
    return True


def _extract_bubbles_from_ocr_json(folder_path: Path, lang: str, target_n: int) -> List[str]:
    ocr_p = folder_path / "ocr_bubbles.json"
    data = vault.read_json_locked(ocr_p)
    raw: List[str] = []
    if isinstance(data, list):
        for page in data:
            if isinstance(page, dict) and isinstance(page.get("bubbles"), list):
                for b in page["bubbles"]:
                    if isinstance(b, dict):
                        txt = str(b.get("text") or "").strip()
                        if txt:
                            raw.append(txt)
    elif isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                for b in v:
                    if isinstance(b, dict):
                        txt = str(b.get("text") or "").strip()
                        if txt:
                            raw.append(txt)

    cleaned = [t for t in raw if _is_clean_bubble(t, lang)]
    # Start slightly into chapter to skip title/watermark banners when enough bubbles exist
    start = 5 if len(cleaned) >= target_n + 15 else 0
    return cleaned[start : start + target_n]


def _extract_bubbles_from_vault_ocr(folder_path: Path, lang: str, target_n: int) -> List[str]:
    import ocr_engine

    files = sorted(vault.list_vault_files(folder_path))
    if not files:
        raise RuntimeError(f"No files found in vault: {folder_path}")

    print(f"  [OCR] Decrypting {len(files)} images from {folder_path.name} into temp dir...", flush=True)
    collected: List[str] = []
    with tempfile.TemporaryDirectory() as tmpd:
        tmp_dir = Path(tmpd)
        eng = ocr_engine.WebtoonOCREngine(ocr_engine.OCRConfig(lang="korean"))
        try:
            for idx, fname in enumerate(files):
                raw_bytes = vault.read_vault_file(folder_path, fname)
                if not raw_bytes:
                    continue
                img_path = tmp_dir / fname
                img_path.write_bytes(raw_bytes)
                res = eng.process_image(str(img_path), None)
                for b in res.get("bubbles", []):
                    txt = str(b.get("text") or "").strip()
                    if _is_clean_bubble(txt, lang):
                        collected.append(txt)
                # Remove temp image immediately
                try:
                    img_path.unlink()
                except OSError:
                    pass
                if (idx + 1) % 10 == 0:
                    print(f"    processed {idx + 1}/{len(files)} pages -> {len(collected)} clean KR bubbles", flush=True)
                if len(collected) >= target_n + 15:
                    break
        finally:
            ocr_engine.clear_openvino_caches()
            gc.collect()

    start = 5 if len(collected) >= target_n + 15 else 0
    return collected[start : start + target_n]


def load_or_build_corpus() -> List[Dict[str, Any]]:
    if CORPUS_CACHE_PATH.exists():
        data = json.loads(CORPUS_CACHE_PATH.read_text(encoding="utf-8"))
        if len(data) == len(CHAPTER_SPECS) and all(len(ch["bubbles"]) == BUBBLES_PER_CHAPTER for ch in data):
            print(f"Loaded cached unseen corpus: {CORPUS_CACHE_PATH} ({len(data)} chapters)", flush=True)
            return data

    chapters: List[Dict[str, Any]] = []
    cap_dir = ROOT_DIR / "data" / "captures"
    for spec in CHAPTER_SPECS:
        fp = cap_dir / spec["folder"]
        if not fp.exists():
            raise FileNotFoundError(f"Missing chapter folder: {fp}")
        print(f"Extracting [{spec['lang'].upper()}] {spec['series']} ({spec['source']})...", flush=True)
        if spec["source"] == "ocr_json":
            bubbles = _extract_bubbles_from_ocr_json(fp, spec["lang"], BUBBLES_PER_CHAPTER)
        else:
            bubbles = _extract_bubbles_from_vault_ocr(fp, spec["lang"], BUBBLES_PER_CHAPTER)
        if len(bubbles) < BUBBLES_PER_CHAPTER:
            raise RuntimeError(f"Only got {len(bubbles)} bubbles for {spec['series']} (need {BUBBLES_PER_CHAPTER})")
        chapters.append({
            "lang": spec["lang"],
            "series": spec["series"],
            "folder": spec["folder"],
            "source": spec["source"],
            "bubbles": bubbles,
        })
        print(f"  -> OK: {len(bubbles)} bubbles", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    CORPUS_CACHE_PATH.write_text(json.dumps(chapters, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved unseen corpus cache -> {CORPUS_CACHE_PATH}", flush=True)
    return chapters


def _is_length_anomaly(src: str, ar: str, lang: str) -> bool:
    s_len = max(1, len(src.strip()))
    a_len = len(ar.strip())
    if a_len == 0:
        return True
    # Extreme bleed (too long)
    if lang == "zh" and a_len > max(70, s_len * 8.0):
        return True
    if lang == "kr" and a_len > max(70, s_len * 6.0):
        return True
    if lang == "en" and a_len > max(70, s_len * 3.8):
        return True
    # Extreme truncation (too short)
    if s_len >= 25 and a_len < 5:
        return True
    return False


def _summarize_items(items: List[Dict[str, Any]], wall_sec: float, bleed_retries: int) -> Dict[str, Any]:
    llm_items = [r for r in items if not r["bypassed"] and not r["cache_hit"] and r["error"] is None]
    latencies = [r["latency_ms"] for r in llm_items]
    p_toks = [r["prompt_tokens"] for r in llm_items]
    c_toks = [r["completion_tokens"] for r in llm_items]
    kv_toks = [r["cache_tokens"] for r in llm_items]
    p_tps = [r["prompt_tps"] for r in llm_items if r["prompt_tps"] > 0]
    g_tps = [r["gen_tps"] for r in llm_items if r["gen_tps"] > 0]

    total_p = sum(p_toks)
    total_c = sum(c_toks)
    total_kv = sum(kv_toks)
    kv_denom = max(1, total_p) if total_p >= total_kv else max(1, total_p + total_kv)

    ar_ratios = [tr.arabic_ratio(r["ar"]) for r in llm_items]
    empty_cnt = sum(1 for r in llm_items if not r["ar"].strip())
    foreign_cnt = sum(1 for r in llm_items if FOREIGN_LEAK_RE.search(r["ar"]))
    repeat_cnt = sum(1 for r in llm_items if tr.has_runaway_repetition(r["ar"]))
    rel_cnt = sum(1 for r in llm_items if RELIGIOUS_LEAK_RE.search(r["ar"]))
    anom_cnt = sum(1 for r in llm_items if _is_length_anomaly(r["src"], r["ar"], r["lang"]))
    needs_rev = sum(1 for r in items if r.get("needs_review"))
    leak_ret = sum(1 for r in items if r.get("leak_retried"))
    http_errs = sum(1 for r in items if r["error"] is not None)
    adj_dups = sum(
        1 for i in range(1, len(items))
        if items[i]["series"] == items[i - 1]["series"]
        and items[i]["ar"] == items[i - 1]["ar"]
        and items[i]["src"] != items[i - 1]["src"]
        and not items[i]["bypassed"]
    )

    return {
        "total_bubbles": len(items),
        "llm_calls": len(llm_items),
        "bypassed": sum(1 for r in items if r["bypassed"]),
        "tm_cache_hits": sum(1 for r in items if r["cache_hit"]),
        "wall_sec": round(wall_sec, 2),
        "eff_gen_tps": round(total_c / wall_sec, 2) if wall_sec > 0 else 0.0,
        "single_gen_tps_avg": round(statistics.mean(g_tps), 2) if g_tps else 0.0,
        "prompt_tps_avg": round(statistics.mean(p_tps), 1) if p_tps else 0.0,
        "kv_hit_pct": round(min(100.0, (total_kv / kv_denom) * 100.0), 1),
        "latency_p50_ms": round(bm.percentile(latencies, 50), 0),
        "latency_p95_ms": round(bm.percentile(latencies, 95), 0),
        "avg_arabic_ratio": round(statistics.mean(ar_ratios), 4) if ar_ratios else 0.0,
        "empty_outputs": empty_cnt,
        "foreign_leak_count": foreign_cnt,
        "runaway_repeat_count": repeat_cnt,
        "religious_leaks": rel_cnt,
        "length_anomaly_count": anom_cnt,
        "needs_review_count": needs_rev,
        "leak_guard_retries": leak_ret,
        "bleed_postpass_retries": bleed_retries,
        "adjacent_duplicates": adj_dups,
        "http_errors": http_errs,
    }


def run_model_on_corpus(label: str, model_path: str, chapters: List[Dict[str, Any]]) -> Dict[str, Any]:
    print(f"\n==================== {label} ({Path(model_path).name}) ====================", flush=True)
    proc = None
    mon = None
    try:
        proc, load_s, sys_base_mb = bm.start_bench_server(model_path, SERVER_FLAGS_X4, timeout=90.0)
        mon = bm.ServerRAMMonitor(proc.pid)
        mon.start()
        pool = tr.ThreadLocalHTTPPool(bm.BENCH_URL)
        try:
            srv_info = tr.fetch_server_info(pool)
            model_id = f"{label}:{srv_info.get('model') or Path(model_path).stem}"
            tm_cache: Dict[str, Any] = {}
            tm_lock = threading.Lock()

            all_items: List[Dict[str, Any]] = []
            by_lang_items: Dict[str, List[Dict[str, Any]]] = {"kr": [], "zh": [], "en": []}
            by_lang_wall: Dict[str, float] = {"kr": 0.0, "zh": 0.0, "en": 0.0}
            by_lang_bleed: Dict[str, int] = {"kr": 0, "zh": 0, "en": 0}
            total_bleed = 0
            t_total0 = time.perf_counter()

            for ch in chapters:
                if mon.aborted_for_ram:
                    print(f"  [ABORT] RAM limit exceeded for {label}", flush=True)
                    break
                lang = ch["lang"]
                series = ch["series"]
                segs = ch["bubbles"]
                t_ch0 = time.perf_counter()

                card = tr.build_chapter_context_card(segs, {}, max_static_entries=0)
                dlg_hist: List[str] = []
                tasks: List[Tuple[int, str, List[str]]] = []
                for i, s in enumerate(segs):
                    pctx = dlg_hist[-CTX_WINDOW:] if CTX_WINDOW > 0 else []
                    tasks.append((i, s, pctx))
                    if tr.is_dialogue_context_worthy(s):
                        dlg_hist.append(s)

                results: List[Optional[Dict[str, Any]]] = [None] * len(segs)
                with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                    futs = {
                        ex.submit(
                            tr.translate_one_instrumented, pool, i, s, pctx, lang,
                            bool(pctx), MAX_CTX_CHARS, {}, tm_cache, tm_lock,
                            model=model_id, chapter_card=card, force_unified_prefix=True,
                        ): i
                        for i, s, pctx in tasks
                    }
                    for fut in as_completed(futs):
                        res = fut.result()
                        results[res["id"]] = res

                # Bleed post-pass
                b_ret = 0
                for i in range(1, len(results)):
                    cur = results[i]
                    if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                        continue
                    for j in range(max(0, i - CTX_WINDOW), i):
                        prev = results[j]
                        if prev and tr.has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"]):
                            b_ret += 1
                            results[i] = tr.translate_one_instrumented(
                                pool, i, cur["src"], [], lang, False, MAX_CTX_CHARS,
                                {}, None, None, model=model_id,
                                chapter_card=card, force_unified_prefix=True,
                            )
                            break

                ch_wall = time.perf_counter() - t_ch0
                by_lang_wall[lang] += ch_wall
                by_lang_bleed[lang] += b_ret
                total_bleed += b_ret

                done_list: List[Dict[str, Any]] = []
                for r in results:
                    if r is not None:
                        r["lang"] = lang
                        r["series"] = series
                        done_list.append(r)
                all_items.extend(done_list)
                by_lang_items[lang].extend(done_list)
                print(
                    f"  [{lang.upper()}] {series}: wall={ch_wall:.1f}s | bleed={b_ret} | "
                    f"errs={sum(1 for x in done_list if x['error'])}",
                    flush=True,
                )

            total_wall = time.perf_counter() - t_total0
        finally:
            pool.close()

        mon.stop()
        overall = _summarize_items(all_items, total_wall, total_bleed)
        per_lang = {
            lg: _summarize_items(by_lang_items[lg], by_lang_wall[lg], by_lang_bleed[lg])
            for lg in ("kr", "zh", "en")
        }
        print(
            f"  ==> {label} SUMMARY: wall={overall['wall_sec']}s | eff={overall['eff_gen_tps']} t/s | "
            f"1x={overall['single_gen_tps_avg']} t/s | KV={overall['kv_hit_pct']}% | P95={overall['latency_p95_ms']}ms | "
            f"AR={overall['avg_arabic_ratio']*100:.1f}% | Leak={overall['foreign_leak_count']} | "
            f"Rep={overall['runaway_repeat_count']} | Rel={overall['religious_leaks']} | "
            f"Anom={overall['length_anomaly_count']} | L/B={overall['leak_guard_retries']}/{overall['bleed_postpass_retries']} | "
            f"RSS={mon.llm_peak_rss_mb:.0f}MB",
            flush=True,
        )
        return {
            "label": label,
            "model_file": Path(model_path).name,
            "size_mb": round(Path(model_path).stat().st_size / 1048576.0, 1),
            "load_sec": round(load_s, 2),
            "llm_peak_rss_mb": round(mon.llm_peak_rss_mb, 1),
            "llm_sys_delta_mb": round(max(0.0, mon.sys_peak_mb - sys_base_mb), 1),
            "overall": overall,
            "per_lang": per_lang,
            "outputs": [
                {
                    "lang": r["lang"],
                    "series": r["series"],
                    "id": r["id"],
                    "src": r["src"],
                    "ar": r["ar"],
                    "bypassed": r["bypassed"],
                    "needs_review": r.get("needs_review", False),
                    "leak_retried": r.get("leak_retried", False),
                    "error": r["error"],
                }
                for r in all_items
            ],
        }
    finally:
        if mon is not None:
            mon.stop()
        bm.stop_bench_server(proc)


def main() -> None:
    chapters = load_or_build_corpus()
    results: Dict[str, Any] = {}
    for label, path in MODELS_4WAY:
        results[label] = run_model_on_corpus(label, path, chapters)
        # Incremental flush after every model so nothing is lost
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "flags": SERVER_FLAGS_X4,
            "ctx_window": CTX_WINDOW,
            "max_ctx_chars": MAX_CTX_CHARS,
            "chapters": [{k: v for k, v in ch.items() if k != "bubbles"} | {"n_bubbles": len(ch["bubbles"])} for ch in chapters],
            "models": results,
        }
        OUT_JSON_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nSaved full 4-way benchmark JSON -> {OUT_JSON_PATH}", flush=True)


if __name__ == "__main__":
    main()
