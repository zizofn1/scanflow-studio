"""Tests for Batch 3 (v1.34.4) OCR post-processing, VLM fallback helpers, and typesetter safety."""

import numpy as np
from PIL import Image, ImageDraw

from core import ocr_postprocess, vlm_ocr_fallback
from core.settings import DEFAULT_SETTINGS, _sanitize_settings
import typesetter


def test_is_ocr_artwork_noise():
    assert ocr_postprocess.is_ocr_artwork_noise("", 0.9) is True
    assert ocr_postprocess.is_ocr_artwork_noise("...", 0.9) is True
    assert ocr_postprocess.is_ocr_artwork_noise("x", 0.7) is True
    assert ocr_postprocess.is_ocr_artwork_noise("I", 0.7) is False
    assert ocr_postprocess.is_ocr_artwork_noise("Hello!", 0.9) is False


def test_clean_english_ocr_text():
    assert ocr_postprocess.clean_english_ocr_text("(RAWL") == "CRAWL"
    assert ocr_postprocess.clean_english_ocr_text("SUBQUESTI") == "SUBQUEST!"
    assert ocr_postprocess.clean_english_ocr_text("0HEY") == "HEY"
    assert ocr_postprocess.clean_english_ocr_text("YO.U") == "YOU"
    assert ocr_postprocess.clean_english_ocr_text("THÉ") == "THE"
    assert "HELLO" in ocr_postprocess.clean_english_ocr_text("HELLO的")


def test_postprocess_ocr_bubbles_filters_and_renumbers():
    bubbles = [
        {"id": 1, "text": "...", "script": "en", "avg_score": 0.9},
        {"id": 2, "text": "(RAWL", "script": "en", "avg_score": 0.92},
        {"id": 3, "text": "SUBQUESTI", "script": "en", "avg_score": 0.95},
    ]
    out = ocr_postprocess.postprocess_ocr_bubbles(bubbles)
    assert len(out) == 2
    assert [b["id"] for b in out] == [1, 2]
    assert out[0]["text"] == "CRAWL"
    assert out[1]["text"] == "SUBQUEST!"


def test_vlm_ocr_fallback_models_and_settings_default():
    assert DEFAULT_SETTINGS["vlm_ocr_fallback"] is False
    assert _sanitize_settings({"vlm_ocr_fallback": True})["vlm_ocr_fallback"] is True
    # Confirm suspicious bubble detection
    assert vlm_ocr_fallback.is_suspicious_ocr_bubble({"text": "Hello", "script": "en", "avg_score": 0.6}) is True
    assert vlm_ocr_fallback.is_suspicious_ocr_bubble({"text": "Hello", "script": "en", "avg_score": 0.95}) is False


def test_typesetter_clamp_and_oversized_word_wrap():
    img = np.full((100, 100, 3), 255, dtype=np.uint8)
    # Missing / invalid box should safely skip instead of raising KeyError
    _, _, _, skipped = typesetter.clean_bubble_region(img, {})
    assert skipped is True
    _, _, _, skipped2 = typesetter.clean_bubble_region(img, {"bubble_box": [120, 120, 150, 150]})
    assert skipped2 is True
    # Out-of-bounds valid box gets clamped
    assert typesetter._clamp_bubble_box([-10, -5, 200, 50], 100, 100) == (0, 0, 100, 50)

    # Oversized single Arabic word gets wrapped cleanly
    font_path = typesetter.find_arabic_font()
    font = typesetter.get_cached_font(font_path, 20)
    pil_img = Image.new("RGB", (100, 100), (255, 255, 255))
    draw = ImageDraw.Draw(pil_img)
    lines = typesetter.wrap_arabic_lines(draw, "مرحبابكفيالعالمالجديدالكبير", font, 60)
    assert len(lines) >= 2
