"""
smart_stitcher.py — Streaming Content-Aware Webtoon Stitcher & Safe-Cut Slicer.

Eliminates split speech bubbles across consecutive chapter images without loading
an entire 50,000px chapter into RAM. Uses:
  1. Full-width gutter detection (row variance + Sobel edge density + vertical continuity).
  2. Text-detector fallback (never cuts through detected text boxes ±24px margin).
"""

import json
import os
import re
import statistics
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

VALID_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_NAT_SORT_RE = re.compile(r"(\d+)")


def _natural_sort_key(path: Path) -> tuple:
    """Sort key ordering numeric runs numerically (1, 2, ..., 10 instead of 1, 10, 2)."""
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in _NAT_SORT_RE.split(path.name)
        if part
    )


def load_image_safe(image_path: str) -> np.ndarray:
    """Loads an image with Unicode-safe Windows paths and RGBA-to-white compositing."""
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Image not found: {image_path}")

    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"Failed to decode image: {image_path}")

    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        white = np.full_like(bgr, 255.0)
        return (bgr * alpha + white * (1.0 - alpha)).astype(np.uint8)
    return img


def save_image_safe(img: np.ndarray, out_path: str, webp_quality: int = 86) -> None:
    """Saves an image safely to Unicode Windows paths."""
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    ext = (Path(out_path).suffix or ".webp").lower()
    params = [cv2.IMWRITE_WEBP_QUALITY, webp_quality] if ext == ".webp" else []
    ok, buf = cv2.imencode(ext, img, params)
    if not ok:
        raise RuntimeError(f"Failed to encode image: {out_path}")
    buf.tofile(out_path)


def compute_dominant_width(image_paths: List[Path]) -> int:
    """Reads image headers only (low RAM) to find the median chapter width."""
    widths: List[int] = []
    for p in image_paths:
        try:
            with Image.open(p) as im:
                w, h = im.size
                if w >= 200 and h >= 50:
                    widths.append(int(w))
        except Exception:
            continue
    if not widths:
        return 800
    return int(statistics.median(widths))


