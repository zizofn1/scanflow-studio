"""Unit tests for PIPE-03 (Jobs & Concurrency) and PIPE-04 (Storage, Vault, Sorting & Batch Safety)."""

import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import core.pipeline_runtime as pr
import core.storage as storage
import ocr_engine
import smart_stitcher as ss
import translator as tr
import vault


class TestPipe03AndPipe04(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scanflow_pipe0304_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- PIPE-04.1: Natural sort ---
    def test_natural_sort_order(self):
        names = [Path("1.png"), Path("10.png"), Path("2.png"), Path("20.png"), Path("3.png")]
        expected = ["1.png", "2.png", "3.png", "10.png", "20.png"]
        self.assertEqual([p.name for p in sorted(names, key=storage.natural_sort_key)], expected)
        self.assertEqual([p.name for p in sorted(names, key=ocr_engine._natural_sort_key)], expected)
        self.assertEqual([p.name for p in sorted(names, key=ss._natural_sort_key)], expected)

    # --- PIPE-04.3: Distinguish missing file from corrupted JSON / wrong vault key ---
    def test_read_capture_json_missing_vs_corrupted(self):
        missing = self.tmp / "does_not_exist.json"
        self.assertEqual(storage.read_capture_json(missing, default={"ok": True}), {"ok": True})

        corrupt = self.tmp / "corrupt.json"
        corrupt.write_text("{not valid json", encoding="utf-8")
        with self.assertRaises(storage.StorageReadError):
            storage.read_capture_json(corrupt, default={})

        locked = self.tmp / "locked.json"
        locked.write_text(
            json.dumps({
                "_sflow_locked": 2,
                "nonce": "AAAAAAAAAAAAAAAAAAAAAA==",
                "tag": "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=",
                "payload": "CCCC",
            }),
            encoding="utf-8",
        )
        with self.assertRaises(storage.StorageReadError):
            storage.read_capture_json(locked, default={})

    # --- PIPE-04.2: Vault verification before deleting loose images ---
    def test_pack_chapter_vault_preserves_images_on_verify_failure(self):
        ch_dir = self.tmp / "ch_vault_fail"
        ch_dir.mkdir()
        img = ch_dir / "001.png"
        img.write_bytes(b"fake-image-bytes-1234567890")
        with mock.patch.object(vault, "decrypt_bytes", side_effect=ValueError("tampered")):
            with self.assertRaises(ValueError):
                vault.pack_chapter_vault(ch_dir)
        self.assertTrue(img.exists(), "Loose image must not be deleted when vault verification fails")
        self.assertFalse((ch_dir / vault.VAULT_FILENAME).exists())

    def test_pack_chapter_vault_verifies_and_packs(self):
        ch_dir = self.tmp / "ch_vault_ok"
        ch_dir.mkdir()
        img = ch_dir / "001.png"
        img.write_bytes(b"fake-image-bytes-1234567890")
        res = vault.pack_chapter_vault(ch_dir)
        self.assertTrue(res["ok"])
        self.assertEqual(res["packed"], 1)
        self.assertFalse(img.exists())
        self.assertTrue((ch_dir / vault.VAULT_FILENAME).exists())

    # --- PIPE-04.2: OCR cleanup requires verified OCR results ---
    def test_cleanup_redundant_raw_images_requires_verified_ocr(self):
        ch_dir = self.tmp / "ch_cleanup"
        prep_dir = ch_dir / "prepared"
        prep_dir.mkdir(parents=True)
        raw_img = ch_dir / "001.png"
        raw_img.write_bytes(b"raw")
        (prep_dir / "001.webp").write_bytes(b"prep")

        # Missing ocr_bubbles.json -> must keep raw image
        self.assertEqual(pr.cleanup_redundant_raw_images(ch_dir), 0)
        self.assertTrue(raw_img.exists())

        # Corrupted ocr_bubbles.json -> must keep raw image
        (ch_dir / "ocr_bubbles.json").write_text("{bad json", encoding="utf-8")
        self.assertEqual(pr.cleanup_redundant_raw_images(ch_dir), 0)
        self.assertTrue(raw_img.exists())

        # Valid ocr_bubbles.json -> safe to delete raw image
        (ch_dir / "ocr_bubbles.json").write_text(
            json.dumps([{"image": str(prep_dir / "001.webp"), "bubbles": []}]),
            encoding="utf-8",
        )
        self.assertEqual(pr.cleanup_redundant_raw_images(ch_dir), 1)
        self.assertFalse(raw_img.exists())

    # --- PIPE-04.4: Strict parse_numbered_batch ---
    def test_parse_numbered_batch_strict_indices(self):
        # Missing #2 must NOT shift #3 into slot 1
        raw = "1. مرحبا\n3. وداعا\n"
        parsed = tr.parse_numbered_batch(raw, 3)
        self.assertEqual(parsed, {0: "مرحبا", 2: "وداعا"})
        self.assertNotIn(1, parsed)

        # Duplicate #1 invalidates index 0 instead of guessing
        raw_dup = "1. أول\n1. ثاني\n2. ثالث\n"
        parsed_dup = tr.parse_numbered_batch(raw_dup, 2)
        self.assertNotIn(0, parsed_dup)
        self.assertEqual(parsed_dup.get(1), "ثالث")

        # Out-of-range #4 is ignored
        raw_oor = "1. واحد\n4. خطأ\n"
        parsed_oor = tr.parse_numbered_batch(raw_oor, 2)
        self.assertEqual(parsed_oor, {0: "واحد"})

        # Unnumbered fallback rejected when expected_count > 1
        raw_unnum = "سطر أول\nسطر ثاني\n"
        self.assertEqual(tr.parse_numbered_batch(raw_unnum, 2), {})

        # Unnumbered fallback allowed for single-item batch
        self.assertEqual(tr.parse_numbered_batch("مرحبا", 1), {0: "مرحبا"})

    def test_translate_batch_rerequests_only_missing_index(self):
        fake_pool = mock.MagicMock()
        fake_pool.post_json.return_value = {
            "choices": [{"message": {"content": "1. مرحبا يا صديقي\n3. إلى اللقاء الآن\n"}}],
            "usage": {},
            "timings": {},
        }
        batch_items = [
            (0, "Hello my friend", []),
            (1, "Wait right here", []),
            (2, "See you later now", []),
        ]
        with mock.patch.object(
            tr,
            "translate_one_instrumented",
            return_value={
                "id": 1,
                "src": "Wait right here",
                "ar": "",
                "bypassed": False,
                "cache_hit": False,
                "latency_ms": 1.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cache_tokens": 0,
                "prompt_tps": 0.0,
                "gen_tps": 0.0,
                "leak_retried": False,
                "needs_review": False,
                "error": None,
            },
        ) as mock_one:
            out = tr.translate_batch_instrumented(fake_pool, batch_items, "en", 120)

        self.assertEqual(mock_one.call_count, 1)
        self.assertEqual(mock_one.call_args.args[1], 1)
        self.assertEqual(out[0]["ar"], "مرحبا يا صديقي")
        self.assertTrue(out[1]["batch_fallback"])
        self.assertTrue(out[1]["needs_review"])
        self.assertEqual(out[2]["ar"], "إلى اللقاء الآن")

    # --- PIPE-03.2: Cancellation token ---
    def test_stitch_and_ocr_respect_cancel_event(self):
        ch_dir = self.tmp / "ch_cancel"
        ch_dir.mkdir()
        (ch_dir / "001.png").write_bytes(b"x")
        ev = threading.Event()
        ev.set()
        with self.assertRaises(RuntimeError):
            ss.stitch_and_slice_chapter(str(ch_dir), str(ch_dir / "prepared"), cancel_event=ev)
        with self.assertRaises(RuntimeError):
            pr.run_ocr_sync(ch_dir, pr.OCRRequest(folder=ch_dir.name), cancel_event=ev)

    # --- PIPE-03.3: Persistence failure status ---
    def test_save_and_load_jobs_state_report_errors(self):
        orig_path = pr.JOBS_STATE_PATH
        try:
            pr.JOBS_STATE_PATH = self.tmp / "bad_jobs.json"
            with mock.patch.object(pr, "atomic_write_json", side_effect=OSError("disk full")):
                ok = pr.save_jobs_state(force=True)
            self.assertFalse(ok)
            status = pr.get_jobs_persistence_status()
            self.assertFalse(status["ok"])
            self.assertIn("disk full", status["last_error"])

            pr.JOBS_STATE_PATH.write_text("{corrupt", encoding="utf-8")
            self.assertFalse(pr.load_jobs_state())
            self.assertFalse(pr.get_jobs_persistence_status()["ok"])
        finally:
            pr.JOBS_STATE_PATH = orig_path

    # --- PIPE-03.4: Clean serialized SSE snapshot under lock ---
    def test_serialize_job_snapshot_strips_private_keys(self):
        jid = "test_snap_pipe03"
        try:
            with pr._jobs_lock:
                pr.jobs[jid] = {
                    "job_id": jid,
                    "status": "running",
                    "pct": 42,
                    "cancelled": False,
                    "_alive": True,
                    "_cancel_event": threading.Event(),
                }
            payload_str, status = pr.serialize_job_snapshot(jid)
            self.assertEqual(status, "running")
            parsed = json.loads(payload_str)
            self.assertEqual(parsed["pct"], 42)
            self.assertNotIn("_alive", parsed)
            self.assertNotIn("_cancel_event", parsed)
        finally:
            with pr._jobs_lock:
                pr.jobs.pop(jid, None)


if __name__ == "__main__":
    unittest.main()
