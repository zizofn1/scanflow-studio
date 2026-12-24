# ScanFlow Studio — Glossary & Translation Pipeline Speed Audit

**Date:** 2026-12-24  
**Scope:** Read-only static code audit + live timing & switch-overhead benchmark (`benchmarks/bench_glossary_speed.py`)  
**Raw Data:** [glossary_speed_audit.json](file:///c:/Users/hp/Documents/manga/benchmarks/reports/glossary_speed_audit.json)  
**Hardware:** Intel Core Ultra 5 135U (12 physical / 14 logical cores), 15.43 GB RAM (`2.26 GB` available at baseline with desktop apps open)  
**Production Code Modified:** None

---

## Executive Summary

The **#1 bottleneck is NOT model switching** — it is **Qwen3-4B degenerate repetition looping straight into the `max_tokens: 600` cap** on every single episode tested (`Ep 34`, `Ep 01`, `Ep 02`, `Ep 03`).

- On **Ep 34** (`133.2 s` total end-to-end):
  - **Qwen3-4B Decode (`pred_n=600` @ `7.27 tok/s`)**: **`82.38 s` (61.9%)**
  - **Qwen3-4B Prefill (`prompt_n=2497` @ `86.39 tok/s`)**: **`28.90 s` (21.7%)**
  - **Stage 3 (`Hy-MT3` translating 17 terms sequentially)**: **`13.70 s` (10.3%)**
  - **Model-Switch Tax (`T2 + T3 + T7 + T8`)**: **`7.93 s` (6.0%)**
  - **Stage 0 + Stage 2 (Python CPU)**: **`25.17 ms` (0.02%)**
- Because `call_qwen3_ner()` sends `temperature: 0.0` with **no `repeat_penalty`** and **no stop/early-exit for repeated pipe lines**, Qwen3-4B emits all real entities cleanly and then loops endlessly on `"Fourth tier"`, `"Fifth tier"`, `"Third tier"`, `"Second tier"`, `"First tier"` until `max_tokens=600` cuts it off (~35+ duplicate lines!).
- **Stage 3 parallelization (4 wave-safe workers matching `Hy-MT3` slots)** cut Stage 3 from **`13.70 s` → `6.16 s` (`2.22×` faster)** with identical chaining (`chained_hits=2`, `translated=17`, `rejected=0`).
- **Dual-resident mode (`Hy-MT3` + `Qwen3-4B` loaded simultaneously)** would consume **`4.74 GB` RSS** (`-c 4096`) + Python (`66.8 MB`) + desktop apps — at baseline (`2.26 GB` free) Qwen3-4B alone pushed system RAM to **`93.6%` (`1.0 GB` free)**. Dual-resident is **unsafe on 15.4 GB RAM**.

---

## Part 1 — Static Code Audit (Read-Only)

### 1. Current `llama-server.exe` Launch Flags

| Parameter | `Hy-MT3-1.8B-MangaAR-v2-Q4_K_M` (`core/settings.py`) | `Qwen3-4B-Q4_K_M` (`core/llama_manager.py`) |
|---|---|---|
| Port | `8080` | `18091` (`NER_DEFAULT_PORT`) |
| GPU layers (`-ngl`) | `99` | `99` |
| Threads (`-t` / `-tb`) | `4` (no `-tb`) | `2` (no `-tb`) |
| Batch (`-b` / `-ub`) | `256` / `256` | `256` / `256` |
| Context (`-c`) | `4096` (`eff_slots * 1024`, `slots=4`) | `4096` |
| Parallel slots (`-np`) | `4` (from `data/settings.json`) | `1` |
| Flash Attention (`-fa`) | `on` | `on` |
| KV Quant (`-ctk` / `-ctv`) | `q8_0` / `q8_0` | `q8_0` / `q8_0` |
| Continuous Batching (`-cb`) | enabled | not set |
| Prompt Cache Flags | `-cram 256 --cache-reuse 64 -sps 0.5` | not set (`cache_prompt: true` in payload) |
| Reasoning | N/A | `--reasoning-budget 0` + `/no_think` |

### 2. Multi-Chapter Batch Model-Switch Behavior
- **`start_series_pipeline_job` (`routers/pipeline_jobs.py:216`)** calls `run_streaming_pipeline_sync()` per chapter, passing `auto_glossary=req.auto_glossary`. However, **`core/pipeline/streaming.py` does not run `auto_glossary` at all** — it only resolves existing glossaries via `resolve_series_glossary()`.
- **`start_pipeline_job` (`routers/pipeline_jobs.py:468, 548`)** explicitly disables streaming when `req.auto_glossary` is true, and runs `extract_glossary_for_chapters(...)` on **one chapter at a time**, triggering a full `Hy-MT3 -> Qwen3-4B -> Hy-MT3` swap **once per chapter**.
- **`extract_glossary_for_chapters` (`core/glossary_extractor.py`)** already supports a **list of chapters** inside a single `run_with_ner_model()` swap.

### 3. Stage 3 (`translate_promoted_terms`) Concurrency
- **Sequential (1-by-1)** in `core/glossary_extractor.py:865`, looping over terms shortest-first and calling `_post_hymt_chat()`.
- Each call creates a **brand-new `httpx.Client(timeout=60.0)`** (no HTTP keep-alive connection reuse).
- `Hy-MT3`'s 4 parallel slots (`llm_slots: 4`) sit **75% idle** during Stage 3.

### 4. `POST /api/glossaries/{series}/auto` Multi-Chapter & Vault Handling
- Supports **both** single chapter (`folder: str`) and multi-chapter (`folders: list[str]`) in `routers/glossaries.py:130`.
- Reads `translated_bubbles.json` or `ocr_bubbles.json` transparently via `read_capture_json()` → `vault.read_json_locked()` (handles v1/v2 encrypted envelopes and legacy plain JSON).
- Passes `persist_quarantine=False` (draft preview mode) and returns `draft_entries` without writing to disk.

### 5. Lifecycle Sleep / Polling / Shutdown Waits (`core/llama_manager.py`)
- `stop_llm(timeout=3.0)`: `psutil.wait_procs(..., timeout=3.0)`, force `kill()`, optional `1.5 s` wait.
- `start_llm()`: `time.sleep(0.4)` polling loop on `probe_llama_sync(timeout=1.5)` (note: `ensure_llm_running()` probes `/health` once, then `start_llm()` probes `/health` a second time before spawning).
- `start_ner_llm()`: calls `stop_llm()` + `stop_ner_llm()` + `trim_process_memory()`, then `time.sleep(0.4)` polling loop on `_probe_url_health(timeout=1.5)`.
- `stop_ner_llm(timeout=10.0)`: `psutil.wait_procs(..., timeout=10.0)`, force `kill()`, optional `5.0 s` wait, then `trim_process_memory()`.

---

## Part 2 — Live End-to-End Waterfall (Ep 34)

| Step | Phase | Time (ms) | Time (s) | % of Total | Server RSS (MB) | System Avail (GB) |
|---|---|---:|---:|---:|---:|---:|
| `T0` | Baseline (Python only) | — | — | — | 0.0 (py: 66.8) | 2.26 |
| `T1` | `Hy-MT3` cold boot → `/health` | 1,248.6 | 1.25 | *(outside cycle)* | 1,577.3 | 2.52 |
| `T2` | `stop_llm()` (`Hy-MT3`) | 190.5 | 0.19 | 0.1% | 0.0 | 4.07 |
| `T3` | `start_ner_llm()` (`Qwen3-4B`) | 5,105.0 | 5.11 | 3.8% | 3,209.7 | 1.00 |
| `T4` | Stage 0 (`clean_bubbles_for_ner`: 191/259 kept) | 6.2 | 0.01 | 0.0% | 3,209.7 | — |
| `T5a` | Stage 1 **Prefill** (`prompt_n=2497`, `86.39 tok/s`) | 28,902.7 | 28.90 | 21.7% | 3,209.7 | — |
| `T5b` | Stage 1 **Decode** (`pred_n=600` capped, `7.27 tok/s`) | 82,381.6 | 82.38 | 61.9% | 3,209.7 | — |
| `T5` | *(Total HTTP wall time, incl. overhead)* | *111,515.1* | *111.52* | *83.7%* | 3,209.7 | — |
| `T6` | Stage 2 (`apply_quarantine`: 17 promoted, 2 Q, 35 drop) | 19.0 | 0.02 | 0.0% | 3,209.7 | — |
| `T7` | `stop_ner_llm()` (`Qwen3-4B`) | 351.3 | 0.35 | 0.3% | 0.0 | 4.15 |
| `T8` | `ensure_llm_running()` (`Hy-MT3` respawn) | 2,283.7 | 2.28 | 1.7% | 1,577.1 | 2.61 |
| `T9` | Stage 3 **Sequential** (17 terms, 2 chained) | 13,697.0 | 13.70 | 10.3% | 1,577.1 | — |
| **Total** | **1-Chapter Cycle (`T2..T9_seq`)** | **133,167.8** | **133.17** | **100.0%** | — | — |
| *Alt* | *Stage 3 **Parallel (4 workers, waves 7/6/3/1)*** | *6,161.3* | *6.16* | *(2.22× faster)* | *1,577.1* | — |

- **Switch Tax (`T2 + T3 + T7 + T8`)**: **`7,930.5 ms` (`7.93 s`, `6.0%`)**
- **Useful Compute (`T5 + T9_seq`)**: **`125,212.1 ms` (`125.21 s`, `94.0%`)**
- **Pipe format vs old JSON (`724` tokens)**: `predicted_n = 600` (`-17.1%`), **capped by `max_tokens: 600`** because of repetition looping (`"Fourth tier"` / `"Fifth tier"` / `"Third tier"` / `"Second tier"` / `"First tier"` repeated dozens of times).
- **Target Recall (Ep 34 Baseline)**: **6 / 6** (`Renee`, `Lavard Greystone`, `Godfather`, `Lartania`, `Oculus`, `Eye of Insight`). `has_think = false`.

---

## Part 3 — Backend Verification & Models Inventory

- **Startup Log Capture Note:** On this Windows `llama-server` build, merging `stderr` into `stdout` with `text=True` captured **0** matching backend lines (`backend_lines: []`) because `llama-server` either emitted minimal/buffered startup output or used a different logging channel. Based on measured throughput (**`86.39–88.45 tok/s` prefill, `7.01–7.53 tok/s` decode** on `Qwen3-4B Q4_K_M`, invariant across `-t 2`, `-t 4`, `-t 6`, `-tb 6`), **compute is clearly GPU/Vulkan-offloaded** (pure CPU on a 15W 135U would drop heavily and scale strongly with `-t 2` → `-t 6`).
- **Local `models/` Inventory:**

| File | Size (GiB) | Size (MB) |
|---|---:|---:|
| `Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf` | 1.055 | 1,080.6 |
| `Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf` | 4.307 | 4,410.4 |
| `Qwen3-4B-Q4_K_M.gguf` | 2.326 | 2,381.6 |

*(No smaller `1.5B`–`3B` or `Q3_K_M` / `IQ4_XS` instruct GGUF is currently present in `models/`.)*

---

## Part 4 — Qwen3-4B Speed Tuning Matrix

### Variant A — Threads & Batch Size (Ep 34)

| Config | Spawn (ms) | RSS (MB) | Prefill (tok/s) | Decode (tok/s) | Wall (ms) | Speedup | Recall |
|---|---:|---:|---:|---:|---:|---:|---|
| **Baseline** (`-t 2 -b 256 -ub 256`) | 5,105.0 | 3,209.7 | 86.39 | **7.27** | **111,515.1** | **1.00×** | 6/6 (exact) |
| A1 (`-t 4 -b 512 -ub 512`) | 5,240.9 | 3,264.6 | **88.45** | 7.01 | 113,890.1 | 0.98× | 6/6 (identical) |
| A2 (`-t 6 -b 512 -ub 512`) | 4,517.5 | 3,264.5 | 88.23 | 7.02 | 113,899.7 | 0.98× | 6/6 (identical) |
| A3 (`-t 4 -tb 6 -b 512 -ub 512`) | 4,272.4 | 3,264.5 | 88.32 | 7.09 | 113,008.1 | 0.99× | 6/6 (identical) |

*Conclusion:* Current prod `-t 2 -b 256 -ub 256` is already optimal for Vulkan iGPU Qwen3-4B (higher `-t` / `-b` adds +2.4% prefill but loses -3.6% decode).

### Variant B — KV Prompt Cache Reuse (`Ep 01 → Ep 02 → Ep 03`, Baseline flags)

| Episode | Bubbles Kept | Known Terms | `cache_n` | `prompt_n` (new) | Cache Hit % | Prefill (ms) | `pred_n` | Wall (ms) | Promoted |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Ep 01 | 174 | 0 | 0 | 2,368 | 0.0% | 25,990.6 | 600 (cap) | 107,496.3 | 14 |
| Ep 02 | 142 | 14 | **460** | 1,776 | **20.6%** | 20,717.7 | 600 (cap) | 101,541.1 | 1 |
| Ep 03 | 166 | 15 | **460** | 1,652 | **21.8%** | 18,618.1 | 600 (cap) | 98,458.0 | 6 |

*Conclusion:* Static `SYSTEM_PROMPT_PIPE` (`460` tokens) caches cleanly across episodes, saving **`~5.3 s` of prefill per subsequent episode** — **~20–22% prefill reduction** for free.

### Variant C — Aggressive Stage 0 Dialogue Pruning (Ep 34)

| Metric | Baseline Stage 0 | Variant C | Delta |
|---|---:|---:|---:|
| Bubbles kept | 191 | 183 | -8 (1 dupe, 7 generic) |
| Total prompt tokens | 2,497 | 2,463 | **-1.4%** |
| Wall time (ms) | 111,515.1 | 107,336.6 | -3.7% (mostly cache_n=461) |
| Target recall | **6/6** | **4/6** | Lost `Renee` (typo'd `Reenee`), `Godfather` |

*Conclusion:* Aggressive pruning yielded only **1.4% prompt reduction** while severely destabilizing entity extraction (24 baseline terms lost, 39 noisy terms gained due to altered context). **Do NOT use aggressive Stage 0 pruning.**

### Variant D — Context Sizing (`-c 2048`) & Dual-Resident RAM Headroom

- **`-c 2048` on Ep 34:** **Failed with HTTP `400 Bad Request`** (Ep 34's `2,497` prompt tokens + `600` output tokens exceed `2048`). RSS only saved **`155 MB`** (`3,054.5 MB` vs `3,209.7 MB`). Keep `-c 4096`.
- **Dual-Resident RAM Check (15.43 GB total, `2.26 GB` available at baseline):**
  - `Hy-MT3 1.8B Q4 (-np 4 -c 4096)`: `1,577.3 MB`
  - `Qwen3-4B Q4 (-c 4096)`: `3,209.7 MB`
  - Python process: `66.8 MB`
  - **Combined Dual-Resident:** **`4,853.8 MB` (`4.74 GB`)** — unsafe under typical desktop load (even single Qwen3-4B left only `1.00 GB` free). Keep sequential swap.

---

## Part 5 — Multi-Chapter Projection Table

| Chapters | Current Per-Ch Swap | Single-Swap Batch (Baseline) | Single-Swap + Parallel Stage 3 (Measured) | Saved vs Current |
|---:|---:|---:|---:|---:|
| **1 ch** | 133.2 s | 133.2 s | **125.6 s** | 7.5 s (1.06×) |
| **5 ch** | 665.8 s (11.1 m) | 634.1 s (10.6 m) | **596.4 s (9.9 m)** | 69.4 s (1.12×) |
| **20 ch** | 2,663.4 s (44.4 m) | 2,512.7 s (41.9 m) | **2,362.0 s (39.4 m)** | 301.4 s (1.13×) |

*(Fixing Qwen3-4B's repetition loop — which currently wastes ~50–65 s of every 82 s decode — is NOT included above because it requires a code change; once fixed, 1 ch drops to **~45–55 s** and 20 ch drops to **~13–15 min**, a **3×+ speedup**.)*

---

## Part 6 — Top Ranked Optimization Recommendations

1. **Fix Qwen3-4B Repetition Loop (Huge Win: ~50–65 s saved/chapter, Very Low Effort)**
   - *Where:* `core/glossary_extractor.py` → `call_qwen3_ner()`.
   - *What:* Add `"repeat_penalty": 1.12` (or `1.15`) and a modest `max_tokens` ceiling (e.g., `320–400` once looping is stopped) / client-side duplicate-line stop. On Ep 34, all 6 real targets appeared in the first ~20 lines (~200 tokens); the remaining ~400 tokens were pure `"Fourth tier"` / `"Fifth tier"` repetition!
2. **Parallelize Stage 3 in Dependency-Safe Waves (Win: 2.22× on Stage 3 / 7.5 s/chapter, Low Effort)**
   - *Where:* `core/glossary_extractor.py` → `translate_promoted_terms()`.
   - *What:* Reuse a single `httpx.Client` across requests (eliminating per-term TCP setup) and dispatch terms in word-count waves (1-word → 2-word → 3+-word) with `ThreadPoolExecutor(max_workers=llm_slots)` so glossary chaining stays 100% intact.
3. **Wire Single-Swap Multi-Chapter Batch Glossary Extraction (Win: ~7.9 s saved per extra chapter + 21% KV cache hit, Medium Effort)**
   - *Where:* `routers/pipeline_jobs.py` → `start_series_pipeline_job()`.
   - *What:* Run `extract_glossary_for_chapters()` once across all chapters in a batch (it already supports multi-chapter lists in a single `run_with_ner_model()` swap), keeping `Qwen3-4B` warm so the `460`-token system prompt stays cached (`~5.3 s` prefill saved per chapter).
4. **Keep Current `Qwen3-4B` Flags & Sequential Swap (No Change Needed — Verified Optimal)**
   - `-t 2 -b 256 -ub 256 -c 4096 -ngl 99 -fa on -ctk q8_0 -ctv q8_0` beat `-t 4/-t 6/-tb 6 -b 512`.
   - `-c 2048` overflows on Ep 34 (`400 Bad Request`).
   - Dual-resident mode is unsafe on `15.43 GB` RAM.
   - Aggressive Stage 0 pruning loses recall for negligible (`1.4%`) token savings.
5. **Remove Duplicate `/health` Probe in `ensure_llm_running()` (Tiny Win: ~100–200 ms, Trivial)**
   - *Where:* `core/llama_manager.py` → `ensure_llm_running()` / `start_llm()`.
   - Pass `already_probed=False` or let `start_llm()` own the single probe, and tighten the polling interval from `0.4 s` to `0.1 s` to save ~150–300 ms per spawn.
