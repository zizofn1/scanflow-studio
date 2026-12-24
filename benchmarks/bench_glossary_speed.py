"""Standalone read-only performance audit and live timing benchmark for the
ScanFlow Studio glossary + translation pipeline (Qwen3-4B NER -> switch -> Hy-MT3 Stage 3).

Strict rules:
- Does NOT modify any production code or live data (glossaries/, data/).
- Only writes benchmarks/reports/glossary_speed_audit.json.
- Always cleans up spawned llama-server.exe processes via try/finally + atexit.
"""

from __future__ import annotations

import atexit
import copy
import gc
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import translator as tr
from core.glossary_extractor import (
    STRONG_INDICATOR_RE,
    SYSTEM_PROMPT_PIPE,
    _is_valid_arabic_term,
    apply_quarantine,
    build_chained_glossary_for_term,
    clean_bubbles_for_ner,
    normalize_dedupe_key,
    parse_ner_response,
    translate_promoted_terms,
)
from core.llama_manager import find_ner_model_path
from core.settings import build_llama_server_args, load_settings, resolve_model_path

HYMT_PORT = 8080
NER_PORT = 18091
HYMT_URL = f"http://127.0.0.1:{HYMT_PORT}"
NER_URL = f"http://127.0.0.1:{NER_PORT}"

REPORT_DIR = REPO_ROOT / "benchmarks" / "reports"
OUT_JSON = REPORT_DIR / "glossary_speed_audit.json"
CORPUS_DIR = REPO_ROOT / "decrypted_patron_of_villains"

TARGET_ENTITIES = [
    "Renee",
    "Lavard Greystone",
    "Godfather",
    "Lartania",
    "Oculus",
    "Eye of Insight",
]

OLD_JSON_PREDICTED_N = 724

_SPAWNED_PROCS: List[Tuple[subprocess.Popen, int]] = []
_PROC_LOCK = threading.Lock()


def _cleanup_all_spawned() -> None:
    with _PROC_LOCK:
        items = list(_SPAWNED_PROCS)
        _SPAWNED_PROCS.clear()
    for proc, port in items:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3.0)
        except Exception:
            pass
        _kill_listeners_on_port(port)


atexit.register(_cleanup_all_spawned)


def _find_llama_pids_on_port(port: int) -> List[int]:
    pids: List[int] = []
    seen = set()
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                continue
            if int(conn.laddr.port) != int(port):
                continue
            pid = conn.pid
            if not pid or pid in seen:
                continue
            try:
                name = (psutil.Process(pid).name() or "").lower()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if "llama-server" in name:
                pids.append(int(pid))
                seen.add(int(pid))
    except Exception:
        pass
    return pids


def _kill_listeners_on_port(port: int, timeout: float = 5.0) -> None:
    pids = _find_llama_pids_on_port(port)
    ps_procs = []
    for pid in pids:
        try:
            p = psutil.Process(pid)
            p.terminate()
            ps_procs.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if ps_procs:
        _gone, alive = psutil.wait_procs(ps_procs, timeout=timeout)
        for p in alive:
            try:
                p.kill()
            except Exception:
                pass
        if alive:
            psutil.wait_procs(alive, timeout=3.0)


def sample_ram(server_pid: Optional[int] = None) -> Dict[str, Any]:
    py_rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    srv_rss_mb = 0.0
    if server_pid is not None:
        try:
            srv_rss_mb = psutil.Process(server_pid).memory_info().rss / (1024 * 1024)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            srv_rss_mb = 0.0
    vm = psutil.virtual_memory()
    return {
        "python_rss_mb": round(py_rss_mb, 1),
        "server_rss_mb": round(srv_rss_mb, 1),
        "sys_used_gb": round(vm.used / (1024 ** 3), 2),
        "sys_avail_gb": round(vm.available / (1024 ** 3), 2),
        "sys_total_gb": round(vm.total / (1024 ** 3), 2),
        "sys_percent": round(float(vm.percent), 1),
    }


def _extract_backend_lines(log_lines: List[str]) -> List[str]:
    pat = re.compile(
        r"(ggml_vulkan|vulkan\d*|offloaded\s+\d+|offload|load_tensors|kv cache|kv_cache|"
        r"BLAS|CPU\s+buffer|model\s+size|n_gpu_layers|using device|device\s+\d+|"
        r"compute buffer|flash_attn|total size)",
        re.IGNORECASE,
    )
    matched: List[str] = []
    seen = set()
    for line in log_lines:
        s = line.strip()
        if not s:
            continue
        if pat.search(s) and s not in seen:
            matched.append(s)
            seen.add(s)
        if len(matched) >= 60:
            break
    return matched


