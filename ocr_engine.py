import gc
import os
import json
import re
import threading
import time
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import openvino as ov
from rapidocr import RapidOCR, EngineType, LangRec, OCRVersion, ModelType

# Na9es noise dial logs dial RapidOCR
logging.getLogger("RapidOCR").setLevel(logging.WARNING)

# Shared OpenVINO Core & compiled model cache (bach ma n3awdouch compilation)
_OV_CORE: Optional[ov.Core] = None
_COMPILED_CACHE: Dict[Tuple[str, str, str, int], ov.CompiledModel] = {}
_OV_LOCK = threading.RLock()

VALID_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_NAT_SORT_RE = re.compile(r"(\d+)")


def _natural_sort_key(path: Path) -> tuple:
    """Sort key ordering numeric runs numerically (1, 2, ..., 10 instead of 1, 10, 2)."""
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in _NAT_SORT_RE.split(path.name)
        if part
    )


@dataclass
class OCRConfig:
    lang: str = "ch"                 # 'ch' (Chinese + English) oula 'korean' (Manhwa)
    device: str = "CPU"              # 'CPU' asra3 f dynamic shapes; 'GPU' ila bghiti t-testi
    precision: str = "f16"           # 'f16' oula 'f32'
    models_dir: str = "models_ov"
    slice_height: int = 2500         # Fits 2200px Smart-Stitched pages in 1 pass instead of 2
    overlap: int = 200               # Safe overlap for taller raw images (>2500px)
    min_score: float = 0.65
    v_group_ratio: float = 0.85      # Masafa 3amoudiya max bin 2 stor f nafs bubble
    max_height_ratio: float = 2.2    # Ma t-jem3ch ktaba kbira (SFX) m3a dialogue sghir
    num_threads: int = 0             # 0 = auto (~60% logical cores); set e.g. 4 for 2x parallel slots


def clear_openvino_caches() -> int:
    """Clear compiled OpenVINO models and reset shared Core to free RAM."""
    global _OV_CORE
    with _OV_LOCK:
        cleared = len(_COMPILED_CACHE)
        _COMPILED_CACHE.clear()
        _OV_CORE = None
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

    # Qelleb 3la .onnx dakhel rapidocr/models
    import rapidocr
    rapid_models_dir = os.path.join(os.path.dirname(rapidocr.__file__), "models")
    onnx_path = os.path.join(rapid_models_dir, onnx_filename)
    if not os.path.exists(onnx_path):
        return None

    print(f"  [AUTO-CONVERT] {onnx_filename} -> {xml_path}")
    ov_model = ov.convert_model(onnx_path)
    ov.save_model(ov_model, xml_path, compress_to_fp16=True)
    return xml_path


def _get_or_compile_ov_model(
    xml_path: str, cache_dir: str, device: str, precision: str, num_threads: int = 0
) -> Tuple[ov.Model, ov.CompiledModel]:
    threads = num_threads if num_threads > 0 else max(2, int((os.cpu_count() or 8) * 0.6))
    abs_xml = os.path.abspath(xml_path)
    cache_key = (abs_xml, device, precision, threads if device.upper() == "CPU" else 0)
    with _OV_LOCK:
        core = _get_ov_core(cache_dir)
        model = core.read_model(abs_xml)
        if cache_key not in _COMPILED_CACHE:
            ov_cfg = {"INFERENCE_PRECISION_HINT": precision}
            if device.upper() == "CPU":
                # Cap CPU threads so Windows UI/mouse never freezes even during parallel OCR
                ov_cfg["INFERENCE_NUM_THREADS"] = threads
            _COMPILED_CACHE[cache_key] = core.compile_model(model, device, ov_cfg)
        return model, _COMPILED_CACHE[cache_key]


def patch_session_openvino(
    orig_session, xml_path: str, cache_dir: str, device: str, precision: str, num_threads: int = 0
):
    """Kay-beddel model OpenVINO dakhel RapidOCR session m3a cache m-partaji."""
    with _OV_LOCK:
        model, compiled = _get_or_compile_ov_model(xml_path, cache_dir, device, precision, num_threads)
        if hasattr(orig_session, "model"):
            setattr(orig_session, "model", model)
        for attr_name, val in list(vars(orig_session).items()):
            if isinstance(val, ov.CompiledModel):
                setattr(orig_session, attr_name, compiled)
            elif isinstance(val, ov.InferRequest):
                setattr(orig_session, attr_name, compiled.create_infer_request())


class WebtoonOCREngine:
    def __init__(self, config: Optional[OCRConfig] = None):
        self.cfg = config or OCRConfig()
        self.cache_dir = os.path.join(self.cfg.models_dir, "ov_cache")
        self._infer_lock = threading.Lock()

        det_onnx = "PP-OCRv6_det_small.onnx"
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
        else:
            rec_onnx = "PP-OCRv6_rec_small.onnx"
            params = {
                "Det.engine_type": EngineType.OPENVINO,
                "Rec.engine_type": EngineType.OPENVINO,
                "Global.use_cls": False,
            }

        det_xml = _ensure_ov_ir(det_onnx, self.cfg.models_dir)
        rec_xml = _ensure_ov_ir(rec_onnx, self.cfg.models_dir)
        if det_xml:
            params["Det.model_path"] = det_xml
        if rec_xml:
            params["Rec.model_path"] = rec_xml

        from rapidocr.inference_engine.openvino import OpenVINOInferSession

        orig_init = OpenVINOInferSession.__init__
        cache_dir = self.cache_dir
        device = self.cfg.device
        precision = self.cfg.precision
        num_threads = self.cfg.num_threads

        def _cached_ov_init(session_self, cfg):
            model_path = cfg.get("model_path", None) if cfg is not None else None
            if model_path and str(model_path).lower().endswith(".xml") and os.path.exists(str(model_path)):
                model, compiled = _get_or_compile_ov_model(
                    str(model_path), cache_dir, device, precision, num_threads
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

        if det_xml and not getattr(self.ocr.text_det.session, "_scanflow_patched", False):
            patch_session_openvino(
                self.ocr.text_det.session, det_xml, self.cache_dir, self.cfg.device, self.cfg.precision, self.cfg.num_threads
            )
        if rec_xml and not getattr(self.ocr.text_rec.session, "_scanflow_patched", False):
            patch_session_openvino(
                self.ocr.text_rec.session, rec_xml, self.cache_dir, self.cfg.device, self.cfg.precision, self.cfg.num_threads
            )

    @staticmethod
    def _is_flat_blank_slice(crop: np.ndarray) -> bool:
        """0.2ms contrast check: skips pure white/black/flat transition strips without text."""
        sub = crop[::6, ::6]
        if sub.size == 0:
            return True
        lo, hi = np.percentile(sub, (1.5, 98.5))
        return float(hi - lo) < 12.0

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
                res = self.ocr(crop)
            if not res.txts:
                continue

            for poly, txt, sc in zip(res.boxes, res.txts, res.scores):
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
