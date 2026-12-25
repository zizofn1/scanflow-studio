import copy
import gc
import math
import os
import json
import re
import socket
import sys
import threading
import time
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import cv2
import numpy as np
import openvino as ov
from rapidocr import RapidOCR, EngineType, LangRec, OCRVersion, ModelType
from rapidocr.ch_ppocr_det.utils import DBPostProcess
from rapidocr.utils.process_img import get_rotate_crop_image
from rapidocr.ch_ppocr_det.main import TextDetOutput

try:
    import psutil
except Exception:
    psutil = None  # type: ignore[assignment]

# Na9es noise dial logs dial RapidOCR
logging.getLogger("RapidOCR").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Shared OpenVINO Core & compiled model cache (bach ma n3awdouch compilation)
_OV_CORE: Optional[ov.Core] = None
_COMPILED_CACHE: Dict[Tuple[str, str, str, int, int, Tuple[int, ...]], ov.CompiledModel] = {}
_AVAILABLE_DEVICES_CACHE: Optional[List[str]] = None
_FAILED_ACCEL_DEVICES: set[str] = set()
_LLAMA_ONLINE_CACHE: Tuple[float, bool] = (0.0, False)
_OV_LOCK = threading.RLock()

DEFAULT_STATIC_DET_BUCKETS: Tuple[int, ...] = (1024, 1600, 2240)
DEFAULT_STATIC_DET_WIDTH = 736

VALID_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_NAT_SORT_RE = re.compile(r"(\d+)")


def _natural_sort_key(path: Path) -> tuple:
    """Sort key ordering numeric runs numerically (1, 2, ..., 10 instead of 1, 10, 2)."""
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in _NAT_SORT_RE.split(path.name)
        if part
    )


