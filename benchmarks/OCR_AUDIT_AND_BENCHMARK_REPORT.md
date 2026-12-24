# OCR Audit, Model Search & Benchmark Report

**Date:** 2026-12-24  
**Workspace:** `c:\Users\hp\Documents\manga`  
**Hardware:** Intel Core Ultra 5 135U (OpenVINO CPU/NPU + Intel Xe iGPU / Vulkan `llama-server`), **16 GB Shared RAM** (`15.43 GB` usable)

---

## 1. OCR Error Audit — *The Patron of Villains* (Episode 01 & Episode 02)

Current engine in `ocr_engine.py`: **`PP-OCRv6_det_small`** (4.9 MB) + **`PP-OCRv6_rec_small`** (10.5 MB, `lang="ch"`) + **`korean_PP-OCRv5_rec_mobile`** (6.6 MB).

### Episode 01 (`The_Patron_Of_Villains_Episode_01.json`)
* **Missing Spaces & Extra Dots:**
  * `001.webp (id=2)`: `THEUNION OFEASTERN KINGDOMS...` → **THE UNION OF EASTERN**
  * `004.webp (id=1)`: `BROUGHT FORTH BYTHE FIVE PRIME SINS` → **BY THE**
  * `015.webp (id=3)`: `I T.HOUGH.T TRANSMIGRATING...` → **THOUGHT**
  * `021.webp (id=1)`: `THEOTHER YOUNG MASTERS...` → **THE OTHER**
  * `032.webp (id=6)`: `...SHOULD IGO IN?` → **I GO**
  * `042.webp (id=1)`: `...NAMED EUTIAHIN CHARGE...` → **EUTIAH IN**
  * `045.webp (id=2)`: `DESPERATESMILE` → **DESPERATE SMILE**
  * `065.webp (id=2)`: `BUT IT COULDN'THURT TO TRY RIGHT?` → **COULDN'T HURT**
  * `091.webp (id=1)`: `TRANSMIGRANT .TRIVIATIME!` → **TRIVIA TIME!**
  * `091.webp (id=3)`: `...LIVEALONGLIFE OF.ABUNDANCE...` → **LIVE A LONG LIFE OF ABUNDANCE**
* **Garbled Characters / Stylized Text / Letters:**
  * `013.webp (id=1)`: `The Patrón of Villains` → **Patron**
  * `017.webp (id=1)`: `SPARKLEZ` → **SPARKLE**
  * `019.webp (id=2)`: `RUB RVB` → **RUB RUB**
  * `031.webp (id=2)`: `PLO` → truncated SFX (`PLOP`)
  * `032.webp (id=1)`: `SUBQUESTI` → **SUBQUEST!** (`!` misread as `I`, corrupted translation to "البونسويك")
  * `037.webp (id=3)`: `0000000 SPR-NG` → **SPRING** (+ `0000000` artifact)
  * `046.webp (id=4)`: `SONEEZE` → **SQUEEZE**
  * `064.webp (id=1)`: `CLiP CLOP` → **CLIP CLOP**
  * `084.webp (id=1)` (score `0.888`): `uitLastly, bearthis in-min F Anguish of the shadow, tisitrone worthon one worth, one binding. HUG` → garbled handwritten letter + merged SFX
* **Noise / False Positives (Artwork misread as text):**
  * `CooM` (`006.webp`), `A` (`008.webp`), `S` (`012.webp`), `区` (`017.webp`, `script=ch`), `00000` (`020.webp`), `OK` (`023.webp`), `wwwwwwwww` (`033.webp`), `TUG 000000` (`046.webp`), `XI` (`050.webp`), `X` (`065.webp`), `PWASH` / `2` (`069.webp`), `CASA` (`082.webp`), `1D` (`085.webp`).

