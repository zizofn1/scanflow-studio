import os
import sys
import urllib.request
from pathlib import Path

BASE_DIR = Path(r"c:\Users\hp\Documents\manga\models\ocr_bench")
BASE_DIR.mkdir(parents=True, exist_ok=True)

# Hard budget: strictly under 2000 MB (2 GB = 2048 MB)
MAX_TOTAL_MB = 1980.0

FILES = [
    # 1. RapidOCR / PaddleOCR ONNX models (lightweight & fast)
    (
        "en_PP-OCRv5_rec_mobile.onnx",
        "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/en_PP-OCRv5_rec_mobile.onnx",
    ),
    (
        "ch_PP-OCRv5_rec_server.onnx",
        "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/ch_PP-OCRv5_rec_server.onnx",
    ),
    (
        "PP-OCRv6_det_medium.onnx",
        "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/det/PP-OCRv6_det_medium.onnx",
    ),
    (
        "PP-OCRv6_rec_medium.onnx",
        "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx",
    ),
    # 2. Comic-native detector (dmMaze comic-text-detector ONNX ~90 MB)
    (
        "comictextdetector.pt.onnx",
        "https://huggingface.co/dreMaz/mit_models/resolve/main/comictextdetector.pt.onnx",
    ),
    # 3. Comic-native recognizer (mit48pxctc ONNX ~159 MB + alphabet)
    (
        "mit48pxctc_ocr.onnx",
        "https://huggingface.co/banned404/mit48pxctc-ocr-onnx/resolve/main/mit48pxctc_ocr.onnx",
    ),
    (
        "alphabet-all-v5.txt",
        "https://huggingface.co/banned404/mit48pxctc-ocr-onnx/resolve/main/alphabet-all-v5.txt",
    ),
    # 4. Lightweight Local VLM (Qwen3-VL-2B-Instruct Q4_K_M + mmproj Q8_0 ~1480 MB)
    (
        "Qwen3VL-2B-Instruct-Q4_K_M.gguf",
        "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/main/Qwen3VL-2B-Instruct-Q4_K_M.gguf",
    ),
    (
        "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf",
        "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/main/mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf",
    ),
]


def get_remote_size(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            cl = resp.headers.get("Content-Length")
            return int(cl) if cl else 0
    except Exception:
        return 0


def download_file(url: str, dest: Path, expected_size: int = 0) -> int:
    if dest.exists() and (expected_size == 0 or dest.stat().st_size == expected_size):
        print(f"  [SKIP] {dest.name} ({dest.stat().st_size / (1024*1024):.2f} MB already exists)", flush=True)
        return dest.stat().st_size
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
        total = int(resp.headers.get("Content-Length") or expected_size or 0)
        done = 0
        last_pct = -10
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if total > 0:
                pct = int(done * 100 / total)
                if pct >= last_pct + 20:
                    print(f"    {dest.name}: {pct}% ({done/(1024*1024):.1f}/{total/(1024*1024):.1f} MB)", flush=True)
                    last_pct = pct
    tmp.replace(dest)
    return dest.stat().st_size


def main():
    print("Checking remote file sizes...", flush=True)
    sizes = []
    total_mb = 0.0
    for name, url in FILES:
        sz = get_remote_size(url)
        mb = sz / (1024 * 1024)
        sizes.append((name, url, sz, mb))
        total_mb += mb
        print(f"  {name:42s} {mb:8.2f} MB", flush=True)

    print(f"Planned total: {total_mb:.2f} MB (budget: {MAX_TOTAL_MB:.0f} MB)", flush=True)
    if total_mb > MAX_TOTAL_MB:
        print("ERROR: Planned total exceeds budget! Trimming optional items...", flush=True)
        # Drop ch_PP-OCRv5_rec_server if needed
        filtered = []
        running = 0.0
        for item in sizes:
            if running + item[3] <= MAX_TOTAL_MB:
                filtered.append(item)
                running += item[3]
            else:
                print(f"  [DROP] {item[0]} ({item[3]:.2f} MB) to stay under {MAX_TOTAL_MB} MB", flush=True)
        sizes = filtered
        print(f"Trimmed total: {running:.2f} MB", flush=True)

    actual_total = 0
    for name, url, sz, mb in sizes:
        dest = BASE_DIR / name
        print(f"Downloading {name}...", flush=True)
        got = download_file(url, dest, sz)
        actual_total += got

    print(f"\nDONE! Actual total downloaded: {actual_total / (1024*1024):.2f} MB ({actual_total / (1024*1024*1024):.3f} GB)", flush=True)


if __name__ == "__main__":
    main()