def _row_metrics(band: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Computes full-width per-row metrics on `band` (H x W x 3):
      - uniform_frac: fraction of pixels in row within +-8 of row median
      - edge_density: Sobel edge pixel fraction across full width
      - row_std: mean channel std across full width
      - v_diff: mean abs vertical difference from previous row
    """
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    bh, bw = gray.shape

    # Row median & uniformity across full width
    row_med = np.median(gray, axis=1, keepdims=True)
    uniform_frac = np.mean(np.abs(gray.astype(np.int16) - row_med) <= 8, axis=1)

    # Edge density across full width (Sobel X + Y)
    gx = cv2.Sobel(gray, cv2.CV_16S, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_16S, 0, 1, ksize=3)
    grad = np.abs(gx) + np.abs(gy)
    edge_density = np.mean(grad > 28, axis=1)

    gray_f = gray.astype(np.float32)
    row_std = np.std(gray_f, axis=1)

    v_diff = np.zeros(bh, dtype=np.float32)
    if bh > 1:
        v_diff[1:] = np.mean(np.abs(gray_f[1:] - gray_f[:-1]), axis=1)

    return uniform_frac, edge_density, row_std, v_diff


def find_safe_gutter_cut(
    buf: np.ndarray,
    min_h: int,
    target_h: int,
    max_h: int,
    gutter_min_band: int = 10,
) -> Optional[int]:
    """
    Searches `[min_h, min(buf_h, max_h)]` for a clean full-width horizontal gutter
    band of at least `gutter_min_band` rows. Returns absolute cut row `y` or None.
    """
    buf_h = buf.shape[0]
    hi = min(buf_h, max_h)
    lo = max(0, min_h)
    if hi - lo < gutter_min_band:
        return None

    band = buf[lo:hi]
    uniform_frac, edge_density, row_std, v_diff = _row_metrics(band)

    clean = (
        (uniform_frac >= 0.95)
        & (edge_density <= 0.015)
        & (row_std <= 14.0)
        & (v_diff <= 5.0)
    )

    # Find contiguous runs of clean rows >= gutter_min_band
    best_center: Optional[int] = None
    best_dist = float("inf")

    run_start: Optional[int] = None
    n = len(clean)
    for i in range(n + 1):
        is_ok = bool(clean[i]) if i < n else False
        if is_ok and run_start is None:
            run_start = i
        elif not is_ok and run_start is not None:
            run_len = i - run_start
            if run_len >= gutter_min_band:
                center = lo + run_start + run_len // 2
                dist = abs(center - target_h)
                if dist < best_dist:
                    best_dist = dist
                    best_center = center
            run_start = None

    return best_center


def find_text_safe_cut(
    buf: np.ndarray,
    min_h: int,
    target_h: int,
    max_h: int,
    text_det_fn: Optional[Callable[[np.ndarray], List[List[int]]]] = None,
    safety_margin: int = 24,
) -> int:
    """
    Fallback when no clean full-width gutter is found before `max_h`.
    Uses `text_det_fn` (if provided) to avoid cutting through any text box (+-24px),
    and picks the lowest-edge row closest to `target_h`.
    """
    buf_h = buf.shape[0]
    lo = max(0, min_h)
    hi = min(buf_h, max_h)
    if hi <= lo:
        return min(buf_h, target_h)

    band = buf[lo:hi]
    band_h = band.shape[0]
    _, edge_density, row_std, _ = _row_metrics(band)
    energy = edge_density * 100.0 + row_std * 0.25

    overlap_counts = np.zeros(band_h, dtype=np.int32)
    if text_det_fn is not None:
        try:
            boxes = text_det_fn(band) or []
            for b in boxes:
                if len(b) < 4:
                    continue
                y1 = max(0, int(b[1]) - safety_margin)
                y2 = min(band_h, int(b[3]) + safety_margin)
                if y2 > y1:
                    overlap_counts[y1:y2] += 1
        except Exception:
            pass

    min_overlap = int(np.min(overlap_counts))
    candidates = np.where(overlap_counts == min_overlap)[0]

    # Prefer lowest energy, breaking ties by proximity to target_h
    rel_target = target_h - lo
    best_rel = int(
        min(
            candidates,
            key=lambda r: (round(float(energy[r]), 2), abs(int(r) - rel_target)),
        )
    )
    return lo + best_rel


def make_rapidocr_text_det_fn(ocr_engine) -> Callable[[np.ndarray], List[List[int]]]:
    """Builds a fast `text_det_fn(band_bgr) -> [[x1, y1, x2, y2], ...]` from WebtoonOCREngine."""
    def _detect(band_bgr: np.ndarray) -> List[List[int]]:
        lock = getattr(ocr_engine, "_infer_lock", None)
        if lock is not None:
            with lock:
                det_res = ocr_engine.ocr.text_det(band_bgr)
        else:
            det_res = ocr_engine.ocr.text_det(band_bgr)
        boxes_out: List[List[int]] = []
        polys = getattr(det_res, "boxes", None)
        if polys is None and isinstance(det_res, tuple) and len(det_res) > 0:
            polys = det_res[0]
        if polys is None:
            return boxes_out
        for poly in polys:
            xs = [int(p[0]) for p in poly]
            ys = [int(p[1]) for p in poly]
            if xs and ys:
                boxes_out.append([min(xs), min(ys), max(xs), max(ys)])
        return boxes_out
    return _detect


def stitch_and_slice_chapter(
    input_dir: str,
    out_dir: str,
    min_slice_height: int = 1400,
    target_slice_height: int = 2200,
    max_slice_height: int = 3400,
    gutter_min_band: int = 10,
    text_det_fn: Optional[Callable[[np.ndarray], List[List[int]]]] = None,
    safety_margin: int = 24,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    webp_quality: int = 86,
) -> dict:
    """
    Streams chapter images from `input_dir`, stitches them in a sliding vertical
    buffer, and cuts only at safe full-width gutters (or text-free rows) into
    `out_dir/001.webp`, `002.webp`, ... using bounded parallel WebP encoding.
    """
    in_path = Path(input_dir)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    eff_quality = max(40, min(95, int(webp_quality)))

    # Clear previous prepared slices to avoid stale files
    for old in out_path.glob("*"):
        if old.is_file() and old.suffix.lower() in VALID_IMG_EXTS:
            old.unlink()

    files = sorted(
        (p for p in in_path.iterdir()
         if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS and p.stem.lower() != "cover"),
        key=_natural_sort_key,
    )
    if not files:
        return {"dominant_width": 0, "source_count": 0, "prepared_count": 0, "slices": []}

    dom_w = compute_dominant_width(files)
    buffer: Optional[np.ndarray] = None
    slices_meta: List[dict] = []
    slice_idx = 0
    encode_workers = min(4, max(1, (os.cpu_count() or 2) // 3))
    encode_futs: List[Future] = []
    encode_ex = ThreadPoolExecutor(max_workers=encode_workers) if encode_workers > 1 else None

    def _emit_slice(img_arr: np.ndarray, cut_reason: str) -> None:
        nonlocal slice_idx
        if img_arr is None or img_arr.shape[0] < 4:
            return
        slice_idx += 1
        fname = f"{slice_idx:03d}.webp"
        out_file = str(out_path / fname)
        if encode_ex is not None:
            arr_copy = np.ascontiguousarray(img_arr)
            encode_futs.append(encode_ex.submit(save_image_safe, arr_copy, out_file, eff_quality))
        else:
            save_image_safe(img_arr, out_file, webp_quality=eff_quality)
        slices_meta.append({
            "file": fname,
            "width": int(img_arr.shape[1]),
            "height": int(img_arr.shape[0]),
            "cut_reason": cut_reason,
        })

    def _flush_buffer(force_all: bool) -> None:
        nonlocal buffer
        while buffer is not None and buffer.shape[0] > 0:
            bh = buffer.shape[0]
            if bh < target_slice_height and not force_all:
                break
            if bh <= max_slice_height and force_all:
                _emit_slice(buffer, "eof_flush")
                buffer = None
                break

            cut_y = find_safe_gutter_cut(
                buffer,
                min_h=min_slice_height,
                target_h=target_slice_height,
                max_h=max_slice_height,
                gutter_min_band=gutter_min_band,
            )
            reason = "gutter"
            if cut_y is None:
                if bh < max_slice_height and not force_all:
                    # Wait for more vertical context to find a clean gutter
                    break
                cut_y = find_text_safe_cut(
                    buffer,
                    min_h=min_slice_height,
                    target_h=target_slice_height,
                    max_h=max_slice_height,
                    text_det_fn=text_det_fn,
                    safety_margin=safety_margin,
                )
                reason = "text_safe_fallback"

            cut_y = max(1, min(cut_y, bh))
            _emit_slice(buffer[:cut_y], reason)
            buffer = buffer[cut_y:].copy() if cut_y < bh else None

    total = len(files)
    try:
        for idx, f in enumerate(files):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Job cancelled by user")
            if progress_cb:
                progress_cb(idx + 1, total)
            try:
                img = load_image_safe(str(f))
            except Exception:
                continue

            h, w = img.shape[:2]
            if w < 100 or h < 20:
                continue

            width_diff_ratio = abs(w - dom_w) / max(1, dom_w)
            if w != dom_w and width_diff_ratio <= 0.10:
                new_h = max(1, int(round(h * (dom_w / w))))
                interp = cv2.INTER_AREA if dom_w < w else cv2.INTER_LINEAR
                img = cv2.resize(img, (dom_w, new_h), interpolation=interp)
            elif width_diff_ratio > 0.10:
                # Drastic width change (e.g., credit banner): flush buffer first, then emit separately
                _flush_buffer(force_all=True)
                _emit_slice(img, "width_change_flush")
                continue

            buffer = img if buffer is None else np.vstack([buffer, img])
            _flush_buffer(force_all=False)

        _flush_buffer(force_all=True)
        for fut in encode_futs:
            fut.result()
    finally:
        if encode_ex is not None:
            encode_ex.shutdown(wait=True, cancel_futures=False)

    manifest = {
        "dominant_width": dom_w,
        "source_count": total,
        "prepared_count": len(slices_meta),
        "slices": slices_meta,
    }
    (out_path / "stitch_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest
