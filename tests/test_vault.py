"""Offline unit tests for vault.py (round-trip, key overwrite protection, path traversal)."""

import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

import vault


@pytest.fixture(autouse=True)
def isolated_vault(tmp_path, monkeypatch):
    """Isolate vault key and captures directory inside tmp_path."""
    key_path = tmp_path / ".vault_key"
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", key_path)
    monkeypatch.setattr(vault, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )
    yield tmp_path
    monkeypatch.setattr(vault, "_CACHED_KEY", None)


def _make_sample_png(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), (10, 20, 30)).save(path, format="PNG")
    return path.read_bytes()


def test_pack_list_read_unpack_round_trip(isolated_vault):
    chapter_dir = isolated_vault / "captures" / "ch_roundtrip"
    prep_dir = chapter_dir / "prepared"
    tr_dir = chapter_dir / "translated"
    prep_dir.mkdir(parents=True)
    tr_dir.mkdir(parents=True)

    _make_sample_png(chapter_dir / "001.png")
    prep_bytes = b"RIFF....WEBPprepdata"
    tr_bytes = b"RIFF....WEBPtranslated"
    (prep_dir / "001.webp").write_bytes(prep_bytes)
    (tr_dir / "001_ar.webp").write_bytes(tr_bytes)

    res = vault.pack_chapter_vault(chapter_dir)
    assert res["ok"] is True
    assert res["packed"] == 3
    assert (chapter_dir / vault.VAULT_FILENAME).exists()
    assert not (chapter_dir / "001.png").exists()
    assert not (prep_dir / "001.webp").exists()
    assert not (tr_dir / "001_ar.webp").exists()

    listed = vault.list_vault_files(chapter_dir)
    assert len(listed) == 3
    assert "prepared/001.webp" in listed
    assert "translated/001_ar.webp" in listed
    assert ("001.png" in listed) or ("001.webp" in listed)

    # read_vault_file handles transparent .png -> .webp fallback when compressed
    root_data = vault.read_vault_file(chapter_dir, "001.png")
    assert root_data is not None and len(root_data) > 0
    assert vault.read_vault_file(chapter_dir, "prepared/001.webp") == prep_bytes
    assert vault.read_vault_file(chapter_dir, "translated/001_ar.webp") == tr_bytes

    restored = vault.unpack_chapter_vault(chapter_dir)
    assert restored == 3
    assert (prep_dir / "001.webp").read_bytes() == prep_bytes
    assert (tr_dir / "001_ar.webp").read_bytes() == tr_bytes
    assert (chapter_dir / "001.png").exists() or (chapter_dir / "001.webp").exists()


def test_locked_json_round_trip_and_tamper_detection(isolated_vault):
    target = isolated_vault / "captures" / "ch_json" / "chapter_info.json"
    payload = {"title": "Test Chapter", "chapter": "1", "note": "مرحبا"}
    vault.write_json_locked(target, payload)

    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk["_sflow_locked"] == 2
    assert vault.read_json_locked(target) == payload

    # Tampering with HMAC tag must raise ValueError
    on_disk["tag"] = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    target.write_text(json.dumps(on_disk), encoding="utf-8")
    with pytest.raises(ValueError, match="integrity check failed"):
        vault.read_json_locked(target)


def test_refuses_silent_key_regeneration_when_sflow_exists(isolated_vault):
    sflow_path = isolated_vault / "captures" / "ch1" / vault.VAULT_FILENAME
    sflow_path.parent.mkdir(parents=True)
    sflow_path.write_bytes(b"PK\x03\x04dummy")

    vault._CACHED_KEY = None
    assert not vault.VAULT_KEY_PATH.exists()

    with pytest.raises(RuntimeError, match="missing"):
        vault._get_vault_key()
    assert not vault.VAULT_KEY_PATH.exists()


def test_refuses_silent_key_overwrite_when_locked_json_exists_and_key_corrupt(isolated_vault):
    locked_json = isolated_vault / "captures" / "ch2" / "chapter_info.json"
    locked_json.parent.mkdir(parents=True)
    locked_json.write_text(json.dumps({"_sflow_locked": 2, "payload": "abc"}), encoding="utf-8")

    vault.VAULT_KEY_PATH.write_bytes(b"short")
    vault._CACHED_KEY = None

    with pytest.raises(RuntimeError, match="invalid/corrupted"):
        vault._get_vault_key()
    assert vault.VAULT_KEY_PATH.read_bytes() == b"short"


def test_backup_vault_key(isolated_vault):
    with pytest.raises(FileNotFoundError):
        vault.backup_vault_key()

    vault._get_vault_key()
    bak_path = vault.backup_vault_key()
    assert bak_path.exists()
    assert bak_path.read_bytes() == vault.VAULT_KEY_PATH.read_bytes()


def test_read_vault_file_rejects_path_traversal_and_sibling_prefix(isolated_vault):
    captures = isolated_vault / "captures"
    chapter_dir = captures / "ch1"
    sibling_dir = captures / "ch1_evil"
    chapter_dir.mkdir(parents=True)
    sibling_dir.mkdir(parents=True)

    (captures / "outside.txt").write_bytes(b"OUTSIDE_SECRET")
    (sibling_dir / "secret.txt").write_bytes(b"SIBLING_SECRET")

    assert vault.read_vault_file(chapter_dir, "../outside.txt") is None
    assert vault.read_vault_file(chapter_dir, "..\\outside.txt") is None
    assert vault.read_vault_file(chapter_dir, "../ch1_evil/secret.txt") is None
    assert vault.read_vault_file(chapter_dir, "..\\ch1_evil\\secret.txt") is None


def test_unpack_chapter_vault_skips_traversal_entries(isolated_vault):
    captures = isolated_vault / "captures"
    chapter_dir = captures / "ch1"
    sibling_dir = captures / "ch1_evil"
    chapter_dir.mkdir(parents=True)
    sibling_dir.mkdir(parents=True)

    vault_path = chapter_dir / vault.VAULT_FILENAME
    enc_ok = vault.encrypt_bytes(b"safe-data")
    enc_bad = vault.encrypt_bytes(b"evil-data")
    with zipfile.ZipFile(vault_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("001.png", enc_ok)
        zf.writestr("../escape.png", enc_bad)
        zf.writestr("..\\escape_win.png", enc_bad)
        zf.writestr("../ch1_evil/escape_sibling.png", enc_bad)

    restored = vault.unpack_chapter_vault(chapter_dir)
    assert restored == 1
    assert (chapter_dir / "001.png").read_bytes() == b"safe-data"
    assert not (captures / "escape.png").exists()
    assert not (captures / "escape_win.png").exists()
    assert not (sibling_dir / "escape_sibling.png").exists()