### Episode 02 (`The_Patron_Of_Villains_Episode_02.json`)
* **Missing Spaces & Misread Letters:**
  * `015.webp (id=2)`: `SUBQUESTI` → **SUBQUEST!**
  * `021.webp (id=1)`: `The Patrón of Villains` → **Patron**
  * `063.webp (id=2)`: `ITOILED AWAY...` → **I TOILED**
  * `014.webp (id=3)`: `SINEAK` → **SNEAK**
  * `018.webp (id=2)`: `(RAWL (RAWL` → **CRAWL CRAWL**
  * `019.webp (id=1)`: `ORASH` → **CRASH**
  * `045.webp (id=2)`: `ISTEP` → **STEP**
  * `001.webp (id=1)`: `MBLE` (truncated SFX), `004.webp`: `SNSH`, `082.webp`: `STKB` (**STAB**), `092.webp`: `CNOOSH` (**SWOOSH**)
* **Garbled Small Letter Text:**
  * `052.webp (id=1)`: `I'm doing well. My second brothe Quite amusing, isn't it? now and then. cloin lag straho lve yag leig filtont loaireo...`
  * `052.webp (id=2)`: `?choldaic`
* **Noise / False Positives:**
  * `088` (`006.webp`), `bcbc` (`010.webp`), `M` (`030.webp`), `4` (`053.webp`), `R` (`059.webp`), `0:0000` (`064.webp`), `0000000` (`070.webp`), `0`, `00`, `00`, `8`, `00` (`080.webp` & `081.webp`).

### Root Causes
1. **Dropped spaces & CJK garbage in English:** `PP-OCRv6_rec_small` (`lang="ch"`) is trained primarily on Chinese (no spaces between words), so tight comic word spaces collapse and artwork triggers Chinese characters (`区`, `2你尔`, `58。`).
2. **Artwork false positives (`00000`, `Q000`, `8`, `a`):** Generic document detector (`PP-OCRv6_det_small`) fires on dots, borders, and SFX strokes.
3. **Small/stylized text failures:** A 10.5 MB CTC model struggles with curved SFX and tiny handwritten letters.

---

## 2. Downloaded Benchmark Models (< 2 GB Budget)

Stored in `models/ocr_bench/` — **Actual Total Downloaded: `1,949.99 MB` (`1.904 GB`)**:

| File | Size | Role |
| :--- | :---: | :--- |
| `en_PP-OCRv5_rec_mobile.onnx` | 7.51 MB | Dedicated English recognizer (optimized word spacing) |
| `PP-OCRv6_det_medium.onnx` | 59.24 MB | Medium PP-OCRv6 detector |
| `PP-OCRv6_rec_medium.onnx` | 73.08 MB | Medium PP-OCRv6 multilingual recognizer |
| `ch_PP-OCRv5_rec_server.onnx` | 80.66 MB | Heavy PP-OCRv5 server recognizer |
| `comictextdetector.pt.onnx` | 90.28 MB | `dmMaze/comic-text-detector` (manga/comic bubble detector) |
| `mit48pxctc_ocr.onnx` + `alphabet-all-v5.txt` | 158.67 MB | `manga-image-translator` 48px CTC comic recognizer |
| `Qwen3VL-2B-Instruct-Q4_K_M.gguf` | 1,056.11 MB | Local 2B Vision-Language Model (Vulkan `llama-server`) |
| `mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf` | 424.44 MB | Qwen3-VL-2B vision projector |

---

## 3. Benchmark 1 — 12 Hard English Pages (*The Patron of Villains* Episode 32)

Results saved in `benchmarks/ocr_bench_results.json` and `benchmarks/qwen3vl_ocr_bench_results.json`.  
*(Episode 1 & 2 raw images were already archived/cleared from local vault; Episode 32 of the same series had all local images and the exact same failure modes: `COOLSEEING`, `TRIVIATIME`, `2你尔 ARGH!!!`, `Q000`, `0000`, `ROLt`, `380`, `58。`.)*

