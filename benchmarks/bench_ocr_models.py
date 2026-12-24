import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import cv2
import numpy as np
import onnxruntime as ort
import openvino as ov
from rapidocr import EngineType, LangRec, ModelType, OCRVersion, RapidOCR

BASE_DIR = Path(r"c:\Users\hp\Documents\manga")
MODELS_DIR = BASE_DIR / "models" / "ocr_bench"
IMAGES_DIR = BASE_DIR / "benchmarks" / "ocr_bench_images"
RAW_EP32_PATH = BASE_DIR / "decrypted_patron_of_villains" / "raw" / "Episode_32" / "ocr_bubbles.json"
OUT_JSON = BASE_DIR / "benchmarks" / "ocr_bench_results.json"


# ---------------------------------------------------------------------------
# Comic Text Detector (ONNX: [1, 3, 1024, 1024] -> blk, seg, det)
# ---------------------------------------------------------------------------
class ComicTextDetectorONNX:
    def __init__(self, onnx_path: Path):
        core = ov.Core()
        self.compiled = core.compile_model(str(onnx_path), "CPU", {"INFERENCE_PRECISION_HINT": "f32"})
        self.req = self.compiled.create_infer_request()
        self.det_out = self.compiled.output("det")

    @staticmethod
    def _letterbox(img: np.ndarray, new_shape: int = 1024) -> Tuple[np.ndarray, float, Tuple[int, int]]:
        h, w = img.shape[:2]
        r = min(new_shape / h, new_shape / w)
        nw, nh = int(round(w * r)), int(round(h * r))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.zeros((new_shape, new_shape, 3), dtype=np.uint8)
        canvas[:nh, :nw] = resized
        return canvas, r, (nh, nw)

    def detect_lines(self, img_bgr: np.ndarray, db_thresh: float = 0.35, min_area: int = 120) -> List[List[int]]:
        H, W = img_bgr.shape[:2]
        slice_h = 1800
        overlap = 200
        boxes_all: List[List[int]] = []

        y0 = 0
        while y0 < H:
            y1 = min(H, y0 + slice_h)
            crop = img_bgr[y0:y1, :]
            rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
            canvas, r, (nh, nw) = self._letterbox(rgb, 1024)
            inp = (canvas.astype(np.float32) / 255.0).transpose(2, 0, 1)[None, ...]
            self.req.infer({0: inp})
            det = self.req.get_tensor(self.det_out).data

            prob = det[0, 0, :nh, :nw]
            mask = (prob > db_thresh).astype(np.uint8) * 255
            kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 3))
            mask = cv2.dilate(mask, kernel, iterations=1)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in contours:
                x, y, bw, bh = cv2.boundingRect(cnt)
                if bw * bh < min_area or bh < 6 or bw < 8:
                    continue
                ox1 = max(0, int(x / r) - 4)
                oy1 = max(0, int(y / r) - 3) + y0
                ox2 = min(W, int((x + bw) / r) + 4)
                oy2 = min(H, int((y + bh) / r) + 3) + y0
                boxes_all.append([ox1, oy1, ox2, oy2])
            if y1 >= H:
                break
            y0 = y1 - overlap

        return self._nms(boxes_all, iou_thresh=0.45)

    @staticmethod
    def _nms(boxes: List[List[int]], iou_thresh: float = 0.45) -> List[List[int]]:
        if not boxes:
            return []
        arr = np.array(boxes, dtype=np.float32)
        areas = (arr[:, 2] - arr[:, 0]) * (arr[:, 3] - arr[:, 1])
        order = areas.argsort()[::-1]
        keep = []
        while order.size > 0:
            i = order[0]
            keep.append(boxes[int(i)])
            xx1 = np.maximum(arr[i, 0], arr[order[1:], 0])
            yy1 = np.maximum(arr[i, 1], arr[order[1:], 1])
            xx2 = np.minimum(arr[i, 2], arr[order[1:], 2])
            yy2 = np.minimum(arr[i, 3], arr[order[1:], 3])
            inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
            iou = inter / np.maximum(1.0, areas[i] + areas[order[1:]] - inter)
            order = order[1:][iou < iou_thresh]
        keep.sort(key=lambda b: (b[1] // 25, b[0]))
        return keep


# ---------------------------------------------------------------------------
# MIT 48px CTC Recognizer (ONNX)
# ---------------------------------------------------------------------------
class Mit48pxCTCRecognizer:
    def __init__(self, onnx_path: Path, alphabet_path: Path):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 6
        self.sess = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.in_name = self.sess.get_inputs()[0].name
        self.vocab = alphabet_path.read_text(encoding="utf-8").splitlines()

    def recognize(self, crops_bgr: List[np.ndarray]) -> List[Tuple[str, float]]:
        results: List[Tuple[str, float]] = []
        for crop in crops_bgr:
            h, w = crop.shape[:2]
            if h < 4 or w < 4:
                results.append(("", 0.0))
                continue
            rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
            nh = 48
            nw = min(640, max(16, int(round(w * (nh / float(h))))))
            pad_w = ((nw + 3) // 4) * 4
            resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_CUBIC)
            canvas = np.full((nh, pad_w, 3), 127, dtype=np.uint8)
            canvas[:, :nw] = resized
            inp = ((canvas.astype(np.float32) - 127.5) / 127.5).transpose(2, 0, 1)[None, ...]
            logits = self.sess.run(None, {self.in_name: inp})[0][0]
            exp_l = np.exp(logits - logits.max(axis=-1, keepdims=True))
            probs = exp_l / exp_l.sum(axis=-1, keepdims=True)
            ids = probs.argmax(axis=-1)
            max_p = probs.max(axis=-1)

            chars = []
            scores = []
            prev = 0
            for idx, p in zip(ids, max_p):
                idx = int(idx)
                if idx != 0 and idx != prev:
                    tok = self.vocab[idx] if idx < len(self.vocab) else ""
                    if tok == "<SP>":
                        chars.append(" ")
                        scores.append(float(p))
                    elif tok in ("<PAD>", "<S>", "</S>", "<SEP>", "<UNK>", "<LF>") or tok.startswith("<UNUSED"):
                        pass
                    else:
                        chars.append(tok)
                        scores.append(float(p))
                prev = idx
            text = "".join(chars).strip()
            score = float(np.mean(scores)) if scores else 0.0
            results.append((text, score))
        return results


def build_rapidocr_rec(rec_path: Path, lang_rec: LangRec, ocr_ver: OCRVersion, rec_type: ModelType, engine: EngineType = EngineType.OPENVINO) -> RapidOCR:
    return RapidOCR(
        params={
            "Global.use_det": False,
            "Global.use_cls": False,
            "Global.use_rec": True,
            "Rec.engine_type": engine,
            "Rec.lang_type": lang_rec,
            "Rec.ocr_version": ocr_ver,
            "Rec.model_type": rec_type,
            "Rec.model_path": str(rec_path),
        }
    )


def run_rec_only(engine: RapidOCR, crops_bgr: List[np.ndarray]) -> List[Tuple[str, float]]:
    if not crops_bgr:
        return []
    out: List[Tuple[str, float]] = []
    for crop in crops_bgr:
        res = engine(crop, use_det=False, use_cls=False, use_rec=True)
        if res is not None and res.txts:
            for t, s in zip(res.txts, res.scores):
                out.append((str(t), float(s)))
    return out


KNOWN_BUG_CHECKS = {
    "ep32_045.webp": {"must_contain": ["COOL SEEING"], "must_not_contain": ["COOLSEEING"]},
    "ep32_052.webp": {"must_contain": ["ARGH"], "must_not_contain": ["你", "尔"]},
    "ep32_071.webp": {"must_contain": ["38TH FLOOR"]},
    "ep32_082.webp": {"must_contain": ["TRIVIA TIME"], "must_not_contain": ["TRIVIATIME"]},
}


def evaluate_engine(name: str, per_page: Dict[str, List[Tuple[str, float]]], total_sec: float) -> Dict[str, Any]:
    noise_hits = 0
    cjk_hallucinations = 0
    merged_word_bugs = 0
    must_contain_pass = 0
    must_contain_total = 0
    total_lines = 0

    for fname, lines in per_page.items():
        total_lines += len(lines)
        joined = " ".join(t for t, _ in lines)
        joined_up = joined.upper()
        if re.search(r"[\u4e00-\u9fff\u3002]", joined):
            cjk_hallucinations += 1
        for t, sc in lines:
            ts = t.strip()
            if not ts:
                continue
            if re.fullmatch(r"[0OQ8o]+", ts) or (len(ts) == 1 and ts.lower() not in ("i", "a", "?", "!")):
                noise_hits += 1
            elif fname == "ep32_016.webp" and ts == "a":
                noise_hits += 1

        checks = KNOWN_BUG_CHECKS.get(fname, {})
        for mc in checks.get("must_contain", []):
            must_contain_total += 1
            if mc in joined_up:
                must_contain_pass += 1
        for mnc in checks.get("must_not_contain", []):
            if mnc in joined or mnc.upper() in joined_up:
                merged_word_bugs += 1

    return {
        "engine": name,
        "total_sec": round(total_sec, 2),
        "sec_per_page": round(total_sec / max(1, len(per_page)), 2),
        "total_lines": total_lines,
        "noise_hits": noise_hits,
        "cjk_hallucinations": cjk_hallucinations,
        "known_bugs_remaining": merged_word_bugs,
        "key_phrases_ok": f"{must_contain_pass}/{must_contain_total}",
        "pages": {k: [[t, round(s, 3)] for t, s in v] for k, v in per_page.items()},
    }


def main():
    images = sorted(IMAGES_DIR.glob("ep32_*.webp"))
    print(f"Benchmarking on {len(images)} Episode 32 pages (OpenVINO + ONNX)...", flush=True)
    loaded = [(p.name, cv2.imread(str(p))) for p in images]

    raw_ep32 = json.loads(RAW_EP32_PATH.read_text(encoding="utf-8"))
    base_map: Dict[str, List[Tuple[str, float]]] = {}
    small_det_crops: Dict[str, List[np.ndarray]] = {}
    base_time = 0.0
    img_by_name = dict(loaded)

    for entry in raw_ep32:
        fn = "ep32_" + entry["image"].split("\\")[-1]
        if fn in img_by_name:
            base_time += float(entry.get("time_sec", 0.0))
            base_map[fn] = [(b["text"], float(b["avg_score"])) for b in entry["bubbles"]]
            img = img_by_name[fn]
            H, W = img.shape[:2]
            crops = []
            for b in entry["bubbles"]:
                for x1, y1, x2, y2 in b.get("lines", []):
                    x1, y1 = max(0, int(x1)), max(0, int(y1))
                    x2, y2 = min(W, int(x2)), min(H, int(y2))
                    if x2 > x1 + 2 and y2 > y1 + 2:
                        crops.append(img[y1:y2, x1:x2])
            small_det_crops[fn] = crops

    results = [evaluate_engine("0_Baseline_PP-OCRv6_small_ch", base_map, base_time)]

    # Build recognizers (OpenVINO for RapidOCR, ONNX for mit48pxctc)
    print("Loading recognizers...", flush=True)
    rec_en = build_rapidocr_rec(MODELS_DIR / "en_PP-OCRv5_rec_mobile.onnx", LangRec.EN, OCRVersion.PPOCRV5, ModelType.MOBILE, EngineType.OPENVINO)
    rec_v6m = build_rapidocr_rec(MODELS_DIR / "PP-OCRv6_rec_medium.onnx", LangRec.CH, OCRVersion.PPOCRV6, ModelType.MOBILE, EngineType.OPENVINO)
    rec_mit = Mit48pxCTCRecognizer(MODELS_DIR / "mit48pxctc_ocr.onnx", MODELS_DIR / "alphabet-all-v5.txt")

    # Pass A: Run recognizers on existing PP-OCRv6_det_small line crops (apples-to-apples rec comparison!)
    det_small_est = base_time * 0.4  # approx det share
    for rname, rfn in [
        ("1_PP-OCRv6_small_det + en_PP-OCRv5_mobile_rec", lambda cs: run_rec_only(rec_en, cs)),
        ("2_PP-OCRv6_small_det + PP-OCRv6_med_rec", lambda cs: run_rec_only(rec_v6m, cs)),
    ]:
        t0 = time.perf_counter()
        per_page = {fn: rfn(small_det_crops[fn]) for fn, _ in loaded}
        dt = time.perf_counter() - t0
        ev = evaluate_engine(rname, per_page, det_small_est + dt)
        ev["rec_only_sec"] = round(dt, 2)
        results.append(ev)
        print(f"  {rname:48s} | rec={dt:5.2f}s | noise={ev['noise_hits']:2d} | cjk={ev['cjk_hallucinations']} | bugs={ev['known_bugs_remaining']} | key={ev['key_phrases_ok']}", flush=True)

    # Pass B: ComicTextDetector detection ONCE + en_PP-OCRv5_mobile_rec
    print("\nRunning ComicTextDetector on 12 pages...", flush=True)
    ctd = ComicTextDetectorONNX(MODELS_DIR / "comictextdetector.pt.onnx")
    t_det0 = time.perf_counter()
    ctd_crops: Dict[str, List[np.ndarray]] = {}
    for fn, img in loaded:
        boxes = ctd.detect_lines(img)
        ctd_crops[fn] = [img[y1:y2, x1:x2] for x1, y1, x2, y2 in boxes]
    t_ctd = time.perf_counter() - t_det0
    print(f"  ComicTextDetector finished in {t_ctd:.2f}s ({t_ctd/len(loaded):.2f}s/page)", flush=True)

    for rname, rfn in [
        ("3_ComicTextDetector + en_PP-OCRv5_mobile_rec", lambda cs: run_rec_only(rec_en, cs)),
        ("4_ComicTextDetector + PP-OCRv6_med_rec", lambda cs: run_rec_only(rec_v6m, cs)),
    ]:
        t0 = time.perf_counter()
        per_page = {fn: rfn(ctd_crops[fn]) for fn, _ in loaded}
        dt = time.perf_counter() - t0
        ev = evaluate_engine(rname, per_page, t_ctd + dt)
        ev["det_sec"] = round(t_ctd, 2)
        ev["rec_only_sec"] = round(dt, 2)
        results.append(ev)
        print(f"  {rname:48s} | total={t_ctd+dt:5.2f}s ({ev['sec_per_page']}s/pg) | noise={ev['noise_hits']:2d} | cjk={ev['cjk_hallucinations']} | bugs={ev['known_bugs_remaining']} | key={ev['key_phrases_ok']}", flush=True)

    # Pass C: mit48pxctc_ocr on 1 key page (ep32_045.webp) since it takes ~90s/page on CPU
    mit_pages = ["ep32_045.webp"]
    print(f"\nRunning mit48pxctc_ocr on {len(mit_pages)} key pages (CTD crops)...", flush=True)
    t0 = time.perf_counter()
    mit_per_page = {}
    for fn in mit_pages:
        t_p0 = time.perf_counter()
        res = rec_mit.recognize(ctd_crops[fn])
        mit_per_page[fn] = [(t, s) for t, s in res if t]
        print(f"    mit48px {fn}: {len(mit_per_page[fn])} lines in {time.perf_counter()-t_p0:.2f}s", flush=True)
    dt_mit = time.perf_counter() - t0
    ev_mit = evaluate_engine("5_ComicTextDetector + mit48pxctc_ocr (4pg)", mit_per_page, (t_ctd * len(mit_pages) / len(loaded)) + dt_mit)
    ev_mit["rec_only_sec"] = round(dt_mit, 2)
    results.append(ev_mit)
    print(f"  {ev_mit['engine']:48s} | {ev_mit['sec_per_page']:5.2f}s/pg | noise={ev_mit['noise_hits']:2d} | cjk={ev_mit['cjk_hallucinations']} | bugs={ev_mit['known_bugs_remaining']} | key={ev_mit['key_phrases_ok']}", flush=True)

    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved full results to {OUT_JSON}", flush=True)

    print("\n=== SUMMARY TABLE ===")
    for r in results:
        print(f"{r['engine']:48s} | {r['sec_per_page']:5.2f}s/pg | lines={r['total_lines']:3d} | noise={r['noise_hits']:2d} | cjk={r['cjk_hallucinations']} | bugs={r['known_bugs_remaining']} | key={r['key_phrases_ok']}")


if __name__ == "__main__":
    main()
