# ScanFlow Studio — Technical Audit & V3.1 / V3.2 Roadmap (`PROJECT_RECOMMENDATIONS_V3.md`)

> **Scope:** Read-only principal-level audit conducted post `v3.0-clean` and commit `6e11401` (`perf-fix-backend-stalls-cache-and-llm-tuning`).
> **Rules:** Ignores V1 (`PROJECT_RECOMMENDATIONS.md`) and omits items already completed in V2 (`PROJECT_RECOMMENDATIONS_V2.md`). Every finding is grounded in verified file paths, functions, and line numbers in the current repository.
> **Target Hardware:** Windows 11 laptop, 2-core / 4-thread CPU + Intel Graphics Vulkan iGPU (`llama-server` on port `8080`, `data/` ≈ 7.21 GB).
> **Toolchain Conventions:** Always run Python via `.\ocr-env\Scripts\python.exe` and JS/TS commands via `npm` inside `frontend/`.

---

## Verified Baseline Snapshot (HEAD `6e11401`)

| Metric | Current Verified Value | Notes |
|---|---|---|
| **Git HEAD** | `6e11401` | `perf-fix-backend-stalls-cache-and-llm-tuning` |
| **Python Tests (`pytest`)** | `63 passed in 13.04s` | Emits `PytestDeprecationWarning`: `asyncio_default_fixture_loop_scope` unset |
| **TypeScript (`npx tsc --noEmit`)** | `0 errors` | `tsconfig.json` lacks `"strict": true` / `"noUnusedLocals": true` / `"node"` types |
| **Frontend Tests (`npm test`)** | `2 files, 12 passed` | Emits Vite 8 warning: `__dirname` at `vite.config.ts:22:40` |
| **Frontend Bundle (`frontend/dist/`)** | **5.93 MB** total | `index-C7dxyLyW.js` = **549.5 kB** (536.6 KiB) + `index-B-bJ946S.css` = 87.8 KiB + **5.32 MiB** dead demo JPEGs in `dist/src/assets/images/` |
| **`data/` Disk Usage** | **7,208.02 MB** (4,150 files) | `captures/` 5,733.86 MB (223 folders), `auto_dataset/` 1,291.34 MB, `training_dataset/` 131.17 MB, `training_data/` 44.97 MB, `corpus/` 5.48 MB, `cache/` 0.11 MB |
| **`data/jobs_state.json`** | **983,922 bytes** (71 jobs) | Top 5 jobs are 16–19 KB each due to retained `completed_pages` arrays |
| **`tm_cache.json` (root)** | **1,688,524 bytes** (21,729 entries) | `data/cache/tm_cache.json` **does not exist** (split-brain path bug) |
| **`models/` Disk Usage** | **7,311.11 MB** (3 GGUFs) | `1.8B-Q4_K_M` (1,080.6 MB), `1.8B-Q8_0` (1,820.1 MB), `7B-Q4_K_M` (4,410.4 MB) |
| **`models_ov/` Disk Usage** | **297.76 MB** (688 files) | 22.27 MB **active** FP16 IR models + **275.49 MB** `ov_cache/` (103.39 MB **dead** `.cl_cache` GPU files + 172.10 MB `.blob`s) |
| **`data/site_health.json`** | `7 ok / 3 cf / 0 fail` | 3 CF (`comix.li` extract, `asurascans.com` chapters, `arabshentai.com` browse) + **1 false-positive OK** (`mihumh.com` extracts covers) |
| **`data/settings.json`** | `llm_profile: "quality"` | `auto_purge_enabled: false`, `purge_after_days: 3` |

---

## Part 1: Deep Audit & Bug/Stability Fixes (`FIX-01` – `FIX-18`)

### 1A. Edge Cases, Silent Error Handling, Leaks, Race Conditions & Vault/Storage Consistency

#### `FIX-01` — Fix `tm_cache.json` Split-Brain Path & Model-Collision Cache Poisoning (`P0` · `S`)
- **Locations:**
  - `core/pipeline/streaming.py:117, 177, 332, 378`
  - `core/pipeline/translate_stage.py:73, 108, 152, 163`
  - `translator.py:18-19, 445-454, 465-466, 475-481` (`ensure_tm_cache_path`, `load_json_dict`, `save_json_dict`)
- **Root Cause & Evidence:**
  - Both `streaming.py:117` and `translate_stage.py:73` hardcode `tm_cache_path = "tm_cache.json"` instead of `tr.DEFAULT_TM_CACHE_PATH` (`data/cache/tm_cache.json`). Because `Path("tm_cache.json").resolve() == Path(LEGACY_TM_CACHE_PATH).resolve()`, `ensure_tm_cache_path()` skips migration. As a result, root `tm_cache.json` (1.69 MB, 21,729 entries) keeps growing while CLI `pipeline.py:298` uses `data/cache/tm_cache.json` (which does not exist).
  - Neither stage passes `model=srv_info.get("model", "")` into `translate_one_instrumented()` or `tm_key()` (unlike `pipeline.py:144, 190`). Every entry is stored under the `"default"` tag, so switching **Turbo 1.8B → Quality 7B** serves stale 1.8B cached translations.
  - `save_json_dict()` overwrites the entire JSON file without a cross-call lock/merge (each run allocates its own local `tm_lock = threading.Lock()`).
  - When `req.series` is `None`, neither stage falls back to `meta.get("series")` from `chapter_info.json`, silently skipping series glossaries.
- **Fix:** Use `tr.ensure_tm_cache_path(tr.DEFAULT_TM_CACHE_PATH)` everywhere, pass the live `llama-server` model ID into `tm_key()`/`translate_one_instrumented()`, protect TM cache persistence with a module-level lock + merge, and fall back to `meta.get("series")` when `req.series` is omitted.

#### `FIX-02` — Fix Vault Windows `PermissionError` Race, `.vault_key` Guard Scope & Lossy WebP Re-Compression Loop (`P0` · `M`)
- **Locations:**
  - `vault.py:47-63` (`_has_locked_vault_data`), `vault.py:107-124` (`_xor_stream`), `vault.py:238-253, 287-293, 319` (`pack_chapter_vault`), `vault.py:379-393` (`read_vault_file`)
  - `core/pipeline/typeset_stage.py:194-213` (`sync_chapter_to_drive_sync`), `core/pipeline/typeset_stage.py:504-512` (`run_typeset_sync`)
  - `gdrive_sync.py:69, 111, 236, 250-258`
