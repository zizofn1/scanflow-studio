import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Tuple

import arabic_reshaper
import cv2
import numpy as np
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

# Module-level font cache: (font_path, size) -> ImageFont.FreeTypeFont
_FONT_CACHE: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}
_CACHE_LOCK = threading.Lock()

# Modern Google Fonts (Cairo, Tajawal, Almarai) map isolated Arabic letters in the standard
# U+0600 block instead of Presentation Forms-B (U+FE80+), so use_unshaped_instead_of_isolated=True
# prevents missing-glyph tofu boxes (▯).
_ARABIC_RESHAPER = arabic_reshaper.ArabicReshaper({
    "use_unshaped_instead_of_isolated": True,
    "delete_harakat": False,
    "support_ligatures": True,
})

_AR_SFX_RE = re.compile(
    r"^[\s!؟?\.…]*(?:فو+ش|بو+م|كابو+م|سلاش|تشك|طا+خ|دو+م|هو+ش|با+م|ترا+خ|كرا+ش|زوو+م|ووش|هبابا|كابو)[\s!؟?\.…]*$"
)

# Qelleb 3la khatt 3arabi zwin f dossier 'fonts/' wla f Windows Fonts
FONT_CANDIDATES = [
    "fonts/Cairo-Bold.ttf",
    "fonts/Tajawal-Bold.ttf",
    r"C:\Windows\Fonts\tahomabd.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\tahoma.ttf",
    r"C:\Windows\Fonts\arial.ttf",
]


def find_arabic_font() -> str:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    raise FileNotFoundError(
        "Ma l9itch khatt 3arabi (.ttf). 7et khatt bhal Cairo-Bold.ttf f dossier 'fonts/'."
    )


def get_cached_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
    key = (font_path, size)
    with _CACHE_LOCK:
        font = _FONT_CACHE.get(key)
        if font is None:
            font = ImageFont.truetype(font_path, size)
            _FONT_CACHE[key] = font
        return font


def load_image_safe(image_path: str) -> np.ndarray:
    data = np.fromfile(image_path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"Ma9dertch n-9ra soura: {image_path}")
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        white = np.full_like(bgr, 255.0)
        return (bgr * alpha + white * (1.0 - alpha)).astype(np.uint8)
    return img


def save_image_safe(img: np.ndarray, out_path: str, webp_quality: int = 86):
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    ext = (Path(out_path).suffix or ".webp").lower()
    params = [cv2.IMWRITE_WEBP_QUALITY, webp_quality] if ext == ".webp" else []
    ok, buf = cv2.imencode(ext, img, params)
    if not ok:
        raise RuntimeError(f"Failed to encode image '{out_path}' with extension '{ext}'")
    buf.tofile(out_path)


_SHAPED_CACHE: Dict[str, str] = {}


def shape_arabic(text: str) -> str:
    """Kay-lase9 l-7orof l-3arabiya w kay-rattebha RTL m3a punctuation (memoized, zero missing glyphs)."""
    with _CACHE_LOCK:
        cached = _SHAPED_CACHE.get(text)
    if cached is not None:
        return cached
    reshaped = _ARABIC_RESHAPER.reshape(text)
    out = get_display(reshaped, base_dir="R")
    with _CACHE_LOCK:
        if len(_SHAPED_CACHE) > 4096:
            _SHAPED_CACHE.clear()
        _SHAPED_CACHE[text] = out
    return out


def _is_likely_sfx(bubble: dict) -> bool:
    """Detects sound effects (SFX) so we don't smear artwork with cv2.inpaint."""
    if bubble.get("is_sfx"):
        return True
    src = (bubble.get("text") or "").strip()
    ar = (bubble.get("translation") or "").strip()
    if _AR_SFX_RE.match(ar):
        return True
    try:
        import translator as tr
        if src and tr.match_sfx(src) is not None:
            return True
    except Exception:
        pass
    return False