def _get_physical_and_logical_cores() -> Tuple[int, int]:
    logical = max(1, int(os.cpu_count() or 2))
    physical = None
    if psutil is not None:
        try:
            physical = psutil.cpu_count(logical=False)
        except Exception:
            physical = None
    if not physical or physical <= 0:
        physical = max(1, logical // 2)
    return int(physical), logical


def get_available_ov_devices(cache_dir: str = "models_ov/ov_cache") -> List[str]:
    """Return cached list of available OpenVINO devices (e.g. ['CPU', 'GPU', 'NPU'])."""
    global _AVAILABLE_DEVICES_CACHE
    with _OV_LOCK:
        if _AVAILABLE_DEVICES_CACHE is None:
            try:
                core = _get_ov_core(cache_dir)
                _AVAILABLE_DEVICES_CACHE = [str(d).upper() for d in core.available_devices]
            except Exception as exc:
                logger.warning("Failed to probe OpenVINO devices, defaulting to ['CPU']: %s", exc)
                _AVAILABLE_DEVICES_CACHE = ["CPU"]
        return list(_AVAILABLE_DEVICES_CACHE)


def _is_llama_port_listening(timeout: float = 0.04) -> bool:
    """Fast loopback probe against LLAMA_SERVER_URL port, cached for 2.0s."""
    global _LLAMA_ONLINE_CACHE
    now = time.monotonic()
    last_ts, last_val = _LLAMA_ONLINE_CACHE
    if now - last_ts < 2.0:
        return last_val
    url = os.environ.get("LLAMA_SERVER_URL", "http://127.0.0.1:8080")
    try:
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = int(parsed.port or 8080)
    except Exception:
        host, port = "127.0.0.1", 8080
    online = False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        online = sock.connect_ex((host, port)) == 0
    except OSError:
        online = False
    finally:
        try:
            sock.close()
        except OSError:
            pass
    _LLAMA_ONLINE_CACHE = (now, online)
    return online


def is_llm_actively_translating(llm_active: Optional[bool] = None) -> bool:
    """Return True only when an LLM translation job is actively running (not merely parked idle)."""
    if llm_active is not None:
        return bool(llm_active)
    prog_mod = sys.modules.get("core.pipeline.progress")
    if prog_mod is not None:
        tr_lock = getattr(prog_mod, "translate_lock", None)
        if tr_lock is not None and hasattr(tr_lock, "locked"):
            try:
                if tr_lock.locked():
                    return True
            except Exception:
                pass
    return False


def is_llama_active_or_online(llm_active: Optional[bool] = None) -> bool:
    """Detect whether llama-server is actively translating OR holding port 8080 Vulkan VRAM."""
    if is_llm_actively_translating(llm_active):
        return True
    return _is_llama_port_listening()


def _parse_int_env(name: str, default: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def resolve_ocr_runtime_plan(
    total_images: int = 1,
    *,
    llm_active: Optional[bool] = None,
    max_workers_cap: Optional[int] = None,
    available_devices: Optional[Sequence[str]] = None,
    cache_dir: str = "models_ov/ov_cache",
) -> Dict[str, Any]:
    """Select hardware-aware OCR device placement, worker count, streams, and CPU threads.

    Profiles (empirically verified on Intel Core Ultra 5 135U — 12c/14t, Xe iGPU, AI Boost NPU):
      - 2-core / low-core PCs: safe 1-worker CPU fallback (`num_streams=1`).
      - Standalone / Auto-Collector with NPU: Hybrid `NPU` static-bucket `det` + `CPU` 4-stream `rec`
        (3.34x speedup, 0 `.cl_cache`, 0% iGPU contention, 0.42s warm `.blob` reload).
      - Active `llama-server` streaming with NPU: Hybrid `NPU` `det` + capped CPU threads (`~58%` logical)
        so Vulkan LLM keeps full iGPU + CPU headroom.
      - CPU-only PCs (>2 cores): multi-stream OpenVINO `CPU` (`NUM_STREAMS == workers`).
    Env overrides:
      - `SCANFLOW_OCR_DEVICE`: AUTO | CPU | NPU | GPU | HYBRID_NPU | HYBRID_GPU
      - `SCANFLOW_OCR_WORKERS`: positive int (0 = auto)
      - `SCANFLOW_OCR_THREADS`: positive int (0 = auto)
    """
    physical, logical = _get_physical_and_logical_cores()
    devices = (
        [str(d).upper() for d in available_devices]
        if available_devices is not None
        else get_available_ov_devices(cache_dir)
    )
    active_devices = [d for d in devices if d not in _FAILED_ACCEL_DEVICES]
    has_npu = "NPU" in active_devices
    has_gpu = "GPU" in active_devices
    llm_translating = is_llm_actively_translating(llm_active)
    llm_gpu_reserved = llm_translating or _is_llama_port_listening()

    req_dev = os.environ.get("SCANFLOW_OCR_DEVICE", "AUTO").strip().upper() or "AUTO"
    env_workers = _parse_int_env("SCANFLOW_OCR_WORKERS", 0)
    env_threads = _parse_int_env("SCANFLOW_OCR_THREADS", 0)

    # Weak / 2-core PC safe fallback
    if physical <= 2 or logical <= 3:
        eff_threads = env_threads if env_threads > 0 else max(1, logical)
        return {
            "mode": "CPU",
            "det_device": "CPU",
            "rec_device": "CPU",
            "workers": 1,
            "num_streams": 1,
            "num_threads": eff_threads,
            "llm_active": llm_translating,
            "fallback_low_core": True,
        }

    # Resolve target mode (respecting env override & safe LLM iGPU avoidance)
    if req_dev == "AUTO":
        mode = "HYBRID_NPU" if has_npu else "CPU"
    elif req_dev in ("NPU", "HYBRID_NPU"):
        mode = "HYBRID_NPU" if has_npu else "CPU"
    elif req_dev == "HYBRID_GPU":
        if has_gpu and not llm_gpu_reserved:
            mode = "HYBRID_GPU"
        elif has_npu:
            mode = "HYBRID_NPU"
        else:
            mode = "CPU"
    elif req_dev == "GPU":
        if has_gpu and not llm_gpu_reserved:
            mode = "GPU"
        elif has_npu:
            mode = "HYBRID_NPU"
        else:
            mode = "CPU"
    elif req_dev == "CPU":
        mode = "CPU"
    else:
        logger.warning("Unknown SCANFLOW_OCR_DEVICE=%r; falling back to AUTO", req_dev)
        mode = "HYBRID_NPU" if has_npu else "CPU"

    if mode == "HYBRID_NPU":
        det_device, rec_device = "NPU", "CPU"
    elif mode == "HYBRID_GPU":
        det_device, rec_device = "GPU", "CPU"
    elif mode == "GPU":
        det_device, rec_device = "GPU", "GPU"
    else:
        det_device, rec_device = "CPU", "CPU"

    # Worker sizing (sweet spot from benchmarks: 4 workers matches NPU opt_reqs=4 & avoids P-core thrash)
    if mode == "HYBRID_NPU":
        auto_workers = 4 if physical >= 6 else max(2, min(4, physical // 2))
        if llm_translating:
            auto_workers = min(auto_workers, 4 if logical >= 12 else 2)
    elif mode in ("HYBRID_GPU", "GPU"):
        auto_workers = 2 if mode == "GPU" else min(4, max(2, physical // 3))
    else:
        if llm_translating:
            auto_workers = 2
        else:
            auto_workers = min(4, max(2, physical // 3))

    workers = env_workers if env_workers > 0 else auto_workers
    if max_workers_cap is not None and max_workers_cap > 0:
        workers = min(workers, int(max_workers_cap))
    if total_images > 0:
        workers = min(workers, int(total_images))
    workers = max(1, workers)

    # Thread sizing (reserve ~40% logical threads when LLM is actively translating; leave 2 UI threads standalone)
    if env_threads > 0:
        num_threads = env_threads
    elif llm_translating:
        num_threads = max(2, int(logical * 0.58))
    else:
        num_threads = max(2, min(12, logical - 2)) if logical >= 6 else max(2, logical)

    num_streams = workers if rec_device == "CPU" else 1
    return {
        "mode": mode,
        "det_device": det_device,
        "rec_device": rec_device,
        "workers": workers,
        "num_streams": num_streams,
        "num_threads": num_threads,
        "llm_active": llm_translating,
        "fallback_low_core": False,
    }


@dataclass
class OCRConfig:
    lang: str = "ch"                 # 'ch' (Chinese + English) oula 'korean' (Manhwa)
    device: str = "CPU"              # Legacy default device; overridden per-stage via det_device/rec_device
    precision: str = "f16"           # 'f16' oula 'f32'
    models_dir: str = "models_ov"
    slice_height: int = 2500         # Fits 2200px Smart-Stitched pages in 1 pass instead of 2
    overlap: int = 200               # Safe overlap for taller raw images (>2500px)
    min_score: float = 0.65
    v_group_ratio: float = 0.85      # Masafa 3amoudiya max bin 2 stor f nafs bubble
    max_height_ratio: float = 2.2    # Ma t-jem3ch ktaba kbira (SFX) m3a dialogue sghir
    num_threads: int = 0             # 0 = auto; set explicitly for LLM coexistence or multi-slot caps
    num_streams: int = 0             # 0 = auto (1); match concurrent CPU worker count when >1
    det_device: Optional[str] = None # None -> uses `device`; set 'NPU' for Hybrid NPU det + CPU rec
    rec_device: Optional[str] = None # None -> uses `device`
    det_limit_side_len: int = 736
    rec_batch_num: int = 6           # Benchmark winner: beats 12/16/24 on speed AND RAM
    static_det_buckets: Tuple[int, ...] = DEFAULT_STATIC_DET_BUCKETS
    static_det_width: int = DEFAULT_STATIC_DET_WIDTH


def clear_openvino_caches() -> int:
    """Clear compiled OpenVINO models and reset shared Core to free RAM."""
    global _OV_CORE, _AVAILABLE_DEVICES_CACHE
    with _OV_LOCK:
        cleared = len(_COMPILED_CACHE)
        _COMPILED_CACHE.clear()
        _OV_CORE = None
        _AVAILABLE_DEVICES_CACHE = None
    gc.collect()
    return cleared


def inspect_ov_cache(models_dir: str = "models_ov") -> Dict[str, Any]:
    """Read-only inspection of models_ov/ov_cache/ separating dead .cl_cache from active .blob files."""
    cache_dir = Path(models_dir) / "ov_cache"
    if not cache_dir.exists() or not cache_dir.is_dir():
        return {
            "total_bytes": 0,
            "total_files": 0,
            "dead_cl_cache_count": 0,
            "dead_cl_cache_bytes": 0,
            "blob_count": 0,
            "blob_bytes": 0,
            "cache_dir": str(cache_dir),
        }
    total_bytes = 0
    total_files = 0
    dead_count = 0
    dead_bytes = 0
    blob_count = 0
    blob_bytes = 0
    for p in cache_dir.rglob("*"):
        if not p.is_file():
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        total_files += 1
        total_bytes += sz
        suf = p.suffix.lower()
        if suf == ".cl_cache":
            dead_count += 1
            dead_bytes += sz
        elif suf == ".blob":
            blob_count += 1
            blob_bytes += sz
    return {
        "total_bytes": total_bytes,
        "total_files": total_files,
        "dead_cl_cache_count": dead_count,
        "dead_cl_cache_bytes": dead_bytes,
        "blob_count": blob_count,
        "blob_bytes": blob_bytes,
        "cache_dir": str(cache_dir),
    }


def prune_dead_ov_gpu_cache(models_dir: str = "models_ov", dry_run: bool = False) -> Dict[str, Any]:
    """Remove unused Intel GPU OpenCL kernel cache files (*.cl_cache) from ov_cache.

    Never touches *.xml, *.bin, or *.blob files.
    """
    cache_dir = Path(models_dir) / "ov_cache"
    if not cache_dir.exists():
        return {
            "ok": True,
            "dry_run": dry_run,
            "removed_files": 0,
            "freed_bytes": 0,
            "cache_dir": str(cache_dir),
        }
    removed = 0
    freed_bytes = 0
    for p in cache_dir.glob("*.cl_cache"):
        if not p.is_file():
            continue
        try:
            sz = p.stat().st_size
            if not dry_run:
                p.unlink()
            removed += 1
            freed_bytes += sz
        except OSError:
            continue
    return {
        "ok": True,
        "dry_run": dry_run,
        "removed_files": removed,
        "freed_bytes": freed_bytes,
        "cache_dir": str(cache_dir),
    }


def _get_ov_core(cache_dir: str) -> ov.Core:
    global _OV_CORE
    with _OV_LOCK:
        if _OV_CORE is None:
            os.makedirs(cache_dir, exist_ok=True)
            _OV_CORE = ov.Core()
            _OV_CORE.set_property({"CACHE_DIR": cache_dir})
        return _OV_CORE


def load_image_safe(image_path: str) -> np.ndarray:
    """Kay-9ra sowar 7ta b Unicode paths f Windows + kay-3alej PNG transparent (RGBA)."""
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Soura makaynach: {image_path}")

    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"Ma9dertch n-9ra soura (fichier corrompu?): {image_path}")

    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        # Composite RGBA 3la background byad bach l-ktaba l-k7la t-ban mzyan
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        white = np.full_like(bgr, 255.0)
        return (bgr * alpha + white * (1.0 - alpha)).astype(np.uint8)
    return img


def _ensure_ov_ir(onnx_filename: str, ov_models_dir: str) -> Optional[str]:
    """Kay-verifi wach *_fp16.xml kayn; ila la, kay-7ewlo automatiquement men RapidOCR."""
    os.makedirs(ov_models_dir, exist_ok=True)
    stem = Path(onnx_filename).stem
    xml_path = os.path.join(ov_models_dir, f"{stem}_fp16.xml")
    if os.path.exists(xml_path):
        return xml_path

    # Qelleb 3la .onnx dakhel rapidocr/models, models/ocr_bench, w models/
    import rapidocr
    rapid_models_dir = os.path.join(os.path.dirname(rapidocr.__file__), "models")
    onnx_candidates = [
        os.path.join(rapid_models_dir, onnx_filename),
        os.path.join("models", "ocr_bench", onnx_filename),
        os.path.join("models", onnx_filename),
    ]
    onnx_path = next((p for p in onnx_candidates if os.path.exists(p)), None)
    if not onnx_path:
        return None

    print(f"  [AUTO-CONVERT] {onnx_filename} -> {xml_path}")
    ov_model = ov.convert_model(onnx_path)
    ov.save_model(ov_model, xml_path, compress_to_fp16=True)
    return xml_path


def _compute_det_dims_width_governed(
    h: int,
    w: int,
    limit_side_len: int = 736,
    max_h: int = 2240,
) -> Tuple[int, int]:
    """Scale preserving aspect ratio governed by width (avoids short-strip vertical blow-up)."""
    scale = limit_side_len / float(max(1, w))
    if h * scale > max_h:
        scale = max_h / float(max(1, h))
    if scale > 1.25 and min(h, w) < limit_side_len:
        scale = min(scale, 1.25)
    rw = max(32, int(round((w * scale) / 32.0) * 32))
    rh = max(32, int(round((h * scale) / 32.0) * 32))
    return rh, rw


def _make_det_blob_fast(img_bgr: np.ndarray, rh: int, rw: int) -> np.ndarray:
    """Fast C++ resize + normalize to NCHW float32 tensor matching (x / 255 - 0.5) / 0.5."""
    if img_bgr.shape[0] != rh or img_bgr.shape[1] != rw:
        resized = cv2.resize(img_bgr, (rw, rh), interpolation=cv2.INTER_LINEAR)
    else:
        resized = img_bgr
    return cv2.dnn.blobFromImage(
        resized,
        scalefactor=1.0 / 127.5,
        size=(rw, rh),
        mean=(127.5, 127.5, 127.5),
        swapRB=False,
        crop=False,
    )


def make_static_letterbox_det_blob(
    img_bgr: np.ndarray,
    target_w: int = DEFAULT_STATIC_DET_WIDTH,
    buckets_h: Sequence[int] = DEFAULT_STATIC_DET_BUCKETS,
    limit_side_len: int = 736,
) -> Tuple[np.ndarray, int, int, int]:
    """Letterbox-pad image onto smallest static bucket >= scaled height (zero .cl_cache / NPU-safe)."""
    h, w = img_bgr.shape[:2]
    max_b = max(buckets_h)
    scale = min(limit_side_len / float(max(1, w)), max_b / float(max(1, h)))
    nw = max(32, min(target_w, int(round((w * scale) / 32.0) * 32)))
    nh = max(32, min(max_b, int(round((h * scale) / 32.0) * 32)))
    bucket_h = next((b for b in buckets_h if b >= nh), max_b)
    resized = cv2.resize(img_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    if nh < bucket_h or nw < target_w:
        canvas = np.full((bucket_h, target_w, 3), 255, dtype=np.uint8)
        canvas[:nh, :nw] = resized
    else:
        canvas = resized
    blob = cv2.dnn.blobFromImage(
        canvas,
        scalefactor=1.0 / 127.5,
        size=(target_w, bucket_h),
        mean=(127.5, 127.5, 127.5),
        swapRB=False,
        crop=False,
    )
    return blob, nh, nw, bucket_h


def _sorted_boxes(dt_boxes: np.ndarray) -> np.ndarray:
    num_boxes = dt_boxes.shape[0]
    if num_boxes == 0:
        return np.empty((0, 4, 2), dtype=np.float32)
    _sorted = sorted(dt_boxes, key=lambda x: (x[0][1], x[0][0]))
    _boxes = list(_sorted)
    for i in range(num_boxes - 1):
        for j in range(i, -1, -1):
            if abs(_boxes[j + 1][0][1] - _boxes[j][0][1]) < 10 and (_boxes[j + 1][0][0] < _boxes[j][0][0]):
                _boxes[j], _boxes[j + 1] = _boxes[j + 1], _boxes[j]
            else:
                break
    return np.asarray(_boxes, dtype=np.float32)


def _fast_argmax_scores(preds: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Single-pass argmax + gather scores (avoids scanning full (B, T, V) logits twice)."""
    idx = preds.argmax(axis=-1)
    scores = np.take_along_axis(preds, idx[..., None], axis=-1)[..., 0]
    return idx, scores


def _get_or_compile_ov_model(
    xml_path: str,
    cache_dir: str,
    device: str,
    precision: str,
    num_threads: int = 0,
    num_streams: int = 0,
    static_shape: Optional[Sequence[int]] = None,
) -> Tuple[ov.Model, ov.CompiledModel]:
    dev = (device or "CPU").upper()
    threads = num_threads if num_threads > 0 else max(2, int((os.cpu_count() or 8) * 0.6))
    streams = max(1, int(num_streams)) if num_streams > 0 else 1
    shape_key: Tuple[int, ...] = tuple(int(d) for d in static_shape) if static_shape else ()
    abs_xml = os.path.abspath(xml_path)
    cache_key = (
        abs_xml,
        dev,
        precision,
        threads if dev == "CPU" else 0,
        streams if dev == "CPU" else 0,
        shape_key,
    )
    with _OV_LOCK:
        core = _get_ov_core(cache_dir)
        model = core.read_model(abs_xml)
        if shape_key:
            model.reshape(list(shape_key))
        if cache_key not in _COMPILED_CACHE:
            if dev == "CPU":
                ov_cfg: Dict[str, Any] = {
                    "INFERENCE_PRECISION_HINT": precision,
                    "INFERENCE_NUM_THREADS": threads,
                }
                if streams > 1:
                    ov_cfg["NUM_STREAMS"] = streams
                else:
                    ov_cfg["PERFORMANCE_HINT"] = "LATENCY"
                    ov_cfg["NUM_STREAMS"] = 1
            elif dev == "NPU":
                # THROUGHPUT on NPU gives opt_reqs=4 with 0.42s warm .blob reload and 0 .cl_cache
                ov_cfg = {"PERFORMANCE_HINT": "THROUGHPUT"}
            elif dev == "GPU":
                # LATENCY + static shapes prevents GPU .cl_cache spam and 20s+ compile stalls
                ov_cfg = {
                    "PERFORMANCE_HINT": "LATENCY",
                    "INFERENCE_PRECISION_HINT": "f16",
                }
            else:
                ov_cfg = {"INFERENCE_PRECISION_HINT": precision}
            _COMPILED_CACHE[cache_key] = core.compile_model(model, dev, ov_cfg)
        return model, _COMPILED_CACHE[cache_key]


def patch_session_openvino(
    orig_session,
    xml_path: str,
    cache_dir: str,
    device: str,
    precision: str,
    num_threads: int = 0,
    num_streams: int = 0,
):
    """Kay-beddel model OpenVINO dakhel RapidOCR session m3a cache m-partaji."""
    with _OV_LOCK:
        model, compiled = _get_or_compile_ov_model(
            xml_path, cache_dir, device, precision, num_threads, num_streams
        )
        if hasattr(orig_session, "model"):
            setattr(orig_session, "model", model)
        for attr_name, val in list(vars(orig_session).items()):
            if isinstance(val, ov.CompiledModel):
                setattr(orig_session, attr_name, compiled)
            elif isinstance(val, ov.InferRequest):
                setattr(orig_session, attr_name, compiled.create_infer_request())


class _FastTextDetProxy:
    """Wraps RapidOCR TextDetector so direct text_det(img) calls use static-bucket NPU/CPU fast det."""

    def __init__(self, engine: "WebtoonOCREngine", orig_det: Any):
        self._engine = engine
        self._orig = orig_det

    def __call__(self, img: np.ndarray) -> TextDetOutput:
        t0 = time.perf_counter()
        if img is None:
            raise ValueError("img is None")
        boxes, scores = self._engine._run_fast_det(img)
        if boxes is None or len(boxes) < 1:
            return TextDetOutput()
        return TextDetOutput(img, boxes, scores, elapse=time.perf_counter() - t0)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._orig, name)


class WebtoonOCREngine:
    def __init__(self, config: Optional[OCRConfig] = None):
        self.cfg = config or OCRConfig()
        self.cache_dir = os.path.join(self.cfg.models_dir, "ov_cache")
        self._infer_lock = threading.Lock()
        self._static_det_reqs: Dict[int, ov.InferRequest] = {}
        self._dyn_det_req: Optional[ov.InferRequest] = None
        self._rec_req: Optional[ov.InferRequest] = None
        self._det_post = DBPostProcess(
            thresh=0.3,
            box_thresh=0.5,
            max_candidates=1000,
            unclip_ratio=1.6,
            use_dilation=True,
            score_mode="fast",
        )

        # Resolve per-stage devices safely (honors explicit cfg.det_device / cfg.rec_device)
        eff_det_dev = (self.cfg.det_device or self.cfg.device or "CPU").upper()
        eff_rec_dev = (self.cfg.rec_device or self.cfg.device or "CPU").upper()
        if eff_det_dev in _FAILED_ACCEL_DEVICES:
            eff_det_dev = "CPU"
        if eff_rec_dev in _FAILED_ACCEL_DEVICES:
            eff_rec_dev = "CPU"
        self.det_device = eff_det_dev
        self.rec_device = eff_rec_dev
        self.num_streams = self.cfg.num_streams if self.cfg.num_streams > 0 else 1

        det_onnx = "PP-OCRv6_det_small.onnx"
        det_xml = _ensure_ov_ir(det_onnx, self.cfg.models_dir)
        if self.cfg.lang == "korean":
            rec_onnx = "korean_PP-OCRv5_rec_mobile.onnx"
            params = {
                "Det.engine_type": EngineType.OPENVINO,
                "Rec.engine_type": EngineType.OPENVINO,
                "Rec.lang_type": LangRec.KOREAN,
                "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Rec.model_type": ModelType.MOBILE,
                "Global.use_cls": False,
            }
            rec_xml = _ensure_ov_ir(rec_onnx, self.cfg.models_dir)
        elif self.cfg.lang == "en":
            en_rec_onnx = "en_PP-OCRv5_rec_mobile.onnx"
            en_rec_xml = _ensure_ov_ir(en_rec_onnx, self.cfg.models_dir)
            if en_rec_xml:
                rec_onnx = en_rec_onnx
                rec_xml = en_rec_xml
                params = {
                    "Det.engine_type": EngineType.OPENVINO,
                    "Rec.engine_type": EngineType.OPENVINO,
                    "Rec.lang_type": LangRec.EN,
                    "Rec.ocr_version": OCRVersion.PPOCRV5,
                    "Rec.model_type": ModelType.MOBILE,
                    "Global.use_cls": False,
                }
            else:
                logger.warning(
                    "en_PP-OCRv5_rec_mobile OpenVINO IR not found; falling back to PP-OCRv6_rec_small."
                )
                rec_onnx = "PP-OCRv6_rec_small.onnx"
                rec_xml = _ensure_ov_ir(rec_onnx, self.cfg.models_dir)
                params = {
                    "Det.engine_type": EngineType.OPENVINO,
                    "Rec.engine_type": EngineType.OPENVINO,
                    "Global.use_cls": False,
                }
        else:
            rec_onnx = "PP-OCRv6_rec_small.onnx"
            params = {
                "Det.engine_type": EngineType.OPENVINO,
                "Rec.engine_type": EngineType.OPENVINO,
                "Global.use_cls": False,
            }
            rec_xml = _ensure_ov_ir(rec_onnx, self.cfg.models_dir)

        if det_xml:
            params["Det.model_path"] = det_xml
        if rec_xml:
            params["Rec.model_path"] = rec_xml
        self._det_xml = det_xml
        self._rec_xml = rec_xml

        # Pre-compile static buckets on NPU/GPU first so we fall back cleanly to CPU on any driver error
        det_is_static = bool(det_xml and self.det_device in ("NPU", "GPU"))
        if det_is_static and det_xml:
            try:
                for bh in self.cfg.static_det_buckets:
                    _, comp = _get_or_compile_ov_model(
                        det_xml,
                        self.cache_dir,
                        self.det_device,
                        self.cfg.precision,
                        self.cfg.num_threads,
                        1,
                        static_shape=(1, 3, int(bh), int(self.cfg.static_det_width)),
                    )
                    self._static_det_reqs[int(bh)] = comp.create_infer_request()
            except Exception as exc:
                logger.warning(
                    "OpenVINO %s static det compile failed (%s); falling back to CPU.",
                    self.det_device,
                    exc,
                )
                with _OV_LOCK:
                    _FAILED_ACCEL_DEVICES.add(self.det_device)
                self._static_det_reqs.clear()
                self.det_device = "CPU"
                det_is_static = False

        # For recognition, avoid dynamic GPU compile (.cl_cache risk); keep CPU unless static buckets added
        if self.rec_device == "GPU":
            logger.info("Using CPU for dynamic-width recognition to prevent GPU .cl_cache spam.")
            self.rec_device = "CPU"
        elif self.rec_device == "NPU":
            self.rec_device = "CPU"

        from rapidocr.inference_engine.openvino import OpenVINOInferSession

        orig_init = OpenVINOInferSession.__init__
        cache_dir = self.cache_dir
        precision = self.cfg.precision
        num_threads = self.cfg.num_threads
        num_streams = self.num_streams
        det_xml_abs = os.path.abspath(det_xml) if det_xml else ""
        rec_dev = self.rec_device
        det_dev = self.det_device

        def _cached_ov_init(session_self, cfg):
            model_path = cfg.get("model_path", None) if cfg is not None else None
            if model_path and str(model_path).lower().endswith(".xml") and os.path.exists(str(model_path)):
                mp_abs = os.path.abspath(str(model_path))
                is_det = bool(det_xml_abs and mp_abs == det_xml_abs)
                if is_det and det_is_static:
                    with _OV_LOCK:
                        core = _get_ov_core(cache_dir)
                        session_self.model = core.read_model(mp_abs)
                    session_self.session = None
                    session_self._scanflow_patched = True
                    return
                target_dev = det_dev if is_det else rec_dev
                model, compiled = _get_or_compile_ov_model(
                    mp_abs, cache_dir, target_dev, precision, num_threads, num_streams
                )
                session_self.model = model
                session_self.session = compiled.create_infer_request()
                session_self._scanflow_patched = True
                return
            orig_init(session_self, cfg)

        with _OV_LOCK:
            OpenVINOInferSession.__init__ = _cached_ov_init
            try:
                self.ocr = RapidOCR(params=params)
                # Force lazy init dial det/rec 9bel patching
                if getattr(self.ocr, "text_det", None) is None:
                    self.ocr.text_det = self.ocr._load_det_model()
                if getattr(self.ocr, "text_rec", None) is None:
                    self.ocr.text_rec = self.ocr._load_rec_model()
            finally:
                OpenVINOInferSession.__init__ = orig_init

        if det_xml and not det_is_static and not getattr(self.ocr.text_det.session, "_scanflow_patched", False):
            patch_session_openvino(
                self.ocr.text_det.session, det_xml, self.cache_dir, self.det_device, self.cfg.precision, self.cfg.num_threads, self.num_streams
            )
        if rec_xml and not getattr(self.ocr.text_rec.session, "_scanflow_patched", False):
            patch_session_openvino(
                self.ocr.text_rec.session, rec_xml, self.cache_dir, self.rec_device, self.cfg.precision, self.cfg.num_threads, self.num_streams
            )

        if not det_is_static and hasattr(self.ocr.text_det.session, "session"):
            self._dyn_det_req = self.ocr.text_det.session.session
        if hasattr(self.ocr.text_rec.session, "session"):
            self._rec_req = self.ocr.text_rec.session.session

        # Install single-pass argmax override on rec session so even direct RapidOCR calls benefit
        rec_sess = self.ocr.text_rec.session

        def _fast_infer_argmax(input_content: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
            preds = rec_sess(input_content)
            return _fast_argmax_scores(preds)

        rec_sess.infer_argmax = _fast_infer_argmax

        # Wrap text_det so direct text_det(band) and eng.ocr(crop) use fast C++ / static-bucket det
        self.ocr.text_det = _FastTextDetProxy(self, self.ocr.text_det)
        # Keep rec_batch_num aligned with config (benchmark winner = 6)
        if hasattr(self.ocr, "text_rec") and self.ocr.text_rec is not None:
            self.ocr.text_rec.rec_batch_num = int(self.cfg.rec_batch_num)

    def _fallback_det_to_cpu(self, exc: Exception) -> None:
        """Runtime safety fallback if NPU/GPU det ever raises during inference."""
        failed_dev = self.det_device
        logger.warning("OpenVINO %s det inference failed (%s); falling back to CPU.", failed_dev, exc)
        with _OV_LOCK:
            _FAILED_ACCEL_DEVICES.add(failed_dev)
            self._static_det_reqs.clear()
            self.det_device = "CPU"
            if self._det_xml and os.path.exists(self._det_xml):
                _, comp = _get_or_compile_ov_model(
                    self._det_xml,
                    self.cache_dir,
                    "CPU",
                    self.cfg.precision,
                    self.cfg.num_threads,
                    self.num_streams,
                )
                self._dyn_det_req = comp.create_infer_request()

    def _run_fast_det(self, crop_bgr: np.ndarray) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        """Run detection using static-bucket letterbox (NPU/GPU) or width-governed blob (CPU)."""
        h, w = crop_bgr.shape[:2]
        if h < 4 or w < 4:
            return None, None

        if self._static_det_reqs:
            try:
                blob, nh, nw, bh = make_static_letterbox_det_blob(
                    crop_bgr,
                    target_w=int(self.cfg.static_det_width),
                    buckets_h=self.cfg.static_det_buckets,
                    limit_side_len=int(self.cfg.det_limit_side_len),
                )
                req = self._static_det_reqs[bh]
                req.infer([blob])
                preds = req.get_output_tensor(0).data[:, :, :nh, :nw].copy()
            except Exception as exc:
                self._fallback_det_to_cpu(exc)
                return self._run_fast_det(crop_bgr)
        elif self._dyn_det_req is not None:
            rh, rw = _compute_det_dims_width_governed(
                h, w, limit_side_len=int(self.cfg.det_limit_side_len), max_h=max(self.cfg.static_det_buckets)
            )
            blob = _make_det_blob_fast(crop_bgr, rh, rw)
            self._dyn_det_req.infer([blob])
            preds = self._dyn_det_req.get_output_tensor(0).data.copy()
        else:
            orig_det = getattr(self.ocr.text_det, "_orig", self.ocr.text_det)
            det_res = orig_det(crop_bgr)
            return getattr(det_res, "boxes", None), getattr(det_res, "scores", None)

        boxes, scores = self._det_post(preds, (h, w))
        if boxes is not None and len(boxes) >= 1:
            boxes = _sorted_boxes(boxes)
        return boxes, scores

    def _run_fast_rec(self, crops: List[np.ndarray]) -> List[Tuple[str, float]]:
        """Width-sorted batched CTC recognition skipping VisRes and redundant crop mapping."""
        n = len(crops)
        if n == 0:
            return []
        rec = self.ocr.text_rec
        req = self._rec_req
        if req is None:
            out = rec(crops)
            return list(zip(out.txts or [], out.scores or []))

        img_h = int(rec.rec_image_shape[1]) if hasattr(rec, "rec_image_shape") else 48
        min_wh_ratio = (float(rec.rec_image_shape[2]) / float(img_h)) if hasattr(rec, "rec_image_shape") else (320.0 / 48.0)
        batch_num = max(1, int(self.cfg.rec_batch_num))

        whs = np.array([im.shape[1] / float(max(1, im.shape[0])) for im in crops], dtype=np.float32)
        indices = np.argsort(whs)
        rec_res: List[Tuple[str, float]] = [("", 0.0)] * n

        for beg in range(0, n, batch_num):
            end = min(n, beg + batch_num)
            max_wh_ratio = min_wh_ratio
            wh_ratio_list: List[float] = []
            for ino in range(beg, end):
                wr = float(whs[indices[ino]])
                wh_ratio_list.append(wr)
                if wr > max_wh_ratio:
                    max_wh_ratio = wr
            img_w = max(1, int(img_h * max_wh_ratio))
            batch = np.zeros((end - beg, 3, img_h, img_w), dtype=np.float32)
            for b_idx, ino in enumerate(range(beg, end)):
                im = crops[indices[ino]]
                ch, cw = im.shape[:2]
                rw = max(1, min(img_w, int(math.ceil(img_h * (cw / float(max(1, ch)))))))
                rsz = cv2.resize(im, (rw, img_h))
                norm = rsz.astype(np.float32)
                norm *= (1.0 / 127.5)
                norm -= 1.0
                batch[b_idx, :, :, :rw] = norm.transpose(2, 0, 1)

            req.infer([batch])
            preds = req.get_output_tensor(0).data
            idx, sc = _fast_argmax_scores(preds)
            line_res, _ = rec.postprocess_op.decode(
                idx,
                sc,
                return_word_box=False,
                wh_ratio_list=wh_ratio_list,
                max_wh_ratio=max_wh_ratio,
                remove_duplicate=True,
            )
            for rno, one in enumerate(line_res):
                rec_res[indices[beg + rno]] = one
        return rec_res

    @staticmethod
    def _is_flat_blank_slice(crop: np.ndarray) -> bool:
        """<0.5ms blank & smooth-gradient text-free slice check (preserves tiny '...' on white pages)."""
        if crop.size == 0:
            return True
        h, w = crop.shape[:2]
        if h < 16 or w < 16:
            return True
        g = cv2.cvtColor(crop[::2, ::2], cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop[::2, ::2]
        if g.shape[0] < 4 or g.shape[1] < 4:
            return True
        if int(g.max()) - int(g.min()) < 12:
            return True
        gi = g.astype(np.int16)
        dx = np.abs(gi[:, 2:] - gi[:, :-2])
        dy = np.abs(gi[2:, :] - gi[:-2, :])
        strong = int(np.count_nonzero(dx > 28)) + int(np.count_nonzero(dy > 28))
        return strong < 8

    _is_blank_or_nontext_slice = _is_flat_blank_slice

    def _slice_image(
        self,
        img: np.ndarray,
        slice_height: Optional[int] = None,
        overlap: Optional[int] = None,
    ) -> List[Tuple[int, np.ndarray]]:
        sh = self.cfg.slice_height if slice_height is None else int(slice_height)
        ov_px = self.cfg.overlap if overlap is None else int(overlap)
        h = img.shape[0]
        if h <= sh:
            return [(0, img)]

        slices = []
        y = 0
        step = max(100, sh - ov_px)
        while y < h:
            y_end = min(y + sh, h)
            slices.append((y, img[y:y_end, :]))
            if y_end == h:
                break
            y += step
        return slices

    @staticmethod
    def _box_overlap_metrics(b1: List[int], b2: List[int]) -> Tuple[float, float]:
        """Kay-raje3 (IoU, intersection / min_area)."""
        ix1 = max(b1[0], b2[0])
        iy1 = max(b1[1], b2[1])
        ix2 = min(b1[2], b2[2])
        iy2 = min(b1[3], b2[3])
        inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if inter == 0:
            return 0.0, 0.0
        a1 = max(1, (b1[2] - b1[0]) * (b1[3] - b1[1]))
        a2 = max(1, (b2[2] - b2[0]) * (b2[3] - b2[1]))
        iou = inter / (a1 + a2 - inter)
        iom = inter / min(a1, a2)
        return iou, iom

    def _merge_or_append(self, new_item: dict, existing: List[dict]):
        """Kay-7iyed doublons dial overlap w kay-khtar n-noskha l-kamla (non-clipped / higher score)."""
        for idx, old in enumerate(existing):
            iou, iom = self._box_overlap_metrics(new_item["box"], old["box"])
            if iou >= 0.35 or iom >= 0.60:
                # Dima faddel li machi m-9tou3 f 7afiyat slice; sinoun li score dialo a3la
                old_rank = (0 if old["clipped"] else 1, old["score"], len(old["text"]))
                new_rank = (0 if new_item["clipped"] else 1, new_item["score"], len(new_item["text"]))
                if new_rank > old_rank:
                    existing[idx] = new_item
                return
        existing.append(new_item)

    @staticmethod
    def _is_valid_text(text: str) -> bool:
        """Kay-filtri ramz wa7ed bhal '-' oula '.' li kay-koun ghir noise, w kay-khalli '?', '!'."""
        t = text.strip()
        if not t:
            return False
        if len(t) == 1 and t in ".,-_|~`'\"\\/:;*+=^":
            return False
        return True

    def _same_bubble(self, b1: List[int], b2: List[int]) -> bool:
        x1_a, y1_a, x2_a, y2_a = b1
        x1_b, y1_b, x2_b, y2_b = b2

        h1, h2 = max(1, y2_a - y1_a), max(1, y2_b - y1_b)
        w1, w2 = max(1, x2_a - x1_a), max(1, x2_b - x1_b)

        # 1. Ma t-jem3ch ktaba kbira bzaf (SFX/Title) m3a dialogue sghir
        if max(h1, h2) / min(h1, h2) > self.cfg.max_height_ratio:
            return False

        h_avg = (h1 + h2) / 2.0
        v_gap = max(0, max(y1_a, y1_b) - min(y2_a, y2_b))
        h_gap = max(0, max(x1_a, x1_b) - min(x2_a, x2_b))
        y_overlap = max(0, min(y2_a, y2_b) - max(y1_a, y1_b))

        # Cas A: Nafs ster ofo9i t-9sem l 2 boxes
        if y_overlap >= min(h1, h2) * 0.5 and h_gap <= h_avg * 1.2:
            return True

        # Cas B: 2 stor fo9 ba3diyathom dakhel nafs bubble (khas y-koun binathom overlap ofo9i)
        if v_gap <= h_avg * self.cfg.v_group_ratio:
            x_overlap = min(x2_a, x2_b) - max(x1_a, x1_b)
            cx_diff = abs((x1_a + x2_a) / 2.0 - (x1_b + x2_b) / 2.0)
            if x_overlap >= -h_avg * 0.35 and cx_diff <= max(w1, w2) * 0.95 + h_avg:
                return True

        return False

    @staticmethod
    def _sort_lines_reading_order(lines: List[dict]) -> List[dict]:
        """Kay-ratteb stor dakhel l-bubble: men l-fo9 l-ta7t, w dakhel nafs ster men lisser l-limen."""
        if len(lines) <= 1:
            return lines
        by_y = sorted(lines, key=lambda x: (x["box"][1] + x["box"][3]) / 2.0)
        rows: List[List[dict]] = []
        for item in by_y:
            cy = (item["box"][1] + item["box"][3]) / 2.0
            h = max(1, item["box"][3] - item["box"][1])
            placed = False
            for row in rows:
                r_cy = sum((x["box"][1] + x["box"][3]) / 2.0 for x in row) / len(row)
                r_h = min(max(1, x["box"][3] - x["box"][1]) for x in row)
                if abs(cy - r_cy) <= min(h, r_h) * 0.5:
                    row.append(item)
                    placed = True
                    break
            if not placed:
                rows.append([item])

        ordered = []
        for row in rows:
            row.sort(key=lambda x: x["box"][0])
            ordered.extend(row)
        return ordered

    @staticmethod
    def _sort_bubbles_reading_order(bubbles: List[dict]) -> List[dict]:
        """Kay-ratteb l-bubbles: men l-fo9 l-ta7t, w ila kanou 2 bubbles f nafs niveau, men lisser l-limen."""
        if len(bubbles) <= 1:
            return bubbles
        by_y = sorted(bubbles, key=lambda b: b["bubble_box"][1])
        bands: List[List[dict]] = []
        for b in by_y:
            y1, y2 = b["bubble_box"][1], b["bubble_box"][3]
            bh = max(1, y2 - y1)
            placed = False
            for band in bands:
                ref = band[0]["bubble_box"]
                ry1, ry2 = ref[1], ref[3]
                rh = max(1, ry2 - ry1)
                y_ov = max(0, min(y2, ry2) - max(y1, ry1))
                if y_ov >= min(bh, rh) * 0.45:
                    band.append(b)
                    placed = True
                    break
            if not placed:
                bands.append([b])

        ordered = []
        for band in bands:
            band.sort(key=lambda b: b["bubble_box"][0])
            ordered.extend(band)
        return ordered

    @staticmethod
    def _detect_script(text: str) -> str:
        cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
        hangul = sum(1 for c in text if "\uac00" <= c <= "\ud7a3")
        latin = sum(1 for c in text if ("A" <= c <= "Z") or ("a" <= c <= "z"))
        if hangul >= cjk and hangul >= latin and hangul > 0:
            return "korean"
        if cjk >= latin and cjk > 0:
            return "ch"
        return "en"

    def _group_bubbles(self, items: List[dict]) -> List[dict]:
        n = len(items)
        if n == 0:
            return []

        parent = list(range(n))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(n):
            for j in range(i + 1, n):
                if self._same_bubble(items[i]["box"], items[j]["box"]):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[ri] = rj

        clusters: Dict[int, List[dict]] = {}
        for i in range(n):
            clusters.setdefault(find(i), []).append(items[i])

        bubbles = []
        for group in clusters.values():
            ordered = self._sort_lines_reading_order(group)
            texts = [x["text"] for x in ordered]
            script = self._detect_script("".join(texts))
            sep = "" if script == "ch" else " "
            avg_score = sum(x["score"] for x in ordered) / len(ordered)

            bubbles.append({
                "text": sep.join(texts),
                "script": script,
                "avg_score": round(avg_score, 4),
                "bubble_box": [
                    min(x["box"][0] for x in ordered),
                    min(x["box"][1] for x in ordered),
                    max(x["box"][2] for x in ordered),
                    max(x["box"][3] for x in ordered),
                ],
                "lines": [x["box"] for x in ordered],
                "line_texts": texts,
                "line_scores": [round(x["score"], 4) for x in ordered],
                "polys": [x["poly"] for x in ordered],  # Darouri l-Inpainting/Cleaning (Module 4)
            })

        bubbles = self._sort_bubbles_reading_order(bubbles)
        for idx, b in enumerate(bubbles, 1):
            b["id"] = idx
        return bubbles

    def process_image_array(
        self,
        img: np.ndarray,
        image_path: str = "",
        debug_out_path: Optional[str] = None,
        *,
        slice_height: Optional[int] = None,
        overlap: Optional[int] = None,
        min_score: Optional[float] = None,
    ) -> dict:
        h, w = img.shape[:2]
        eff_min_score = self.cfg.min_score if min_score is None else float(min_score)
        slices = self._slice_image(img, slice_height=slice_height, overlap=overlap)
        items: List[dict] = []

        t0 = time.perf_counter()
        border_margin = 10

        for y_offset, crop in slices:
            if self._is_flat_blank_slice(crop):
                continue
            crop_h = crop.shape[0]
            with self._infer_lock:
                boxes, _scores = self._run_fast_det(crop)
                if boxes is None or len(boxes) == 0:
                    continue
                crops = [get_rotate_crop_image(crop, copy.deepcopy(b)) for b in boxes]
                rec_out = self._run_fast_rec(crops)

            for poly, (txt, sc) in zip(boxes, rec_out):
                txt = txt.strip()
                sc = float(sc)
                if sc < eff_min_score or not self._is_valid_text(txt):
                    continue

                global_poly = [[int(p[0]), int(p[1]) + y_offset] for p in poly]
                xs = [p[0] for p in global_poly]
                ys = [p[1] for p in global_poly]
                ly1, ly2 = min(ys) - y_offset, max(ys) - y_offset

                # Wach had box jat nishan f 7afiyat ta9ti3 (clipped)?
                clipped_top = (y_offset > 0) and (ly1 <= border_margin)
                clipped_bot = (y_offset + crop_h < h) and (ly2 >= crop_h - border_margin)

                item = {
                    "text": txt,
                    "score": round(sc, 4),
                    "box": [min(xs), min(ys), max(xs), max(ys)],
                    "poly": global_poly,
                    "clipped": clipped_top or clipped_bot,
                }
                self._merge_or_append(item, items)

        bubbles = self._group_bubbles(items)
        elapsed = time.perf_counter() - t0

        if debug_out_path:
            self.save_debug_image(img, bubbles, debug_out_path)

        return {
            "image": str(image_path),
            "image_size": [w, h],
            "num_slices": len(slices),
            "time_sec": round(elapsed, 3),
            "num_bubbles": len(bubbles),
            "bubbles": bubbles,
        }

    def process_image(
        self,
        image_path: str,
        debug_out_path: Optional[str] = None,
        *,
        slice_height: Optional[int] = None,
        overlap: Optional[int] = None,
        min_score: Optional[float] = None,
    ) -> dict:
        img = load_image_safe(image_path)
        return self.process_image_array(
            img,
            image_path=str(image_path),
            debug_out_path=debug_out_path,
            slice_height=slice_height,
            overlap=overlap,
            min_score=min_score,
        )

    def process_folder(self, folder_path: str, debug_dir: Optional[str] = None) -> List[dict]:
        """Kay-duwez chapitre kamel (dossier fih sowar mratbin)."""
        folder = Path(folder_path)
        files = sorted(
            (p for p in folder.iterdir()
             if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS and p.stem.lower() != "cover"),
            key=_natural_sort_key,
        )
        if debug_dir:
            os.makedirs(debug_dir, exist_ok=True)

        results = []
        for f in files:
            dbg = os.path.join(debug_dir, f"debug_{f.stem}.jpg") if debug_dir else None
            results.append(self.process_image(str(f), debug_out_path=dbg))
        return results

    @staticmethod
    def save_debug_image(img: np.ndarray, bubbles: List[dict], out_path: str):
        """Kay-rsem boxes + polygons + tartib (#1, #2...) bach t-verifi grouping b 3inik."""
        vis = img.copy()
        for b in bubbles:
            x1, y1, x2, y2 = b["bubble_box"]
            # Polygons exact (zra9)
            for poly in b["polys"]:
                pts = np.array(poly, dtype=np.int32)
                cv2.polylines(vis, [pts], True, (255, 160, 0), 1)
            # Bubble box (khder)
            cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 200, 0), 2)
            # Ra9m bubble (7mer)
            label = f"#{b['id']} ({b['script']})"
            cv2.putText(
                vis, label, (x1, max(18, y1 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2, cv2.LINE_AA
            )
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        ok, buf = cv2.imencode(Path(out_path).suffix or ".jpg", vis)
        if ok:
            buf.tofile(out_path)


if __name__ == "__main__":
    print("Loading WebtoonOCREngine v2 (OpenVINO FP16 on CPU, shared cache)...")
    t_load = time.perf_counter()
    eng_ch = WebtoonOCREngine(OCRConfig(lang="ch", device="CPU"))
    eng_ko = WebtoonOCREngine(OCRConfig(lang="korean", device="CPU"))
    print(f"Engines ready in {time.perf_counter() - t_load:.2f}s\n")

    test_cases = [
        ("en", "samples/webtoon_test.png", eng_ch),
        ("ch", "samples/webtoon_test2.png", eng_ch),
        ("korean", "samples/webtoon_test3.png", eng_ko),
    ]

    os.makedirs("data", exist_ok=True)
    output = {}
    for label, path, eng in test_cases:
        if not os.path.exists(path):
            print(f"[SKIP] {path} not found")
            continue
        dbg_path = os.path.join("output", "debug_ocr", f"{label}_debug.jpg")
        res = eng.process_image(path, debug_out_path=dbg_path)
        output[label] = res
        print(f"[{label.upper()}] {path} ({res['image_size'][0]}x{res['image_size'][1]}) -> {res['time_sec']}s | {res['num_bubbles']} bubbles")
        for b in res["bubbles"]:
            print(f"  #{b['id']} [{b['script']}|{b['avg_score']:.2f}]: {b['text']}")
        print()

    with open("data/ocr_bubbles.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print("Saved -> data/ocr_bubbles.json | Debug images -> output/debug_ocr/")