- **Root Cause & Evidence:**
  - **Windows commit race:** `pack_chapter_vault` (`vault.py:319`) runs without a per-folder lock and executes bare `os.replace(tmp, vault_path)` with no `PermissionError` retry loop (unlike `write_json_locked` at `vault.py:174`). Concurrent `GET /captures/{folder}/{subpath}` (`read_vault_file`) holding the vault open triggers `[WinError 5] Access is denied` on Windows and aborts packing.
  - **Incomplete `.vault_key` loss guard:** `_has_locked_vault_data()` (`vault.py:47-63`) only scans `data/captures/`. If `data/captures/` is empty while `.vault_key` is missing, `_get_vault_key()` regenerates a new key and permanently locks out `data/chapters_index.json`, `data/training_data/archived_chapters/`, and `glossaries/private/`.
  - **Lossy WebP re-compression loop:** `pack_chapter_vault` converts `prepared/001.png` → `prepared/001.webp` inside the vault while JSON keeps `001.png`. On re-typeset (`typeset_stage.py:504-512`), `read_vault_file` returns WebP bytes via `webp_alt`, writes them to `prepared/001.png`, and `pack_chapter_vault` re-decodes and lossily re-encodes them again.
  - **Legacy vault / corrupt ZIP crash:** `read_vault_file` (`vault.py:379-393`) skips non-ZIP legacy vaults and does not catch `zipfile.BadZipFile` / `ValueError`, causing unhandled 500s on `/captures/...`.
  - **Drive metadata race & duplicates:** `sync_chapter_to_drive_sync` (`typeset_stage.py:194-213`) reads `meta` before a 10–30s Drive upload and writes it back without `folder_lock` or re-reading, risking lost updates to `read_confirmed_at`/`lang`. `gdrive_sync.py:236` falls back to `files().create` on any transient `files().update` exception (creating duplicate Drive vaults); `download_vault` (`L250-258`) uses a non-unique `.sflow.tmp` with no `PermissionError` retry; `TOKEN_PATH.write_text` (`L69, 111`) is non-atomic.
- **Fix:** Add per-folder locking + retry loop around `os.replace` in `pack_chapter_vault`, expand `_has_locked_vault_data()` to cover all locked paths, check actual magic bytes before re-encoding to WebP, catch `BadZipFile`/`ValueError` in `read_vault_file` (returning 404/500 cleanly), re-read/merge `meta` under `folder_lock` in `sync_chapter_to_drive_sync`, and make `gdrive_sync.py` token/vault writes atomic with unique temp files and narrower update-error fallback.

#### `FIX-03` — Stop Stitching `cover.*` Into Chapter Pages & Preserving Cover Extensions (`P0` · `S`)
- **Locations:**
  - `smart_stitcher.py:261-265` (`stitch_and_slice_chapter`)
  - `core/pipeline/ocr_stage.py:83, 154-160, 316`
  - `core/pipeline/streaming.py:98`
  - `ocr_engine.py:459`
  - `routers/captures.py:187, 488`
  - `routers/catalog.py:150-158, 183` (`_apply_cover_to_folders_sync`, `fetch_series_cover`)
- **Root Cause & Evidence:**
  - `import_chapter` (`routers/captures.py:187`) saves `cover{c_ext}` into the chapter root, but `smart_stitcher.py:261-265`, `ocr_stage.py:83,316`, `streaming.py:98`, `ocr_engine.py:459`, and `export_series_zip` (`routers/captures.py:488`) do not filter `p.stem != "cover"`. The cover image gets stitched, OCR'd, translated, and typeset as a chapter page.
  - Conversely, `cleanup_redundant_raw_images` (`core/pipeline/ocr_stage.py:154-160`) forgets `p.stem != "cover"` and deletes loose cover files.
  - `fetch_series_cover` (`routers/catalog.py:183`) discards `_ext` from `fetch_image_bytes_smart` and writes WebP/PNG bytes to `cover.jpg` (MIME mismatch).
- **Fix:** Add `p.stem.lower() != "cover"` consistently across stitcher/OCR/streaming/export/cleanup, and persist covers with their true detected extension (`cover{_ext}`).

#### `FIX-04` — Fix `dataset_manager.py` Broken on Vault-Packed Chapters & `routers/dataset.py` Bugs (`P0` · `M`)
- **Locations:**
  - `dataset_manager.py:213, 285-294, 324-380, 415-420, 433-459, 571`
  - `routers/dataset.py:62, 78-96, 148-158, 304-312`
- **Root Cause & Evidence:**
  - `_resolve_chapter_meta` (`L213`) and `collect_all_chapters` (`L415`) read encrypted `_sflow_locked` JSONs via raw `json.loads(...)` instead of `vault.read_json_locked(...)`; failures are silently dropped by `except Exception: continue` (`L420`).
  - `collect_from_chapter` (`L285-294`) only checks loose disk paths and never reads from `chapter_vault.sflow` via `vault.read_vault_file`.
  - `get_dataset_summary` (`L571`) rewrites 7 manifest files via `rebuild_export_manifests(idx)` on every `GET /api/dataset/stats`, with no lock protecting `samples.json`.
  - Crops and full pages are duplicated in both `dataset_raw/` and `ocr_rec/`+`ocr_det/` (doubling `data/training_dataset/` to 131.17 MB), and `delete_chapter_from_dataset` never removes `dataset_raw/`.
  - `routers/dataset.py:62` sorts images lexicographically (missing `key=natural_sort_key`); `L78-96` uses a non-unique `.zip.tmp` leaked on error; `L148-158` downloads sequentially without `fetch_image_bytes_smart` or HTML error-page filtering.
- **Fix:** Update `dataset_manager.py` to use `vault.read_json_locked` and `vault.read_vault_file`, guard `samples.json` with a lock, rebuild manifests only on mutations, deduplicate `dataset_raw/`, and harden `routers/dataset.py` with `natural_sort_key`, unique temp ZIPs, and `fetch_image_bytes_smart`.

#### `FIX-05` — Fix `WebtoonOCREngine` Thread-Safety Races & Broken Pipeline Cancellation (`P0` · `M`)
- **Locations:**
  - `core/pipeline/ocr_stage.py:56-58, 323-326, 367`
  - `ocr_engine.py:18-19, 49-56, 108-115`
  - `smart_stitcher.py:219` (`make_rapidocr_text_det_fn`)
  - `core/pipeline/translate_stage.py:104-116, 138-153`
  - `core/pipeline/streaming.py:239, 265-270, 295, 311, 324-327, 361-366, 374, 381`
  - `routers/pipeline_jobs.py:102-182, 233, 391, 514, 694-849`
- **Root Cause & Evidence:**
  - **OCR slot contention:** `run_ocr_sync` (`ocr_stage.py:323-326`) ignores its `slot_id` parameter and always fetches slots `0..ocr_workers-1`. Batch/overnight jobs run up to 3 parallel `run_ocr_sync` calls without `ocr_lock`, contending on the same 2 engines.
  - **Unlocked mutation/inference:** `get_ocr_engine` (`ocr_stage.py:56-58`) mutates `eng.cfg.slice_height/overlap/min_score` in place (raced by Drive verify passing `min_score=0.72` at `typeset_stage.py:138`). `smart_stitcher.py:219` invokes `ocr_engine.ocr.text_det()` without acquiring `ocr_engine._infer_lock`. `_OV_CORE` and `_COMPILED_CACHE` (`ocr_engine.py:18-19, 49-56, 108-115`) have no lock.
  - **Broken translate cancellation:** `translate_stage.py:114` ignores `cancel_event`, blocks inside `ThreadPoolExecutor.__exit__(wait=True)`, skips cancel checks in the bleed-retry pool (`L138-153`), does not cap `workers` against `llama-server` `total_slots`, and omits `bubble["is_sfx"]`.
  - **Streaming state & truncation bugs:** `streaming.py` mixes `_cancelled()` with unlocked `job["cancelled"]` checks, never resets `job["status"] = "running"` after unpause, omits `flat_results.append` for `edited_by == "user"` bubbles (desyncing `ctx_window` bleed checks at `L324-327`), and overwrites `ocr_bubbles.json` with a truncated `ready_ocr` list on mid-run cancel (`L361-366`).
  - **Job lifecycle leaks:** `_alive` is set `True` (`pipeline_jobs.py:233, 391`) and never reset to `False` on completion/error/cancel. `start_overnight_job` (`L694-849`) lacks `_cancel_event`, `_alive`, `save_jobs_state`, and `_jobs_lock`, and writes raw bytes blindly as `.jpg`. `start_pipeline_job` (`L514`) skips `save_jobs_state(force=True)` if cancelled while queued.
