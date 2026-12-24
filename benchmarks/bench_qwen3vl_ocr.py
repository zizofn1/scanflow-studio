import base64
import json
import subprocess
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

BASE_DIR = Path(r"c:\Users\hp\Documents\manga")
MODELS_DIR = BASE_DIR / "models" / "ocr_bench"
IMAGES_DIR = BASE_DIR / "benchmarks" / "ocr_bench_images"
RAW_EP32_PATH = BASE_DIR / "decrypted_patron_of_villains" / "raw" / "Episode_32" / "ocr_bubbles.json"
OUT_JSON = BASE_DIR / "benchmarks" / "qwen3vl_ocr_bench_results.json"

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


def ask_vlm(img_bgr: np.ndarray, prompt: str, max_tokens: int = 256, max_dim: int = 1024) -> tuple[str, float]:
    uri = img_to_data_uri(img_bgr, max_dim=max_dim)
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
        "max_tokens": max_tokens,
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
    txt = data["choices"][0]["message"]["content"].strip()
    return txt, dt


def main():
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
    print("Starting llama-server (Qwen3-VL-2B-Instruct Q4_K_M)...", flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_server(90.0):
            raise RuntimeError("llama-server failed to become healthy within 90s")
        print("llama-server is ready!", flush=True)

        raw_ep32 = json.loads(RAW_EP32_PATH.read_text(encoding="utf-8"))
        ep32_by_name = {"ep32_" + e["image"].split("\\")[-1]: e for e in raw_ep32}

        # Mode A: Hybrid Fallback on the exact problematic bubbles (noise + merged words + CJK garbage)
        target_bubbles = [
            ("ep32_006.webp", "380"),
            ("ep32_011.webp", "0000"),
            ("ep32_016.webp", "a"),
            ("ep32_027.webp", "Q000"),
            ("ep32_045.webp", "COOLSEEING"),
            ("ep32_052.webp", "ARGH"),
            ("ep32_060.webp", "Q000"),
            ("ep32_060.webp", "ROLt"),
            ("ep32_066.webp", "00Q"),
            ("ep32_077.webp", "NBU"),
            ("ep32_082.webp", "TRIVIATIME"),
        ]

        crop_prompt = (
            "Read the English comic/manhwa text in this cropped image. "
            "Fix no meaning, just transcribe the exact text with proper spaces. "
            "If there is NO readable text (only drawing/pattern/dots/borders), reply with exactly: EMPTY\n"
            "Output ONLY the transcribed text or EMPTY."
        )

        fallback_results = []
        total_crop_s = 0.0
        print("\n=== MODE A: Qwen3-VL-2B Hybrid Fallback on 11 Hard Bubbles ===", flush=True)
        for fn, needle in target_bubbles:
            img = cv2.imread(str(IMAGES_DIR / fn))
            H, W = img.shape[:2]
            entry = ep32_by_name[fn]
            matched = None
            for b in entry["bubbles"]:
                if needle in b["text"]:
                    matched = b
                    break
            if not matched:
                continue
            x1, y1, x2, y2 = matched["bubble_box"]
            pad = 16
            x1, y1 = max(0, int(x1) - pad), max(0, int(y1) - pad)
            x2, y2 = min(W, int(x2) + pad), min(H, int(y2) + pad)
            crop = img[y1:y2, x1:x2]
            pred, dt = ask_vlm(crop, crop_prompt, max_tokens=128, max_dim=768)
            total_crop_s += dt
            fallback_results.append({
                "page": fn,
                "baseline_ocr": matched["text"],
                "baseline_score": round(matched["avg_score"], 3),
                "qwen3vl_text": pred,
                "sec": round(dt, 2),
            })
            print(f"  [{fn}] BASE={matched['text']!r} -> QWEN3VL={pred!r} ({dt:.2f}s)", flush=True)

        # Mode B: Full-page OCR on 3 hard pages
        full_prompt = (
            "Transcribe ALL readable English dialogue/narration text in this webtoon panel from top to bottom, "
            "one speech bubble per line. Ignore artwork/noise. Output ONLY the text lines."
        )
        full_results = []
        total_full_s = 0.0
        print("\n=== MODE B: Qwen3-VL-2B Full-Page OCR on 3 Hard Pages ===", flush=True)
        for fn in ["ep32_045.webp", "ep32_052.webp", "ep32_082.webp"]:
            img = cv2.imread(str(IMAGES_DIR / fn))
            pred, dt = ask_vlm(img, full_prompt, max_tokens=300, max_dim=1280)
            total_full_s += dt
            full_results.append({"page": fn, "qwen3vl_text": pred, "sec": round(dt, 2)})
            print(f"  [{fn}] ({dt:.2f}s):\n    {pred.replace(chr(10), ' | ')}", flush=True)

        out = {
            "mode_a_fallback": {
                "count": len(fallback_results),
                "total_sec": round(total_crop_s, 2),
                "sec_per_bubble": round(total_crop_s / max(1, len(fallback_results)), 2),
                "items": fallback_results,
            },
            "mode_b_full_page": {
                "count": len(full_results),
                "total_sec": round(total_full_s, 2),
                "sec_per_page": round(total_full_s / max(1, len(full_results)), 2),
                "items": full_results,
            },
        }
        OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nSaved Qwen3-VL results to {OUT_JSON}", flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