def _clamp_bubble_box(box, img_w: int, img_h: int) -> Tuple[int, int, int, int] | None:
    """Validate and clamp a [x1, y1, x2, y2] bubble box to image bounds."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        x1, y1, x2, y2 = (int(v) for v in box)
    except (TypeError, ValueError):
        return None
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    if x2 <= 0 or y2 <= 0 or x1 >= img_w or y1 >= img_h:
        return None
    x1 = max(0, min(img_w - 1, x1))
    y1 = max(0, min(img_h - 1, y1))
    x2 = max(0, min(img_w, x2))
    y2 = max(0, min(img_h, y2))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def clean_bubble_region(img: np.ndarray, bubble: dict) -> Tuple[Tuple[int, int, int], bool, bool, bool]:
    """
    Kay-mse7 n-nas l-asli men soura (in-place) w kay-raje3:
    (bg_bgr, is_dark_bg, is_uniform, skipped)
    - Protects artwork from destructive inpainting on SFX / huge non-uniform boxes.
    - Blends textured/grainy/colored bubbles smoothly instead of flat solid rectangles.
    """
    h, w = img.shape[:2]
    clamped = _clamp_bubble_box(bubble.get("bubble_box"), w, h)
    if clamped is None:
        return (255, 255, 255), False, True, True
    x1, y1, x2, y2 = clamped
    box_w = max(1, x2 - x1)
    box_h = max(1, y2 - y1)
    pad = 14
    rx1, ry1 = max(0, x1 - pad), max(0, y1 - pad)
    rx2, ry2 = min(w, x2 + pad), min(h, y2 + pad)

    roi = img[ry1:ry2, rx1:rx2]
    if roi.size == 0:
        return (255, 255, 255), False, True, False

    # 1. Build exact mask from OCR polygons
    mask = np.zeros((ry2 - ry1, rx2 - rx1), dtype=np.uint8)
    for poly in bubble.get("polys", []):
        pts = np.array([[p[0] - rx1, p[1] - ry1] for p in poly], dtype=np.int32)
        cv2.fillPoly(mask, [pts], 255)
    if cv2.countNonZero(mask) == 0:
        cv2.rectangle(mask, (x1 - rx1, y1 - ry1), (x2 - rx1, y2 - ry1), 255, -1)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    dilated_mask = cv2.dilate(mask, kernel, iterations=1)

    # 2. Sample surrounding ring pixels to classify background (flat / textured / artwork)
    ring_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    ring = cv2.subtract(cv2.dilate(dilated_mask, ring_kernel, iterations=1), dilated_mask)
    ring_pixels = roi[ring > 0]

    if len(ring_pixels) < 10:
        bg_bgr = (255, 255, 255)
        ring_std = np.array([0.0, 0.0, 0.0])
        std_val = 0.0
    else:
        bg_bgr = tuple(int(v) for v in np.median(ring_pixels, axis=0))
        ring_std = np.std(ring_pixels.astype(np.float32), axis=0)
        std_val = float(np.mean(ring_std))

    is_flat = std_val < 7.0
    is_textured = 7.0 <= std_val < 36.0
    is_uniform = std_val < 22.0

    # 3. SFX / Artwork-destruction safety guard:
    # Never smear large non-uniform artwork panels or floating SFX over art!
    ar_text = (bubble.get("translation") or "").strip()
    mask_area_ratio = float(cv2.countNonZero(dilated_mask)) / max(1.0, float(w * h))
    is_sfx = _is_likely_sfx(bubble)
    if not is_flat:
        if is_sfx and std_val >= 14.0:
            return bg_bgr, False, False, True
        if not is_uniform and (mask_area_ratio > 0.10 or (box_h > 190 and len(ar_text) <= 16)):
            return bg_bgr, False, False, True

    # 4. Clean with feathered alpha blending so there are no harsh rectangular seams
    feather = cv2.GaussianBlur(dilated_mask, (9, 9), 0).astype(np.float32) / 255.0
    alpha = feather[:, :, None]

    if is_flat:
        fill = np.full_like(roi, bg_bgr, dtype=np.float32)
        blended = roi.astype(np.float32) * (1.0 - alpha) + fill * alpha
        roi[:] = np.clip(blended, 0, 255).astype(np.uint8)
    elif is_textured:
        # Preserve color gradients via TELEA + synthesize matched film-grain/stipple texture
        inpainted = cv2.inpaint(roi, dilated_mask, inpaintRadius=5, flags=cv2.INPAINT_TELEA).astype(np.float32)
        rng = np.random.default_rng(seed=(x1 * 31 + y1) & 0xFFFFFFFF)
        noise = rng.normal(0.0, np.clip(ring_std * 0.72, 0.0, 22.0), size=roi.shape).astype(np.float32)
        textured_fill = np.clip(inpainted + noise, 0, 255)
        blended = roi.astype(np.float32) * (1.0 - alpha) + textured_fill * alpha
        roi[:] = np.clip(blended, 0, 255).astype(np.uint8)
    else:
        inpainted = cv2.inpaint(roi, dilated_mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA).astype(np.float32)
        blended = roi.astype(np.float32) * (1.0 - alpha) + inpainted * alpha
        roi[:] = np.clip(blended, 0, 255).astype(np.uint8)

    lum = 0.114 * bg_bgr[0] + 0.587 * bg_bgr[1] + 0.299 * bg_bgr[2]
    is_dark = lum < 128
    return bg_bgr, is_dark, is_uniform, False


def _split_oversized_word(
    draw: ImageDraw.ImageDraw, word: str, font: ImageFont.FreeTypeFont, max_width: int
) -> List[str]:
    """Break a single Arabic word that exceeds max_width into fitting chunks."""
    if len(word) <= 1 or max_width <= 0:
        return [word]
    bb = draw.textbbox((0, 0), shape_arabic(word), font=font)
    if (bb[2] - bb[0]) <= max_width:
        return [word]
    chunks: List[str] = []
    cur = ""
    for ch in word:
        cand = cur + ch
        cbb = draw.textbbox((0, 0), shape_arabic(cand), font=font)
        if cur and (cbb[2] - cbb[0]) > max_width:
            chunks.append(cur)
            cur = ch
        else:
            cur = cand
    if cur:
        chunks.append(cur)
    return chunks or [word]


def wrap_arabic_lines(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int
) -> List[str]:
    """Kay-9sem n-nas l-3arabi l-stor m-nasbin l-3ard dial bubble (fast word-width estimate + exact check)."""
    raw_words = text.split()
    if not raw_words:
        return []
    words: List[str] = []
    for w in raw_words:
        words.extend(_split_oversized_word(draw, w, font, max_width))
    if len(words) == 1:
        return words

    # Pre-measure individual word widths + space once per font size instead of reshaping O(W) prefixes
    space_w = max(2, draw.textbbox((0, 0), " ", font=font)[2])
    word_widths = [
        draw.textbbox((0, 0), shape_arabic(w), font=font)[2] - draw.textbbox((0, 0), shape_arabic(w), font=font)[0]
        for w in words
    ]

    lines: List[str] = []
    current = words[0]
    cur_est_w = word_widths[0]

    for word, ww in zip(words[1:], word_widths[1:]):
        if cur_est_w + space_w + ww <= max_width:
            candidate = f"{current} {word}"
            # Verify exact ligature width only near boundary (>88% of max_width)
            if cur_est_w + space_w + ww > max_width * 0.88:
                bb = draw.textbbox((0, 0), shape_arabic(candidate), font=font)
                exact_w = bb[2] - bb[0]
                if exact_w <= max_width:
                    current = candidate
                    cur_est_w = exact_w
                else:
                    lines.append(current)
                    current = word
                    cur_est_w = ww
            else:
                current = candidate
                cur_est_w += space_w + ww
        else:
            lines.append(current)
            current = word
            cur_est_w = ww
    lines.append(current)
    return lines


def draw_arabic_in_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    box: List[int],
    font_path: str,
    is_dark_bg: bool,
    is_uniform: bool = True,
    img_size: Tuple[int, int] = (2000, 4000),
):
    """Kay-lqa akbar font_size li kay-dkhol f bubble_box w kay-centri l-ktaba b diqqa."""
    x1, y1, x2, y2 = box
    img_w, img_h = img_size
    # Elliptical inner padding: slightly narrower than raw box so text avoids oval borders
    raw_w = max(24, x2 - x1)
    raw_h = max(24, y2 - y1)
    bw = max(24, int(raw_w * 0.96))
    bh = max(24, int(raw_h * 1.04))
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2

    max_font = min(42, max(14, int(bh * 0.55)))
    min_font = 8

    best_font = get_cached_font(font_path, min_font)
    best_lines = wrap_arabic_lines(draw, text, best_font, bw) or [text]
    best_spacing = max(2, int(min_font * 0.25))

    def _measure_block(lines: List[str], font: ImageFont.FreeTypeFont, spacing: int):
        bboxes = []
        max_w = 0
        total_h = 0
        for idx, ln in enumerate(lines):
            shaped = shape_arabic(ln)
            bb = draw.textbbox((0, 0), shaped, font=font)
            lw = bb[2] - bb[0]
            lh = max(1, bb[3] - bb[1])
            max_w = max(max_w, lw)
            total_h += lh + (spacing if idx > 0 else 0)
            bboxes.append((shaped, bb, lw, lh))
        return max_w, total_h, bboxes

    _, _, best_bboxes = _measure_block(best_lines, best_font, best_spacing)

    # Binary search over [min_font, max_font] (~5 probes instead of up to 35 linear probes)
    lo, hi = min_font, max_font
    while lo <= hi:
        mid = (lo + hi) // 2
        font = get_cached_font(font_path, mid)
        lines = wrap_arabic_lines(draw, text, font, bw)
        if not lines:
            hi = mid - 1
            continue
        spacing = max(3, int(mid * 0.25))
        max_w, total_h, bboxes = _measure_block(lines, font, spacing)
        if max_w <= bw and total_h <= bh:
            best_font = font
            best_lines = lines
            best_spacing = spacing
            best_bboxes = bboxes
            lo = mid + 1
        else:
            hi = mid - 1

    # Stronger stroke on non-uniform/inpainted backgrounds for readability
    stroke_w = 1 if is_uniform else 2
    text_color = (245, 245, 245) if is_dark_bg else (15, 15, 15)
    stroke_color = (15, 15, 15) if is_dark_bg else (255, 255, 255)

    total_block_h = sum(b[3] for b in best_bboxes) + best_spacing * max(0, len(best_bboxes) - 1)
    y_cursor = max(4, min(img_h - total_block_h - 4, cy - total_block_h // 2))

    for shaped, bb, lw, lh in best_bboxes:
        lx = max(4, min(img_w - lw - 4, cx - lw // 2 - bb[0]))
        ly = y_cursor - bb[1]
        draw.text(
            (lx, ly),
            shaped,
            font=best_font,
            fill=text_color,
            stroke_width=stroke_w,
            stroke_fill=stroke_color,
        )
        y_cursor += lh + best_spacing


def render_translated_image(page_data: dict, out_path: str, font_path: str) -> float:
    t0 = time.perf_counter()
    bubbles = page_data.get("bubbles", [])
    has_any_text = any((not b.get("skip")) and (b.get("translation") or "").strip() for b in bubbles)
    src_path = page_data["image"]
    if not has_any_text and Path(src_path).suffix.lower() == (Path(out_path).suffix or ".webp").lower():
        import shutil
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        shutil.copyfile(src_path, out_path)
        return round(time.perf_counter() - t0, 3)

    img_bgr = load_image_safe(src_path)
    img_h, img_w = img_bgr.shape[:2]

    # 1. Clean kol bubble w 7fed wach dark + uniform + skipped (SFX over artwork)
    bubble_styles = []
    for b in page_data.get("bubbles", []):
        if b.get("skip") or not (b.get("translation") or "").strip():
            bubble_styles.append((False, True, True))
            continue
        _, is_dark, is_uniform, skipped = clean_bubble_region(img_bgr, b)
        bubble_styles.append((is_dark, is_uniform, skipped))

    # 2. Convert BGR -> PIL RGB bach n-ketbo l-3arabiya
    pil_img = Image.fromarray(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_img)

    for b, (is_dark, is_uniform, skipped) in zip(page_data.get("bubbles", []), bubble_styles):
        if skipped or b.get("skip"):
            continue
        ar_text = (b.get("translation") or "").strip()
        if not ar_text:
            continue
        clamped = _clamp_bubble_box(b.get("bubble_box"), img_w, img_h)
        if clamped is None:
            continue
        draw_arabic_in_bubble(
            draw, ar_text, list(clamped), font_path, is_dark, is_uniform, (img_w, img_h)
        )

    # 3. Convert PIL RGB -> BGR w sauvegardi
    final_bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    save_image_safe(final_bgr, out_path)
    return round(time.perf_counter() - t0, 3)


if __name__ == "__main__":
    font_path = find_arabic_font()
    print(f"Using Arabic font: {font_path}\n")

    with open("data/translated_bubbles.json", "r", encoding="utf-8") as f:
        data = json.load(f)

    out_dir = "output/translated"
    os.makedirs(out_dir, exist_ok=True)

    for label, page in data.items():
        img_path = page["image"]
        if not os.path.exists(img_path):
            alt_path = os.path.join("samples", os.path.basename(img_path))
            if os.path.exists(alt_path):
                img_path = alt_path
                page = {**page, "image": alt_path}
            else:
                print(f"[SKIP] {img_path} not found")
                continue
        out_file = os.path.join(out_dir, f"{label}_{Path(img_path).stem}_ar.png")
        dt = render_translated_image(page, out_file, font_path)
        print(f"[{label.upper()}] {img_path} -> {out_file} ({dt}s)")

    print(f"\nSaliina! 7ell dossier '{out_dir}/' bach t-chouf sowar m-tarjmin b l-3arabiya.")