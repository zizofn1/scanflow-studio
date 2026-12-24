# Benchmark Report: `Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf` vs `v1-Q4_K_M`

- **Date:** 2026-12-24
- **Server Flags:** `-ngl 99 -t 4 -fa on -ctk q8_0 -ctv q8_0 -b 256 -ub 256 -cb -cram 256 --cache-reuse 64 -sps 0.5 -np 4 -c 4096`
- **Full JSON:** `benchmarks/reports/benchmark_v2_report.json`

## 1. Speed & Resource Efficiency (90-Segment Corpus, `kv_card/w3`, x4 slots)

| Metric | `v2-Q4_K_M` | `v1-Q4_K_M` | Delta |
| :--- | ---: | ---: | ---: |
| File Size (MB) | 1080.6 | 1080.6 | 0.0 |
| Load Time (s) | 3.67 | 2.94 | +0.73s |
| Wall Time (s) | **55.15** | 60.74 | **-9.2% faster** |
| Effective Throughput (`eff t/s`) | **29.39** | 27.15 | **+8.3%** |
| Single-Stream Speed (`1x t/s`) | **10.39** | 9.43 | **+10.2%** |
| Prompt Speed (`P t/s`) | 152.7 | 153.6 | -0.6% |
| KV Cache Hit (%) | 61.7% | 61.7% | 0.0% |
| Latency P95 (ms) | **4919** | 5361 | **-442ms** |
| Peak RSS (MB) | 1906 | 1909 | -3 MB |

## 2. Quality (`v2-Q4_K_M` vs `v1-Q4_K_M`)

### A. 90-Segment Manhwa/Manhua/Webtoon Corpus (`kv_card/w3`)
| Metric | `v2-Q4_K_M` | `v1-Q4_K_M` | Delta |
| :--- | ---: | ---: | ---: |
| Arabic Purity (AR%) | 100.0% | 100.0% | 0.0% |
| Glossary Adherence | **89.5%** | 73.7% | **+15.8%** |
| Gender Consistency | **100.0%** | 84.6% | **+15.4%** |
| Leak / Bleed Retries | 0 / 0 | 0 / 0 | — |
| Religious / FP Leaks | 0 / 0 | 0 / 0 | — |

### B. Held-Out `val_chat.jsonl` (120 Stratified Samples, 0 Series Overlap)
| Subset | `v2-Q4_K_M` chrF++ | `v1-Q4_K_M` chrF++ | Delta |
| :--- | ---: | ---: | ---: |
| **Overall (120)** | **51.89** | 47.35 | **+4.54** |
| With Context (`has_ctx=True`) | **53.39** | 45.56 | **+7.83** |
| Standalone (`has_ctx=False`) | 49.48 | 50.23 | -0.75 |
| Korean (`kr`, 30) | **47.66** | 32.48 | **+15.18** |
| Chinese Simplified (`zh_hans`, 30) | **45.12** | 39.42 | **+5.70** |
| Chinese Traditional (`zh_hant`, 30) | **57.14** | 52.38 | **+4.76** |
| English (`en`, 30) | 57.65 | **65.12** | -7.47 |
| Glossary Hit Rate | **80.6%** | 63.9% | **+16.7%** |
| CJK/Hangul Leaks / Repeats | 0 / 0 | 0 / 0 | — |

### C. Held-Out `dpo_val.jsonl` (40 Stratified Samples)
| Metric | `v2-Q4_K_M` | `v1-Q4_K_M` | Delta |
| :--- | ---: | ---: | ---: |
| Overall DPO Win Rate | **50.0%** (20/40) | 37.5% (15/40) | **+12.5%** |
| Mean chrF vs `chosen` | **43.60** | 28.94 | **+14.66** |
| Mean Margin (`chosen - rejected`) | **+8.43** | -3.56 | **+11.99** |
| `sfx` Win Rate / Margin | **100.0%** (+48.02) | 50.0% (-10.38) | **+50.0%** |
| `kufr` Win Rate / Margin | **83.3%** (+14.76) | 33.3% (-9.23) | **+50.0%** |
| `gender` Win Rate / Margin | **33.3%** (+3.22) | 16.7% (+2.88) | **+16.6%** |
| `literal` Win Rate / Margin | **50.0%** (+2.26) | 33.3% (-2.77) | **+16.7%** |

## 3. Context Comprehension & Window Ablation (`v2-Q4_K_M`)

| Context Mode | Wall(s) | Eff t/s | KV Hit% | Gloss% | Gender% | L/B |
| :--- | ---: | ---: | ---: | ---: | ---: | :---: |
| `w0` (no ctx) | 40.82 | 39.52 | 91.3% | 100.0% | 92.3% | 0/0 |
| **`w2` (2 prev, 180c)** ★ | **49.96** | **32.49** | **76.7%** | **94.7%** | **100.0%** | **0/0** |
| `w3` (3 prev, 220c) | 55.15 | 29.39 | 61.7% | 89.5% | 100.0% | 0/0 |
| `w4` (4 prev, 280c) | 54.41 | 30.08 | 68.5% | 94.7% | 100.0% | 0/0 |

### Context Stress Suite (14 Targeted Tests)
- **Gender inference from `上文`:** `v2` got **6/6 (100%)** semantically (correctly infers feminine Arabic for KR `소녀` and ZH `公主`, where `v1` defaulted to masculine).
- **Short-bubble bleed resistance:** **6/6 (100%)** — zero context bleed on short lines (`"네!"`, `"不逃！"`, `"WAIT!"`, `"어?"`, `"什么？"`, `"REALLY?"`).
- **Long-context novel paragraphs:** `v2` kept all key terms (`إيلينا`, `معاطف الرماد`, `كايل`, `لين شوان`, `دان تيان`, `الشيطان السماوي`) at ~17.2 t/s with zero truncation.
