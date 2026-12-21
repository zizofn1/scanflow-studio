"""Comprehensive OCR Backend, Device, Quantization, and Algorithm Benchmark Matrix.

Strictly read-only on `data/` and `models_ov/`. All sample images are loaded in-memory
from `data/auto_dataset/` ZIP archives and all OpenVINO caches are isolated inside a
temporary directory so zero `.cl_cache` or `.blob` files pollute `models_ov/ov_cache/`.

Run:
    .\ocr-env\Scripts\python.exe benchmarks/bench_ocr_matrix.py
"""

from __future__ import annotations

import copy
import difflib
import gc
import json
import logging
import math
import os
import queue
import re
import sys
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import openvino as ov
import psutil

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import ocr_engine  # noqa: E402
from rapidocr.ch_ppocr_det.utils import DBPostProcess  # noqa: E402
from rapidocr.ch_ppocr_rec.utils import CTCLabelDecode  # noqa: E402
from rapidocr.utils.process_img import get_rotate_crop_image  # noqa: E402

logging.getLogger("RapidOCR").setLevel(logging.ERROR)

try:
    import onnxruntime as ort
except Exception:
    ort = None  # type: ignore[assignment]

try:
    import nncf
except Exception:
    nncf = None  # type: ignore[assignment]

SAMPLE_CHAPTERS: List[Tuple[str, str, str]] = [
    ("KR", "korean", "data/auto_dataset/dark_magician_transmigrates_66666_years/ch209.zip"),
    ("CN", "ch", "data/auto_dataset/devouring_domain/ch53.zip"),
    ("EN", "ch", "data/auto_dataset/a_spell_for_a_smith/ch05.zip"),
]

MODELS_DIR = ROOT_DIR / "models_ov"
REPORT_DIR = ROOT_DIR / "benchmarks" / "reports"
DET_XML = str(MODELS_DIR / "PP-OCRv6_det_small_fp16.xml")
REC_CH_XML = str(MODELS_DIR / "PP-OCRv6_rec_small_fp16.xml")
REC_KR_XML = str(MODELS_DIR / "korean_PP-OCRv5_rec_mobile_fp16.xml")

STATIC_DET_BUCKETS = (1024, 1600, 2240)
STATIC_REC_WIDTH_BUCKETS = (320, 640, 960)
_WS_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# Integrity & Memory Helpers
# ---------------------------------------------------------------------------


def snapshot_models_dir() -> Dict[str, Tuple[int, int]]:
    snap: Dict[str, Tuple[int, int]] = {}
    for p in sorted(MODELS_DIR.iterdir()):
        if p.is_file() and p.suffix.lower() in (".xml", ".bin"):
            st = p.stat()
            snap[p.name] = (st.st_size, st.st_mtime_ns)
    return snap


def count_cache_files(cache_dir: str) -> Tuple[int, int]:
    cl_cnt = 0
    blob_cnt = 0
    for p in Path(cache_dir).rglob("*"):
        if not p.is_file():
            continue
        suf = p.suffix.lower()
        if suf == ".cl_cache":
            cl_cnt += 1
        elif suf == ".blob":
            blob_cnt += 1
    return cl_cnt, blob_cnt


class PeakRSSMonitor:
    def __init__(self, interval_s: float = 0.015):
        self.interval_s = interval_s
        self.proc = psutil.Process(os.getpid())
        self.peak_mb = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                mb = self.proc.memory_info().rss / (1024.0 * 1024.0)
                if mb > self.peak_mb:
                    self.peak_mb = mb
            except Exception:
                pass
            time.sleep(self.interval_s)

    def __enter__(self) -> "PeakRSSMonitor":
        self.peak_mb = self.proc.memory_info().rss / (1024.0 * 1024.0)
        self._stop.clear()
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        try:
            mb = self.proc.memory_info().rss / (1024.0 * 1024.0)
            if mb > self.peak_mb:
                self.peak_mb = mb
        except Exception:
            pass