- **Fix:** Pass per-call OCR config instead of mutating shared `eng.cfg`, honor `slot_id` (or serialize OCR workers via a bounded pool), lock `_OV_CORE`/`_COMPILED_CACHE` and `text_det`, switch `translate_stage.py` to non-blocking shutdown on `cancel_event` with `total_slots` capping and `is_sfx` parity, preserve full `ocr_bubbles.json` on cancel, keep `flat_results` aligned in `streaming.py`, and always clear `_alive = False` + persist job state in `finally`.

#### `FIX-06` — Fix `typesetter.py` Ignoring `bubble["skip"]`, `None` Crash & Thread-Unsafe Caches (`P1` · `S`)
- **Locations:** `typesetter.py:15, 52-55, 78-80, 83-95, 348, 361`
- **Root Cause & Evidence:**
  - `render_translated_image` (`L348, 361`) never checks `if b.get("skip"):` — skipped bubbles with text still get inpainted and rendered.
  - `b.get("translation", "").strip()` raises `AttributeError: 'NoneType' object has no attribute 'strip'` when `"translation": null` (unlike `L334` which safely uses `(b.get("translation") or "").strip()`).
  - `_FONT_CACHE` and `_SHAPED_CACHE` (`.clear()` at >4096 entries) are mutated without a lock while `/api/typeset` has no lock; `save_image_safe` (`L78-80`) silently drops `ok=False`.
- **Fix:** Check `if b.get("skip"):` before inpaint/draw, use `(b.get("translation") or "").strip()`, protect caches with a `threading.Lock`, and raise on `imencode` failure.

#### `FIX-07` — Close Resource Leaks, Path/SSRF Guards & Metadata Races (`P1` · `S`)
- **Locations:**
  - `routers/glossaries.py:25-27, 79` (`resolve_series_glossary`, `save_glossary`)
  - `routers/catalog.py:305-417, 570-587` (`catalog_tags.json`, `/proxy-img`)
  - `routers/captures.py:124-125, 202, 283-299`
  - `core/http_images.py:18-29`, `scraper_bridge.py:48-51`, `core/ext_cache.py:151`
  - `translator.py:88-135` (`ThreadLocalHTTPPool`)
  - `core/pipeline/typeset_stage.py:109`
- **Root Cause & Evidence:**
  - `resolve_series_glossary` (`glossaries.py:25-27`) accepts any filesystem path in `glossary_path` with no containment check; `save_glossary` (`L79`) leaks `"private": True` into glossary JSON if caller omits `"entries"`.
  - `catalog_tags.json` read-modify-write (`catalog.py:305-417`) has no lock; `refresh_catalog_tags_metadata` overwrites concurrent `PUT /api/catalog/tags` updates.
  - `import_chapter` (`captures.py:124-125`) uses minute-granularity folder names (`%Y-%m-%d_%H-%M`), risking overwriting/deleting a prior chapter on failed download; `L202` creates a fire-and-forget Drive task with no reference/error callback; `lock_all_captures` (`L283-299`) aborts on a single corrupt JSON.
  - `_proxy_client` (`http_images.py:18-29`) is never closed on shutdown; `scraper_bridge.py:49` cancels `purge_task` without awaiting; `ext_cache.py:151` (`purge_expired_chapter_cache`) is never called; `/proxy-img` allows localhost/private-IP URLs; `ThreadLocalHTTPPool` lacks `close()` and HTTPS support.
  - `typeset_stage.py:109` sorts `tr_files` lexicographically (missing `natural_sort_key`) during Drive OCR verification.
- **Fix:** Constrain `glossary_path` to `glossaries/`/`glossary.json`, strip control keys in `save_glossary`, lock `catalog_tags.json`, append short random suffix or URL-dedup in `import_chapter`, pass `raise_on_error=False` in `lock_all_captures`, track background Drive tasks, close `_proxy_client` + await `purge_task` + schedule `purge_expired_chapter_cache()` in `lifespan`, block loopback/private IPs in `/proxy-img`, and add `close()` + HTTPS to `ThreadLocalHTTPPool`.

---

### 1B. Remaining Performance Bottlenecks & Disk/Bundle Bloat

#### `FIX-08` — Eliminate ~1.9 GB Vault Raw-Image Duplication & `jobs_state.json` 984 KB Rewrite Thrashing (`P0` · `M`)
- **Locations:**
  - `core/pipeline/ocr_stage.py:123-163` (`cleanup_redundant_raw_images`), `vault.py:256-286` (`pack_chapter_vault`)
  - `core/pipeline/progress.py:114-120, 174` (`save_jobs_state`, `load_jobs_state`)
- **Root Cause & Evidence:**
  - **~1.9 GB wasted inside vaults:** `cleanup_redundant_raw_images` deletes loose raw images on disk after `prepared/` is stitched, but `pack_chapter_vault` unconditionally reads and preserves all existing vault entries before adding `prepared/` and `translated/`. Verified on `data/captures/The_Patron_Of_Villains_—_Episode_29_2026-12-18_20-53/chapter_vault.sflow` (**65.14 MB**): `root` 188 files (**21.55 MB**) + `prepared/` 99 files (**21.76 MB**) + `translated/` 99 files (**21.00 MB**) — **3 full copies** per chapter. Interrupted runs also leave loose unpacked files (e.g., `Episode_17`: 100.35 MB total).
  - **`jobs_state.json` thrashing:** Live file is **983,922 bytes** across 71 jobs because every `chapter_pipeline` job stores the entire `completed_pages` array forever even after completion. `save_jobs_state` deep-copies and rewrites ~1 MB every 2s during active runs, and SSE sends the full 18 KB snapshot every 400ms.
  - **Import-time side effect:** `load_jobs_state()` runs at module import (`progress.py:174`), so importing `core.pipeline.progress` in tests/scripts can mutate `data/jobs_state.json`.
- **Fix:** Add `drop_root_raw_if_prepared=True` support to `pack_chapter_vault` (preserving `cover.*`, `prepared/`, and `translated/` once `ocr_bubbles.json` is verified), prune `completed_pages` from terminal jobs (`done`/`error`/`cancelled`) in `save_jobs_state` (cuts `jobs_state.json` from ~984 KB to ~15 KB), and move `load_jobs_state()` into FastAPI `lifespan`.

#### `FIX-09` — Clean Up `models_ov/ov_cache/` 275.5 MB Bloat & Double Compilation (`P1` · `S`)
- **Locations:** `models_ov/` (disk audit), `ocr_engine.py:39, 41, 78-96, 137-166`, `core/pipeline/ocr_stage.py:47`
- **Audit Finding (Important Distinction):**
  - Top-level `models_ov/` holds **6 active FP16 IR files (22.27 MB)**: `korean_PP-OCRv5_rec_mobile_fp16.{xml,bin}`, `PP-OCRv6_det_small_fp16.{xml,bin}`, `PP-OCRv6_rec_small_fp16.{xml,bin}`. **Do NOT delete `models_ov/`.**
  - **`models_ov/ov_cache/` (275.49 MB, 682 files = 92.5% of folder)** IS bloated:
    - `667` `.cl_cache` files (**103.39 MB**, last modified `2026-12-15`): Intel GPU OpenCL kernel caches that are **100% dead weight** because every caller hardcodes `device="CPU"`.
    - `15` `.blob` files (**172.10 MB**, last modified `2026-12-13`, up to 40 MB each): stale compiled CPU model blobs from prior thread/precision configs.
  - Additionally, `ocr_engine.py:137-166` compiles RapidOCR's default OpenVINO sessions only to discard/overwrite them in `patch_session_openvino()`, doubling startup time on a 2-core CPU.