def spawn_llama_server(
    args: List[str],
    port: int,
    *,
    label: str = "llama",
    timeout: float = 90.0,
    poll_interval_s: float = 0.05,
) -> Dict[str, Any]:
    exe = shutil.which("llama-server")
    if not exe:
        raise RuntimeError("llama-server not found in PATH")

    _kill_listeners_on_port(port)

    log_lines: List[str] = []
    log_lock = threading.Lock()

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [exe, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    with _PROC_LOCK:
        _SPAWNED_PROCS.append((proc, port))

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                with log_lock:
                    if len(log_lines) < 2000:
                        log_lines.append(line.rstrip("\r\n"))
        except Exception:
            pass

    rt = threading.Thread(target=_reader, daemon=True)
    rt.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + timeout
    ready = False
    with httpx.Client(timeout=1.5) as client:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                rt.join(timeout=1.0)
                tail = "\n".join(log_lines[-30:])
                raise RuntimeError(
                    f"[{label}] llama-server exited early (code={proc.returncode}). Tail:\n{tail}"
                )
            try:
                r = client.get(f"{base_url}/health")
                if r.status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(poll_interval_s)

    spawn_to_health_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    if not ready:
        stop_llama_proc(proc, port)
        raise RuntimeError(f"[{label}] Timeout ({timeout}s) waiting for /health on {base_url}")

    ram = sample_ram(proc.pid)
    # Give reader thread a tiny moment to flush final startup lines
    time.sleep(0.1)
    with log_lock:
        backend_lines = _extract_backend_lines(log_lines)
        total_log_lines = len(log_lines)

    return {
        "proc": proc,
        "pid": proc.pid,
        "url": base_url,
        "port": port,
        "args": args,
        "spawn_to_health_ms": spawn_to_health_ms,
        "ram": ram,
        "backend_lines": backend_lines,
        "total_log_lines": total_log_lines,
    }


def stop_llama_proc(proc: Optional[subprocess.Popen], port: int, timeout: float = 10.0) -> Dict[str, Any]:
    t0 = time.perf_counter()
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
        except Exception:
            pass
    _kill_listeners_on_port(port, timeout=timeout)
    with _PROC_LOCK:
        _SPAWNED_PROCS[:] = [(p, prt) for (p, prt) in _SPAWNED_PROCS if p is not proc and prt != port]

    # Confirm port is free
    port_free = len(_find_llama_pids_on_port(port)) == 0
    gc.collect()
    stop_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "stop_ms": stop_ms,
        "port_free": port_free,
        "ram_after": sample_ram(),
    }


def load_episode(ep_num: int) -> List[Dict[str, Any]]:
    path = CORPUS_DIR / f"The_Patron_Of_Villains_Episode_{ep_num:02d}.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing episode fixture: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected list in {path}")
    return data


def list_models_inventory() -> List[Dict[str, Any]]:
    models_dir = REPO_ROOT / "models"
    items: List[Dict[str, Any]] = []
    if models_dir.exists():
        for p in sorted(models_dir.glob("*.gguf")):
            sz = p.stat().st_size
            items.append({
                "name": p.name,
                "size_bytes": sz,
                "size_gib": round(sz / (1024 ** 3), 3),
                "size_mb": round(sz / (1024 ** 2), 1),
            })
    return items


def check_target_recall(parsed: Dict[str, Any]) -> Dict[str, Any]:
    found_strings: List[str] = []
    for e in parsed.get("new_entries", []) or []:
        t = str(e.get("term") or "").strip()
        if t:
            found_strings.append(t)
        for a in e.get("aliases") or []:
            if str(a).strip():
                found_strings.append(str(a).strip())
    for m in parsed.get("merges", []) or []:
        for a in m.get("add_aliases") or []:
            if str(a).strip():
                found_strings.append(str(a).strip())

    found_low = [s.lower() for s in found_strings]
    hits: Dict[str, bool] = {}
    for target in TARGET_ENTITIES:
        tl = target.lower()
        hits[target] = any(tl in s or s == tl for s in found_low)
    return {
        "hits": hits,
        "found_count": sum(1 for v in hits.values() if v),
        "total_targets": len(TARGET_ENTITIES),
        "extracted_terms": [str(e.get("term") or "") for e in parsed.get("new_entries", []) or []],
    }