def decode_image_bytes(raw_b: bytes) -> np.ndarray:
    arr = np.frombuffer(raw_b, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("Failed to decode image bytes")
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        return (bgr * alpha + 255.0 * (1.0 - alpha)).astype(np.uint8)
    return img


def load_chapters_in_memory() -> List[Dict[str, Any]]:
    loaded = []
    for ch_id, lang, rel_zip in SAMPLE_CHAPTERS:
        zpath = ROOT_DIR / rel_zip
        items = []
        with zipfile.ZipFile(zpath, "r") as zf:
            img_names = sorted(n for n in zf.namelist() if n.startswith("images/"))
            for name in img_names:
                raw_b = zf.read(name)
                img = decode_image_bytes(raw_b)
                items.append((name, raw_b, img))
        loaded.append({"id": ch_id, "lang": lang, "zip_path": rel_zip, "images": items})
    return loaded


def get_rapidocr_onnx_paths() -> Dict[str, str]:
    import rapidocr

    rm_dir = Path(rapidocr.__file__).parent / "models"
    return {
        "det": str(rm_dir / "PP-OCRv6_det_small.onnx"),
        "ch_rec": str(rm_dir / "PP-OCRv6_rec_small.onnx"),
        "korean_rec": str(rm_dir / "korean_PP-OCRv5_rec_mobile.onnx"),
    }


def load_ctc_decoders() -> Dict[str, CTCLabelDecode]:
    """Read character dicts straight from existing OpenVINO IR rt_info (no mutation)."""
    core = ov.Core()
    decoders: Dict[str, CTCLabelDecode] = {}
    for lang, xml_path in (("ch", REC_CH_XML), ("korean", REC_KR_XML)):
        model = core.read_model(xml_path)
        chars = model.get_rt_info()["framework"]["character"].value.splitlines()
        decoders[lang] = CTCLabelDecode(character=chars)
    return decoders


# ---------------------------------------------------------------------------
# Parity & Accuracy Evaluation
# ---------------------------------------------------------------------------


def _norm_text(t: str) -> str:
    return _WS_RE.sub("", t or "")


def _overlap_metrics(b1: Sequence[int], b2: Sequence[int]) -> Tuple[float, float]:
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


def evaluate_parity(
    baseline_results: Dict[str, List[dict]],
    cand_results: Dict[str, List[dict]],
) -> Dict[str, Any]:
    total_base_bubbles = 0
    total_cand_bubbles = 0
    total_matched = 0
    weighted_sim_num = 0.0
    weighted_sim_den = 0
    total_matched_chars = 0
    total_base_chars = 0
    total_cand_chars = 0
    per_lang: Dict[str, Dict[str, float]] = {}

    for ch_id in ("KR", "CN", "EN"):
        b_pages = baseline_results[ch_id]
        c_pages = cand_results[ch_id]
        ch_base_b = 0
        ch_cand_b = 0
        ch_matched = 0
        ch_wsim_num = 0.0
        ch_wsim_den = 0
        ch_mchars = 0
        ch_bchars = 0
        ch_cchars = 0

        for bp, cp in zip(b_pages, c_pages):
            bb = bp.get("bubbles", [])
            cb = cp.get("bubbles", [])
            ch_base_b += len(bb)
            ch_cand_b += len(cb)

            # Greedy matching by best overlap
            pairs = []
            for bi, b in enumerate(bb):
                for ci, c in enumerate(cb):
                    iou, iom = _overlap_metrics(b["bubble_box"], c["bubble_box"])
                    if iou >= 0.45 or iom >= 0.65:
                        pairs.append((iou + 0.5 * iom, bi, ci))
            pairs.sort(reverse=True)
            used_b: set[int] = set()
            used_c: set[int] = set()
            for _, bi, ci in pairs:
                if bi in used_b or ci in used_c:
                    continue
                used_b.add(bi)
                used_c.add(ci)
                ch_matched += 1
                nb = _norm_text(bb[bi]["text"])
                nc = _norm_text(cb[ci]["text"])
                w_len = max(1, len(nb))
                sim = 1.0 if nb == nc else difflib.SequenceMatcher(None, nb, nc, autojunk=False).ratio()
                ch_wsim_num += sim * w_len
                ch_wsim_den += w_len

            # Corpus-wide page-level character F1
            b_norm_page = "".join(_norm_text(b["text"]) for b in bb)
            c_norm_page = "".join(_norm_text(c["text"]) for c in cb)
            ch_bchars += len(b_norm_page)
            ch_cchars += len(c_norm_page)
            if b_norm_page and c_norm_page:
                sm = difflib.SequenceMatcher(None, b_norm_page, c_norm_page, autojunk=False)
                ch_mchars += sum(blk.size for blk in sm.get_matching_blocks())

        total_base_bubbles += ch_base_b
        total_cand_bubbles += ch_cand_b
        total_matched += ch_matched
        weighted_sim_num += ch_wsim_num
        weighted_sim_den += ch_wsim_den
        total_matched_chars += ch_mchars
        total_base_chars += ch_bchars
        total_cand_chars += ch_cchars

        denom_c = ch_bchars + ch_cchars
        per_lang[ch_id] = {
            "base_bubbles": ch_base_b,
            "cand_bubbles": ch_cand_b,
            "box_recall_pct": round(100.0 * ch_matched / max(1, ch_base_b), 2),
            "text_sim_pct": round(100.0 * ch_wsim_num / max(1, ch_wsim_den), 2),
            "char_f1_pct": round(100.0 * 2.0 * ch_mchars / max(1, denom_c), 2) if denom_c else 100.0,
        }

    denom_all = total_base_chars + total_cand_chars
    return {
        "base_bubbles": total_base_bubbles,
        "cand_bubbles": total_cand_bubbles,
        "bubble_delta_pct": round(100.0 * (total_cand_bubbles - total_base_bubbles) / max(1, total_base_bubbles), 2),
        "box_recall_pct": round(100.0 * total_matched / max(1, total_base_bubbles), 2),
        "matched_text_sim_pct": round(100.0 * weighted_sim_num / max(1, weighted_sim_den), 2),
        "char_parity_f1_pct": round(100.0 * 2.0 * total_matched_chars / max(1, denom_all), 2) if denom_all else 100.0,
        "per_lang": per_lang,
    }


# ---------------------------------------------------------------------------
# Fast Pre-Filter, Pre-Processing, and Post-Processing Helpers
# ---------------------------------------------------------------------------


def is_blank_slice_flat(crop: np.ndarray) -> bool:
    sub = crop[::6, ::6]
    if sub.size == 0:
        return True
    lo, hi = np.percentile(sub, (1.5, 98.5))
    return float(hi - lo) < 12.0


def is_blank_slice_gradient_safe(crop: np.ndarray) -> bool:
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


def slice_image_np(img: np.ndarray, slice_height: int = 2500, overlap: int = 200) -> List[Tuple[int, np.ndarray]]:
    h = img.shape[0]
    if h <= slice_height:
        return [(0, img)]
    slices = []
    y = 0
    step = max(100, slice_height - overlap)
    while y < h:
        y_end = min(y + slice_height, h)
        slices.append((y, img[y:y_end, :]))
        if y_end == h:
            break
        y += step
    return slices


def compute_det_dims_width_governed(
    h: int,
    w: int,
    limit_side_len: int = 736,
    max_h: int = 2240,
) -> Tuple[int, int]:
    """Scale preserving aspect ratio governed by width (avoids blowing up short strips!)."""
    # For tall portrait slices: match width to limit_side_len (if w <= limit_side_len keep or gentle scale to 736)
    # Prevent short wide strips (e.g. 240x960) from blowing up to 736x3008.
    scale = limit_side_len / float(max(1, w))
    if h * scale > max_h:
        scale = max_h / float(max(1, h))
    # Never excessively upscale super tiny strips (>1.5x)
    if scale > 1.25 and min(h, w) < limit_side_len:
        scale = min(scale, 1.25)
    rw = max(32, int(round((w * scale) / 32.0) * 32))
    rh = max(32, int(round((h * scale) / 32.0) * 32))
    return rh, rw


def compute_det_dims_rapidocr_min(h: int, w: int, limit_side_len: int = 736, max_side_len: int = 2000) -> Tuple[int, int, float, float]:
    """Matches RapidOCR preprocess_img (max_side_len=2000) + limit_type='min'."""
    ratio_h = 1.0
    ratio_w = 1.0
    ph, pw = h, w
    if max(h, w) > max_side_len:
        s = float(max_side_len) / max(h, w)
        ph = max(1, int(round(h * s)))
        pw = max(1, int(round(w * s)))
        ratio_h = h / float(ph)
        ratio_w = w / float(pw)
    if min(ph, pw) < limit_side_len:
        ratio = float(limit_side_len) / min(ph, pw)
    else:
        ratio = 1.0
    rh = max(32, int(round(int(ph * ratio) / 32.0) * 32))
    rw = max(32, int(round(int(pw * ratio) / 32.0) * 32))
    return rh, rw, ratio_h, ratio_w


def make_det_blob_fast(img_bgr: np.ndarray, rh: int, rw: int) -> np.ndarray:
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
    target_w: int,
    buckets_h: Sequence[int],
    limit_side_len: int = 736,
) -> Tuple[np.ndarray, int, int, int]:
    h, w = img_bgr.shape[:2]
    max_b = max(buckets_h)
    scale = min(limit_side_len / float(max(1, w)), max_b / float(max(1, h)))
    nw = max(32, min(target_w, int(round((w * scale) / 32.0) * 32)))
    nh = max(32, min(max_b, int(round((h * scale) / 32.0) * 32)))
    # Choose smallest bucket >= nh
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


def sorted_boxes(dt_boxes: np.ndarray) -> List[np.ndarray]:
    num_boxes = dt_boxes.shape[0]
    _sorted = sorted(dt_boxes, key=lambda x: (x[0][1], x[0][0]))
    _boxes = list(_sorted)
    for i in range(num_boxes - 1):
        for j in range(i, -1, -1):
            if abs(_boxes[j + 1][0][1] - _boxes[j][0][1]) < 10 and (_boxes[j + 1][0][0] < _boxes[j][0][0]):
                _boxes[j], _boxes[j + 1] = _boxes[j + 1], _boxes[j]
            else:
                break
    return _boxes


def build_rec_batch_tensor(
    crops: List[np.ndarray],
    indices: Sequence[int],
    beg: int,
    end: int,
    img_h: int = 48,
    min_wh_ratio: float = 320.0 / 48.0,
    fixed_width: Optional[int] = None,
) -> Tuple[np.ndarray, List[float], float]:
    wh_ratio_list = []
    max_wh_ratio = min_wh_ratio
    for ino in range(beg, end):
        h, w = crops[indices[ino]].shape[:2]
        wh_r = w / float(max(1, h))
        wh_ratio_list.append(wh_r)
        if wh_r > max_wh_ratio:
            max_wh_ratio = wh_r
    img_w = fixed_width if fixed_width is not None else int(img_h * max_wh_ratio)
    if fixed_width is not None:
        max_wh_ratio = img_w / float(img_h)
    batch = np.zeros((end - beg, 3, img_h, img_w), dtype=np.float32)
    for b_idx, ino in enumerate(range(beg, end)):
        im = crops[indices[ino]]
        h, w = im.shape[:2]
        rw = min(img_w, int(math.ceil(img_h * (w / float(max(1, h))))))
        rw = max(1, rw)
        rsz = cv2.resize(im, (rw, img_h))
        # (x / 255 - 0.5) / 0.5 = x * (1/127.5) - 1.0
        norm = rsz.astype(np.float32)
        norm *= (1.0 / 127.5)
        norm -= 1.0
        batch[b_idx, :, :, :rw] = norm.transpose(2, 0, 1)
    return batch, wh_ratio_list, max_wh_ratio