- **Fix:** Expose safe `.cl_cache` cleanup (see `FEAT-07`) and add an optional `--prune-ov-cache` script / startup guard keeping only active CPU blobs; avoid double session compilation where RapidOCR allows injecting the compiled session directly.

#### `FIX-10` — Fix Vite `__dirname` Warning, Delete 5.32 MiB Dead Assets & Remove Unused Deps (`P0` · `S`)
- **Locations:**
  - `frontend/vite.config.ts:15-30, 40`
  - `frontend/src/assets/images/` (6 unreferenced JPEGs, **5,575,229 bytes / 5.32 MiB**)
  - `frontend/package.json:10, 22, 23, 25`, `frontend/bun.lock` (0 bytes)
- **Root Cause & Evidence:**
  - `vite.config.ts` uses `__dirname` under `"type": "module"`, triggering Vite 8's `configLoader: 'native'` warning (`vite.config.ts:22:40`).
  - Leftover AI Studio plugin `copy-unbundled-src-assets` (`vite.config.ts:15-30`) blindly copies all 6 unreferenced demo JPEGs into `frontend/dist/src/assets/images/` (accounting for **90%** of `dist/` size). Zero references exist in `frontend/src/` (only legacy passthrough `http.ts:16`).
  - Unused `devDependencies`: `autoprefixer` (Tailwind v4 uses `@tailwindcss/vite`), `esbuild` (Vite 8 uses Rolldown/Oxc), `tsx`. Leftover `"clean": "rm -rf dist server.js"` fails on Windows. Empty 0-byte `bun.lock` sits beside `package-lock.json`.
- **Fix:** Replace `__dirname` with `import.meta.dirname`, remove `copy-unbundled-src-assets` and the 6 unused JPEGs, drop unused deps/`bun.lock`, and replace `"clean"` with a cross-platform Node command. Pair with `FEAT-01` (`React.lazy`) to cut the `549.5 kB` main JS bundle well below 500 kB.

#### `FIX-11` — Fix Frontend Hot-Path Performance Bugs (`P0` · `M`)
- **Locations & Evidence:**
  - **`LectureView` scroll/POST storm (`CRITICAL`)** — `frontend/src/components/studio/LectureView.tsx:92-125`: fires on every scroll event (60–120 Hz), calling `setReadProgress(pct)`, synchronous `JSON.parse` + `localStorage.setItem` on 2 keys (`scanflow_lecture_progress`, `scanflow_recent_reads`), AND `confirmChapterRead(chapter.folder, true)` **with no fired-once guard** — spamming `POST /api/captures/{folder}/confirm-read` on every pixel near the bottom.
  - **`O(N²)` SSE image cache-busting (`HIGH`)** — `frontend/src/components/studio/StudioSpace.tsx:318-336, 387-399` & `services/pipeline.ts:154`: every SSE event generates a new `Date.now()` stamp and overwrites `translated_url` for **all** `completed_pages`, forcing the browser to re-download and re-decode pages `0..k-1` on every new page completion.
  - **Unthrottled global polling (`HIGH`)** — `frontend/src/hooks/useJobs.ts:4, 29, 51-57` polls every 2s unconditionally (even when `runningJobsCount === 0` or `document.hidden`), triggering full `App` re-renders. `useHealth.ts:78-80` polls `/health` every 15s without pausing on hidden tab.
  - **Missing `loading="lazy" decoding="async"` (`HIGH`)** — `WebtoonView.tsx:145`, `GridView.tsx:76`, `DatasetSpace.tsx:251`, `SplitCurtainViewer.tsx:47, 60`. `DatasetSpace` renders all crops without pagination.
  - **Redundant work (`MEDIUM`)** — `LibrarySpace.tsx:134` recomputes `groupCapturesBySeries(captures)` already memoized in `useCaptures.ts:189`; `BrowseSpace.tsx:86, 106-171` double-fetches catalog on mount (after `fetchDiscoverSources()` mutates `siteOptions`) and grows `cacheRef` unbounded; `RemoteChapters.tsx:93, 141` calls unawaited `onRefreshCaptures?.()` per chapter inside batch loops.
- **Fix:** Throttle `LectureView` scroll (rAF + 250ms debounce) with a `confirmedRef` guard; stamp `?t=` only on newly completed page indices; pause polling on `document.hidden` and back off `useJobs` to 10–15s when idle; add `loading="lazy" decoding="async"` everywhere + 50-item pagination in `DatasetSpace`; reuse `seriesGroups` from `App.tsx`; cap `BrowseSpace` cache and wait for source init before initial catalog fetch.

---

### 1C. UX Friction, Broken States, Missing Error Feedback & Mobile/Responsive Polish

#### `FIX-12` — Fix Critical Broken UI States (`P0` · `S`)
- **`LibrarySpace.tsx:195` (swapped args):** calls `fetchRemoteSeriesChapters(sampleUrl, activeSeries.name)` while `services/catalog.ts:143` expects `(series, chapterUrl?)` — synopsis fetch always fails silently (`L210`).
- **`CoverImage.tsx:12` (sticky error state):** `failed` never resets when `src` changes, so clicking `Cover HD` leaves the fallback icon permanently visible.
- **`BubbleEditorView.tsx:67-72, 79, 251` (edit-loss race & sparse no-op):** `useEffect` wipes `pagesDraft` and resets `dirty = false` whenever `detail.translated_pages`/`ocr_pages` reference changes (e.g. background SSE tick). Also updating a missing page entry is a silent no-op while setting `dirty = true`.
- **`services/glossary.ts:17` + `GlossariesSpace.tsx:135` (overwrite trap):** `fetchGlossary` returns `{ series, entries: {} }` on HTTP error instead of throwing; clicking Save can overwrite the server glossary with `{}`.
- **`DiscoverSpace.tsx:9, 51-76, 131-191, 249, 264`:** ~150 lines of dead unreachable search UI (plus wasted `fetchDiscoverSources()` call on mount), non-canonical `lang: 'korean'` (should be `'kr'`), and silent `imageFiles.slice(0, 40)` truncation with no warning.
- **`StudioSpace.tsx:214-216` & `SplitCurtainViewer.tsx:29-42`:** holding `Space` + window `blur` sticks `peekingOriginal = true`; missing `onPointerCancel` sticks `draggingRef.current = true`.

