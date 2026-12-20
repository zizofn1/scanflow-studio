"""ScanFlow Studio Vault — Ultra-fast transparent encryption for chapter images & JSON metadata.

- Locked JSONs (`ocr_bubbles.json`, `translated_bubbles.json`, `chapter_info.json`):
  Stored on disk as valid JSON envelopes `{"_sflow_locked": 1, "nonce": ..., "tag": ..., "payload": ...}`
  so `.json` files remain present on disk but unreadable without the local vault decoder.
- Locked Chapter Vault (`chapter_vault.sflow`):
  ZIP container where EVERY individual image entry is encrypted with `SFLW_V1` (HMAC-authenticated
  vectorized stream cipher). Listing files takes <0.5ms (reads ZIP directory only, zero decryption);
  serving a single image decrypts ONLY that image in <2ms.
"""

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import shutil
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

try:
    import numpy as np
except Exception:
    np = None

try:
    import cv2
except Exception:
    cv2 = None

VAULT_KEY_PATH = Path("data") / ".vault_key"
CAPTURES_DIR = Path("data") / "captures"
CHAPTERS_INDEX_PATH = Path("data") / "chapters_index.json"
ARCHIVED_CHAPTERS_DIR = Path("data") / "training_data" / "archived_chapters"
PRIVATE_GLOSSARIES_DIR = Path("glossaries") / "private"
VAULT_FILENAME = "chapter_vault.sflow"
MAGIC_VAULT = b"SFLW_V1\x00"

_KEY_LOCK = threading.Lock()
_CACHED_KEY: Optional[bytes] = None


def _file_has_locked_marker(path: Path) -> bool:
    if path.suffix == ".sflow":
        return True
    if path.suffix == ".json":
        try:
            head = path.read_bytes()[:256]
            return b'"_sflow_locked"' in head or b"_sflow_locked" in head
        except OSError:
            return False
    return False


def _has_locked_vault_data(
    captures_dir: Optional[Path] = None,
    extra_paths: Optional[List[Path]] = None,
) -> bool:
    """Return True if any `.sflow` archive or `_sflow_locked` JSON exists in locked storage locations."""
    if captures_dir is None:
        targets: List[Path] = [CAPTURES_DIR, CHAPTERS_INDEX_PATH, ARCHIVED_CHAPTERS_DIR, PRIVATE_GLOSSARIES_DIR]
        if extra_paths:
            targets.extend(Path(p) for p in extra_paths)
    else:
        targets = [Path(captures_dir)]
        if extra_paths:
            targets.extend(Path(p) for p in extra_paths)

    for target in targets:
        if not target.exists():
            continue
        if target.is_file():
            if _file_has_locked_marker(target):
                return True
            continue
        if target.is_dir():
            for path in target.rglob("*"):
                if path.is_file() and _file_has_locked_marker(path):
                    return True
    return False


def backup_vault_key(backup_path: Optional[Path] = None) -> Path:
    """Create a backup copy of `.vault_key` and return the destination path."""
    if not VAULT_KEY_PATH.exists():
        raise FileNotFoundError(f"Vault key not found at {VAULT_KEY_PATH}")
    dest = Path(backup_path) if backup_path is not None else VAULT_KEY_PATH.with_name(".vault_key.bak")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(VAULT_KEY_PATH, dest)
    return dest


def _get_vault_key() -> bytes:
    global _CACHED_KEY
    if _CACHED_KEY is not None:
        return _CACHED_KEY
    with _KEY_LOCK:
        if _CACHED_KEY is not None:
            return _CACHED_KEY
        VAULT_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        if VAULT_KEY_PATH.exists():
            raw = VAULT_KEY_PATH.read_bytes().strip()
            if len(raw) >= 32:
                _CACHED_KEY = hashlib.sha256(raw).digest()
                return _CACHED_KEY
            if _has_locked_vault_data():
                raise RuntimeError(
                    f"Vault key at '{VAULT_KEY_PATH}' is invalid/corrupted while encrypted vault data "
                    f"(.sflow or _sflow_locked) exists in '{CAPTURES_DIR}'. Refusing to regenerate key "
                    "to prevent permanent data loss. Restore your backed-up '.vault_key'."
                )
        elif _has_locked_vault_data():
            raise RuntimeError(
                f"Vault key at '{VAULT_KEY_PATH}' is missing while encrypted vault data "
                f"(.sflow or _sflow_locked) exists in '{CAPTURES_DIR}'. Refusing to generate a new key "
                "to prevent permanent data loss. Restore your backed-up '.vault_key'."
            )
        secret = os.urandom(32)
        VAULT_KEY_PATH.write_bytes(base64.urlsafe_b64encode(secret))
        _CACHED_KEY = hashlib.sha256(VAULT_KEY_PATH.read_bytes().strip()).digest()
        return _CACHED_KEY


