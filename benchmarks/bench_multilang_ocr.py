import base64
import json
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Tuple

import cv2
import numpy as np
from rapidocr import EngineType, LangRec, ModelType, OCRVersion, RapidOCR

BASE_DIR = Path(r"c:\Users\hp\Documents\manga")
MODELS_DIR = BASE_DIR / "models" / "ocr_bench"
IMAGES_DIR = BASE_DIR / "benchmarks" / "ocr_bench_multilang"
OUT_JSON = BASE_DIR / "benchmarks" / "multilang_ocr_bench_results.json"

# Import user's actual OpenVINO OCR engine for exact baseline detection & recognition
import sys
sys.path.insert(0, str(BASE_DIR))
from ocr_engine import OCRConfig, WebtoonOCREngine

PORT = 8099
BASE_URL = f"http://127.0.0.1:{PORT}"


def wait_server(timeout_s: float = 90.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            with urllib.request.urlopen(f"{BASE_URL}/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


def img_to_data_uri(img_bgr: np.ndarray, max_dim: int = 1280) -> str:
    h, w = img_bgr.shape[:2]
    if max(h, w) > max_dim:
        sc = max_dim / float(max(h, w))
        img_bgr = cv2.resize(img_bgr, (max(1, int(w * sc)), max(1, int(h * sc))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, 90])
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def ask_vlm(img_bgr: np.ndarray, lang_hint: str) -> Tuple[str, float]:
    prompt = (
        f"Transcribe ALL readable {lang_hint} dialogue/narration text in this webtoon/manhwa panel from top to bottom, "
        "one speech bubble per line. Keep the original language (do NOT translate). "
        "Ignore background art/noise. Output ONLY the text lines."
    )
    uri = img_to_data_uri(img_bgr, max_dim=1280)
    payload = {
        "model": "qwen3-vl-2b",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": uri}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        "temperature": 0.0,
        "max_tokens": 350,
    }
    req = urllib.request.Request(
        f"{BASE_URL}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    dt = time.perf_counter() - t0
    return data["choices"][0]["message"]["content"].strip(), dt


def build_rapidocr_rec(rec_path: Path, lang_rec: LangRec, ocr_ver: OCRVersion, rec_type: ModelType) -> RapidOCR:
    return RapidOCR(
        params={
            "Global.use_det": False,
            "Global.use_cls": False,
            "Global.use_rec": True,
            "Rec.engine_type": EngineType.OPENVINO,
            "Rec.lang_type": lang_rec,
            "Rec.ocr_version": ocr_ver,
            "Rec.model_type": rec_type,
            "Rec.model_path": str(rec_path),
        }
    )


def run_rec_only(engine: RapidOCR, crops_bgr: List[np.ndarray]) -> List[Tuple[str, float]]:
    out = []
    for crop in crops_bgr:
        res = engine(crop, use_det=False, use_cls=False, use_rec=True)
        if res is not None and res.txts:
            for t, s in zip(res.txts, res.scores):
                out.append((str(t), float(s)))
    return out


def main():
    images = sorted(IMAGES_DIR.glob("*.webp"))
    print(f"Multilingual benchmark on {len(images)} pages (3 EN, 3 KO, 3 ZH)...", flush=True)

    # 1. Run user's actual OpenVINO engine (ch for EN/ZH, korean for KO)
    eng_ch = WebtoonOCREngine(OCRConfig(lang="ch", device="CPU"))
    eng_ko = WebtoonOCREngine(OCRConfig(lang="korean", device="CPU"))

    # Also load upgraded OpenVINO recognizers (en_PP-OCRv5_rec_mobile & PP-OCRv6_rec_medium)
    rec_en = build_rapidocr_rec(MODELS_DIR / "en_PP-OCRv5_rec_mobile.onnx", LangRec.EN, OCRVersion.PPOCRV5, ModelType.MOBILE)
    rec_v6m = build_rapidocr_rec(MODELS_DIR / "PP-OCRv6_rec_medium.onnx", LangRec.CH, OCRVersion.PPOCRV6, ModelType.MOBILE)

    report = {}
    crops_by_page: Dict[str, List[np.ndarray]] = {}

    for p in images:
        fn = p.name
        lang = "en" if fn.startswith("en_") else ("ko" if fn.startswith("ko_") else "zh")
        img = cv2.imread(str(p))
        H, W = img.shape[:2]

        # Baseline (current ScanFlowOCREngine)
        eng = eng_ko if lang == "ko" else eng_ch
        t0 = time.perf_counter()
        res = eng.process_image(str(p))
        dt_base = time.perf_counter() - t0
        base_bubbles = [(b["text"], round(float(b["avg_score"]), 3)) for b in res.get("bubbles", [])]

        # Extract line crops from baseline detection
        crops = []
        for b in res.get("bubbles", []):
            for x1, y1, x2, y2 in b.get("lines", []):
                x1, y1 = max(0, int(x1)), max(0, int(y1))
                x2, y2 = min(W, int(x2)), min(H, int(y2))
                if x2 > x1 + 2 and y2 > y1 + 2:
                    crops.append(img[y1:y2, x1:x2])
        crops_by_page[fn] = crops

        entry = {
            "lang": lang,
            "size": f"{W}x{H}",
            "baseline_sec": round(dt_base, 2),
            "baseline_bubbles": base_bubbles,
        }

        if lang == "en":
            t0 = time.perf_counter()
            en_res = run_rec_only(rec_en, crops)
            dt_en = time.perf_counter() - t0
            entry["en_v5_mobile_rec_sec"] = round(dt_en, 2)
            entry["en_v5_mobile_lines"] = [[t, round(s, 3)] for t, s in en_res]
        if lang in ("en", "zh"):
            t0 = time.perf_counter()
            v6m_res = run_rec_only(rec_v6m, crops)
            dt_v6m = time.perf_counter() - t0
            entry["v6_medium_rec_sec"] = round(dt_v6m, 2)
            entry["v6_medium_lines"] = [[t, round(s, 3)] for t, s in v6m_res]

        report[fn] = entry
        print(f"  [OpenVINO] {fn:28s} ({lang}) | base={dt_base:.2f}s ({len(base_bubbles)} bubbles)", flush=True)

    # 2. Run Qwen3-VL-2B-Instruct on all 9 pages (single multilingual model!)
    model_path = MODELS_DIR / "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
    mmproj_path = MODELS_DIR / "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
    cmd = [
        "llama-server",
        "-m", str(model_path),
        "--mmproj", str(mmproj_path),
        "--port", str(PORT),
        "-ngl", "99",
        "-c", "4096",
        "--log-disable",
    ]
    print("\nStarting llama-server (Qwen3-VL-2B-Instruct) for all 9 multilingual pages...", flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_server(90.0):
            raise RuntimeError("llama-server failed to start")
        lang_labels = {"en": "English", "ko": "Korean", "zh": "Chinese"}
        for p in images:
            fn = p.name
            lang = report[fn]["lang"]
            img = cv2.imread(str(p))
            txt, dt = ask_vlm(img, lang_labels[lang])
            report[fn]["qwen3vl_sec"] = round(dt, 2)
            report[fn]["qwen3vl_text"] = txt
            print(f"  [Qwen3-VL] {fn:28s} ({lang}) | {dt:.2f}s | {txt[:90].replace(chr(10), ' | ')}", flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved multilingual results to {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
