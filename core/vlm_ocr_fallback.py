"""Optional Qwen3-VL-2B fallback for suspicious low-confidence OCR bubble crops.

Disabled by default (settings.vlm_ocr_fallback = False). When enabled and the
Qwen3VL-2B GGUF + mmproj files are present on disk, spawns a temporary llama-server
on port 8089, re-reads up to MAX_VLM_SUSPECTS cropped bubbles, updates text or drops
EMPTY artwork false-positives, and always cleans up the temporary server in finally.
"""

from __future__ import annotations

import base64
import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from core.llama_manager import probe_llama_sync, start_llm, stop_llm
from core.ocr_postprocess import is_suspicious_ocr_bubble

logger = logging.getLogger(__name__)

VLM_PORT = 8089
VLM_URL = f"http://127.0.0.1:{VLM_PORT}"
MAX_VLM_SUSPECTS = 40
_MODEL_DIRS = (Path("models/ocr_bench"), Path("models"))


def find_llama_server_exe() -> Optional[Path]:
    """Locate llama-server executable locally or on PATH."""
    for candidate in (
        Path("llama/llama-server.exe"),
        Path("llama-server.exe"),
        Path("bin/llama-server.exe"),
        Path("tools/llama/llama-server.exe"),
        Path("llama/llama-server"),
        Path("bin/llama-server"),
    ):
        if candidate.is_file():
            return candidate
    found = shutil.which("llama-server") or shutil.which("llama-server.exe")
    return Path(found) if found else None


def find_vlm_ocr_models() -> Tuple[Optional[Path], Optional[Path]]:
    """Locate (qwen3vl_gguf, mmproj_gguf) on disk if installed."""
    vlm_model: Optional[Path] = None
    mmproj: Optional[Path] = None
    for d in _MODEL_DIRS:
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.gguf")):
            low = p.name.lower()
            if "qwen3vl" in low and "mmproj" in low and mmproj is None:
                mmproj = p
            elif "qwen3vl" in low and "mmproj" not in low and vlm_model is None:
                vlm_model = p
    return vlm_model, mmproj


def is_vlm_ocr_available() -> bool:
    """Return True if Qwen3-VL-2B GGUF, mmproj GGUF, and llama-server binary are available."""
    m, mm = find_vlm_ocr_models()
    if m is None or mm is None:
        return False
    return find_llama_server_exe() is not None


def _crop_bubble_png_b64(img: np.ndarray, box: List[int], pad: int = 12) -> Optional[str]:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    h, w = img.shape[:2]
    x1 = max(0, int(box[0]) - pad)
    y1 = max(0, int(box[1]) - pad)
    x2 = min(w, int(box[2]) + pad)
    y2 = min(h, int(box[3]) + pad)
    if x2 <= x1 or y2 <= y1:
        return None
    crop = img[y1:y2, x1:x2]
    ok, buf = cv2.imencode(".png", crop)
    if not ok:
        return None
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _wait_for_vlm_server(timeout_s: float = 45.0) -> bool:
    import urllib.request

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{VLM_URL}/health", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _query_vlm_crop(b64_png: str, lang: str) -> str:
    import json
    import urllib.request

    prompt = (
        f"Transcribe ONLY the exact {lang.upper()} comic dialogue text visible in this image crop. "
        "Preserve punctuation and capitalization. Do not translate or explain. "
        "If there is no readable text (only artwork/noise), output exactly EMPTY."
    )
    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_png}"}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        "temperature": 0.0,
        "max_tokens": 128,
    }
    req = urllib.request.Request(
        f"{VLM_URL}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"] or "").strip()


def refine_suspicious_bubbles_with_vlm(
    pages: List[dict],
    lang: str = "en",
    *,
    max_suspects: int = MAX_VLM_SUSPECTS,
) -> Dict[str, int]:
    """Re-read suspicious OCR bubbles with Qwen3-VL-2B; returns summary stats."""
    stats = {"suspects": 0, "updated": 0, "dropped": 0, "skipped": 0}
    if not pages:
        return stats
    model_path, mmproj_path = find_vlm_ocr_models()
    exe = find_llama_server_exe()
    if model_path is None or mmproj_path is None or exe is None:
        logger.info("VLM OCR fallback skipped: model/mmproj/llama-server missing.")
        return stats

    candidates: List[Tuple[int, int]] = []
    for p_idx, page in enumerate(pages):
        for b_idx, b in enumerate(page.get("bubbles") or []):
            if is_suspicious_ocr_bubble(b):
                candidates.append((p_idx, b_idx))
    if not candidates:
        return stats
    candidates = candidates[:max(1, int(max_suspects))]
    stats["suspects"] = len(candidates)

    was_llm_running = False
    try:
        was_llm_running = bool(probe_llama_sync().get("online"))
        if was_llm_running:
            stop_llm()
    except Exception as exc:
        logger.warning("Could not stop translation LLM before VLM OCR fallback: %s", exc)

    proc: Optional[subprocess.Popen] = None
    try:
        cmd = [
            str(exe),
            "-m", str(model_path),
            "--mmproj", str(mmproj_path),
            "--port", str(VLM_PORT),
            "--host", "127.0.0.1",
            "-c", "2048",
            "-ngl", "99",
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not _wait_for_vlm_server(timeout_s=60.0):
            logger.warning("Temporary Qwen3-VL-2B server did not become ready on port %d.", VLM_PORT)
            return stats

        from ocr_engine import load_image_safe

        img_cache: Dict[str, np.ndarray] = {}
        drop_by_page: Dict[int, set[int]] = {}
        for p_idx, b_idx in candidates:
            page = pages[p_idx]
            img_path = str(page.get("image") or "")
            if not img_path:
                stats["skipped"] += 1
                continue
            if img_path not in img_cache:
                try:
                    img_cache[img_path] = load_image_safe(img_path)
                except Exception:
                    stats["skipped"] += 1
                    continue
            bubble = page["bubbles"][b_idx]
            b64 = _crop_bubble_png_b64(img_cache[img_path], bubble.get("bubble_box"))
            if not b64:
                stats["skipped"] += 1
                continue
            try:
                ans = _query_vlm_crop(b64, lang)
            except Exception as exc:
                logger.warning("VLM OCR query failed for page %d bubble %d: %s", p_idx, b_idx, exc)
                stats["skipped"] += 1
                continue
            if not ans or ans.upper() == "EMPTY":
                drop_by_page.setdefault(p_idx, set()).add(b_idx)
                stats["dropped"] += 1
            elif ans != bubble.get("text"):
                bubble["text"] = ans
                bubble["vlm_refined"] = True
                stats["updated"] += 1

        for p_idx, drop_set in drop_by_page.items():
            kept = [b for i, b in enumerate(pages[p_idx].get("bubbles") or []) if i not in drop_set]
            for new_id, b in enumerate(kept, 1):
                b["id"] = new_id
            pages[p_idx]["bubbles"] = kept
            pages[p_idx]["num_bubbles"] = len(kept)
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if was_llm_running:
            try:
                start_llm(wait_ready=False)
            except Exception as exc:
                logger.warning("Failed to restart translation LLM after VLM OCR fallback: %s", exc)
    return stats