def call_ner_with_timings(
    base_url: str,
    ep_label: str,
    ep_text: str,
    known_terms: List[str],
    *,
    series_name: str = "The Patron of Villains",
    timeout_s: float = 300.0,
) -> Dict[str, Any]:
    known_block = ", ".join(known_terms) if known_terms else "(none)"
    series_hdr = f"Manhwa: {series_name} — " if series_name else ""
    user_prompt = (
        f"{series_hdr}{ep_label}\n"
        f"Already known official terms (do NOT duplicate): {known_block}\n\n"
        f"Dialogue:\n{ep_text}\n\n"
        "Output ONLY pipe lines (N|Term|type|gender|alias1,alias2 or M|Existing Term|alias1,alias2 or NONE)."
    )
    payload = {
        "model": "qwen3-4b",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT_PIPE},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "top_p": 0.9,
        "max_tokens": 600,
        "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    t0 = time.perf_counter()
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.post(f"{base_url.rstrip('/')}/v1/chat/completions", json=payload)
        resp.raise_for_status()
        body = resp.json()
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    msg = body["choices"][0]["message"]
    content = msg.get("content") or ""
    has_think = ("<think>" in content) or bool(msg.get("reasoning_content"))
    usage = body.get("usage", {})
    timings = body.get("timings", {})
    parsed = parse_ner_response(content)
    recall = check_target_recall(parsed)

    prompt_n = timings.get("prompt_n")
    cache_n = timings.get("cache_n", 0)
    predicted_n = timings.get("predicted_n")
    return {
        "wall_ms": wall_ms,
        "timings": {
            "prompt_n": prompt_n,
            "prompt_ms": round(float(timings.get("prompt_ms", 0.0)), 1) if timings.get("prompt_ms") is not None else None,
            "prompt_per_second": round(float(timings.get("prompt_per_second", 0.0)), 2) if timings.get("prompt_per_second") is not None else None,
            "predicted_n": predicted_n,
            "predicted_ms": round(float(timings.get("predicted_ms", 0.0)), 1) if timings.get("predicted_ms") is not None else None,
            "predicted_per_second": round(float(timings.get("predicted_per_second", 0.0)), 2) if timings.get("predicted_per_second") is not None else None,
            "cache_n": cache_n,
        },
        "usage": usage,
        "has_think": has_think,
        "parsed": parsed,
        "recall": recall,
        "raw": content,
    }


def translate_promoted_terms_parallel_waves(
    new_entries: Dict[str, Dict[str, Any]],
    *,
    existing_translated: Optional[Dict[str, str]] = None,
    hy_mt_url: str = HYMT_URL,
    max_workers: int = 4,
) -> Dict[str, Any]:
    """Dependency-safe wave-parallel Stage 3 using 4 workers matching Hy-MT3 slots."""
    t0 = time.perf_counter()
    translated_map: Dict[str, str] = dict(existing_translated or {})
    entries = list(new_entries.values())

    # Group by word count wave so shorter base terms finish before longer compound terms
    # (preserves 100% of glossary chaining semantics).
    waves: Dict[int, List[Dict[str, Any]]] = {}
    for e in entries:
        wc = max(1, len(e["term"].split()))
        wave_key = wc if wc <= 3 else 4
        waves.setdefault(wave_key, []).append(e)

    translated = 0
    rejected = 0
    chained_hits = 0
    lock = threading.Lock()

    with httpx.Client(timeout=60.0) as client:
        def _post(prompt: str, temp: float = 0.2, max_tokens: int = 64) -> str:
            payload = {
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temp,
                "top_p": 0.6,
                "top_k": 20,
                "repeat_penalty": 1.12,
                "max_tokens": max_tokens,
                "cache_prompt": True,
                "stop": ["｜", ">#", "<|extra_0|>", "<|eos|>"],
            }
            resp = client.post(f"{hy_mt_url.rstrip('/')}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            return tr.clean_output(resp.json()["choices"][0]["message"]["content"])

        def _translate_one(entry: Dict[str, Any], snapshot_map: Dict[str, str]) -> Tuple[Dict[str, Any], str, bool, bool]:
            term = entry["term"]
            ctx = entry.get("context_sentence") or ""
            prev_ctx = [ctx] if ctx else []
            chain_gloss = build_chained_glossary_for_term(term, snapshot_map)
            did_chain = bool(chain_gloss)
            prompt = tr.build_hy_mt_prompt(
                term, prev_ctx, max_ctx_chars=180, glossary=chain_gloss or None
            )
            try:
                ar = _post(prompt, temp=0.2, max_tokens=64)
                if not _is_valid_arabic_term(ar, term):
                    prompt_no_ctx = tr.build_hy_mt_prompt(
                        term, [], max_ctx_chars=180, glossary=chain_gloss or None
                    )
                    ar = _post(prompt_no_ctx, temp=0.0, max_tokens=64)
                if _is_valid_arabic_term(ar, term):
                    return entry, ar.strip(), True, did_chain
                return entry, "", False, did_chain
            except Exception:
                return entry, "", False, did_chain

        for wave_key in sorted(waves.keys()):
            wave_items = waves[wave_key]
            snapshot_map = dict(translated_map)
            with ThreadPoolExecutor(max_workers=max_workers) as ex:
                futs = [ex.submit(_translate_one, item, snapshot_map) for item in wave_items]
                for fut in as_completed(futs):
                    entry, ar_val, ok, did_chain = fut.result()
                    with lock:
                        if did_chain:
                            chained_hits += 1
                        entry["ar"] = ar_val
                        if ok:
                            translated_map[entry["term"]] = ar_val
                            translated += 1
                        else:
                            rejected += 1

    wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "status": "completed",
        "translated": translated,
        "rejected": rejected,
        "chained_hits": chained_hits,
        "wall_ms": wall_ms,
        "waves": {str(k): len(v) for k, v in sorted(waves.items())},
    }


