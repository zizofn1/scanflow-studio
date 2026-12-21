"""Focused offline unit tests for OCR acceleration, parity guards, fallback, and thread safety.

Never mutates `data/` or `models_ov/`; redirects OpenVINO cache to `tmp_path` whenever
a live engine is instantiated.
"""

from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import openvino as ov
import pytest

import ocr_engine
import routers.dataset as dataset_router
import smart_stitcher as ss
from core.models import AutoCollectChapterRequest
from core.pipeline import ocr_stage
from core.pipeline.repair_merge import make_engine_crop_ocr_fn


# ---------------------------------------------------------------------------
# 1. Blank & smooth-gradient slice pre-filter tests
# ---------------------------------------------------------------------------


def test_blank_and_gradient_slice_prefilter():
    fn = ocr_engine.WebtoonOCREngine._is_flat_blank_slice

    # Pure white, black, gray, tiny strip
    assert fn(np.full((400, 720, 3), 255, dtype=np.uint8)) is True
    assert fn(np.zeros((400, 720, 3), dtype=np.uint8)) is True
    assert fn(np.full((400, 720, 3), 128, dtype=np.uint8)) is True
    assert fn(np.full((10, 720, 3), 200, dtype=np.uint8)) is True

    # Smooth vertical & horizontal gradients (no text strokes)
    v_grad = np.tile(np.linspace(0, 255, 600, dtype=np.uint8)[:, None, None], (1, 720, 3))
    h_grad = np.tile(np.linspace(20, 240, 720, dtype=np.uint8)[None, :, None], (600, 1, 3))
    t0 = time.perf_counter()
    assert fn(v_grad) is True
    assert fn(h_grad) is True
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 25.0

    # Synthetic speech bubble with small text / punctuation MUST NEVER be skipped
    for txt in ("HELLO!", "?", "...", "NO"):
        canvas = np.full((600, 720, 3), 245, dtype=np.uint8)
        cv2.putText(canvas, txt, (280, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (15, 15, 15), 2)
        assert fn(canvas) is False, f"Pre-filter must not skip text {txt!r}"


# ---------------------------------------------------------------------------
# 2. Hardware auto-sizing, LLM coexistence, env overrides & 2-core fallback
# ---------------------------------------------------------------------------


def test_runtime_plan_two_core_fallback(monkeypatch):
    monkeypatch.delenv("SCANFLOW_OCR_DEVICE", raising=False)
    monkeypatch.delenv("SCANFLOW_OCR_WORKERS", raising=False)
    monkeypatch.delenv("SCANFLOW_OCR_THREADS", raising=False)

    monkeypatch.setattr(ocr_engine, "_get_physical_and_logical_cores", lambda: (2, 2))
    plan = ocr_engine.resolve_ocr_runtime_plan(total_images=20, llm_active=False, available_devices=["CPU", "GPU", "NPU"])
    assert plan["fallback_low_core"] is True
    assert plan["mode"] == "CPU"
    assert plan["det_device"] == "CPU"
    assert plan["rec_device"] == "CPU"
    assert plan["workers"] == 1
    assert plan["num_streams"] == 1
    assert plan["num_threads"] == 2

    monkeypatch.setattr(ocr_engine, "_get_physical_and_logical_cores", lambda: (1, 2))
    plan2 = ocr_engine.resolve_ocr_runtime_plan(total_images=10, llm_active=True, available_devices=["CPU"])
    assert plan2["fallback_low_core"] is True
    assert plan2["workers"] == 1
    assert plan2["num_streams"] == 1


def test_runtime_plan_meteor_lake_standalone_vs_llm_and_overrides(monkeypatch):
    monkeypatch.delenv("SCANFLOW_OCR_DEVICE", raising=False)
    monkeypatch.delenv("SCANFLOW_OCR_WORKERS", raising=False)
    monkeypatch.delenv("SCANFLOW_OCR_THREADS", raising=False)
    monkeypatch.setattr(ocr_engine, "_get_physical_and_logical_cores", lambda: (12, 14))
    monkeypatch.setattr(ocr_engine, "_is_llama_port_listening", lambda timeout=0.04: False)

    # Standalone with NPU
    p_std = ocr_engine.resolve_ocr_runtime_plan(total_images=30, llm_active=False, available_devices=["CPU", "GPU", "NPU"])
    assert p_std["fallback_low_core"] is False
    assert p_std["mode"] == "HYBRID_NPU"
    assert p_std["det_device"] == "NPU"
    assert p_std["rec_device"] == "CPU"
    assert p_std["workers"] == 4
    assert p_std["num_streams"] == 4
    assert p_std["num_threads"] == 12

    # total_images == 0 must not clamp workers down to 1
    p_zero = ocr_engine.resolve_ocr_runtime_plan(total_images=0, llm_active=False, available_devices=["CPU", "GPU", "NPU"])
    assert p_zero["workers"] == 4
    assert p_zero["num_streams"] == 4

    # Active LLM translation: keeps NPU, reserves CPU threads, blocks GPU overrides
    p_llm = ocr_engine.resolve_ocr_runtime_plan(total_images=30, llm_active=True, available_devices=["CPU", "GPU", "NPU"])
    assert p_llm["det_device"] == "NPU"
    assert p_llm["rec_device"] == "CPU"
    assert p_llm["num_threads"] == 8
    assert p_llm["llm_active"] is True

    for gpu_mode in ("GPU", "HYBRID_GPU"):
        monkeypatch.setenv("SCANFLOW_OCR_DEVICE", gpu_mode)
        p_blk = ocr_engine.resolve_ocr_runtime_plan(total_images=20, llm_active=True, available_devices=["CPU", "GPU", "NPU"])
        assert p_blk["det_device"] != "GPU"
        assert p_blk["rec_device"] != "GPU"

    # Parked idle llama-server blocks GPU but does NOT throttle CPU threads
    monkeypatch.setattr(ocr_engine, "_is_llama_port_listening", lambda timeout=0.04: True)
    monkeypatch.setenv("SCANFLOW_OCR_DEVICE", "HYBRID_GPU")
    p_parked = ocr_engine.resolve_ocr_runtime_plan(total_images=20, llm_active=False, available_devices=["CPU", "GPU", "NPU"])
    assert p_parked["det_device"] == "NPU"
    assert p_parked["num_threads"] == 12

    # Explicit CPU + worker + thread overrides
    monkeypatch.setenv("SCANFLOW_OCR_DEVICE", "CPU")
    monkeypatch.setenv("SCANFLOW_OCR_WORKERS", "3")
    monkeypatch.setenv("SCANFLOW_OCR_THREADS", "6")
    p_ovr = ocr_engine.resolve_ocr_runtime_plan(total_images=20, llm_active=False, available_devices=["CPU", "GPU", "NPU"])
    assert p_ovr["mode"] == "CPU"
    assert p_ovr["det_device"] == "CPU"
    assert p_ovr["workers"] == 3
    assert p_ovr["num_streams"] == 3
    assert p_ovr["num_threads"] == 6

    # Unknown device falls back gracefully to AUTO
    monkeypatch.setenv("SCANFLOW_OCR_DEVICE", "QUANTUM_TPU_99")
    monkeypatch.delenv("SCANFLOW_OCR_WORKERS", raising=False)
    monkeypatch.delenv("SCANFLOW_OCR_THREADS", raising=False)
    p_unk = ocr_engine.resolve_ocr_runtime_plan(total_images=20, llm_active=False, available_devices=["CPU"])
    assert p_unk["mode"] == "CPU"
    assert p_unk["det_device"] == "CPU"


# ---------------------------------------------------------------------------
# 3. Geometry, letterbox padding, _sorted_boxes ndarray, and fast argmax
# ---------------------------------------------------------------------------


def test_geometry_letterbox_sorted_boxes_and_fast_argmax():
    # Width-governed scaling prevents short wide strip blow-up (200x960 -> height stays small, NOT 736)
    rh, rw = ocr_engine._compute_det_dims_width_governed(200, 960, limit_side_len=736, max_h=2240)
    assert rw == 736
    assert rh <= 256
    assert rh % 32 == 0 and rw % 32 == 0

    # Static letterbox tensor exact shape, dtype, and normalization math
    sample = np.full((600, 690, 3), 64, dtype=np.uint8)
    sample[100:200, 100:300] = (200, 100, 50)
    blob, nh, nw, bh = ocr_engine.make_static_letterbox_det_blob(
        sample, target_w=736, buckets_h=(1024, 1600, 2240), limit_side_len=736
    )
    assert blob.shape == (1, 3, bh, 736)
    assert blob.dtype == np.float32
    assert bh == 1024
    # Expected value for bottom padding (white 255 -> (255 - 127.5) / 127.5 == 1.0)
    assert np.allclose(blob[0, :, nh:, :], 1.0, atol=1e-5)
    # Expected value for constant region 64 -> (64 - 127.5) / 127.5
    exp_bg = (64.0 - 127.5) / 127.5
    assert np.allclose(blob[0, :, 10, 10], exp_bg, atol=1e-4)

    # _sorted_boxes MUST return 3D float32 ndarray for RapidOCR map_boxes_to_original compatibility
    unsorted = np.array([
        [[200, 50], [260, 50], [260, 80], [200, 80]],
        [[20, 52], [90, 52], [90, 82], [20, 82]],
        [[10, 10], [80, 10], [80, 40], [10, 40]],
    ], dtype=np.float32)
    sb = ocr_engine._sorted_boxes(unsorted)
    assert isinstance(sb, np.ndarray)
    assert sb.shape == (3, 4, 2)
    assert sb.dtype == np.float32
    assert sb[0, 0, 1] == 10.0
    assert sb[1, 0, 0] == 20.0
    assert sb[2, 0, 0] == 200.0

    # Empty array case
    sb_empty = ocr_engine._sorted_boxes(np.empty((0, 4, 2), dtype=np.float32))
    assert isinstance(sb_empty, np.ndarray) and sb_empty.shape == (0, 4, 2)

    # _fast_argmax_scores parity vs naive argmax + max
    rng = np.random.default_rng(123)
    logits = rng.standard_normal((6, 40, 128), dtype=np.float32)
    idx_f, sc_f = ocr_engine._fast_argmax_scores(logits)
    assert np.array_equal(idx_f, logits.argmax(axis=-1))
    assert np.allclose(sc_f, logits.max(axis=-1), atol=1e-6)


# ---------------------------------------------------------------------------
# 4. Live engine compatibility, thread-safety & accelerator fallback
# ---------------------------------------------------------------------------


def _make_bubble_img(path: Path, text: str) -> Path:
    img = np.full((420, 640, 3), 255, dtype=np.uint8)
    cv2.ellipse(img, (320, 210), (240, 90), 0, 0, 360, (255, 255, 255), -1)
    cv2.ellipse(img, (320, 210), (240, 90), 0, 0, 360, (15, 15, 15), 3)
    cv2.putText(img, text, (140, 222), cv2.FONT_HERSHEY_SIMPLEX, 1.35, (10, 10, 10), 3, cv2.LINE_AA)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    buf.tofile(str(path))
    return path


def test_live_engine_parallel_compatibility_and_cpu_fallback(tmp_path, monkeypatch):
    tmp_cache = tmp_path / "ov_cache"
    tmp_cache.mkdir()
    holder = []

    def _tmp_core(_cd: str) -> ov.Core:
        if not holder:
            c = ov.Core()
            c.set_property({"CACHE_DIR": str(tmp_cache)})
            holder.append(c)
        return holder[0]

    ocr_engine.clear_openvino_caches()
    monkeypatch.setattr(ocr_engine, "_get_ov_core", _tmp_core)
    monkeypatch.setattr(ocr_engine, "_FAILED_ACCEL_DEVICES", set())

    try:
        texts = ["HELLO 101", "WORLD 202", "TEST 303", "SCAN 404"]
        paths = [_make_bubble_img(tmp_path / f"{i + 1:03d}.png", t) for i, t in enumerate(texts)]

        # Two CPU slots sharing 2-stream compiled model (fast, zero NPU cold compile in unit tests)
        engines = [
            ocr_engine.WebtoonOCREngine(
                ocr_engine.OCRConfig(
                    lang="ch", device="CPU", det_device="CPU", rec_device="CPU", num_threads=4, num_streams=2
                )
            )
            for _ in range(2)
        ]
        pages = ocr_stage.run_ocr_pages_parallel(paths, engines)
        assert len(pages) == 4
        assert [Path(p["image"]).name for p in pages] == ["001.png", "002.png", "003.png", "004.png"]
        joined = " | ".join(" ".join(b["text"] for b in p["bubbles"]) for p in pages)
        for token in ("101", "202", "303", "404"):
            assert token in joined, f"Missing expected token {token} in {joined!r}"

        # Direct eng.ocr(crop) via repair_merge helper & smart_stitcher text_det proxy
        sample_arr = ocr_engine.load_image_safe(str(paths[0]))
        crop_ocr = make_engine_crop_ocr_fn(engines[0])
        crop_bubbles = crop_ocr(sample_arr, min_score=0.30)
        assert len(crop_bubbles) >= 1

        det_fn = ss.make_rapidocr_text_det_fn(engines[0])
        boxes = det_fn(sample_arr)
        assert len(boxes) >= 1

        # Simulated broken static accelerator InferRequest must transparently fall back to CPU
        class _BrokenReq:
            def infer(self, _inputs):
                raise RuntimeError("simulated driver crash")

        engines[0].det_device = "NPU"
        engines[0]._static_det_reqs = {1024: _BrokenReq(), 1600: _BrokenReq(), 2240: _BrokenReq()}
        fb_boxes, _fb_scores = engines[0]._run_fast_det(sample_arr)
        assert engines[0].det_device == "CPU"
        assert "NPU" in ocr_engine._FAILED_ACCEL_DEVICES
        assert fb_boxes is not None and len(fb_boxes) >= 1
    finally:
        ocr_engine.clear_openvino_caches()


# ---------------------------------------------------------------------------
# 5. Auto-Collector single-encode WebP & parallel OCR tests
# ---------------------------------------------------------------------------


def test_auto_collector_skips_redundant_webp_reencode_when_stitched(tmp_path, monkeypatch):
    class _FakeEng:
        def process_image(self, path_str, debug_out_path=None, **_kwargs):
            return {
                "image": path_str,
                "num_bubbles": 1,
                "bubbles": [{"id": 1, "text": "HI", "bubble_box": [10, 10, 60, 40]}],
            }

    fake = _FakeEng()
    monkeypatch.setattr(dataset_router, "get_ocr_engine", lambda *a, **k: fake)
    monkeypatch.setattr(ocr_stage, "build_ocr_engine_pool", lambda *a, **k: [fake, fake])
    monkeypatch.setattr(ss, "make_rapidocr_text_det_fn", lambda _e: None)

    # Case A: auto_stitch=True -> dataset.py MUST reuse prepared/*.webp bytes without calling cv2.imencode
    work_a = tmp_path / "work_a"
    work_a.mkdir()
    _make_bubble_img(work_a / "001.png", "PAGE 1")
    _make_bubble_img(work_a / "002.png", "PAGE 2")
    zip_a = tmp_path / "out" / "ch01_stitched.zip"
    req_a = AutoCollectChapterRequest(
        title="Demo", series="Demo", chapter="1", lang="en", auto_stitch=True, webp_quality=80
    )

    real_imencode = cv2.imencode
    caller_modules = []

    def _spy_imencode(ext, img, params=None):
        import inspect

        caller_file = inspect.stack()[1].filename
        caller_modules.append(Path(caller_file).name)
        return real_imencode(ext, img, params or [])

    with mock.patch.object(cv2, "imencode", side_effect=_spy_imencode):
        res_a = dataset_router._auto_collect_ocr_and_compress(work_a, zip_a, req_a, "demo", "ch01")

    assert res_a["ok"] is True
    assert res_a["total_pages"] >= 1
    assert res_a["total_bubbles"] == res_a["total_pages"]
    assert "dataset.py" not in caller_modules, f"Redundant WebP encode in dataset.py: {caller_modules}"
    assert zip_a.exists()
    with zipfile.ZipFile(zip_a, "r") as zf:
        names = set(zf.namelist())
        assert "ocr_bubbles.json" in names
        assert "chapter_info.json" in names
        assert any(n.startswith("images/") and n.endswith(".webp") for n in names)
        meta = json.loads(zf.read("chapter_info.json").decode("utf-8"))
        assert meta["total_pages"] == res_a["total_pages"]

    # Case B: auto_stitch=False -> parallel WebP encode fallback produces valid ZIP
    work_b = tmp_path / "work_b"
    work_b.mkdir()
    _make_bubble_img(work_b / "001.png", "RAW 1")
    _make_bubble_img(work_b / "002.png", "RAW 2")
    zip_b = tmp_path / "out" / "ch02_raw.zip"
    req_b = AutoCollectChapterRequest(
        title="Demo", series="Demo", chapter="2", lang="en", auto_stitch=False, webp_quality=80
    )
    res_b = dataset_router._auto_collect_ocr_and_compress(work_b, zip_b, req_b, "demo", "ch02")
    assert res_b["ok"] is True
    assert res_b["total_pages"] == 2
    assert res_b["total_bubbles"] == 2
    with zipfile.ZipFile(zip_b, "r") as zf:
        assert sorted(n for n in zf.namelist() if n.startswith("images/")) == ["images/001.webp", "images/002.webp"]