def _xor_stream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    """Fast vectorized XOR stream cipher (derives 4 KB keystream block via SHA-256 + repeats via NumPy)."""
    n = len(data)
    if n == 0:
        return b""
    # Derive a unique 4096-byte keystream tile per (key, nonce)
    tile_blocks = [hashlib.sha256(key + nonce + i.to_bytes(4, "big")).digest() for i in range(128)]
    tile = b"".join(tile_blocks)  # 4096 bytes
    if np is not None:
        arr = np.frombuffer(data, dtype=np.uint8)
        t_arr = np.frombuffer(tile, dtype=np.uint8)
        reps = (n + len(t_arr) - 1) // len(t_arr)
        ks = np.tile(t_arr, reps)[:n]
        return np.bitwise_xor(arr, ks).tobytes()
    # Fallback without NumPy: big-int XOR
    reps = (n + len(tile) - 1) // len(tile)
    ks = (tile * reps)[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(ks, "big")).to_bytes(n, "big")


def _xor_stream_legacy(data: bytes, key: bytes, nonce: bytes) -> bytes:
    """Legacy block-by-block SHA-256 CTR stream (used only to migrate old vaults)."""
    n = len(data)
    if n == 0:
        return b""
    blocks = [hashlib.sha256(key + nonce + i.to_bytes(4, "big")).digest() for i in range((n + 31) // 32)]
    ks = b"".join(blocks)[:n]
    if np is not None:
        return np.bitwise_xor(np.frombuffer(data, dtype=np.uint8), np.frombuffer(ks, dtype=np.uint8)).tobytes()
    return (int.from_bytes(data, "big") ^ int.from_bytes(ks, "big")).to_bytes(n, "big")


def encrypt_bytes(plain: bytes) -> bytes:
    key = _get_vault_key()
    nonce = os.urandom(16)
    ct = _xor_stream(plain, key, nonce)
    tag = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    return MAGIC_VAULT + nonce + tag + ct


def decrypt_bytes(blob: bytes) -> bytes:
    if not blob.startswith(MAGIC_VAULT):
        return blob
    key = _get_vault_key()
    off = len(MAGIC_VAULT)
    nonce = blob[off : off + 16]
    tag = blob[off + 16 : off + 48]
    ct = blob[off + 48 :]
    expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Vault integrity check failed")
    return _xor_stream(ct, key, nonce)


def _decrypt_legacy_blob(blob: bytes) -> bytes:
    key = _get_vault_key()
    off = len(MAGIC_VAULT)
    nonce = blob[off : off + 16]
    tag = blob[off + 16 : off + 48]
    ct = blob[off + 48 :]
    expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Legacy vault integrity check failed")
    return _xor_stream_legacy(ct, key, nonce)


def write_json_locked(path: Path, data: Any) -> None:
    """Encrypt JSON data into a locked `.json` envelope on disk (atomic write)."""
    plain = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    key = _get_vault_key()
    nonce = os.urandom(16)
    ct = _xor_stream(plain, key, nonce)
    tag = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    envelope = {
        "_sflow_locked": 2,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
        "payload": base64.b64encode(ct).decode("ascii"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.05)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def read_json_locked(path: Path, default: Any = None) -> Any:
    """Read locked JSON envelope (v1 or v2) or legacy plain JSON file."""
    if not path.exists():
        return default
    raw_text = path.read_text(encoding="utf-8")
    obj = json.loads(raw_text)
    if isinstance(obj, dict) and obj.get("_sflow_locked") in (1, 2) and "payload" in obj:
        key = _get_vault_key()
        nonce = base64.b64decode(obj["nonce"])
        tag = base64.b64decode(obj["tag"])
        ct = base64.b64decode(obj["payload"])
        expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError(f"Locked JSON integrity check failed: {path.name}")
        if obj.get("_sflow_locked") == 1:
            plain = _xor_stream_legacy(ct, key, nonce)
        else:
            plain = _xor_stream(ct, key, nonce)
        return json.loads(plain.decode("utf-8"))
    return obj


def _is_zip_vault(vault_path: Path) -> bool:
    try:
        with open(vault_path, "rb") as f:
            return f.read(4) == b"PK\x03\x04"
    except Exception:
        return False


def _is_webp_bytes(raw: bytes) -> bool:
    return len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"


def _compress_to_webp(raw: bytes, rel_path: str, quality: int = 85) -> tuple[bytes, str]:
    """Compress PNG/JPG/BMP to compact WebP (quality=85) if smaller; keep WebP/covers intact."""
    ext = Path(rel_path).suffix.lower()
    if Path(rel_path).stem.lower() == "cover":
        return raw, rel_path
    if _is_webp_bytes(raw):
        if ext != ".webp":
            return raw, Path(rel_path).with_suffix(".webp").as_posix()
        return raw, rel_path
    if ext == ".webp" or cv2 is None or np is None:
        return raw, rel_path
    try:
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
        if img is None:
            return raw, rel_path
        ok, buf = cv2.imencode(".webp", img, [cv2.IMWRITE_WEBP_QUALITY, quality])
        if ok:
            wb = buf.tobytes()
            if len(wb) < len(raw):
                return wb, Path(rel_path).with_suffix(".webp").as_posix()
    except Exception:
        pass
    return raw, rel_path


def _has_verified_ocr_bubbles(chapter_dir: Path) -> bool:
    """Return True if ocr_bubbles.json exists, decrypts/parses cleanly, and has valid page entries."""
    ocr_path = chapter_dir / "ocr_bubbles.json"
    if not ocr_path.exists():
        return False
    try:
        data = read_json_locked(ocr_path, None)
    except Exception:
        return False
    return bool(
        isinstance(data, list)
        and len(data) > 0
        and all(isinstance(p, dict) and "image" in p and "bubbles" in p for p in data)
    )


def inspect_chapter_vault_reclaimable(
    chapter_dir: Path,
    valid_exts: tuple = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".bmp"),
) -> Dict[str, Any]:
    """Read-only inspection of redundant root raw images in a chapter (vault + loose disk).

    Zero decryption: reads only the ZIP directory metadata and disk file sizes.
    Requires both `prepared/` images and a verified `ocr_bubbles.json`.
    """
    if not chapter_dir.exists() or not chapter_dir.is_dir():
        return {"has_redundant_raw": False, "redundant_raw_count": 0, "reclaimable_bytes": 0}
    if not _has_verified_ocr_bubbles(chapter_dir):
        return {"has_redundant_raw": False, "redundant_raw_count": 0, "reclaimable_bytes": 0}

    has_prepared = False
    raw_count = 0
    raw_bytes = 0

    vault_path = chapter_dir / VAULT_FILENAME
    if vault_path.exists() and _is_zip_vault(vault_path):
        try:
            with zipfile.ZipFile(vault_path, "r") as zf:
                for info in zf.infolist():
                    name = info.filename
                    ext = Path(name).suffix.lower()
                    if ext not in valid_exts:
                        continue
                    if name.startswith("prepared/"):
                        has_prepared = True
                    elif "/" not in name and Path(name).stem.lower() != "cover":
                        raw_count += 1
                        raw_bytes += int(info.file_size or 0)
        except (zipfile.BadZipFile, OSError) as exc:
            logger.warning("Failed to inspect vault %s: %s", vault_path, exc)
            return {"has_redundant_raw": False, "redundant_raw_count": 0, "reclaimable_bytes": 0}

    prep_dir = chapter_dir / "prepared"
    if not has_prepared and prep_dir.exists() and prep_dir.is_dir():
        try:
            for p in prep_dir.iterdir():
                if p.is_file() and p.suffix.lower() in valid_exts:
                    has_prepared = True
                    break
        except OSError:
            pass

    if not has_prepared:
        return {"has_redundant_raw": False, "redundant_raw_count": 0, "reclaimable_bytes": 0}

    try:
        for p in chapter_dir.iterdir():
            if (
                p.is_file()
                and p.suffix.lower() in valid_exts
                and p.stem.lower() != "cover"
            ):
                raw_count += 1
                try:
                    raw_bytes += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass

    return {
        "has_redundant_raw": raw_count > 0,
        "redundant_raw_count": raw_count,
        "reclaimable_bytes": raw_bytes,
    }


def pack_chapter_vault(
    chapter_dir: Path,
    valid_exts: tuple = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".bmp"),
    drop_root_raw_if_prepared: bool = True,
) -> Dict[str, Any]:
    """Pack & WebP-compress all chapter images into encrypted `chapter_vault.sflow` and remove loose images."""
    from core.storage import folder_lock

    with folder_lock(chapter_dir):
        vault_path = chapter_dir / VAULT_FILENAME
        entries: Dict[str, bytes] = {}  # rel_path -> encrypted bytes

        # Preserve existing vault entries (compressing any uncompressed PNG/JPG entries to WebP)
        if vault_path.exists():
            try:
                if _is_zip_vault(vault_path):
                    with zipfile.ZipFile(vault_path, "r") as zf:
                        for name in zf.namelist():
                            raw = zf.read(name)
                            plain = decrypt_bytes(raw) if raw.startswith(MAGIC_VAULT) else raw
                            comp, new_name = _compress_to_webp(plain, name)
                            entries[new_name] = encrypt_bytes(comp)
                else:
                    raw_zip = _decrypt_legacy_blob(vault_path.read_bytes())
                    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                        for name in zf.namelist():
                            comp, new_name = _compress_to_webp(zf.read(name), name)
                            entries[new_name] = encrypt_bytes(comp)
            except Exception as exc:
                logger.exception("Cannot read existing vault %s; aborting pack to protect data", vault_path)
                raise RuntimeError(f"Cannot read existing vault {vault_path}: {exc}") from exc

        to_delete: List[Path] = []
        for p in chapter_dir.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in valid_exts:
                continue
            rel = p.relative_to(chapter_dir).as_posix()
            comp, new_rel = _compress_to_webp(p.read_bytes(), rel)
            entries[new_rel] = encrypt_bytes(comp)
            to_delete.append(p)

        dropped_raw = 0
        if drop_root_raw_if_prepared:
            has_prepared = any(
                rel.startswith("prepared/") and Path(rel).suffix.lower() in valid_exts
                for rel in entries
            )
            if has_prepared and _has_verified_ocr_bubbles(chapter_dir):
                for rel in list(entries.keys()):
                    if (
                        "/" not in rel
                        and Path(rel).suffix.lower() in valid_exts
                        and Path(rel).stem.lower() != "cover"
                    ):
                        entries.pop(rel, None)
                        dropped_raw += 1

        if not entries:
            return {"ok": True, "packed": 0, "dropped_raw": dropped_raw}

        tmp = vault_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.sflow.tmp")
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as zf:
                for rel, enc_data in sorted(entries.items()):
                    zf.writestr(rel, enc_data)

            # Verify every archive entry before replacing the vault or deleting any loose image
            with zipfile.ZipFile(tmp, "r") as zf:
                bad_member = zf.testzip()
                if bad_member is not None:
                    raise IOError(f"Corrupted ZIP member in vault: {bad_member}")
                archived_names = set(zf.namelist())
                expected_names = set(entries.keys())
                if archived_names != expected_names:
                    raise IOError(
                        f"Vault entry mismatch: expected {len(expected_names)} entries, got {len(archived_names)}"
                    )
                for rel, enc_data in entries.items():
                    raw = zf.read(rel)
                    plain = decrypt_bytes(raw)
                    if len(enc_data) > len(MAGIC_VAULT) + 48 and len(plain) == 0:
                        raise IOError(f"Vault entry decrypted to empty payload: {rel}")

            for attempt in range(8):
                try:
                    os.replace(tmp, vault_path)
                    break
                except PermissionError:
                    if attempt == 7:
                        raise
                    time.sleep(0.05)
        except Exception:
            logger.exception("Vault verification or commit failed for %s; keeping standalone images", vault_path)
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise

        for p in to_delete:
            try:
                p.unlink()
            except Exception:
                pass

        for sub_name in ("prepared", "translated"):
            sub = chapter_dir / sub_name
            if sub.exists() and sub.is_dir():
                try:
                    if not any(sub.iterdir()):
                        sub.rmdir()
                except Exception:
                    pass

        return {
            "ok": True,
            "packed": len(entries),
            "dropped_raw": dropped_raw,
            "vault_kb": round(vault_path.stat().st_size / 1024, 1),
        }


def list_vault_files(chapter_dir: Path, prefix: str = "") -> List[str]:
    """List relative paths inside `chapter_vault.sflow` in <0.5ms (zero decryption!)."""
    vault_path = chapter_dir / VAULT_FILENAME
    names = set()
    if vault_path.exists():
        try:
            with zipfile.ZipFile(vault_path, "r") as zf:
                for n in zf.namelist():
                    if not prefix or n.startswith(prefix):
                        names.add(n)
        except Exception:
            pass
    root_str = str(chapter_dir)
    stack = [root_str]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        if entry.name == VAULT_FILENAME or entry.name.endswith(".json"):
                            continue
                        rel = os.path.relpath(entry.path, root_str).replace("\\", "/")
                        if not prefix or rel.startswith(prefix):
                            names.add(rel)
        except OSError:
            continue
    return sorted(names)


def read_vault_file(chapter_dir: Path, rel_path: str) -> Optional[bytes]:
    """Read a single file from disk or decrypt ONLY that single entry from `chapter_vault.sflow` (<2ms)."""
    rel_clean = rel_path.lstrip("/").replace("\\", "/")
    disk_path = (chapter_dir / rel_clean).resolve()
    if disk_path.exists() and disk_path.is_file() and disk_path.is_relative_to(chapter_dir.resolve()):
        return disk_path.read_bytes()

    vault_path = chapter_dir / VAULT_FILENAME
    if vault_path.exists() and _is_zip_vault(vault_path):
        try:
            with zipfile.ZipFile(vault_path, "r") as zf:
                names = set(zf.namelist())
                if rel_clean in names:
                    return decrypt_bytes(zf.read(rel_clean))
                webp_alt = Path(rel_clean).with_suffix(".webp").as_posix()
                if webp_alt in names:
                    return decrypt_bytes(zf.read(webp_alt))
        except (zipfile.BadZipFile, ValueError, OSError) as exc:
            logger.warning("Failed to read '%s' from vault %s: %s", rel_clean, vault_path, exc)
            return None
    return None


class ChapterVaultReader:
    """Reads a chapter's `.sflow` ZIP directory once for multi-file operations (e.g. export)."""

    def __init__(self, chapter_dir: Path):
        self.chapter_dir = Path(chapter_dir)
        self._resolved_dir = self.chapter_dir.resolve()
        self._zf: Optional[zipfile.ZipFile] = None
        self._zip_names: set[str] = set()

        vault_path = self.chapter_dir / VAULT_FILENAME
        if vault_path.exists() and _is_zip_vault(vault_path):
            try:
                self._zf = zipfile.ZipFile(vault_path, "r")
                self._zip_names = set(self._zf.namelist())
            except (zipfile.BadZipFile, OSError) as exc:
                logger.warning("Failed to open vault %s: %s", vault_path, exc)
                self.close()

    def list_files(self, prefix: str = "") -> List[str]:
        """List relative paths across the open ZIP vault and loose files on disk."""
        names = set()
        for n in self._zip_names:
            if not prefix or n.startswith(prefix):
                names.add(n)

        root_str = str(self.chapter_dir)
        if self.chapter_dir.exists():
            stack = [root_str]
            while stack:
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                if entry.name == VAULT_FILENAME or entry.name.endswith(".json"):
                                    continue
                                rel = os.path.relpath(entry.path, root_str).replace("\\", "/")
                                if not prefix or rel.startswith(prefix):
                                    names.add(rel)
                except OSError:
                    continue
        return sorted(names)

    def read_file(self, rel_path: str) -> Optional[bytes]:
        """Read a single file from disk or decrypt it using the already-open ZIP handle."""
        rel_clean = rel_path.lstrip("/").replace("\\", "/")
        disk_path = (self.chapter_dir / rel_clean).resolve()
        if disk_path.exists() and disk_path.is_file() and disk_path.is_relative_to(self._resolved_dir):
            try:
                return disk_path.read_bytes()
            except OSError:
                return None

        if self._zf is not None:
            try:
                if rel_clean in self._zip_names:
                    return decrypt_bytes(self._zf.read(rel_clean))
                webp_alt = Path(rel_clean).with_suffix(".webp").as_posix()
                if webp_alt in self._zip_names:
                    return decrypt_bytes(self._zf.read(webp_alt))
            except (zipfile.BadZipFile, ValueError, OSError, KeyError) as exc:
                logger.warning("Failed to read '%s' from open vault %s: %s", rel_clean, self.chapter_dir, exc)
                return None
        return None

    def close(self) -> None:
        if self._zf is not None:
            try:
                self._zf.close()
            except Exception:
                pass
            self._zf = None


@contextmanager
def open_chapter_vault(chapter_dir: Path) -> Iterator[ChapterVaultReader]:
    """Context manager opening a chapter's `.sflow` ZIP directory once for bulk reads."""
    reader = ChapterVaultReader(chapter_dir)
    try:
        yield reader
    finally:
        reader.close()


def stat_vault_file(chapter_dir: Path, rel_path: str) -> Optional[tuple[int, int]]:
    """Return `(mtime_ns, size)` for a loose file or vaulted entry with zero decryption."""
    rel_clean = rel_path.lstrip("/").replace("\\", "/")
    disk_path = (chapter_dir / rel_clean).resolve()
    if disk_path.exists() and disk_path.is_file() and disk_path.is_relative_to(chapter_dir.resolve()):
        try:
            st = disk_path.stat()
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    vault_path = chapter_dir / VAULT_FILENAME
    if vault_path.exists() and _is_zip_vault(vault_path):
        try:
            with zipfile.ZipFile(vault_path, "r") as zf:
                names = set(zf.namelist())
                matched: Optional[str] = None
                if rel_clean in names:
                    matched = rel_clean
                else:
                    webp_alt = Path(rel_clean).with_suffix(".webp").as_posix()
                    if webp_alt in names:
                        matched = webp_alt
                if matched is not None:
                    return vault_path.stat().st_mtime_ns, zf.getinfo(matched).file_size
        except (zipfile.BadZipFile, OSError, KeyError) as exc:
            logger.warning("Failed to stat '%s' in vault %s: %s", rel_clean, vault_path, exc)
            return None
    return None


def unpack_chapter_vault(chapter_dir: Path) -> int:
    """Temporarily restore images from `chapter_vault.sflow` to disk if loose images are absent."""
    vault_path = chapter_dir / VAULT_FILENAME
    if not vault_path.exists():
        return 0
    restored = 0
    if _is_zip_vault(vault_path):
        with zipfile.ZipFile(vault_path, "r") as zf:
            for name in zf.namelist():
                dest = (chapter_dir / name).resolve()
                if not dest.is_relative_to(chapter_dir.resolve()):
                    continue
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(decrypt_bytes(zf.read(name)))
                    restored += 1
    else:
        raw_zip = _decrypt_legacy_blob(vault_path.read_bytes())
        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
            for name in zf.namelist():
                dest = (chapter_dir / name).resolve()
                if not dest.is_relative_to(chapter_dir.resolve()):
                    continue
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(name))
                    restored += 1
    return restored