_COMMON_DIALOGUE_WORDS = {
    "i", "you", "he", "she", "it", "we", "they", "me", "him", "her", "us", "them",
    "my", "your", "his", "its", "our", "their", "mine", "yours", "this", "that",
    "these", "those", "here", "there", "now", "then", "just", "only", "even", "still",
    "not", "no", "yes", "yeah", "yep", "nope", "nah", "ok", "okay", "well", "so",
    "but", "and", "or", "if", "when", "what", "who", "why", "how", "where", "which",
    "is", "are", "was", "were", "be", "been", "being", "am", "do", "does", "did",
    "have", "has", "had", "can", "could", "will", "would", "shall", "should", "may",
    "might", "must", "to", "of", "in", "on", "at", "for", "with", "from", "by", "up",
    "out", "off", "down", "go", "come", "see", "look", "wait", "stop", "get", "got",
    "know", "think", "want", "need", "like", "make", "take", "give", "say", "said",
    "tell", "told", "all", "one", "two", "good", "bad", "very", "too", "really",
    "right", "sure", "fine", "sorry", "please", "thank", "thanks", "hey", "oh", "ah",
    "huh", "hmm", "uh", "um", "lets", "let", "im", "ive", "dont", "cant", "wont",
    "didnt", "isnt", "arent", "wasnt", "werent", "youre", "hes", "shes", "its",
    "thats", "whats", "whos", "time", "way", "back", "again", "already", "enough",
    "more", "much", "any", "some", "ever", "never", "always", "maybe", "about",
    "after", "before", "into", "over", "under", "away", "alone", "done", "mean",
    "true", "false", "great", "nice", "dead", "die", "kill", "help", "run", "move",
    "hurt", "fine", "calm", "quiet", "shut", "damn", "hell", "god", "oh",
}


def aggressive_prune_stage0(lines: List[str]) -> Tuple[List[str], Dict[str, int]]:
    """Variant C: Deduplicate identical lines & drop short generic dialogue with no proper-noun candidates."""
    kept: List[str] = []
    seen = set()
    dupes_dropped = 0
    generic_dropped = 0
    for line in lines:
        norm_key = re.sub(r"\s+", " ", line.strip().lower())
        if norm_key in seen:
            dupes_dropped += 1
            continue
        seen.add(norm_key)

        words = [re.sub(r"[^a-zA-Z']", "", w).lower().replace("'", "") for w in line.split()]
        words = [w for w in words if w]
        if (
            len(words) <= 4
            and not STRONG_INDICATOR_RE.search(line)
            and all(w in _COMMON_DIALOGUE_WORDS for w in words)
        ):
            generic_dropped += 1
            continue
        kept.append(line)

    return kept, {
        "input_lines": len(lines),
        "kept_lines": len(kept),
        "dupes_dropped": dupes_dropped,
        "generic_dropped": generic_dropped,
        "total_dropped": dupes_dropped + generic_dropped,
    }


def make_ner_args(
    model_path: Path,
    port: int,
    *,
    threads: int = 2,
    batch_threads: Optional[int] = None,
    batch: int = 256,
    ubatch: int = 256,
    ctx: int = 4096,
) -> List[str]:
    args = [
        "-m", str(model_path),
        "--host", "127.0.0.1",
        "--port", str(port),
        "-ngl", "99",
        "-t", str(threads),
    ]
    if batch_threads is not None and batch_threads != threads:
        args.extend(["-tb", str(batch_threads)])
    args.extend([
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "-c", str(ctx),
        "-np", "1",
        "-b", str(batch),
        "-ub", str(ubatch),
        "--reasoning-budget", "0",
    ])
    return args


def entity_set(parsed: Dict[str, Any]) -> set:
    return {normalize_dedupe_key(e.get("term", "")) for e in (parsed.get("new_entries") or []) if e.get("term")}


