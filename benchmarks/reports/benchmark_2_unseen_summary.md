# Benchmark 2 Report: 4-Way 1.8B Comparison on 9 Unseen Real Site Manhwa Chapters

- **Date:** 2026-12-24
- **Corpus:** 9 unseen real site chapters decrypted from `data/captures/` (0 overlap with `train_chat.jsonl` / `val_chat.jsonl`):
  - **KR (3 series, 120 bubbles):** `생존지상주의`, `천재 타자가 강속구를 숨김`, `계속 써도 돈이 쌓임` (OCR extracted from `chapter_vault.sflow`)
  - **ZH (3 series, 120 bubbles):** `A Wimps Tower Strategy Guide`, `野蠻人的奇幻生存記`, `非官方校園戀人`
  - **EN (3 series, 120 bubbles):** `The Lazy Lord Masters The Sword`, `The Patron Of Villains`, `Veteran of the Apocalypse`
- **Config:** `kv_card/w2` (`ctx_window=2`, `max_ctx_chars=180`), `x4` slots, KV `q8_0`, `-fa on`, `-t 4`
- **Full JSON:** `benchmarks/reports/benchmark_2_unseen_4way.json`

## 1. Overall Speed, Memory & Reliability (360 Unseen Bubbles)

| Model | Size (MB) | Wall (s) | Eff t/s | 1x t/s | KV Hit% | P95 (ms) | Peak RSS (MB) | AR% | Leaks / Rep / Rel / Anom | L/B Retries |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: |
| **`v2_Q4_K_M`** ★ | 1080.6 | **180.3** | **30.8** | **10.5** | **41.0%** | 3921 | **1913** | 100.0% | `0 / 0 / 0 / 0` | **1 / 1** |
| `v1_Q4_K_M` | 1080.6 | 186.6 | 30.9 | 10.7 | 40.9% | **3867** | 1923 | 100.0% | `0 / 0 / 0 / 0` | 3 / 0 |
| `v2_Q8_0` | 1820.1 | 351.3 | 15.8 | 5.5 | 41.0% | 7554 | 2700 | 100.0% | `0 / 0 / 0 / 0` | **1 / 0** |
| `v1_Q8_0` | 1820.1 | 374.3 | 15.6 | 5.4 | 40.7% | 8083 | 2697 | 100.0% | `0 / 0 / 0 / 0` | 2 / 0 |

## 2. Per-Language Speed & Retries

| Lang | Model | Wall (s) | Eff t/s | 1x t/s | P95 (ms) | L/B Retries |
| :--- | :--- | ---: | ---: | ---: | ---: | :---: |
| **KR** | `v2_Q4_K_M` | **63.0** | 30.0 | 10.7 | **3756** | **0 / 1** |
| **KR** | `v1_Q4_K_M` | 63.1 | 31.7 | 11.0 | 3865 | 1 / 0 |
| **KR** | `v2_Q8_0` | 117.8 | 16.2 | 5.6 | 7541 | **0 / 0** |
| **KR** | `v1_Q8_0` | 128.5 | 15.8 | 5.4 | 7190 | 1 / 0 |
| **ZH** | `v2_Q4_K_M` | **58.2** | **30.6** | 10.2 | 3960 | **1 / 0** |
| **ZH** | `v1_Q4_K_M` | 60.3 | 30.1 | 10.6 | 3880 | 2 / 0 |
| **ZH** | `v2_Q8_0` | 113.0 | 15.5 | 5.5 | **6938** | 1 / 0 |
| **ZH** | `v1_Q8_0` | 121.5 | 15.1 | 5.4 | 7683 | 1 / 0 |
| **EN** | `v2_Q4_K_M` | **59.1** | **31.9** | **10.5** | 3942 | 0 / 0 |
| **EN** | `v1_Q4_K_M` | 63.2 | 30.8 | 10.4 | **3824** | 0 / 0 |
| **EN** | `v2_Q8_0` | 120.4 | 15.7 | 5.4 | 7795 | 0 / 0 |
| **EN** | `v1_Q8_0` | 124.4 | 15.7 | 5.3 | 8195 | 0 / 0 |

## 3. Key Findings & Qualitative Comparison
1. **`v2_Q4_K_M` is the clear winner overall:** Fastest wall time (**180.3s**, ~6.3s faster than `v1_Q4_K_M` and **~2× faster** than `Q8_0`), lowest RAM (**1913 MB** vs **2700 MB** for `Q8_0`), zero leaks/repeats/anomalies, and fewer leak-guard retries (`1` vs `3`).
2. **Cleaner, more natural translations on unseen manhwa:**
   - **KR** (`이게진짜 마법의반지라면 얼마나좋을까`): `v1` hallucinated `"يا للهول! ، "` at the start; both `v2-Q4` and `v2-Q8` translated it cleanly: `كم سيكون رائعًا لو كانت هذه خاتم سحر حقيقي`.
   - **EN** (`I ALLOW THIS DUEL TO PROCEED.`): `v2` used the natural manga/fantasy word **«النزال»** (`duel`), while `v1` used the generic word `القتال`.
   - **EN** (`...WHY I AM WHOLLY DEVOTED TO THE GREAT MOON.`): `v2` preserved the exact meaning (`...لماذا أنا مولعة تمامًا بالقمر العظيم.`), while `v1-Q4` dropped `WHY` and switched gender to masculine (`مولع`).
3. **`Q8_0` vs `Q4_K_M`:** `v2_Q8_0` is ~2× slower (351s vs 180s) and uses +787 MB more RAM for almost no visible quality jump over `v2_Q4_K_M`.