def fast_argmax_scores(preds: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    idx = preds.argmax(axis=-1)
    scores = np.take_along_axis(preds, idx[..., None], axis=-1)[..., 0]
    return idx, scores


def make_width_grouped_ranges(
    crops: List[np.ndarray],
    max_batch: int,
    ratio_jump_split: float = 2.0,
) -> Tuple[np.ndarray, List[Tuple[int, int]]]:
    whs = np.array([im.shape[1] / float(max(1, im.shape[0])) for im in crops], dtype=np.float32)
    indices = np.argsort(whs)
    n = len(crops)
    ranges: List[Tuple[int, int]] = []
    beg = 0
    while beg < n:
        end = min(n, beg + max_batch)
        if ratio_jump_split > 0 and end - beg > 4:
            base_r = max(float(whs[indices[beg]]), 320.0 / 48.0)
            for k in range(beg + 4, end):
                if float(whs[indices[k]]) > base_r * ratio_jump_split:
                    end = k
                    break
        ranges.append((beg, end))
        beg = end
    return indices, ranges


def group_items_to_bubbles(helper_eng: ocr_engine.WebtoonOCREngine, items: List[dict]) -> List[dict]:
    return helper_eng._group_bubbles(items)


# ---------------------------------------------------------------------------
# Fast Modular Runner (supports OV CPU/GPU/NPU, ORT CPU/DML/OV, Hetero)
# ---------------------------------------------------------------------------


class FastModularPipeline:
    def __init__(
        self,
        *,
        det_runners: List[Callable[[np.ndarray], Tuple[np.ndarray, int, int, int, int]]],
        rec_runners: Dict[str, List[Callable[[np.ndarray], Tuple[np.ndarray, np.ndarray]]]],
        ctc_decoders: Dict[str, CTCLabelDecode],
        blank_fn: Callable[[np.ndarray], bool] = is_blank_slice_flat,
        det_limit_side_len: int = 736,
        use_static_det: bool = False,
        static_buckets_h: Sequence[int] = STATIC_DET_BUCKETS,
        static_det_w: int = 736,
        use_width_governed_det: bool = True,
        rec_batch_num: int = 6,
        cross_slice_rec: bool = False,
        rec_fixed_widths: Optional[Sequence[int]] = None,
        rec_fixed_batch: Optional[int] = None,
        overlap: int = 200,
        slice_height: int = 2500,
        min_score: float = 0.65,
        ratio_jump_split: float = 0.0,
    ):
        self.det_q: queue.Queue = queue.Queue()
        for fn in det_runners:
            self.det_q.put(fn)
        self.rec_qs: Dict[str, queue.Queue] = {}
        for lang, fns in rec_runners.items():
            q: queue.Queue = queue.Queue()
            for fn in fns:
                q.put(fn)
            self.rec_qs[lang] = q
        self.ctc_decoders = ctc_decoders
        self.blank_fn = blank_fn
        self.det_limit_side_len = det_limit_side_len
        self.use_static_det = use_static_det
        self.static_buckets_h = tuple(static_buckets_h)
        self.static_det_w = static_det_w
        self.use_width_governed_det = use_width_governed_det
        self.rec_batch_num = rec_batch_num
        self.cross_slice_rec = cross_slice_rec
        self.rec_fixed_widths = tuple(rec_fixed_widths) if rec_fixed_widths else None
        self.rec_fixed_batch = rec_fixed_batch
        self.overlap = overlap
        self.slice_height = slice_height
        self.min_score = min_score
        self.ratio_jump_split = ratio_jump_split
        self.db_post = DBPostProcess(
            thresh=0.3, box_thresh=0.5, max_candidates=1000, unclip_ratio=1.6, use_dilation=True, score_mode="fast"
        )
        # Lightweight helper instance for exact bubble-grouping parity (never loads models)
        self._helper = object.__new__(ocr_engine.WebtoonOCREngine)
        self._helper.cfg = ocr_engine.OCRConfig(min_score=min_score)

    def _run_det(self, crop: np.ndarray) -> List[np.ndarray]:
        fn = self.det_q.get()
        try:
            boxes, _scores = fn(crop)
            return boxes
        finally:
            self.det_q.put(fn)

    def _recognize_crops(self, lang: str, crops: List[np.ndarray]) -> List[Tuple[str, float]]:
        n = len(crops)
        if n == 0:
            return []
        rec_q = self.rec_qs[lang]
        dec = self.ctc_decoders[lang]
        results: List[Tuple[str, float]] = [("", 0.0)] * n
        indices, ranges = make_width_grouped_ranges(crops, self.rec_batch_num, self.ratio_jump_split)
        for beg, end in ranges:
            if self.rec_fixed_widths:
                # Pick smallest static width bucket >= max needed width
                max_wh = max(
                    max(320.0 / 48.0, crops[indices[ino]].shape[1] / float(max(1, crops[indices[ino]].shape[0])))
                    for ino in range(beg, end)
                )
                need_w = int(48 * max_wh)
                fw = next((w for w in self.rec_fixed_widths if w >= need_w), self.rec_fixed_widths[-1])
                batch, wh_list, max_wh_r = build_rec_batch_tensor(crops, indices, beg, end, fixed_width=fw)
                actual_b = end - beg
                if self.rec_fixed_batch and actual_b < self.rec_fixed_batch:
                    padded = np.zeros((self.rec_fixed_batch, 3, 48, fw), dtype=np.float32)
                    padded[:actual_b] = batch
                    batch = padded
            else:
                batch, wh_list, max_wh_r = build_rec_batch_tensor(crops, indices, beg, end)
                actual_b = end - beg

            fn = rec_q.get()
            try:
                idx, sc = fn(batch)
            finally:
                rec_q.put(fn)
            if actual_b < idx.shape[0]:
                idx = idx[:actual_b]
                sc = sc[:actual_b]
            line_res, _ = dec.decode(idx, sc, return_word_box=False, wh_ratio_list=wh_list, max_wh_ratio=max_wh_r, remove_duplicate=True)
            for rno, one in enumerate(line_res):
                results[indices[beg + rno]] = one
        return results

    def process_np(self, img: np.ndarray, lang: str) -> dict:
        h, w = img.shape[:2]
        slices = slice_image_np(img, self.slice_height, self.overlap)
        items: List[dict] = []

        if self.cross_slice_rec:
            pending_meta: List[Tuple[int, int, np.ndarray]] = []
            pending_crops: List[np.ndarray] = []
            for y_offset, crop in slices:
                if self.blank_fn(crop):
                    continue
                boxes = self._run_det(crop)
                if boxes is None or len(boxes) == 0:
                    continue
                crop_h = crop.shape[0]
                for b in boxes:
                    pending_meta.append((y_offset, crop_h, b))
                    pending_crops.append(get_rotate_crop_image(crop, copy.deepcopy(b)))
            if pending_crops:
                rec_out = self._recognize_crops(lang, pending_crops)
                for (y_offset, crop_h, poly), (txt, sc) in zip(pending_meta, rec_out):
                    txt = txt.strip()
                    scf = float(sc)
                    if scf < self.min_score or not ocr_engine.WebtoonOCREngine._is_valid_text(txt):
                        continue
                    gpoly = [[int(p[0]), int(p[1]) + y_offset] for p in poly]
                    xs = [p[0] for p in gpoly]
                    ys = [p[1] for p in gpoly]
                    ly1, ly2 = min(ys) - y_offset, max(ys) - y_offset
                    clipped = ((y_offset > 0) and (ly1 <= 10)) or ((y_offset + crop_h < h) and (ly2 >= crop_h - 10))
                    self._helper._merge_or_append({
                        "text": txt, "score": round(scf, 4),
                        "box": [min(xs), min(ys), max(xs), max(ys)],
                        "poly": gpoly, "clipped": clipped,
                    }, items)
        else:
            for y_offset, crop in slices:
                if self.blank_fn(crop):
                    continue
                boxes = self._run_det(crop)
                if boxes is None or len(boxes) == 0:
                    continue
                crop_h = crop.shape[0]
                crops = [get_rotate_crop_image(crop, copy.deepcopy(b)) for b in boxes]
                rec_out = self._recognize_crops(lang, crops)
                for poly, (txt, sc) in zip(boxes, rec_out):
                    txt = txt.strip()
                    scf = float(sc)
                    if scf < self.min_score or not ocr_engine.WebtoonOCREngine._is_valid_text(txt):
                        continue
                    gpoly = [[int(p[0]), int(p[1]) + y_offset] for p in poly]
                    xs = [p[0] for p in gpoly]
                    ys = [p[1] for p in gpoly]
                    ly1, ly2 = min(ys) - y_offset, max(ys) - y_offset
                    clipped = ((y_offset > 0) and (ly1 <= 10)) or ((y_offset + crop_h < h) and (ly2 >= crop_h - 10))
                    self._helper._merge_or_append({
                        "text": txt, "score": round(scf, 4),
                        "box": [min(xs), min(ys), max(xs), max(ys)],
                        "poly": gpoly, "clipped": clipped,
                    }, items)

        bubbles = self._helper._group_bubbles(items)
        return {"image_size": [w, h], "num_bubbles": len(bubbles), "bubbles": bubbles}

    def run_all(self, chapters: List[Dict[str, Any]], workers: int) -> Dict[str, List[dict]]:
        out: Dict[str, List[dict]] = {}
        for ch in chapters:
            imgs = [x[2] for x in ch["images"]]
            lang = ch["lang"]
            if workers <= 1:
                out[ch["id"]] = [self.process_np(im, lang) for im in imgs]
            else:
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    out[ch["id"]] = list(ex.map(lambda im: self.process_np(im, lang), imgs))
        return out


# ---------------------------------------------------------------------------
# Runner Builders (OpenVINO / ORT / NNCF)
# ---------------------------------------------------------------------------


def make_ov_det_runner_dynamic(
    core: ov.Core,
    model_or_path: Any,
    device: str,
    ov_cfg: Dict[str, Any],
    num_requests: int,
    *,
    limit_side_len: int = 736,
    width_governed: bool = True,
    max_h: int = 2240,
) -> Tuple[List[Callable], float]:
    model = core.read_model(model_or_path) if isinstance(model_or_path, str) else model_or_path
    t0 = time.perf_counter()
    compiled = core.compile_model(model, device, ov_cfg)
    compile_s = time.perf_counter() - t0
    post = DBPostProcess(thresh=0.3, box_thresh=0.5, max_candidates=1000, unclip_ratio=1.6, use_dilation=True, score_mode="fast")

    def _build_fn(req: ov.InferRequest):
        def _fn(crop_bgr: np.ndarray):
            h, w = crop_bgr.shape[:2]
            if width_governed:
                rh, rw = compute_det_dims_width_governed(h, w, limit_side_len=limit_side_len, max_h=max_h)
            else:
                rh, rw, _, _ = compute_det_dims_rapidocr_min(h, w, limit_side_len=limit_side_len, max_side_len=2000)
            blob = make_det_blob_fast(crop_bgr, rh, rw)
            req.infer([blob])
            preds = req.get_output_tensor(0).data.copy()
            boxes, scores = post(preds, (h, w))
            if boxes is not None and len(boxes) >= 1:
                boxes = sorted_boxes(boxes)
            return boxes, scores
        return _fn

    return [_build_fn(compiled.create_infer_request()) for _ in range(num_requests)], compile_s


def make_ov_det_runner_static(
    core: ov.Core,
    model_or_path: Any,
    device: str,
    ov_cfg: Dict[str, Any],
    num_requests: int,
    *,
    buckets_h: Sequence[int] = STATIC_DET_BUCKETS,
    target_w: int = 736,
    limit_side_len: int = 736,
) -> Tuple[List[Callable], float]:
    compiled_by_b: Dict[int, ov.CompiledModel] = {}
    t0 = time.perf_counter()
    for bh in buckets_h:
        if isinstance(model_or_path, str):
            m = core.read_model(model_or_path)
        else:
            m = model_or_path.clone()
        m.reshape([1, 3, bh, target_w])
        compiled_by_b[bh] = core.compile_model(m, device, ov_cfg)
    compile_s = time.perf_counter() - t0
    post = DBPostProcess(thresh=0.3, box_thresh=0.5, max_candidates=1000, unclip_ratio=1.6, use_dilation=True, score_mode="fast")

    def _build_fn(req_map: Dict[int, ov.InferRequest]):
        def _fn(crop_bgr: np.ndarray):
            h, w = crop_bgr.shape[:2]
            blob, nh, nw, bh = make_static_letterbox_det_blob(crop_bgr, target_w, buckets_h, limit_side_len=limit_side_len)
            req = req_map[bh]
            req.infer([blob])
            preds = req.get_output_tensor(0).data[:, :, :nh, :nw].copy()
            boxes, scores = post(preds, (h, w))
            if boxes is not None and len(boxes) >= 1:
                boxes = sorted_boxes(boxes)
            return boxes, scores
        return _fn

    fns = []
    for _ in range(num_requests):
        rmap = {bh: cm.create_infer_request() for bh, cm in compiled_by_b.items()}
        fns.append(_build_fn(rmap))
    return fns, compile_s


def make_ov_rec_runners(
    core: ov.Core,
    device: str,
    ov_cfg: Dict[str, Any],
    num_requests: int,
    *,
    static_widths: Optional[Sequence[int]] = None,
    static_batch: int = 6,
) -> Tuple[Dict[str, List[Callable]], float]:
    out: Dict[str, List[Callable]] = {}
    t0 = time.perf_counter()
    for lang, xml_path in (("ch", REC_CH_XML), ("korean", REC_KR_XML)):
        if static_widths:
            comp_map = {}
            for fw in static_widths:
                m = core.read_model(xml_path)
                m.reshape([static_batch, 3, 48, fw])
                comp_map[fw] = core.compile_model(m, device, ov_cfg)

            def _build_static_rec(rmap):
                def _fn(batch: np.ndarray):
                    fw = batch.shape[3]
                    req = rmap[fw]
                    req.infer([batch])
                    preds = req.get_output_tensor(0).data
                    return fast_argmax_scores(preds)
                return _fn

            out[lang] = [_build_static_rec({fw: cm.create_infer_request() for fw, cm in comp_map.items()}) for _ in range(num_requests)]
        else:
            m = core.read_model(xml_path)
            cm = core.compile_model(m, device, ov_cfg)

            def _build_dyn_rec(req: ov.InferRequest):
                def _fn(batch: np.ndarray):
                    req.infer([batch])
                    preds = req.get_output_tensor(0).data
                    return fast_argmax_scores(preds)
                return _fn

            out[lang] = [_build_dyn_rec(cm.create_infer_request()) for _ in range(num_requests)]
    return out, time.perf_counter() - t0


def make_ort_det_runners(
    onnx_path: str,
    providers: List[Any],
    num_slots: int,
    *,
    intra_threads: int = 2,
    inter_threads: int = 1,
    limit_side_len: int = 736,
    use_static: bool = False,
    buckets_h: Sequence[int] = STATIC_DET_BUCKETS,
    target_w: int = 736,
) -> Tuple[List[Callable], float]:
    so = ort.SessionOptions()
    so.intra_op_num_threads = intra_threads
    so.inter_op_num_threads = inter_threads
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    t0 = time.perf_counter()
    sess = ort.InferenceSession(onnx_path, sess_options=so, providers=providers)
    compile_s = time.perf_counter() - t0
    inp_name = sess.get_inputs()[0].name
    post = DBPostProcess(thresh=0.3, box_thresh=0.5, max_candidates=1000, unclip_ratio=1.6, use_dilation=True, score_mode="fast")
    lock = threading.Lock() if use_static else None

    def _build_fn():
        def _fn(crop_bgr: np.ndarray):
            h, w = crop_bgr.shape[:2]
            if use_static:
                blob, nh, nw, _bh = make_static_letterbox_det_blob(crop_bgr, target_w, buckets_h, limit_side_len=limit_side_len)
                if lock:
                    with lock:
                        preds = sess.run(None, {inp_name: blob})[0][:, :, :nh, :nw]
                else:
                    preds = sess.run(None, {inp_name: blob})[0][:, :, :nh, :nw]
            else:
                rh, rw = compute_det_dims_width_governed(h, w, limit_side_len=limit_side_len)
                blob = make_det_blob_fast(crop_bgr, rh, rw)
                preds = sess.run(None, {inp_name: blob})[0]
            boxes, scores = post(preds, (h, w))
            if boxes is not None and len(boxes) >= 1:
                boxes = sorted_boxes(boxes)
            return boxes, scores
        return _fn

    return [_build_fn() for _ in range(num_slots)], compile_s


def make_ort_rec_runners(
    onnx_paths: Dict[str, str],
    providers: List[Any],
    num_slots: int,
    *,
    intra_threads: int = 2,
    inter_threads: int = 1,
) -> Tuple[Dict[str, List[Callable]], float]:
    out: Dict[str, List[Callable]] = {}
    t0 = time.perf_counter()
    for lang, key in (("ch", "ch_rec"), ("korean", "korean_rec")):
        so = ort.SessionOptions()
        so.intra_op_num_threads = intra_threads
        so.inter_op_num_threads = inter_threads
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess = ort.InferenceSession(onnx_paths[key], sess_options=so, providers=providers)
        inp_name = sess.get_inputs()[0].name

        def _make_fn(s, in_n):
            def _fn(batch: np.ndarray):
                preds = s.run(None, {in_n: batch})[0]
                return fast_argmax_scores(preds)
            return _fn

        out[lang] = [_make_fn(sess, inp_name) for _ in range(num_slots)]
    return out, time.perf_counter() - t0


def quantize_det_in_memory_int8(chapters: List[Dict[str, Any]], subset_size: int = 24) -> Tuple[ov.Model, float]:
    if nncf is None:
        raise RuntimeError("nncf not installed")
    calib_blobs: List[np.ndarray] = []
    for ch in chapters:
        for _name, _raw, img in ch["images"]:
            if len(calib_blobs) >= subset_size:
                break
            rh, rw = compute_det_dims_width_governed(img.shape[0], img.shape[1], limit_side_len=736)
            calib_blobs.append(make_det_blob_fast(img, rh, rw))
        if len(calib_blobs) >= subset_size:
            break

    core = ov.Core()
    det_model = core.read_model(DET_XML)
    t0 = time.perf_counter()
    dataset = nncf.Dataset(calib_blobs, lambda x: x)
    q_model = nncf.quantize(
        det_model,
        dataset,
        subset_size=len(calib_blobs),
        preset=nncf.QuantizationPreset.MIXED,
    )
    return q_model, time.perf_counter() - t0


# ---------------------------------------------------------------------------
# Baseline Runners using Actual Existing WebtoonOCREngine
# ---------------------------------------------------------------------------


def run_existing_engine_baseline(
    chapters: List[Dict[str, Any]],
    tmp_cache: str,
    *,
    workers: int = 1,
    num_threads: int = 8,
) -> Tuple[Dict[str, List[dict]], float, float, float]:
    ocr_engine.clear_openvino_caches()
    orig_get_core = ocr_engine._get_ov_core
    core_holder: List[ov.Core] = []

    def _tmp_get_core(_cd: str) -> ov.Core:
        if not core_holder:
            c = ov.Core()
            c.set_property({"CACHE_DIR": tmp_cache})
            core_holder.append(c)
        return core_holder[0]

    ocr_engine._get_ov_core = _tmp_get_core
    try:
        t_init0 = time.perf_counter()
        engines_by_lang: Dict[str, List[ocr_engine.WebtoonOCREngine]] = {}
        for lang in ("korean", "ch"):
            engines_by_lang[lang] = [
                ocr_engine.WebtoonOCREngine(ocr_engine.OCRConfig(lang=lang, device="CPU", precision="f16", num_threads=num_threads))
                for _ in range(workers)
            ]
        init_s = time.perf_counter() - t_init0

        # Warmup 1 image per lang
        w_img = chapters[0]["images"][0][2]
        for lang in ("korean", "ch"):
            _ = engines_by_lang[lang][0].ocr(w_img)

        gc.collect()
        results: Dict[str, List[dict]] = {}
        with PeakRSSMonitor() as rss:
            t0 = time.perf_counter()
            for ch in chapters:
                lang = ch["lang"]
                eng_list = engines_by_lang[lang]
                imgs = [x[2] for x in ch["images"]]
                if workers <= 1:
                    eng = eng_list[0]
                    ch_res = []
                    for im in imgs:
                        ch_res.append(_process_existing_np(eng, im))
                    results[ch["id"]] = ch_res
                else:
                    q: queue.Queue = queue.Queue()
                    for e in eng_list:
                        q.put(e)

                    def _one(im_arr: np.ndarray) -> dict:
                        e = q.get()
                        try:
                            return _process_existing_np(e, im_arr)
                        finally:
                            q.put(e)

                    with ThreadPoolExecutor(max_workers=workers) as ex:
                        results[ch["id"]] = list(ex.map(_one, imgs))
            wall_s = time.perf_counter() - t0
        return results, wall_s, init_s, rss.peak_mb
    finally:
        ocr_engine._get_ov_core = orig_get_core
        ocr_engine.clear_openvino_caches()


def _process_existing_np(eng: ocr_engine.WebtoonOCREngine, img: np.ndarray) -> dict:
    h, w = img.shape[:2]
    slices = eng._slice_image(img)
    items: List[dict] = []
    for y_offset, crop in slices:
        if eng._is_flat_blank_slice(crop):
            continue
        crop_h = crop.shape[0]
        with eng._infer_lock:
            res = eng.ocr(crop)
        if not res.txts:
            continue
        for poly, txt, sc in zip(res.boxes, res.txts, res.scores):
            txt = txt.strip()
            scf = float(sc)
            if scf < eng.cfg.min_score or not eng._is_valid_text(txt):
                continue
            gpoly = [[int(p[0]), int(p[1]) + y_offset] for p in poly]
            xs = [p[0] for p in gpoly]
            ys = [p[1] for p in gpoly]
            ly1, ly2 = min(ys) - y_offset, max(ys) - y_offset
            clipped = ((y_offset > 0) and (ly1 <= 10)) or ((y_offset + crop_h < h) and (ly2 >= crop_h - 10))
            eng._merge_or_append({
                "text": txt, "score": round(scf, 4),
                "box": [min(xs), min(ys), max(xs), max(ys)],
                "poly": gpoly, "clipped": clipped,
            }, items)
    bubbles = eng._group_bubbles(items)
    return {"image_size": [w, h], "num_bubbles": len(bubbles), "bubbles": bubbles}


# ---------------------------------------------------------------------------
# Benchmark Harness
# ---------------------------------------------------------------------------


def record_run(
    rows: List[dict],
    name: str,
    category: str,
    total_imgs: int,
    base_wall_s: float,
    baseline_results: Dict[str, List[dict]],
    cand_results: Dict[str, List[dict]],
    wall_s: float,
    cold_s: float,
    warm_s: Optional[float],
    peak_mb: float,
    cl_cache_cnt: int,
    blob_cnt: int,
    notes: str = "",
) -> None:
    parity = evaluate_parity(baseline_results, cand_results)
    speedup = base_wall_s / max(0.001, wall_s)
    ips = total_imgs / max(0.001, wall_s)
    ok_parity = (
        parity["char_parity_f1_pct"] >= 98.0
        and parity["box_recall_pct"] >= 98.0
        and all(v["char_f1_pct"] >= 97.5 for v in parity["per_lang"].values())
    )
    row = {
        "name": name,
        "category": category,
        "status": "PASS" if ok_parity else "LOW_PARITY",
        "wall_s": round(wall_s, 3),
        "speedup_x": round(speedup, 2),
        "img_per_s": round(ips, 2),
        "cold_s": round(cold_s, 3),
        "warm_s": round(warm_s, 3) if warm_s is not None else None,
        "peak_ram_mb": round(peak_mb, 1),
        "cl_cache": cl_cache_cnt,
        "blobs": blob_cnt,
        "parity": parity,
        "notes": notes,
    }
    rows.append(row)
    p = parity
    pl = p["per_lang"]
    warm_str = f"{warm_s:.2f}s" if warm_s is not None else "n/a"
    print(
        f"[{row['status']:10s}] {name:34s} | {wall_s:6.2f}s | {speedup:5.2f}x | {ips:5.2f} img/s | "
        f"Recall={p['box_recall_pct']:5.1f}% F1={p['char_parity_f1_pct']:5.1f}% "
        f"(KR={pl['KR']['char_f1_pct']:.1f} CN={pl['CN']['char_f1_pct']:.1f} EN={pl['EN']['char_f1_pct']:.1f}) | "
        f"dBub={p['bubble_delta_pct']:+5.1f}% | RAM={peak_mb:6.0f}MB | cold={cold_s:.2f}s warm={warm_str} | cl={cl_cache_cnt}",
        flush=True,
    )


def run_modular_candidate(
    rows: List[dict],
    name: str,
    category: str,
    chapters: List[Dict[str, Any]],
    total_imgs: int,
    base_wall_s: float,
    baseline_results: Dict[str, List[dict]],
    workers: int,
    build_fn: Callable[[str], Tuple[FastModularPipeline, float]],
    *,
    measure_warm: bool = False,
    notes: str = "",
) -> None:
    with tempfile.TemporaryDirectory(prefix=f"sflow_bench_{name}_") as tmp_cache:
        try:
            pipe, cold_s = build_fn(tmp_cache)
            warm_s: Optional[float] = None
            if measure_warm:
                gc.collect()
                pipe2, warm_s = build_fn(tmp_cache)
                del pipe2
            # Warmup 1 KR & 1 EN/CN image
            _ = pipe.process_np(chapters[0]["images"][0][2], "korean")
            _ = pipe.process_np(chapters[1]["images"][0][2], "ch")
            gc.collect()
            with PeakRSSMonitor() as rss:
                t0 = time.perf_counter()
                cand_results = pipe.run_all(chapters, workers=workers)
                wall_s = time.perf_counter() - t0
            cl_cnt, blob_cnt = count_cache_files(tmp_cache)
            record_run(
                rows, name, category, total_imgs, base_wall_s, baseline_results, cand_results,
                wall_s, cold_s, warm_s, rss.peak_mb, cl_cnt, blob_cnt, notes=notes,
            )
            del pipe
            gc.collect()
        except Exception as exc:
            print(f"[ERROR     ] {name:34s} | {type(exc).__name__}: {exc}")
            rows.append({
                "name": name, "category": category, "status": "ERROR", "error": str(exc), "notes": notes,
            })


def write_reports(rows: List[dict], hw_info: dict, meta: dict) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = REPORT_DIR / "ocr_matrix_results.json"
    md_path = REPORT_DIR / "ocr_matrix_results.md"

    payload = {"hardware": hw_info, "meta": meta, "results": rows}
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# ScanFlow Studio OCR Benchmark Matrix Results",
        "",
        f"- **CPU:** {hw_info['cpu']} ({hw_info['physical_cores']}c / {hw_info['logical_cores']}t)",
        f"- **RAM:** {hw_info['ram_gb']} GB",
        f"- **OpenVINO:** {hw_info['openvino']} | Devices: `{hw_info['ov_devices']}`",
        f"- **ONNX Runtime:** {hw_info['onnxruntime']} | Providers: `{hw_info['ort_providers']}`",
        f"- **NNCF:** {hw_info['nncf']}",
        f"- **Corpus:** 3 real chapters — KR (29 imgs), CN (32 imgs), EN (31 imgs) = **{meta['total_images']} images**, {meta['base_bubbles']} baseline bubbles",
        f"- **Models mutated:** `{meta['models_mutated']}`",
        "",
        "| Candidate | Category | Status | Wall (s) | Speedup | img/s | Box Recall | Char F1 | KR/CN/EN F1 | ΔBubbles | Peak RAM | Cold / Warm | `.cl_cache` | Notes |",
        "|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---|---:|---|",
    ]
    for r in rows:
        if r["status"] == "ERROR":
            lines.append(f"| `{r['name']}` | {r['category']} | ERROR | - | - | - | - | - | - | - | - | - | - | {r.get('error','')[:80]} |")
            continue
        p = r["parity"]
        pl = p["per_lang"]
        cw = f"{r['cold_s']:.2f}s / {r['warm_s']:.2f}s" if r["warm_s"] is not None else f"{r['cold_s']:.2f}s / -"
        lines.append(
            f"| `{r['name']}` | {r['category']} | **{r['status']}** | {r['wall_s']:.2f} | **{r['speedup_x']:.2f}x** | "
            f"{r['img_per_s']:.2f} | {p['box_recall_pct']:.1f}% | {p['char_parity_f1_pct']:.1f}% | "
            f"{pl['KR']['char_f1_pct']:.1f} / {pl['CN']['char_f1_pct']:.1f} / {pl['EN']['char_f1_pct']:.1f} | "
            f"{p['bubble_delta_pct']:+.1f}% | {r['peak_ram_mb']:.0f} MB | {cw} | {r['cl_cache']} | {r['notes']} |"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nSaved JSON -> {json_path}\nSaved MD   -> {md_path}")


def main() -> None:
    snap_before = snapshot_models_dir()
    core_probe = ov.Core()
    hw_info = {
        "cpu": core_probe.get_property("CPU", "FULL_DEVICE_NAME"),
        "physical_cores": psutil.cpu_count(logical=False),
        "logical_cores": os.cpu_count(),
        "ram_gb": round(psutil.virtual_memory().total / (1024 ** 3), 2),
        "openvino": ov.__version__,
        "ov_devices": list(core_probe.available_devices),
        "onnxruntime": getattr(ort, "__version__", "not installed") if ort else "not installed",
        "ort_providers": list(ort.get_available_providers()) if ort else [],
        "nncf": getattr(nncf, "__version__", "not installed") if nncf else "not installed",
    }
    print("Hardware:", json.dumps(hw_info, indent=2))
    print("Loading 3 real chapters (KR/CN/EN) strictly in-memory...")
    chapters = load_chapters_in_memory()
    total_imgs = sum(len(ch["images"]) for ch in chapters)
    print(f"Loaded {total_imgs} images across KR/CN/EN.\n")
    ctc_decoders = load_ctc_decoders()
    onnx_paths = get_rapidocr_onnx_paths()
    rows: List[dict] = []

    def _new_core(cache_dir: str) -> ov.Core:
        c = ov.Core()
        c.set_property({"CACHE_DIR": cache_dir})
        return c

    # ------------------------------------------------------------------
    # Baselines
    # ------------------------------------------------------------------
    with tempfile.TemporaryDirectory(prefix="sflow_b0_") as tc0:
        b0_res, b0_wall, b0_init, b0_ram = run_existing_engine_baseline(chapters, tc0, workers=1, num_threads=8)
        cl0, bl0 = count_cache_files(tc0)
    record_run(
        rows, "B0_baseline_cpu_1w", "Baseline", total_imgs, b0_wall, b0_res, b0_res,
        b0_wall, b0_init, None, b0_ram, cl0, bl0, notes="Current WebtoonOCREngine 1w t=8",
    )

    with tempfile.TemporaryDirectory(prefix="sflow_b1_") as tc1:
        b1_res, b1_wall, b1_init, b1_ram = run_existing_engine_baseline(chapters, tc1, workers=2, num_threads=4)
        cl1, bl1 = count_cache_files(tc1)
    record_run(
        rows, "B1_baseline_stage_2w", "Baseline", total_imgs, b0_wall, b0_res, b1_res,
        b1_wall, b1_init, None, b1_ram, cl1, bl1, notes="Current ocr_stage 2w shared stream=1",
    )

    # ------------------------------------------------------------------
    # 1A. OpenVINO CPU Tuned (using fast blob + RapidOCR-like min resize to isolate CPU tuning)
    # ------------------------------------------------------------------
    def _cpu_builder(workers: int, threads: int, ov_cfg: dict, *, width_gov: bool = False, blank_fn=is_blank_slice_flat, limit: int = 736, rec_batch: int = 6, cross_slice: bool = False, overlap: int = 200, ratio_jump: float = 0.0, det_model_override: Any = None):
        def _build(cache_dir: str):
            c = _new_core(cache_dir)
            det_src = det_model_override if det_model_override is not None else DET_XML
            det_fns, d_s = make_ov_det_runner_dynamic(
                c, det_src, "CPU", ov_cfg, workers, limit_side_len=limit, width_governed=width_gov,
            )
            rec_fns, r_s = make_ov_rec_runners(c, "CPU", ov_cfg, workers)
            pipe = FastModularPipeline(
                det_runners=det_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders,
                blank_fn=blank_fn, det_limit_side_len=limit, use_width_governed_det=width_gov,
                rec_batch_num=rec_batch, cross_slice_rec=cross_slice, overlap=overlap,
                ratio_jump_split=ratio_jump,
            )
            return pipe, d_s + r_s
        return _build

    for cname, w, th, cfg, note in [
        ("A1_ov_cpu_2w_s2_t8", 2, 8, {"NUM_STREAMS": 2, "INFERENCE_NUM_THREADS": 8, "INFERENCE_PRECISION_HINT": "f16"}, "LLM-safe CPU budget"),
        ("A2_ov_cpu_4w_s4_t12", 4, 12, {"NUM_STREAMS": 4, "INFERENCE_NUM_THREADS": 12, "INFERENCE_PRECISION_HINT": "f16"}, "4 streams / 12t"),
        ("A3_ov_cpu_6w_throughput_t12", 6, 12, {"PERFORMANCE_HINT": "THROUGHPUT", "INFERENCE_NUM_THREADS": 12, "INFERENCE_PRECISION_HINT": "f16"}, "THROUGHPUT hint (6 streams)"),
        ("A4_ov_cpu_8w_s8_t14", 8, 14, {"NUM_STREAMS": 8, "INFERENCE_NUM_THREADS": 14, "INFERENCE_PRECISION_HINT": "f16"}, "8 streams / 14t"),
        ("A5_ov_cpu_6w_fp32_explicit", 6, 12, {"NUM_STREAMS": 6, "INFERENCE_NUM_THREADS": 12, "INFERENCE_PRECISION_HINT": "f32"}, "Explicit FP32"),
        ("A6_ov_cpu_6w_bf16_hint", 6, 12, {"NUM_STREAMS": 6, "INFERENCE_NUM_THREADS": 12, "INFERENCE_PRECISION_HINT": "bf16"}, "BF16 hint check"),
    ]:
        run_modular_candidate(rows, cname, "1A-OV-CPU", chapters, total_imgs, b0_wall, b0_res, w, _cpu_builder(w, th, cfg), notes=note)

    # ------------------------------------------------------------------
    # 1B. OpenVINO GPU (Static buckets + LATENCY hint -> zero .cl_cache!)
    # ------------------------------------------------------------------
    if "GPU" in hw_info["ov_devices"]:
        def _build_gpu_full(cache_dir: str):
            c = _new_core(cache_dir)
            g_cfg = {"PERFORMANCE_HINT": "LATENCY", "INFERENCE_PRECISION_HINT": "f16"}
            det_fns, d_s = make_ov_det_runner_static(c, DET_XML, "GPU", g_cfg, 2, buckets_h=STATIC_DET_BUCKETS, target_w=736, limit_side_len=736)
            rec_fns, r_s = make_ov_rec_runners(c, "GPU", g_cfg, 2, static_widths=STATIC_REC_WIDTH_BUCKETS, static_batch=6)
            pipe = FastModularPipeline(
                det_runners=det_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders,
                use_static_det=True, rec_batch_num=6, rec_fixed_widths=STATIC_REC_WIDTH_BUCKETS, rec_fixed_batch=6,
            )
            return pipe, d_s + r_s

        run_modular_candidate(rows, "B2_ov_gpu_full_static", "1B-OV-GPU", chapters, total_imgs, b0_wall, b0_res, 2, _build_gpu_full, measure_warm=True, notes="Static det+rec LATENCY")

        def _build_gpu_hybrid(cache_dir: str):
            c = _new_core(cache_dir)
            g_cfg = {"PERFORMANCE_HINT": "LATENCY", "INFERENCE_PRECISION_HINT": "f16"}
            c_cfg = {"NUM_STREAMS": 4, "INFERENCE_NUM_THREADS": 10}
            det_fns, d_s = make_ov_det_runner_static(c, DET_XML, "GPU", g_cfg, 2, buckets_h=STATIC_DET_BUCKETS, target_w=736, limit_side_len=736)
            rec_fns, r_s = make_ov_rec_runners(c, "CPU", c_cfg, 4)
            pipe = FastModularPipeline(det_runners=det_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders, use_static_det=True, rec_batch_num=6)
            return pipe, d_s + r_s

        run_modular_candidate(rows, "B3_ov_hybrid_gpu_det_cpu_rec_4w", "1B-OV-GPU", chapters, total_imgs, b0_wall, b0_res, 4, _build_gpu_hybrid, measure_warm=True, notes="GPU static det + CPU rec")

    # ------------------------------------------------------------------
    # 1C. OpenVINO NPU (Intel AI Boost static buckets -> zero iGPU contention!)
    # ------------------------------------------------------------------
    if "NPU" in hw_info["ov_devices"]:
        def _build_npu_hybrid(workers: int, cpu_threads: int, cpu_streams: int, *, cross_slice: bool = False, rec_batch: int = 6, blank_fn=is_blank_slice_flat, overlap: int = 200, ratio_jump: float = 0.0, limit: int = 736, det_model_override: Any = None):
            def _build(cache_dir: str):
                c = _new_core(cache_dir)
                n_cfg = {"PERFORMANCE_HINT": "LATENCY"}
                c_cfg = {"NUM_STREAMS": cpu_streams, "INFERENCE_NUM_THREADS": cpu_threads}
                det_src = det_model_override if det_model_override is not None else DET_XML
                det_fns, d_s = make_ov_det_runner_static(c, det_src, "NPU", n_cfg, 2, buckets_h=STATIC_DET_BUCKETS, target_w=736, limit_side_len=limit)
                rec_fns, r_s = make_ov_rec_runners(c, "CPU", c_cfg, workers)
                pipe = FastModularPipeline(
                    det_runners=det_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders,
                    blank_fn=blank_fn, use_static_det=True, det_limit_side_len=limit,
                    rec_batch_num=rec_batch, cross_slice_rec=cross_slice, overlap=overlap,
                    ratio_jump_split=ratio_jump,
                )
                return pipe, d_s + r_s
            return _build

        run_modular_candidate(rows, "C1_ov_hybrid_npu_det_cpu_rec_4w", "1C-OV-NPU", chapters, total_imgs, b0_wall, b0_res, 4, _build_npu_hybrid(4, 12, 4), measure_warm=True, notes="NPU static det + CPU rec")

        def _build_hetero_npu_cpu(workers: int, npu_slots: int, cpu_det_slots: int, cpu_threads: int, *, cross_slice: bool = False, rec_batch: int = 6, blank_fn=is_blank_slice_flat, overlap: int = 200, ratio_jump: float = 0.0, limit: int = 736):
            def _build(cache_dir: str):
                c = _new_core(cache_dir)
                n_cfg = {"PERFORMANCE_HINT": "LATENCY"}
                c_det_cfg = {"NUM_STREAMS": cpu_det_slots, "INFERENCE_NUM_THREADS": cpu_threads}
                c_rec_cfg = {"NUM_STREAMS": workers, "INFERENCE_NUM_THREADS": cpu_threads}
                npu_fns, d_n = make_ov_det_runner_static(c, DET_XML, "NPU", n_cfg, npu_slots, buckets_h=STATIC_DET_BUCKETS, target_w=736, limit_side_len=limit)
                cpu_fns, d_c = make_ov_det_runner_dynamic(c, DET_XML, "CPU", c_det_cfg, cpu_det_slots, limit_side_len=limit, width_governed=True)
                rec_fns, r_s = make_ov_rec_runners(c, "CPU", c_rec_cfg, workers)
                pipe = FastModularPipeline(
                    det_runners=npu_fns + cpu_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders,
                    blank_fn=blank_fn, use_static_det=True, det_limit_side_len=limit,
                    rec_batch_num=rec_batch, cross_slice_rec=cross_slice, overlap=overlap,
                    ratio_jump_split=ratio_jump,
                )
                return pipe, d_n + d_c + r_s
            return _build

        run_modular_candidate(rows, "C2_ov_hetero_npu_plus_cpu_det_6w", "1C-OV-NPU", chapters, total_imgs, b0_wall, b0_res, 6, _build_hetero_npu_cpu(6, 2, 4, 12), measure_warm=True, notes="2 NPU + 4 CPU det + 6 CPU rec")

    # ------------------------------------------------------------------
    # 1D. ONNX Runtime (CPU / DirectML / OpenVINO EP)
    # ------------------------------------------------------------------
    if ort is not None:
        provs = ort.get_available_providers()
        if "CPUExecutionProvider" in provs:
            def _build_ort_cpu(_cache_dir: str):
                det_fns, d_s = make_ort_det_runners(onnx_paths["det"], ["CPUExecutionProvider"], 6, intra_threads=2, inter_threads=1)
                rec_fns, r_s = make_ort_rec_runners(onnx_paths, ["CPUExecutionProvider"], 6, intra_threads=2, inter_threads=1)
                pipe = FastModularPipeline(det_runners=det_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders, rec_batch_num=6)
                return pipe, d_s + r_s

            run_modular_candidate(rows, "D1_ort_cpu_6w", "1D-ORT", chapters, total_imgs, b0_wall, b0_res, 6, _build_ort_cpu, notes="ORT CPU 6w intra=2")

        if "DmlExecutionProvider" in provs:
            def _build_ort_dml(_cache_dir: str):
                det_fns, d_s = make_ort_det_runners(onnx_paths["det"], ["DmlExecutionProvider", "CPUExecutionProvider"], 4, intra_threads=2, use_static=True)
                rec_fns, r_s = make_ort_rec_runners(onnx_paths, ["CPUExecutionProvider"], 4, intra_threads=3)
                pipe = FastModularPipeline(det_runners=det_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders, use_static_det=True, rec_batch_num=6)
                return pipe, d_s + r_s

            run_modular_candidate(rows, "D2_ort_dml_hybrid_4w", "1D-ORT", chapters, total_imgs, b0_wall, b0_res, 4, _build_ort_dml, notes="DirectML static det + CPU rec")

        if "OpenVINOExecutionProvider" in provs:
            def _build_ort_ov(_cache_dir: str):
                det_fns, d_s = make_ort_det_runners(onnx_paths["det"], ["OpenVINOExecutionProvider", "CPUExecutionProvider"], 4, intra_threads=2)
                rec_fns, r_s = make_ort_rec_runners(onnx_paths, ["OpenVINOExecutionProvider", "CPUExecutionProvider"], 4, intra_threads=2)
                pipe = FastModularPipeline(det_runners=det_fns, rec_runners=rec_fns, ctc_decoders=ctc_decoders, rec_batch_num=6)
                return pipe, d_s + r_s

            run_modular_candidate(rows, "D3_ort_openvino_ep_4w", "1D-ORT", chapters, total_imgs, b0_wall, b0_res, 4, _build_ort_ov, notes="ORT OpenVINO EP 4w")

    # ------------------------------------------------------------------
    # 1E. Model Precision / In-Memory NNCF INT8 PTQ (NEVER writes models_ov/)
    # ------------------------------------------------------------------
    if nncf is not None:
        try:
            q_det_model, q_time = quantize_det_in_memory_int8(chapters, subset_size=24)
            print(f"In-memory NNCF INT8 det quantized in {q_time:.2f}s (models_ov untouched)")
            run_modular_candidate(
                rows, "E1_ov_int8_det_cpu_6w", "1E-INT8", chapters, total_imgs, b0_wall, b0_res, 6,
                _cpu_builder(6, 12, {"NUM_STREAMS": 6, "INFERENCE_NUM_THREADS": 12}, width_gov=True, det_model_override=q_det_model),
                notes=f"In-mem INT8 det (PTQ {q_time:.1f}s) + FP16 rec",
            )
            if "NPU" in hw_info["ov_devices"]:
                run_modular_candidate(
                    rows, "E2_ov_int8_det_npu_hybrid_4w", "1E-INT8", chapters, total_imgs, b0_wall, b0_res, 4,
                    _build_npu_hybrid(4, 12, 4, det_model_override=q_det_model),
                    notes="In-mem INT8 det NPU + FP16 rec CPU",
                )
        except Exception as exc:
            print(f"[ERROR     ] NNCF INT8 PTQ: {exc}")
            rows.append({"name": "E1_ov_int8_det_cpu_6w", "category": "1E-INT8", "status": "ERROR", "error": str(exc)})

    # ------------------------------------------------------------------
    # 2. Algorithmic & Pipeline Ablations (on 6w CPU for apples-to-apples)
    # ------------------------------------------------------------------
    base_tp_cfg = {"NUM_STREAMS": 6, "INFERENCE_NUM_THREADS": 12}
    # Standalone pre-filter check (verify 0% bubble loss!)
    skipped_old = sum(1 for ch in chapters for _n, _r, im in ch["images"] for _, cr in slice_image_np(im) if is_blank_slice_flat(cr))
    skipped_new = sum(1 for ch in chapters for _n, _r, im in ch["images"] for _, cr in slice_image_np(im) if is_blank_slice_gradient_safe(cr))
    print(f"\nPre-filter slices skipped: flat={skipped_old} vs gradient_safe={skipped_new} / {sum(len(slice_image_np(im)) for ch in chapters for _, _, im in ch['images'])}")

    run_modular_candidate(rows, "F1_algo_prefilter_grad_safe", "2-Algo", chapters, total_imgs, b0_wall, b0_res, 6, _cpu_builder(6, 12, base_tp_cfg, blank_fn=is_blank_slice_gradient_safe), notes=f"Skipped {skipped_new} slices")
    run_modular_candidate(rows, "F2_algo_fast_blob_width_det_736", "2-Algo", chapters, total_imgs, b0_wall, b0_res, 6, _cpu_builder(6, 12, base_tp_cfg, width_gov=True, limit=736), notes="Width-governed 736 + blob")
    run_modular_candidate(rows, "F2b_algo_width_det_736_ov120", "2-Algo", chapters, total_imgs, b0_wall, b0_res, 6, _cpu_builder(6, 12, base_tp_cfg, width_gov=True, limit=736, overlap=120), notes="Overlap=120 vs 200")
    run_modular_candidate(rows, "F3_algo_fast_blob_width_det_640", "2-Algo", chapters, total_imgs, b0_wall, b0_res, 6, _cpu_builder(6, 12, base_tp_cfg, width_gov=True, limit=640), notes="Width-governed 640")
    run_modular_candidate(rows, "F4_algo_fast_blob_width_det_960", "2-Algo", chapters, total_imgs, b0_wall, b0_res, 6, _cpu_builder(6, 12, base_tp_cfg, width_gov=True, limit=960), notes="Width-governed 960")
    run_modular_candidate(rows, "F5_algo_rec_batch16_cross_slice", "2-Algo", chapters, total_imgs, b0_wall, b0_res, 6, _cpu_builder(6, 12, base_tp_cfg, width_gov=True, rec_batch=16, cross_slice=True, ratio_jump=2.0), notes="rec_batch=16 cross-slice")
    run_modular_candidate(rows, "F6_algo_rec_batch24_cross_slice", "2-Algo", chapters, total_imgs, b0_wall, b0_res, 6, _cpu_builder(6, 12, base_tp_cfg, width_gov=True, rec_batch=24, cross_slice=True, ratio_jump=2.0), notes="rec_batch=24 cross-slice")

    # ------------------------------------------------------------------
    # 3. Combined Winning Stacks
    # ------------------------------------------------------------------
    run_modular_candidate(
        rows, "W1_combined_ov_cpu_6w", "3-Combined", chapters, total_imgs, b0_wall, b0_res, 6,
        _cpu_builder(6, 12, {"NUM_STREAMS": 6, "INFERENCE_NUM_THREADS": 12}, width_gov=True, blank_fn=is_blank_slice_gradient_safe, limit=736, rec_batch=16, cross_slice=True, overlap=200, ratio_jump=2.0),
        notes="Algo+6w CPU streams=6 t=12",
    )
    if "NPU" in hw_info["ov_devices"]:
        run_modular_candidate(
            rows, "W2_combined_npu_hybrid_4w", "3-Combined", chapters, total_imgs, b0_wall, b0_res, 4,
            _build_npu_hybrid(4, 12, 4, cross_slice=True, rec_batch=16, blank_fn=is_blank_slice_gradient_safe, overlap=200, ratio_jump=2.0, limit=736),
            measure_warm=True,
            notes="Algo+NPU det + 4w CPU rec",
        )
        run_modular_candidate(
            rows, "W2_llm_safe_npu_hybrid_3w", "3-Combined", chapters, total_imgs, b0_wall, b0_res, 3,
            _build_npu_hybrid(3, 8, 3, cross_slice=True, rec_batch=16, blank_fn=is_blank_slice_gradient_safe, overlap=200, ratio_jump=2.0, limit=736),
            notes="LLM-safe: NPU det + 3w/8t CPU rec",
        )
        run_modular_candidate(
            rows, "W3_combined_hetero_npu_cpu_6w", "3-Combined", chapters, total_imgs, b0_wall, b0_res, 6,
            _build_hetero_npu_cpu(6, 2, 4, 12, cross_slice=True, rec_batch=16, blank_fn=is_blank_slice_gradient_safe, overlap=200, ratio_jump=2.0, limit=736),
            measure_warm=True,
            notes="Algo+2 NPU+4 CPU det+6 CPU rec",
        )

    snap_after = snapshot_models_dir()
    mutated = (snap_before != snap_after)
    assert not mutated, f"models_ov/ was mutated! before={snap_before} after={snap_after}"
    write_reports(rows, hw_info, {
        "total_images": total_imgs,
        "base_bubbles": rows[0]["parity"]["base_bubbles"],
        "models_mutated": mutated,
    })


if __name__ == "__main__":
    main()