def main() -> int:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    print("=== ScanFlow Studio Glossary + Translation Speed Audit ===")

    cfg = load_settings()
    hymt_profile = str(cfg.get("llm_profile") or "turbo")
    hymt_slots = int(cfg.get("llm_slots") or 4)
    hymt_model_path = resolve_model_path(hymt_profile)
    ner_model_path = find_ner_model_path()
    if not hymt_model_path or not Path(hymt_model_path).exists():
        raise RuntimeError(f"Hy-MT3 model not found for profile {hymt_profile}")
    if not ner_model_path or not ner_model_path.exists():
        raise RuntimeError("Qwen3-4B NER model not found in models/")

    hymt_args = build_llama_server_args(hymt_profile, hymt_slots, model_path=hymt_model_path, port=HYMT_PORT)
    ner_prod_args = make_ner_args(ner_model_path, NER_PORT, threads=2, batch=256, ubatch=256, ctx=4096)

    ep34_bubbles = load_episode(34)
    ep01_bubbles = load_episode(1)
    ep02_bubbles = load_episode(2)
    ep03_bubbles = load_episode(3)

    results: Dict[str, Any] = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hardware": {
            "cpu_logical": os.cpu_count(),
            "cpu_physical": psutil.cpu_count(logical=False),
            "ram_total_gb": round(psutil.virtual_memory().total / (1024 ** 3), 2),
        },
        "settings": cfg,
        "models_inventory": list_models_inventory(),
        "prod_flags": {
            "hymt3": hymt_args,
            "qwen3_ner": ner_prod_args,
        },
        "lifecycle_ep34": {},
        "tuning_matrix": {},
    }

    try:
        # ------------------------------------------------------------------
        # PART 2.1 — Exact End-to-End Lifecycle & Switch-Overhead (Ep 34)
        # ------------------------------------------------------------------
        print("\n[Part 2.1] T0: Baseline RAM...")
        t0_ram = sample_ram()
        results["lifecycle_ep34"]["T0_baseline_ram"] = t0_ram
        print(f"  RAM avail={t0_ram['sys_avail_gb']} GB / {t0_ram['sys_total_gb']} GB, py={t0_ram['python_rss_mb']} MB")

        print("[Part 2.1] T1: Hy-MT3 cold boot...")
        hymt_boot = spawn_llama_server(hymt_args, HYMT_PORT, label="Hy-MT3-T1")
        hymt_rss_mb = hymt_boot["ram"]["server_rss_mb"]
        results["lifecycle_ep34"]["T1_hymt_cold_boot"] = {
            "ms": hymt_boot["spawn_to_health_ms"],
            "ram": hymt_boot["ram"],
            "backend_lines": hymt_boot["backend_lines"],
        }
        print(f"  T1={hymt_boot['spawn_to_health_ms']} ms, RSS={hymt_rss_mb} MB, avail={hymt_boot['ram']['sys_avail_gb']} GB")

        print("[Part 2.1] T2: stop_llm() (Hy-MT3)...")
        t2_stop = stop_llama_proc(hymt_boot["proc"], HYMT_PORT)
        results["lifecycle_ep34"]["T2_stop_hymt"] = t2_stop
        print(f"  T2={t2_stop['stop_ms']} ms, port_free={t2_stop['port_free']}, avail={t2_stop['ram_after']['sys_avail_gb']} GB")

        print("[Part 2.1] T3: start_ner_llm() (Qwen3-4B prod flags)...")
        ner_boot = spawn_llama_server(ner_prod_args, NER_PORT, label="Qwen3-T3-prod")
        ner_rss_4k_mb = ner_boot["ram"]["server_rss_mb"]
        results["lifecycle_ep34"]["T3_start_ner"] = {
            "ms": ner_boot["spawn_to_health_ms"],
            "ram": ner_boot["ram"],
            "backend_lines": ner_boot["backend_lines"],
        }
        print(f"  T3={ner_boot['spawn_to_health_ms']} ms, RSS={ner_rss_4k_mb} MB, avail={ner_boot['ram']['sys_avail_gb']} GB")

        print("[Part 2.1] T4: Stage 0 (clean_bubbles_for_ner) on Ep 34...")
        t4_0 = time.perf_counter()
        ep34_lines, ep34_pre_stats = clean_bubbles_for_ner(ep34_bubbles, lang="en")
        t4_ms = round((time.perf_counter() - t4_0) * 1000.0, 2)
        ep34_text = "\n".join(ep34_lines)
        results["lifecycle_ep34"]["T4_stage0"] = {"ms": t4_ms, **ep34_pre_stats}
        print(f"  T4={t4_ms} ms, kept={ep34_pre_stats['bubbles_kept']}/{ep34_pre_stats['bubbles_total']} (dropped {ep34_pre_stats['bubbles_filtered']})")

        print("[Part 2.1] T5: Stage 1 (Qwen3-4B NER inference) on Ep 34...")
        t5_res = call_ner_with_timings(ner_boot["url"], "Episode 34", ep34_text, [])
        baseline_entities = entity_set(t5_res["parsed"])
        pred_n = t5_res["timings"]["predicted_n"]
        vs_old_json = (
            round((1.0 - (pred_n / OLD_JSON_PREDICTED_N)) * 100.0, 1)
            if isinstance(pred_n, (int, float)) and pred_n > 0
            else None
        )
        results["lifecycle_ep34"]["T5_stage1_ner"] = {
            "wall_ms": t5_res["wall_ms"],
            "timings": t5_res["timings"],
            "usage": t5_res["usage"],
            "has_think": t5_res["has_think"],
            "old_json_predicted_n": OLD_JSON_PREDICTED_N,
            "predicted_n_reduction_pct_vs_json": vs_old_json,
            "recall": t5_res["recall"],
        }
        print(
            f"  T5={t5_res['wall_ms']} ms | prompt_n={t5_res['timings']['prompt_n']} ({t5_res['timings']['prompt_per_second']} tok/s, {t5_res['timings']['prompt_ms']} ms) "
            f"| pred_n={pred_n} ({t5_res['timings']['predicted_per_second']} tok/s, {t5_res['timings']['predicted_ms']} ms) "
            f"| targets={t5_res['recall']['found_count']}/{t5_res['recall']['total_targets']}"
        )

        print("[Part 2.1] T6: Stage 2 (apply_quarantine) on Ep 34...")
        official_entries: Dict[str, Dict[str, Any]] = {}
        candidates: Dict[str, Dict[str, Any]] = {}
        t6_0 = time.perf_counter()
        q_stats = apply_quarantine("Episode 34", ep34_lines, t5_res["parsed"], official_entries, candidates)
        t6_ms = round((time.perf_counter() - t6_0) * 1000.0, 2)
        newly_promoted = dict(official_entries)
        results["lifecycle_ep34"]["T6_stage2_quarantine"] = {
            "ms": t6_ms,
            "stats": q_stats,
            "promoted_count": len(newly_promoted),
            "promoted_terms": [v["term"] for v in newly_promoted.values()],
        }
        print(f"  T6={t6_ms} ms, promoted={len(newly_promoted)}, quarantined={q_stats['quarantined']}, dropped={q_stats['dropped']}")

        print("[Part 2.1] T7: stop_ner_llm() (Qwen3-4B)...")
        t7_stop = stop_llama_proc(ner_boot["proc"], NER_PORT)
        results["lifecycle_ep34"]["T7_stop_ner"] = t7_stop
        print(f"  T7={t7_stop['stop_ms']} ms, port_free={t7_stop['port_free']}, avail={t7_stop['ram_after']['sys_avail_gb']} GB")

        print("[Part 2.1] T8: ensure_llm_running() (Hy-MT3 respawn)...")
        hymt_respawn = spawn_llama_server(hymt_args, HYMT_PORT, label="Hy-MT3-T8-respawn")
        results["lifecycle_ep34"]["T8_respawn_hymt"] = {
            "ms": hymt_respawn["spawn_to_health_ms"],
            "ram": hymt_respawn["ram"],
        }
        print(f"  T8={hymt_respawn['spawn_to_health_ms']} ms, RSS={hymt_respawn['ram']['server_rss_mb']} MB")

        print(f"[Part 2.1] T9: Stage 3 ({len(newly_promoted)} promoted terms) sequential vs parallel(4)...")
        copy_seq = copy.deepcopy(newly_promoted)
        t9s_0 = time.perf_counter()
        s3_seq = translate_promoted_terms(copy_seq, existing_translated={}, hy_mt_url=HYMT_URL, ensure_running=False)
        t9_seq_ms = round((time.perf_counter() - t9s_0) * 1000.0, 1)

        copy_par = copy.deepcopy(newly_promoted)
        s3_par = translate_promoted_terms_parallel_waves(copy_par, existing_translated={}, hy_mt_url=HYMT_URL, max_workers=4)
        t9_par_ms = s3_par["wall_ms"]
        par_speedup = round(t9_seq_ms / t9_par_ms, 2) if t9_par_ms > 0 else 0.0

        results["lifecycle_ep34"]["T9_stage3"] = {
            "seq": {**s3_seq, "wall_ms": t9_seq_ms},
            "par4": {**s3_par, "speedup_vs_seq": par_speedup},
        }
        print(f"  T9_seq={t9_seq_ms} ms (translated={s3_seq['translated']}) | T9_par4={t9_par_ms} ms (speedup={par_speedup}x)")

        print("  Stopping Hy-MT3 after T9...")
        stop_llama_proc(hymt_respawn["proc"], HYMT_PORT)

        switch_tax_ms = round(t2_stop["stop_ms"] + ner_boot["spawn_to_health_ms"] + t7_stop["stop_ms"] + hymt_respawn["spawn_to_health_ms"], 1)
        useful_seq_ms = round(t5_res["wall_ms"] + t9_seq_ms, 1)
        useful_par_ms = round(t5_res["wall_ms"] + t9_par_ms, 1)
        total_ep34_seq_ms = round(switch_tax_ms + t4_ms + t5_res["wall_ms"] + t6_ms + t9_seq_ms, 1)

        results["lifecycle_ep34"]["summary"] = {
            "switch_tax_ms": switch_tax_ms,
            "useful_compute_seq_ms": useful_seq_ms,
            "useful_compute_par4_ms": useful_par_ms,
            "total_ep34_seq_ms": total_ep34_seq_ms,
            "switch_tax_pct": round((switch_tax_ms / total_ep34_seq_ms) * 100.0, 1) if total_ep34_seq_ms > 0 else 0.0,
        }
        print(f"  => Switch Tax={switch_tax_ms} ms ({results['lifecycle_ep34']['summary']['switch_tax_pct']}%), Useful(seq)={useful_seq_ms} ms, Total={total_ep34_seq_ms} ms")

        # ------------------------------------------------------------------
        # PART 2.2 — Targeted Qwen3-4B Speed Tuning Matrix
        # ------------------------------------------------------------------
        print("\n[Part 2.2] Variant A: Threads & Batch tuning on Ep 34...")
        variant_a_configs = [
            ("A1_t4_b512_ub512", dict(threads=4, batch_threads=None, batch=512, ubatch=512, ctx=4096)),
            ("A2_t6_b512_ub512", dict(threads=6, batch_threads=None, batch=512, ubatch=512, ctx=4096)),
            ("A3_t4_tb6_b512_ub512", dict(threads=4, batch_threads=6, batch=512, ubatch=512, ctx=4096)),
        ]
        variant_a_results: Dict[str, Any] = {}
        best_name = "baseline_t2_b256_ub256"
        best_wall_ms = t5_res["wall_ms"]
        best_kwargs = dict(threads=2, batch_threads=None, batch=256, ubatch=256, ctx=4096)

        for name, kw in variant_a_configs:
            args = make_ner_args(ner_model_path, NER_PORT, **kw)
            srv = spawn_llama_server(args, NER_PORT, label=name)
            try:
                res = call_ner_with_timings(srv["url"], "Episode 34", ep34_text, [])
                ents = entity_set(res["parsed"])
                lost = sorted(baseline_entities - ents)
                gained = sorted(ents - baseline_entities)
                variant_a_results[name] = {
                    "flags": kw,
                    "spawn_ms": srv["spawn_to_health_ms"],
                    "rss_mb": srv["ram"]["server_rss_mb"],
                    "wall_ms": res["wall_ms"],
                    "speedup_vs_baseline": round(t5_res["wall_ms"] / res["wall_ms"], 2) if res["wall_ms"] > 0 else 0.0,
                    "timings": res["timings"],
                    "recall": res["recall"],
                    "lost_vs_baseline": lost,
                    "gained_vs_baseline": gained,
                }
                print(
                    f"  {name}: wall={res['wall_ms']} ms ({variant_a_results[name]['speedup_vs_baseline']}x) "
                    f"| prefill={res['timings']['prompt_per_second']} tok/s | decode={res['timings']['predicted_per_second']} tok/s "
                    f"| targets={res['recall']['found_count']}/{res['recall']['total_targets']}"
                )
                if res["wall_ms"] < best_wall_ms:
                    best_wall_ms = res["wall_ms"]
                    best_name = name
                    best_kwargs = dict(kw)
            finally:
                stop_llama_proc(srv["proc"], NER_PORT)

        results["tuning_matrix"]["variant_a"] = variant_a_results
        results["tuning_matrix"]["best_config"] = {"name": best_name, "kwargs": best_kwargs, "wall_ms": best_wall_ms}
        print(f"  => Best Qwen3 config: {best_name} ({best_wall_ms} ms)")

        # Variant B + C on one warm server with best_kwargs
        print(f"\n[Part 2.2] Variant B: KV Prompt Cache reuse (Ep 01 -> 02 -> 03) on {best_name}...")
        warm_args = make_ner_args(ner_model_path, NER_PORT, **best_kwargs)
        warm_srv = spawn_llama_server(warm_args, NER_PORT, label="Qwen3-Warm-BC")
        try:
            b_official: Dict[str, Dict[str, Any]] = {}
            b_candidates: Dict[str, Dict[str, Any]] = {}
            variant_b_eps: List[Dict[str, Any]] = []
            for ep_num, ep_bubbles in [(1, ep01_bubbles), (2, ep02_bubbles), (3, ep03_bubbles)]:
                lines, pstats = clean_bubbles_for_ner(ep_bubbles, lang="en")
                known = [e["term"] for e in b_official.values()]
                res = call_ner_with_timings(warm_srv["url"], f"Episode {ep_num}", "\n".join(lines), known)
                qst = apply_quarantine(f"Episode {ep_num}", lines, res["parsed"], b_official, b_candidates)
                pn = res["timings"]["prompt_n"] or 0
                cn = res["timings"]["cache_n"] or 0
                hit_pct = round((cn / (pn + cn)) * 100.0, 1) if (pn + cn) > 0 else 0.0
                variant_b_eps.append({
                    "episode": ep_num,
                    "bubbles_kept": pstats["bubbles_kept"],
                    "known_terms_count": len(known),
                    "wall_ms": res["wall_ms"],
                    "timings": res["timings"],
                    "cache_hit_pct": hit_pct,
                    "extracted_count": len(res["recall"]["extracted_terms"]),
                    "promoted_added": qst["added"],
                })
                print(
                    f"  Ep {ep_num:02d}: wall={res['wall_ms']} ms | cache_n={cn} prompt_n={pn} (hit={hit_pct}%) "
                    f"| prefill={res['timings']['prompt_ms']} ms | pred_n={res['timings']['predicted_n']}"
                )
            results["tuning_matrix"]["variant_b_kv_cache"] = {
                "config": best_name,
                "episodes": variant_b_eps,
            }

            print(f"\n[Part 2.2] Variant C: Aggressive Stage 0 pruning on Ep 34 ({best_name})...")
            c_lines, c_stats = aggressive_prune_stage0(ep34_lines)
            c_res = call_ner_with_timings(warm_srv["url"], "Episode 34", "\n".join(c_lines), [])
            c_ents = entity_set(c_res["parsed"])
            c_lost = sorted(baseline_entities - c_ents)
            c_gained = sorted(c_ents - baseline_entities)
            base_pn = t5_res["timings"]["prompt_n"] or 0
            c_pn = (c_res["timings"]["prompt_n"] or 0) + (c_res["timings"]["cache_n"] or 0)
            pn_reduction_pct = round((1.0 - (c_pn / base_pn)) * 100.0, 1) if base_pn > 0 else None
            results["tuning_matrix"]["variant_c_aggressive_prune"] = {
                "config": best_name,
                "prune_stats": c_stats,
                "wall_ms": c_res["wall_ms"],
                "timings": c_res["timings"],
                "total_prompt_tokens": c_pn,
                "baseline_prompt_tokens": base_pn,
                "prompt_n_reduction_pct": pn_reduction_pct,
                "recall": c_res["recall"],
                "lost_vs_baseline": c_lost,
                "gained_vs_baseline": c_gained,
            }
            print(
                f"  Variant C: kept={c_stats['kept_lines']}/{c_stats['input_lines']} (dupes={c_stats['dupes_dropped']}, generic={c_stats['generic_dropped']}) "
                f"| prompt_tokens={c_pn} vs {base_pn} ({pn_reduction_pct}% cut) | wall={c_res['wall_ms']} ms "
                f"| targets={c_res['recall']['found_count']}/{c_res['recall']['total_targets']} | lost={c_lost}"
            )
        finally:
            stop_llama_proc(warm_srv["proc"], NER_PORT)

        # Variant D — Context sizing (-c 2048) & RAM headroom check
        print(f"\n[Part 2.2] Variant D: Context sizing (-c 2048) & dual-resident RAM headroom...")
        d_kwargs = dict(best_kwargs)
        d_kwargs["ctx"] = 2048
        d_args = make_ner_args(ner_model_path, NER_PORT, **d_kwargs)
        d_srv = spawn_llama_server(d_args, NER_PORT, label="Qwen3-D-c2048")
        try:
            d_rss_2k_mb = d_srv["ram"]["server_rss_mb"]
            d_error = None
            d_res_summary = None
            try:
                d_res = call_ner_with_timings(d_srv["url"], "Episode 34", ep34_text, [])
                d_res_summary = {
                    "wall_ms": d_res["wall_ms"],
                    "timings": d_res["timings"],
                    "fits_in_2048": True,
                    "targets_found": d_res["recall"]["found_count"],
                }
                print(f"  -c 2048: RSS={d_rss_2k_mb} MB | fits=True | wall={d_res['wall_ms']} ms")
            except Exception as exc:
                d_error = str(exc)
                d_res_summary = {"fits_in_2048": False, "error": d_error}
                print(f"  -c 2048: RSS={d_rss_2k_mb} MB | fits=False | error={d_error}")
        finally:
            stop_llama_proc(d_srv["proc"], NER_PORT)

        py_mb = t0_ram["python_rss_mb"]
        total_gb = t0_ram["sys_total_gb"]
        avail_gb = t0_ram["sys_avail_gb"]
        combo_4k_mb = round(hymt_rss_mb + ner_rss_4k_mb + py_mb, 1)
        combo_2k_mb = round(hymt_rss_mb + d_rss_2k_mb + py_mb, 1)
        results["tuning_matrix"]["variant_d_ram_headroom"] = {
            "hymt3_1_8b_np4_rss_mb": hymt_rss_mb,
            "qwen3_4b_c4096_rss_mb": ner_rss_4k_mb,
            "qwen3_4b_c2048_rss_mb": d_rss_2k_mb,
            "python_rss_mb": py_mb,
            "dual_resident_c4096_total_mb": combo_4k_mb,
            "dual_resident_c4096_total_gb": round(combo_4k_mb / 1024.0, 2),
            "dual_resident_c2048_total_mb": combo_2k_mb,
            "dual_resident_c2048_total_gb": round(combo_2k_mb / 1024.0, 2),
            "sys_total_gb": total_gb,
            "baseline_sys_avail_gb": avail_gb,
            "c2048_ep34_test": d_res_summary,
        }

        # Multi-chapter projections (1, 5, 20 chapters)
        per_ch_overhead = switch_tax_ms
        per_ch_compute_seq = t4_ms + t5_res["wall_ms"] + t6_ms + t9_seq_ms
        # Tuned compute estimate: best Variant A wall_ms + parallel Stage 3 (with KV hit discount not double-counted)
        tuned_per_ch_compute = t4_ms + best_wall_ms + t6_ms + t9_par_ms
        projections = {}
        for n in (1, 5, 20):
            cur_ms = n * (per_ch_overhead + per_ch_compute_seq)
            single_swap_base_ms = per_ch_overhead + n * per_ch_compute_seq
            single_swap_tuned_ms = per_ch_overhead + n * tuned_per_ch_compute
            projections[f"{n}_ch"] = {
                "current_per_chapter_swap_s": round(cur_ms / 1000.0, 1),
                "single_swap_baseline_s": round(single_swap_base_ms / 1000.0, 1),
                "single_swap_tuned_par3_s": round(single_swap_tuned_ms / 1000.0, 1),
                "saved_vs_current_s": round((cur_ms - single_swap_tuned_ms) / 1000.0, 1),
                "speedup_vs_current": round(cur_ms / single_swap_tuned_ms, 2) if single_swap_tuned_ms > 0 else 0.0,
            }
        results["projections"] = projections

    finally:
        _cleanup_all_spawned()

    OUT_JSON.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved raw audit JSON to: {OUT_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