#### `FIX-13` — Add Missing Error Feedback, Request Cancellation & Replace `window.confirm()` (`P1` · `M`)
- **Missing `try/catch` / user toasts:** `LibrarySpace.tsx:263-267` (`lockAllCaptures`), `BubbleEditorView.tsx:274-281` (`handleSaveReTypeset`), `DatasetSpace.tsx:60-95` (`handleSaveGroundTruth`, `handleDeleteSample` + fix `by_lang` count decrement), `SeriesDetail.tsx:114, 195, 516, 552`, `RemoteChapters.tsx:96, 155, 213-230`, `GlossariesSpace.tsx:274-284`, `JobsSpace.tsx:277-280`, `App.tsx:897`.
- **Race guards & unmount leaks:** add `AbortController`/request-id guards to `useCaptures.ts:139-155`, `BrowseSpace.tsx:134-171, 229-249`, and `StudioSpace.tsx:357-420`; add unmount guard to `AutoCollectorTab.tsx:249-325`; clear `setTimeout`s in `CommandPalette.tsx:46` and `BubbleEditorView.tsx:130, 243`; defer `URL.revokeObjectURL` (`PipelineBar.tsx:137`, `GlossariesSpace.tsx:296`); add SSE reconnect backoff (`services/pipeline.ts:164-168`).
- **Confirmations:** replace blocking `window.confirm()` (`App.tsx:240`, `StudioSpace.tsx:104`) and add inline/modal confirmation for one-click deletes (`SeriesDetail.tsx:552`, `DatasetSpace.tsx:294`, `AutoCollectorTab.tsx:755`).

#### `FIX-14` — Mobile / Responsive Layout, Touch Controls & Keyboard Navigation (`P2` · `S`)
- Add `overflow-x-auto` / `flex-wrap` to `PipelineBar.tsx:177-205` and `BrowseSpace.tsx:271-334` tab bars.
- Make hover-only controls reachable on touch: `SeriesDetail.tsx:198` (`Cover HD`), `ContinueShelf.tsx:108`, `WebtoonView.tsx:154`, `LectureView.tsx:140`.
- Remove nested `max-h-[calc(100vh-230px)]` scroll traps below `lg` in `BubbleEditorView.tsx:336, 364`.
- Add `Escape` / click-outside close to `PipelineBar.tsx:467` (Export dropdown) and `SettingsSpace.tsx:552` (Purge modal).
- Add ArrowUp/ArrowDown keyboard nav + missing `Catalogue`/`Jobs`/`Studio` entries in `CommandPalette.tsx:148-156`; remove or wire unused `selectedGridPages` in `GridView.tsx:21, 35-48`.

---

### 1D. Scraper/Site Adapter Fragility (`sites/`), `webtoon-snap` Extension & `start_studio.bat`

#### `FIX-15` — Fix Broken & False-Positive Site Adapters (`P0` · `M`)
- **`mihumh.com` false-positive OK (`sites/mihumh.py:256-257`, `sites/utils.py:678-709`, `core/config.py:31-34`):** `site_health.json:407-413` reports `extract: ok (8)` with `sample_url: "https://cover.mihumh.top/cover/..."`. Add `/cover/` & `cover.mihumh.top` exclusions and Nuxt chapter-image selectors.
- **`ComixAdapter.extract_images` short-circuit (`sites/__init__.py:149-153`):** `if res: return res` treats truthy `{"ok": False, "cloudflare_blocked": True}` from `extract_images_httpx` as success and never falls through to `playwright_extract_images(url)` (which succeeds for browse/chapters).
- **`webtoons.py:48, 155, 173-184, 201`:** accepts only `title_no` while `search_webtoons` rewrites hits to `titleNo=`; fabricates `range(max_ep, 0, -1)` from page 1 instead of reading real episodes; raises `HTTPException` directly on non-200.
- **`mangadex.py:143-185` + `sites/__init__.py:114, 282-286`:** caps chapters at `limit=100` (no `offset` loop), hardcodes `"translatedLanguage[]": "en"`, lacks HTTP/JSON `try/except`, and conflicts with `supports_browse = False`.
- **`sites/utils.py:21-33, 85-103, 624-720, 766-809` & `sites/discovery.py:165-170`:** unbounded scroll loop takes >30s on 150k-px webtoons (deterministic 504); `playwright_extract_images` lacks document-level CF listener; raises FastAPI `HTTPException` from shared utility; `detect_cloudflare` flags HTTP 200 pages containing Turnstile widgets in login/comment modals.
- **Sync Playwright thread leak (`sites/comix.py:124-127, 258-262, 421-424`, `sites/utils.py:582, 798`):** `asyncio.wait_for(asyncio.to_thread(...))` cannot cancel threads, leaking Chromium processes on timeout; `comix.list_chapters` doesn't catch `TimeoutError`.
- **`wp_generic.py:114-140, 240-273, 391-429` & `naver.py:50-78, 109-146`:** stop mixing homepage cards into sparse genre results, make semicolon optional in `ts_reader.run`, filter cover/thumb in generic `<img>` fallback, guard `naver.py` pagination HTTP/JSON, proxy `browse_naver_kr` covers consistently.
- **Event-loop blocking & request storm:** offload `get_cached_chapters`/`set_cached_chapters` (`sites/__init__.py:305-339`) and `load_sites_health` (`sites/health.py:379`) via `asyncio.to_thread`; throttle/cache `enrich_latest_items` (`sites/utils.py:349-407`). Fix `health.py:258` missing `Referer` on Stage 4 probe and remove dead `_CF_MARKERS` (`health.py:29-37`).

#### `FIX-16` — Fix `webtoon-snap` ↔ Studio Protocol Mismatch, Concurrency Races & Pagination Bugs (`P0` · `M`)
- **Completely broken `DiscoverSpace` extract bridge (`CRITICAL`):** `DiscoverSpace.tsx:285` sends `{ type: 'SCANFLOW_EXT_EXTRACT', url, autoSendLocal: true }` while `webtoon-snap/content.js:561, 604` expects `{ type, payload: { url } }`. Status response shape also mismatches (`content.js:615-629` sends `{ status: st }` vs `DiscoverSpace.tsx:109-123` reading top-level `message`/`done`/`images`).
- **`STOP_CAPTURE` ignored during CF wait (`background.js:574-621, 784-808`):** `EXT_EXTRACT_URL` falls straight through into `runQueue()` after stop; `waitPastCloudflare` misses DOM Turnstile/hCaptcha iframes.
- **`EXT_FETCH_CHAPTERS` races & pagination (`background.js:823-1165`):** add concurrency lock + cancellation message; use post-redirect `tabInfo.url` instead of `targetUrl`; stop forcing `hasPagination = true` on 1-page `comix.li` series; break immediately when `pageAdded === 0` (fixes 7s stall per dead page); add CF detection during pages `2..30`; restore CJK/KR chapter regexes on paginated pages; send `pages_scanned` to cache endpoint; replace 5-minute MV3 `sendResponse` channel with push tab messages (`EXT_FETCH_CHAPTERS_DONE`).
- **Channel leaks, DNR scope & version handshake:** scope `REFERER_RULE_ID = 9001` (`background.js:69-104`) with `tabIds` (stops leaking headers to unrelated tabs and localhost POSTs); add timeout to `sendToLocalServer` (`L144`); fix first `onMessage` listener returning `true` unconditionally (`content.js:444-535`); clean up `setInterval` (`content.js:619-626`) and `wsManualCrop` storage; fix stale `dataset.webtoonsnapInstalled` check after extension reload (`useExtensionVersion.ts:28-53`); fix `SeriesChaptersModal.tsx:188-196` marking every `ok: false` as `cloudflare_blocked: true`; update `popup.html:6, 13, 116` drift.