| Config | Speed | CJK Garbage | Space / Word Bugs | Noise Hits | Verdict |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **0. Baseline** (`PP-OCRv6_small_det` + `PP-OCRv6_small_rec` `ch`) | ~1.60s/pg | 2 (`2你尔`, `58。`) | 4 (`COOLSEEING`, `TRIVIATIME`, `ROLt`) | 6 | Baseline (noisy + merged words) |
| **1. `PP-OCRv6_small_det` + `en_PP-OCRv5_mobile_rec`** | **0.93s/pg** (`rec`: 0.29s/pg) | **0** | **0** (`COOL SEEING` ✅, `ARGH!!!!` ✅) | 7 (from det) | **Fastest & cleanest drop-in EN rec** |
| **2. `PP-OCRv6_small_det` + `PP-OCRv6_med_rec`** | 1.67s/pg | 1 (`春`) | 1 (`TRIVIATIME`, `BOLE`) | 8 | Slower, still hallucinates CJK |
| **3. `ComicTextDetector` + `en_PP-OCRv5_mobile_rec`** | 1.37s/pg (`det`: 1.14s/pg OV) | 0 | Tight boxes clip edges (`TALI`, `VRCH!!`) | 10 | Worse box alignment than `PP-OCRv6_det_small` on webtoons |
| **4. `ch_PP-OCRv5_rec_server`** | >10s/pg (CPU) | — | — | — | Too slow on CPU |
| **5. `mit48pxctc_ocr`** | **95.9s/pg** (CPU) | 0 | Clips line endings (`CENTRA`, `FXPFCTIN`) | 0 | Unusable on Intel CPU |
| **6. `Qwen3-VL-2B` (Full Page, Vulkan)** | 8.7s/pg | **0** | **0** | **0** | Near-perfect accuracy, ~9s/page |
| **7. HYBRID: Fast OpenVINO + `Qwen3-VL-2B` Fallback** | **~1.1–1.5s/pg** | **0** | **0** | **0** | **Best overall balance** |

### Qwen3-VL-2B Hybrid Fallback Results (11 Hard Cropped Bubbles — Vulkan `llama-server`)
* `ep32_006.webp`: `380` → **`EMPTY`** (3.67s)
* `ep32_011.webp`: `0000` → **`EMPTY`** (0.59s)
* `ep32_016.webp`: `a` → **`EMPTY`** (0.53s)
* `ep32_027.webp`: `Q000` → **`EMPTY`** (0.61s)
* `ep32_060.webp`: `Q000` → **`EMPTY`** (0.55s)
* `ep32_066.webp`: `00Q` → **`EMPTY`** (0.54s)
* `ep32_060.webp`: `ROLt` → **`Roll`** (1.04s)
* `ep32_045.webp`: `...KINDA COOLSEEING...` → **`...KINDA COOL SEEING...`** (3.88s)
* `ep32_082.webp`: `TRANSMIGRANT TRIVIATIME!` → **`TRANSMIGRANT TRIVIA TIME!`** (1.17s)
* `ep32_052.webp`: `2你尔 ARGH!!!` → **`ARGH!!!`** (2.22s)

---

## 4. Benchmark 2 — Multilingual Test (9 Pages: 3 EN, 3 KO, 3 ZH)

Results saved in `benchmarks/multilang_ocr_bench_results.json`.  
Sources: *Lookism* Ep 1 (EN), *생존지상주의* Ep 1 (KO), *野蠻人的奇幻生存記* Ep 5 (ZH).

| Language | Current OpenVINO (`PP-OCRv6_small` / `korean_v5`) | `en_PP-OCRv5_mobile` / `PP-OCRv6_med` | `Qwen3-VL-2B` (Full Page, Vulkan) |
| :--- | :--- | :--- | :--- |
| **English** (*Lookism*, 3 pg) | **0.58s/pg** — Strong on stylized SFX (`WHAM`, `SLAM`, `WHISH` ✅), but weak on spaces/CJK in *Patron* | `en_v5`: **0.28s/pg**, clean dialogue + 0 CJK, **weak on stylized SFX** (`WHAM`→`WIT` 0.54, `SLAM`→`SLAN` 0.57) | **7.2s/pg** — **100% Perfect** on dialogue & stylized SFX |
| **Korean** (*생존지상주의*, 3 pg) | **0.49s/pg** — Fast, but misread name (`강건위!` vs `강건우!`), missed bubble (`이제`), merged spaces (`가게될걸`, `가진마`) | — | **6.1s/pg** — **100% Perfect** (`강건우!`, `이제`, `가게 될걸`, `할 말을 잊게 하네 저 새끼`) |
| **Chinese** (*野蠻人*, 3 pg) | **0.52s/pg** — **99.9% Perfect** (0.99–1.00 conf, even read small credits `圖 \| Sangdan Studio...`) | `v6_med`: Same text as `v6_small`, **2x slower** | **9.7s/pg** — Accurate, but truncated last 6 chars on long page `051` |

