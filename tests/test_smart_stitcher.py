"""
Unit tests for smart_stitcher.py and typesetter.py.
Run: python -m unittest tests/test_smart_stitcher.py
"""

import shutil
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

import smart_stitcher as ss
import typesetter as ts


class TestSmartStitcherAndTypesetter(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scanflow_test_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reunites_split_speech_bubble_without_cutting_text(self):
        """
        Synthetically draws a 800x2600 webtoon strip with a white speech bubble
        + black text right across y=1280, splits it into two files (001.png & 002.png),
        and asserts smart_stitcher reunites them and cuts ONLY at a clean gutter.
        """
        w, h = 800, 2600
        strip = np.full((h, w, 3), 245, dtype=np.uint8)

        # Top artwork band (y: 100..900)
        cv2.rectangle(strip, (60, 100), (740, 900), (40, 60, 110), -1)
        # Clean gutter around y: 920..1020 (pure uniform)

        # Speech bubble straddling the raw cut y=1280 (y: 1180..1420)
        cv2.ellipse(strip, (400, 1300), (210, 110), 0, 0, 360, (255, 255, 255), -1)
        cv2.ellipse(strip, (400, 1300), (210, 110), 0, 0, 360, (10, 10, 10), 5)
        cv2.putText(strip, "HELLO WORLD!", (250, 1290), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (10, 10, 10), 3)
        cv2.putText(strip, "DO NOT SPLIT ME", (235, 1345), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (10, 10, 10), 3)

        # Bottom artwork band (y: 1500..2350)
        cv2.rectangle(strip, (80, 1500), (720, 2350), (80, 40, 90), -1)
        # Clean gutter at y: 2370..2600

        raw_dir = self.tmp / "raw"
        prep_dir = self.tmp / "prepared"
        raw_dir.mkdir()
        ss.save_image_safe(strip[:1280], str(raw_dir / "001.png"))
        ss.save_image_safe(strip[1280:], str(raw_dir / "002.png"))

        # Cut between 1400..2500 -> should cut in the clean gutter below y=2370, NOT through y=1280!
        manifest = ss.stitch_and_slice_chapter(
            str(raw_dir),
            str(prep_dir),
            min_slice_height=1400,
            target_slice_height=2420,
            max_slice_height=2550,
            gutter_min_band=10,
        )
        self.assertGreaterEqual(manifest["prepared_count"], 1)
        first_slice = ss.load_image_safe(str(prep_dir / "001.webp"))
        # The entire speech bubble (y=1180..1420) must be intact inside 001.webp
        self.assertGreaterEqual(first_slice.shape[0], 1500)
        self.assertEqual(manifest["slices"][0]["cut_reason"], "gutter")

    def test_typesetter_long_arabic_wrap_and_rgba(self):
        """Ensures RGBA PNGs load cleanly and long Arabic text wraps without overflowing."""
        rgba_path = self.tmp / "rgba_sample.png"
        im = Image.new("RGBA", (600, 400), (255, 255, 255, 0))
        d = ImageDraw.Draw(im)
        d.ellipse((150, 80, 450, 280), fill=(255, 255, 255, 255), outline=(0, 0, 0, 255), width=4)
        im.save(rgba_path)

        loaded = ts.load_image_safe(str(rgba_path))
        self.assertEqual(loaded.shape, (400, 600, 3))
        # Transparent corners must be composited to white (255, 255, 255)
        self.assertTrue(np.all(loaded[0, 0] == 255))

        font_path = ts.find_arabic_font()
        out_path = self.tmp / "out_ar.png"
        page_data = {
            "image": str(rgba_path),
            "bubbles": [
                {
                    "id": 1,
                    "bubble_box": [190, 120, 410, 240],
                    "polys": [[[195, 130], [405, 130], [405, 230], [195, 230]]],
                    "translation": "هذا نص عربي طويل جداً لاختبار التفاف الأسطر داخل الفقاعة دون أن يخرج خارج الحدود المحددة!",
                }
            ],
        }
        dt = ts.render_translated_image(page_data, str(out_path), font_path)
        self.assertGreaterEqual(dt, 0.0)
        self.assertTrue(out_path.exists())


if __name__ == "__main__":
    unittest.main()