#### `FIX-17` — Fix `start_studio.bat` `-np 2` Slot Throttling, Stale-Model Check & Orphaned Processes (`P0` · `S`)
- **Locations:** `start_studio.bat:2, 27, 57-74, 88-97`
- **Root Cause & Evidence:**
  - Hardcodes `-np 2` (`L62`), contradicting `core/settings.py` (`turbo: 6`, `quality: 3`) and throttling Turbo parallelism in `streaming.py:115-116`.
  - Probes only `/health` on port 8080 (`L57-67`), never checking `/props` `model_path` — so re-running `start_studio.bat quality` while `1.8B` is running silently keeps the wrong model.
  - Missing `where llama-server` check; blind `timeout /t 2` races cold-start imports; `taskkill /F /PID` lacks `/T` (leaves `--dev` reloader parent alive); `pause >nul` exit leaves both `python.exe` and `llama-server.exe` orphaned; `enabledelayedexpansion` (`L2`) strips `!` from paths/args.
- **Fix:** Align `-np`/`-c` with `core/settings.py` / `FEAT-03` hardware-tuned profiles, compare live `/props` model before skipping launch, add `where llama-server`, use `taskkill /F /T /PID`, poll `/health` before opening browser, and disable delayed expansion until strictly needed.

#### `FIX-18` — Repo & Test Hygiene (`P2` · `S`)
- Add `pytest.ini` (or `pyproject.toml`) setting `asyncio_default_fixture_loop_scope = function` to silence `PytestDeprecationWarning`.
- Add `.pytest_cache/` and `glossaries/private/` to `.gitignore`; add `models_ov/*` to `scraper_bridge.py:165` `reload_excludes`.
- Remove unused imports (`get_folder_lock` in `routers/captures.py:39`, `PURGE_AFTER_SECONDS` in `typeset_stage.py:17`).

---

## Part 2: High-Impact New Features (`FEAT-01` – `FEAT-08` — v3.1 / v3.2)

### `FEAT-01` — Vite Code-Splitting (`React.lazy`) & Vendor Chunking (`P1` · `S`)
- **Goal:** Cut initial JS entry chunk from **549.5 kB** to **< 250 kB** (and total `dist/` from **5.93 MB** to **< 700 kB** after `FIX-10`).
- **Design:**
  - Keep `LibrarySpace` eager in `frontend/src/App.tsx:31` for instant landing paint on `/library`.
  - Lazy-load named exports via `React.lazy(() => import(...).then(m => ({ default: m.X })))` in `App.tsx:32-38, 652-737, 935`: `BrowseSpace`, `JobsSpace`, `StudioSpace`, `GlossariesSpace`, `DatasetSpace`, `SettingsSpace`, and `CommandPalette`.
  - Wrap route switch inside `<Suspense fallback={...}>` within `SpaceErrorBoundary`.
  - Add `manualChunks` in `frontend/vite.config.ts` isolating `react`/`react-dom` and `lucide-react`.

### `FEAT-02` — Re-translate Flagged Only (`needs_review`) (`P0` · `M`)
- **Goal:** Re-translate and re-typeset strictly flagged (`needs_review: true`) bubbles without touching clean bubbles or `edited_by: "user"` edits.
- **Critical Pitfall Found:** `PUT /api/captures/{folder}/bubbles` (`routers/captures.py:452-454`) currently stamps `edited_by = "user"` whenever `"needs_review"` changes! That would cause manually flagged bubbles to be skipped. **Fix:** only stamp `edited_by = "user"` when `text`, `translation`, `skip`, or `is_sfx` changes.
- **Backend Design:**
  - Add `flagged_only: bool = False` and `bypass_tm_cache: bool = False` to `TranslateRequest` and `PipelineJobRequest` (`core/models.py:139-225`).
  - In `core/pipeline/translate_stage.py`, when `flagged_only=True`: load `translated_bubbles.json` as base, queue only bubbles where `needs_review == True`, `edited_by != "user"`, and not `skip`, bypass TM cache lookup, and return the list of modified `page_indices`.
  - Extend `run_typeset_sync` (`core/pipeline/typeset_stage.py`) to accept `page_indices: Optional[List[int]]` so only touched pages are re-rendered before packing the vault once.
- **Frontend Hooks:**
  - Forward `flagged_only` in `types/scanflow.ts:164-177`, `services/pipeline.ts:53-57`, `PipelineBar.tsx:38-44`, and `StudioSpace.tsx:287-302`.
  - Add `Re-translate Flagged ({totalNeedsReview})` button in `PipelineBar.tsx:313-329` and `BubbleEditorView.tsx:379-404`.

### `FEAT-03` — Live LLM Profile Switcher (`1.8B Turbo` ↔ `1.8B Q8` ↔ `7B Quality`) (`P0` · `M`)
- **Goal:** Safely stop/restart `llama-server` on port `8080` directly from Settings without closing `start_studio.bat`.
- **Hardware-Tuned Profiles (2-core/4-thread CPU + Intel Vulkan iGPU):**

| Profile ID | GGUF Model | Size | Recommended Flags | Rationale |
|---|---|---|---|---|
| `turbo` | `Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf` | 1.08 GB | `-ngl 99 -t 2 -fa on -ctk q8_0 -ctv q8_0 -np 4 -c 6144 -b 256 -ub 256 -cb --port 8080` | 4×1536 ctx — doubles current `-np 2` without 6-slot CPU/iGPU thrashing |
| `q8` | `Hy-MT3-1.8B-MangaAR-Q8_0.gguf` | 1.82 GB | `-ngl 99 -t 2 -fa on -ctk q8_0 -ctv q8_0 -np 3 -c 4608 -b 256 -ub 256 -cb --port 8080` | Higher precision 1.8B; aligns `start_studio.bat` `q8` with `core/settings.py` |
| `quality` | `Hy-MT3-7B-MangaAR-Q4_K_M.gguf` | 4.41 GB | `-ngl 99 -t 2 -fa on -ctk q8_0 -ctv q8_0 -np 2 -c 3072 -b 256 -ub 256 -cb --port 8080` | Safe shared-iGPU VRAM budget; best translation fidelity |

- **Backend Design:**
  - Create `core/llama_manager.py` using already-installed `psutil` (`requirements.txt:13`): locate port 8080 listener (`psutil.net_connections` / tracked `Popen`), graceful `terminate()` → 3s wait → `kill()`, spawn detached (`CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS`), and poll `/health` + `/props` up to 45s.
  - Endpoints in `routers/settings.py`: `POST /api/settings/llm/switch` (refuse with HTTP `409` if `translate_lock.locked()`) and `POST /api/settings/llm/stop`.
  - Expand `Literal["turbo", "quality", "q8"]` and `detect_profile_from_model_path()` in `core/settings.py`.
- **Frontend Hooks:**
  - Upgrade `SettingsSpace.tsx:134-164, 303-399` with one-click live apply + status progression (`Arrêt… → Chargement GGUF… → En ligne`).
  - Pass `onHealthChanged={() => void refreshHealth()}` from `App.tsx:731-737` so the navbar badge updates immediately.
  - Remove hardcoded `workers: 4` in `StudioSpace.tsx:299` and `RemoteChapters.tsx:149`.

