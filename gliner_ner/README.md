# `gliner_ner` — Fast Zero-Swap Manhwa Glossary Extractor

Self-contained GLiNER v2.1 FP16 ONNX NER package integrated into **ScanFlow Studio** (zero PyTorch dependency, runs on CPU via ONNX Runtime without stopping `Hy-MT3` 1.8B).

## Package Structure
- `labels.py` — Zero-shot manhwa label set (`MANHWA_LABELS`), ScanFlow type mapping, and FP16 model registry (`gliner_large-v2.1`, `gliner_medium-v2.1`, `gliner_multi-v2.1`).
- `model_manager.py` — Local inventory & Hugging Face download helpers (`models/gliner/<model_key>/`).
- `engine.py` — `GlinerOnnxEngine` supporting ONNX Runtime (`ORT_ENABLE_BASIC`, default `num_threads=8`) and opt-in OpenVINO CPU, with `detect_bubbles_lang()` script auto-detection, expanded scanlation watermark/URL filtering, `wordfreq`-driven ALL-CAPS casing restoration (`restore_webtoon_casing`), zero-dep CJK `wordfreq.get_frequency_dict` + `opencc t2s` (`_cjk_zipf`), CJK-aware tokenization, `is_gibberish_ocr_line`, and greedy Flat-NER NMS span decoding.
- `postprocess.py` — Generalizable, zero-cheating NLP algorithms:
  1. OCR stutter, possessive, Korean particle/copula & CJK/Hangul Unicode normalizer.
  2. Universal `wordfreq`-adaptive proper-noun gate (EN/ZH/KO), OCR-glued `The/A/An<common>` filter, mixed-case SFX filter (sparing `Mc/Mac/De/La/O'`), finite-verb clause rejector, isolated 1-word SFX killer, generic item/skill/org head-noun filter, and 1–2 word OCR background-scribble filter (`_only_in_ocr_scribble`).
  3. Universal bracketed skill/ability extractor (`[...]`, `【...】`, `《...》`, `「...」`, `<...>`) with CJK system-sentence filtering + appositive/declarative skill/magic/technique boosters + fantasy structural grammar boosters.
  4. High-confidence OOV single-hit & recurring multi-word quarantine promotion.
  5. Cross-chapter cumulative M/F gender inference (EN/KR/ZH titles, kinship nouns, pronoun co-reference).
  6. Dict-key-drift title folding, prefix/subsequence `org`/`place` folding, geographic place inference (`King/Capital/Kingdom of X`), `Kingdom of X ↔ X Kingdom` dedupe, `<Title> <First> → <First> <Last>`, standalone surname → unique character, `opencc t2s` Traditional↔Simplified ZH dedupe, Levenshtein typo merge, and `protected_keys` preservation.
- `__init__.py` — Public facade `GlinerGlossaryExtractor`, `resolve_model_for_lang()`, and `detect_bubbles_lang()`.
- `core/glossary_extractor.py` Stage 3 — Deterministic fantasy Arabic templates (`House`, nobles w/ gender, `Kingdom/Empire/Estate/Manor/Palace/Labyrinth/Archive/Color+Noun`, literary dictionary), full-name surname consistency guard, and bad-Arabic hyphen/stutter retry guard.

## Final Verified Benchmark (v4 — ZERO series-specific hardcoding)

### 1. *The Patron of Villains* (Ep 01–10 vs 64-entity Gold Glossary)

| Model | 10-ch Time | Avg / Ch | RAM Delta | Recall / 64 | Precision | FPs | Gender |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`Qwen3-4B` (v3.1 ref)** | 921.92s | 92.19s | +3,209.7 MB | 40/64 (62.5%) | 88.0% | 2 | **100.0%** (20/20) |
| **`gliner_large-v2.1` (v3)** | 116.33s | 11.63s | +1,009.8 MB | 56/64 (87.5%) | 90.9% | 3 | **95.0%** (19/20) |
| **`gliner_large-v2.1` (v4, `t=8`)** 🏆 | **84.66s** | **8.47s** | **+1,011.0 MB** | **57/64 (89.1%)** | **92.4%** | **2** | **90.5%** (19/21) |

*Per-category recall (`gliner_large-v2.1` v4):* `org`: **9/9 (100%)**, `item`: **1/1 (100%)**, `title`: **10/11 (90.9%)**, `character`: **22/25 (88.0%)**, `place`: **11/13 (84.6%)**, `skill`: **4/5 (80.0%)**.  
*Remaining 2 FPs on Patron 10ch:* `Palateo Estate` (valid location not in core list), `Leigort` (background prop artifact).

### 2. True Unseen Blind Test #1 — *The Lazy Lord Masters The Sword* (Ep 01–05 & full 21 ch)
- **Ep 01–05:** `17/17 = 100.0%` precision, `100.0%` gender (`10/10` gendered characters), clean title folding.
- **Full 21 ch:** `47` entries, publication-grade deterministic Arabic (`Farreira Estate → إقطاعية فارييرا`, `Hayle Kingdom → مملكة هايل`, `Farreira Family → آل فارييرا`, `Baron Farreira → البارون فارييرا`, `Airen Farreira → أيرين فارييرا`).

### 3. Full Site + Unseen Dataset Audit (32 series, ~300+ chapters)
- Regenerated **ALL 23 site series** (`data/captures/` → `glossaries/` & `glossaries/private/`) and audited **9 unseen `data/auto_dataset/` series** (EN/KR/ZH).
- **Zero** `latin_leak`, `cjk_leak`, `ar_hyphen`, `gender_ar_mismatch`, `mixed_case_sfx`, `glued_the`, `clause_verb`, `duplicate_key`, or `missing_ar` across all 32 series!
- **Full audit report:** `benchmarks/reports/glossary_audit_report.json` (backups saved in `benchmarks/reports/glossary_backups/`).

### Key Files
- `benchmarks/reports/gliner_large_v3_eval.json` — Gold benchmark JSON (v4).
- `benchmarks/reports/glossary_audit_report.json` — Full 32-series regeneration & audit report.
- `benchmarks/regen_and_audit_glossaries.py` — Repeatable site regeneration & audit runner.
- `tests/test_gliner_ner_integration.py` — Offline unit & integration tests.