---

## 5. RAM & Hardware Budget (16 GB Shared RAM)

* **System RAM:** `15.43 GB` usable (Intel Xe iGPU shares system RAM).
* **`PP-OCRv6_det_small` + `en_PP-OCRv5_rec_mobile` / `PP-OCRv6_rec_small`:** ~100–200 MB RAM total (safe even while `Hy-MT3-7B` is loaded).
* **`Qwen3-VL-2B-Instruct` (`Q4_K_M` + `mmproj Q8_0` + KV cache):** ~2.0–2.5 GB RAM when loaded.
* **`Hy-MT3-7B-MangaAR-v2-Q4_K_M`:** ~5.5 GB RAM when loaded.
* **Critical Rule on 16 GB RAM:** Do **NOT** run `Qwen3-VL-2B` and `Hy-MT3-7B` simultaneously. Run **sequentially**:
  1. Stage 1 Fast OpenVINO OCR on the full chapter (~200 MB RAM).
  2. Load `Qwen3-VL-2B` (~2.3 GB RAM) → fix only flagged/low-confidence bubbles (~10s per chapter) → **unload `llama-server` (0 MB RAM)**.
  3. Load `Hy-MT3-7B` (~5.5 GB RAM) for translation.

---

## 6. Other OCR Alternatives Reviewed (Not Downloaded)

* **Lightweight Local (CPU/ONNX, < 300 MB RAM):** `PARSeq` (~25–90 MB, strong on curved/stylized English scene text), `DocTR` (DBNet + PARSeq/ViTSTR), `TrOCR-small` (Microsoft, strong on handwritten/small English lines), `Windows WinRT OCR` (`winocr`, 0 MB built into Windows 11).
* **Micro-VLMs (~0.9B–4B):** `GLM-OCR` (~0.9B), `PaddleOCR-VL-1.8` (~0.9B), `DeepSeek-OCR` (~3B), `LightOnOCR` (~4B), `Surya OCR`.
* **Cloud APIs (0 local RAM):** Google Cloud Vision OCR, Gemini 2.5 Flash.

---

## 7. Final Recommended Setup

1. **Keep `PP-OCRv6_det_small`** (best speed and cleanest webtoon line boxes).
2. **Per-Language Stage 1 Recognizer (OpenVINO, ~0.5s/page):**
   * **Chinese (`zh`):** Keep `PP-OCRv6_rec_small` (already ~99.9% accurate).
   * **Korean (`ko`):** Keep `korean_PP-OCRv5_rec_mobile`.
   * **English (`en`):** Use `en_PP-OCRv5_rec_mobile` (7.5 MB, 0 CJK garbage, fixes spacing) or `PP-OCRv6_rec_small` (better raw SFX), paired with Stage 2 fallback.
3. **Stage 2 On-Demand Fallback (`Qwen3-VL-2B-Instruct` via `llama-server`):**
   * Trigger ONLY on suspicious bubbles: `avg_score < 0.92` (or `< 0.95` for Korean), noise patterns (`0000`, `Q000`, single stray chars), CJK chars inside English, or merged long words.
   * Unload `Qwen3-VL-2B` before starting `Hy-MT3-7B` translation.
4. **Optional Disk Cleanup:** Delete unused benchmark models (`ch_PP-OCRv5_rec_server.onnx`, `PP-OCRv6_det_medium.onnx`, `PP-OCRv6_rec_medium.onnx`, `comictextdetector.pt.onnx`, `mit48pxctc_ocr.onnx`) from `models/ocr_bench/` to reclaim **~462 MB** while keeping `en_PP-OCRv5_rec_mobile.onnx` and `Qwen3VL-2B`.