### `FEAT-04` — Offline Reader Export (`.cbz` / `.pdf`, Mihon / Tachiyomi Compatible) (`P1` · `M`)
- **Goal:** Export single chapters or full series for phone/tablet offline reading without RAM spikes.
- **Backend Design:**
  - Add context-managed `vault.open_chapter_vault(chapter_dir)` (`vault.py`) so exporting reads the ZIP directory once per chapter instead of once per page.
  - Add streaming endpoints in `routers/captures.py`:
    - `GET /api/captures/{folder}/export?format=cbz|pdf&mode=translated|raw`
    - `GET /api/series/export?folders=...&series=...&format=cbz|pdf|zip&mode=translated|raw&order=asc|desc`
  - Replace `io.BytesIO()` with `tempfile.SpooledTemporaryFile(max_size=32*1024*1024)` + cleanup `BackgroundTask` to eliminate OOM risk.
  - Include `ComicInfo.xml` (`Title`, `Series`, `Number`, `LanguageISO=ar`, `PageCount`) in `.cbz`, default to ascending reading order (`Ch 1 → Ch N`), exclude `cover.*` from raw pages (optionally embed as `000_cover.*`), handle `local_images_purged` chapters explicitly (on-demand Drive restore or skip warning header).
  - Generate `.pdf` via already-installed Pillow (`Image.save(..., "PDF", save_all=True)`), streaming pages incrementally to stay memory-light.
- **Frontend Hooks:** Centralize URL builders in `services/captures.ts`; add Export dropdowns in `SeriesDetail.tsx:292-304, 346-402, 491-559` and fix misleading `.cbz`→`.zip` label in `PipelineBar.tsx:114-152, 467-504`.

### `FEAT-05` — One-Click Backup & TM Cache Manager (`P1` · `M`)
- **Goal:** Protect irreplaceable keys/glossaries/settings and allow searching/deleting bad entries in `data/cache/tm_cache.json`.
- **Backend Design:**
  - **Backup (`routers/settings.py`):**
    - `GET /api/settings/backup/export` streams `scanflow_backup_YYYYMMDD_HHMM.zip` containing `data/.vault_key`, `data/settings.json`, `glossary.json`, `glossaries/` (public + private), `data/catalog_tags.json`, `data/discover_sources.json`, `data/chapters_index.json`, and `manifest.json` (SHA-256 checksums). Never includes heavy `captures/` or `models/`.
    - Optional `POST /api/settings/backup/verify` (dry-run) and `POST /api/settings/backup/restore` (creates `.bak` snapshot first, validates SHA-256, writes atomically).
  - **TM Cache Manager (`routers/settings.py` + `translator.py`):**
    - Store rich entries (or lightweight sidecar index) `{src, ar, lang, model, updated_at}` with full backward compatibility for legacy `key -> ar` string entries from `tm_cache.json`.
    - Endpoints: `GET /api/settings/tm-cache?q=&model=&limit=50&offset=0`, `DELETE /api/settings/tm-cache/{key}`, `POST /api/settings/tm-cache/purge` (by model tag, legacy untagged entries, or clear all).
- **Frontend Hooks:** Insert **Section 4 (Sauvegarde)** and **Section 5 (Cache Mémoire de Traduction)** in `SettingsSpace.tsx:548` with helpers in `services/settings.ts` and types in `types/scanflow.ts`.

### `FEAT-06` — *(Codebase-Discovered)* Cached Thumbnail Endpoint & HTTP `ETag`/`304` on `/captures/` (`P1` · `S`)
- **Why:** `SeriesGrid`, `ContinueShelf`, and `GridView` currently decode full 1–3 MB stitched manhwa strips for 160px cards, and `serve_capture_file` (`routers/captures.py:508-515`) has zero caching headers — re-decrypting from `chapter_vault.sflow` on every revisit.
- **Design:**
  - Add `GET /captures/{folder}/thumb?w=360` generating cached WebP thumbnails in `data/cache/thumbs/`.
  - Add `ETag` (from `(mtime_ns, size)`) + `Cache-Control: private, max-age=60, must-revalidate` + `304 Not Modified` handling to `serve_capture_file`.

### `FEAT-07` — *(Codebase-Discovered)* Storage Inspector & Safe One-Click Disk Reclaim (`~2.0+ GB` Immediate Win) (`P1` · `S`)
- **Why:** Our audit uncovered **~1.9 GB** of duplicate raw slices inside `chapter_vault.sflow`, **103.4 MB** of dead Intel GPU `.cl_cache` files in `models_ov/ov_cache/`, and **984 KB** of stale `completed_pages` in `jobs_state.json`.
- **Design:** Expand `SettingsSpace` Section 2 with full disk breakdown (`captures/` duplicate raw, `models_ov/ov_cache/`, `auto_dataset/`, `training_dataset/`, `jobs_state.json`) plus two dry-run + execute actions:
  - **Compacter les vaults** — strips redundant root raw slices when `prepared/` + verified `ocr_bubbles.json` exist.
  - **Nettoyer cache GPU OpenVINO mort** — removes unused `.cl_cache` files safely.

### `FEAT-08` — *(Codebase-Discovered)* Series-Wide Flagged Review Queue & Edits → Dataset Sync (`P2` · `M`)
- **Why:** After `FIX-04` fixes vault reading in `dataset_manager.py`, everyday proofreading in `BubbleEditorView` can directly fuel fine-tuning for future `Hy-MT3` models.
- **Design:**
  - Add `GET /api/series/flagged?folders=...` returning per-chapter `needs_review` counts so `SeriesDetail` displays QA badges and jumps straight into `BubbleEditorView` (`flaggedOnly=true`).
  - Add opt-in **"Sync manual edits to Dataset"** action exporting `edited_by == "user"` `(src, ar)` pairs into `data/training_dataset/translation/pairs.jsonl`.

---

## Part 3: Phased Execution Plan (Prompt-Ready Batches)

| Batch | Priority | Effort | Included Items | Key Verification |
|---|---|---|---|---|
| **Batch A** | `P0` | `S` | `FIX-01`, `FIX-02`, `FIX-03`, `FIX-06` | `pytest` (vault, translator, typesetter, captures) |
| **Batch B** | `P0` | `M` | `FIX-05`, `FIX-07`, `FIX-08`, `FIX-09`, `FIX-18` | `pytest` + check `jobs_state.json` size & no warnings |
| **Batch C** | `P0` | `M` | `FIX-10`, `FIX-11`, `FIX-12`, `FEAT-01` | `tsc --noEmit`, `npm test`, `npm run build` (`< 250 kB` main chunk, 0 warnings) |
| **Batch D** | `P0` | `M` | `FIX-17`, `FEAT-03` | Live switch `1.8B ↔ 7B` in Settings UI + `start_studio.bat` test |
| **Batch E** | `P0` | `M` | `FEAT-02` | `pytest` + manual flagged-only re-translate preserving `edited_by: "user"` |
| **Batch F** | `P0/P1` | `M` | `FIX-15`, `FIX-16` | `pytest` site parsers + live `sites/health` + `webtoon-snap` manual check |
| **Batch G** | `P1` | `M` | `FEAT-04`, `FEAT-05`, `FEAT-06`, `FEAT-07` | `.cbz`/`.pdf` open test, backup ZIP check, TM search/delete, disk reclaim |
| **Batch H** | `P1/P2` | `M` | `FIX-04`, `FIX-13`, `FIX-14`, `FEAT-08` | `pytest` dataset vault tests, mobile viewport check, `tsc` + `npm test` |

### Batch Details & Files Touched

#### Batch A — Core Data & Cache Integrity (`P0` · `S` · `FIX-01`, `FIX-02`, `FIX-03`, `FIX-06`)
- **Files:** `translator.py`, `core/pipeline/streaming.py`, `core/pipeline/translate_stage.py`, `core/pipeline/ocr_stage.py`, `core/pipeline/typeset_stage.py`, `vault.py`, `smart_stitcher.py`, `ocr_engine.py`, `typesetter.py`, `routers/captures.py`, `routers/catalog.py`, `gdrive_sync.py`.
- **Verification:** `.\ocr-env\Scripts\python.exe -m pytest -q` (add tests verifying `tm_cache` resolves to `data/cache/tm_cache.json` with model tag, `cover.*` excluded from stitcher, `bubble["skip"]` honored, `translation: None` safe, and `_has_locked_vault_data` checks all locked dirs).

#### Batch B — Pipeline Concurrency, Cancellation, Vault Compaction & Hygiene (`P0` · `M` · `FIX-05`, `FIX-07`, `FIX-08`, `FIX-09`, `FIX-18`)
- **Files:** `core/pipeline/ocr_stage.py`, `core/pipeline/translate_stage.py`, `core/pipeline/streaming.py`, `core/pipeline/progress.py`, `core/pipeline/typeset_stage.py`, `ocr_engine.py`, `smart_stitcher.py`, `routers/pipeline_jobs.py`, `routers/glossaries.py`, `routers/catalog.py`, `routers/captures.py`, `core/http_images.py`, `scraper_bridge.py`, `vault.py`, `.gitignore`, `pytest.ini` (new).
- **Verification:** `.\ocr-env\Scripts\python.exe -m pytest -q` (zero `pytest-asyncio` warnings, verify `jobs_state.json` prunes `completed_pages` on terminal jobs, `glossary_path` rejects traversal, cancel exits promptly, and `pack_chapter_vault` strips raw slices when `prepared/` + verified OCR exist).

#### Batch C — Frontend Critical Bugs, Hot-Path Perf & Code-Splitting (`P0` · `M` · `FIX-10`, `FIX-11`, `FIX-12`, `FEAT-01`)
- **Files:** `frontend/vite.config.ts`, `frontend/package.json`, remove `frontend/src/assets/images/*.jpg` & `frontend/bun.lock`, `frontend/src/App.tsx`, `frontend/src/hooks/{useJobs,useHealth,useCaptures}.ts`, `frontend/src/components/{CoverImage,BubbleEditorView,DiscoverSpace,BrowseSpace,DatasetSpace,GlossariesSpace,SplitCurtainViewer}.tsx`, `frontend/src/components/library/LibrarySpace.tsx`, `frontend/src/components/studio/{LectureView,StudioSpace,WebtoonView,GridView}.tsx`, `frontend/src/services/{glossary,pipeline}.ts`.
- **Verification:** Inside `frontend/`: `npx tsc --noEmit && npm test && npm run build`. Confirm 0 Vite `__dirname` warnings, main JS chunk `< 250 kB`, total `dist/` `< 700 kB`. Manual check: scroll `LectureView` to bottom (confirm single POST), open `SeriesDetail` synopsis + `Cover HD` recovery.

#### Batch D — Live LLM Profile Switcher & Launcher Hardening (`P0` · `M` · `FIX-17`, `FEAT-03`)
- **Files:** `core/llama_manager.py` (new), `core/settings.py`, `routers/settings.py`, `start_studio.bat`, `frontend/src/types/scanflow.ts`, `frontend/src/services/settings.ts`, `frontend/src/components/SettingsSpace.tsx`, `frontend/src/components/studio/StudioSpace.tsx`, `frontend/src/components/library/RemoteChapters.tsx`, `frontend/src/App.tsx`.
- **Verification:** `.\ocr-env\Scripts\python.exe -m pytest -q`, `npm run build` in `frontend/`. Manual test: launch `start_studio.bat`, switch `turbo` ↔ `quality` inside Settings while keeping backend alive, confirm HTTP `409` while translating, confirm navbar badge updates live.

#### Batch E — Re-translate Flagged Only (`P0` · `M` · `FEAT-02`)
- **Files:** `core/models.py`, `core/pipeline/translate_stage.py`, `core/pipeline/typeset_stage.py`, `routers/captures.py`, `routers/pipeline_jobs.py`, `frontend/src/types/scanflow.ts`, `frontend/src/services/pipeline.ts`, `frontend/src/components/BubbleEditorView.tsx`, `frontend/src/components/studio/{PipelineBar,StudioSpace}.tsx`.
- **Verification:** `pytest` test proving toggling `needs_review` does NOT stamp `edited_by: "user"`, and `flagged_only=True` leaves clean + user-edited bubbles untouched while re-translating flagged ones with `bypass_tm_cache=True`. Manual check in `BubbleEditorView`.

#### Batch F — Scrapers & `webtoon-snap` Extension Reliability (`P0/P1` · `M` · `FIX-15`, `FIX-16`)
- **Files:** `sites/{__init__,mihumh,comix,webtoons,mangadex,utils,wp_generic,naver,health}.py`, `core/config.py`, `webtoon-snap/{background.js,content.js,popup.js,popup.html}`, `frontend/src/components/{DiscoverSpace,SeriesChaptersModal}.tsx`, `frontend/src/hooks/useExtensionVersion.ts`.
- **Verification:** `.\ocr-env\Scripts\python.exe -m pytest tests/test_sites_parsers.py tests/test_site03_site04.py -q`. Re-run site health audit and confirm `mihumh.com` extracts real chapter panels (not `cover.mihumh.top`), and `comix.li` falls through to Playwright. Reload `webtoon-snap` in Chrome and test `DiscoverSpace` extract + `SeriesChaptersModal` cancel/pagination.

#### Batch G — Offline Export (`.cbz`/`.pdf`), Thumbnails, Backup, TM Cache & Disk Reclaim (`P1` · `M` · `FEAT-04`, `FEAT-05`, `FEAT-06`, `FEAT-07`)
- **Files:** `vault.py`, `translator.py`, `core/settings.py`, `routers/{captures,settings}.py`, `frontend/src/types/scanflow.ts`, `frontend/src/services/{captures,settings}.ts`, `frontend/src/components/SettingsSpace.tsx`, `frontend/src/components/library/{SeriesDetail,SeriesGrid,ContinueShelf}.tsx`, `frontend/src/components/studio/{PipelineBar,GridView}.tsx`.
- **Verification:** `pytest` round-trip tests for `.cbz` (`ComicInfo.xml` valid), `.pdf` (non-empty), backup ZIP (manifest SHA-256 valid, no captures/models), TM search/delete, `ETag`/`304`, and thumbnail generation. Manual check: open exported `.cbz` and `.pdf`, run dry-run disk reclaim preview in Settings.

#### Batch H — Dataset Vault Fix, Error Feedback, Responsive Polish & Review Queue (`P1/P2` · `M` · `FIX-04`, `FIX-13`, `FIX-14`, `FEAT-08`)
- **Files:** `dataset_manager.py`, `routers/dataset.py`, `frontend/src/components/{DatasetSpace,AutoCollectorTab,BubbleEditorView,CommandPalette,GlossariesSpace,JobsSpace,BrowseSpace,SettingsSpace}.tsx`, `frontend/src/components/library/{LibrarySpace,SeriesDetail,RemoteChapters,ContinueShelf}.tsx`, `frontend/src/components/studio/{PipelineBar,StudioSpace,WebtoonView,LectureView,GridView}.tsx`.
- **Verification:** `.\ocr-env\Scripts\python.exe -m pytest -q` (add vault-packed dataset collection test), `cd frontend && npx tsc --noEmit && npm test && npm run build`. Manual check at 390px mobile width and Command Palette keyboard navigation.
