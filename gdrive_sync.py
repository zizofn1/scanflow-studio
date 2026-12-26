"""ScanFlow Google Drive Sync — Free Google Drive API v3 vault offload, in-place replace & restore.

- Uses OAuth 2.0 Desktop credentials (`data/gdrive_credentials.json` or `client_secret_*.json`).
- Stores encrypted `chapter_vault.sflow` files under `ScanFlow_Vault/<series>/<folder>.sflow`.
- Replaces existing Drive files in-place (`files().update`) when a chapter is translated to AR
  or re-sent via Envoyer / Force.
"""

from __future__ import annotations

import io
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _replace_with_retry(tmp_path: Path, dest_path: Path, attempts: int = 8, delay: float = 0.05) -> None:
    """Atomically replace dest_path with tmp_path, retrying transient Windows PermissionError locks."""
    try:
        for attempt in range(attempts):
            try:
                os.replace(tmp_path, dest_path)
                return
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(delay)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    _replace_with_retry(tmp, path)

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
TOKEN_PATH = Path("data") / "gdrive_token.json"
DEFAULT_CREDS_PATH = Path("data") / "gdrive_credentials.json"
ROOT_FOLDER_NAME = "ScanFlow_Vault"
DATA_ROOT_FOLDER_NAME = "ScanFlow_Data"
AUTO_DATASET_ROOT_FOLDER_NAME = "ScanFlow_AutoDataset"

_AUTH_LOCK = threading.RLock()
_INTERACTIVE_AUTH_LOCK = threading.Lock()
_LAST_AUTH_ERROR: Optional[str] = None
_FOLDER_CACHE: Dict[str, str] = {}
_FOLDER_LOCK = threading.Lock()


def _imports_available() -> bool:
    try:
        import google.auth.transport.requests  # noqa: F401
        import google.oauth2.credentials  # noqa: F401
        import google_auth_oauthlib.flow  # noqa: F401
        import googleapiclient.discovery  # noqa: F401
        return True
    except Exception:
        return False


def find_credentials_path() -> Optional[Path]:
    """Locate OAuth client_secret JSON in data/ or workspace root."""
    if DEFAULT_CREDS_PATH.exists():
        return DEFAULT_CREDS_PATH
    for pattern in ("client_secret_*.json", "gdrive_credentials.json"):
        for base in (Path("data"), Path(".")):
            matches = sorted(base.glob(pattern))
            if matches:
                return matches[0]
    return None


def _load_credentials():
    global _LAST_AUTH_ERROR
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not TOKEN_PATH.exists():
        return None
    try:
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
    except Exception as exc:
        _LAST_AUTH_ERROR = f"Invalid token file: {exc}"
        return None
    if creds and creds.valid:
        _LAST_AUTH_ERROR = None
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            with _AUTH_LOCK:
                # Re-read in case another thread just refreshed TOKEN_PATH
                creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
                if creds and creds.valid:
                    _LAST_AUTH_ERROR = None
                    return creds
                creds.refresh(Request())
                _atomic_write_text(TOKEN_PATH, creds.to_json())
                _LAST_AUTH_ERROR = None
            return creds
        except Exception as exc:
            _LAST_AUTH_ERROR = str(exc)
            return None
    return None


def is_authorized() -> bool:
    if not _imports_available():
        return False
    return _load_credentials() is not None


def get_status() -> Dict[str, Any]:
    installed = _imports_available()
    creds_path = find_credentials_path()
    authorized = bool(installed and _load_credentials() is not None)
    return {
        "installed": installed,
        "has_credentials": creds_path is not None,
        "credentials_file": creds_path.name if creds_path else None,
        "authorized": authorized,
        "last_error": None if authorized else _LAST_AUTH_ERROR,
    }


def authorize_interactive() -> Dict[str, Any]:
    """Run one-time OAuth Desktop browser login and persist data/gdrive_token.json."""
    global _LAST_AUTH_ERROR
    if not _imports_available():
        raise RuntimeError("Google Drive packages not installed (google-api-python-client, google-auth-oauthlib)")
    creds_path = find_credentials_path()
    if creds_path is None:
        raise FileNotFoundError("OAuth credentials JSON not found (place client_secret_*.json in project or data/)")

    from google_auth_oauthlib.flow import InstalledAppFlow

    if not _INTERACTIVE_AUTH_LOCK.acquire(blocking=False):
        raise RuntimeError("Une connexion Google Drive est déjà en cours dans le navigateur.")
    try:
        existing = _load_credentials()
        if existing is not None:
            return {"ok": True, "authorized": True, "already_authorized": True}
        flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
        creds = flow.run_local_server(
            port=0,
            prompt="consent",
            access_type="offline",
            timeout_seconds=180,
        )
        with _AUTH_LOCK:
            _atomic_write_text(TOKEN_PATH, creds.to_json())
            _LAST_AUTH_ERROR = None
        return {"ok": True, "authorized": True, "already_authorized": False}
    finally:
        _INTERACTIVE_AUTH_LOCK.release()


def _build_service():
    from googleapiclient.discovery import build

    creds = _load_credentials()
    if creds is None:
        raise RuntimeError("Google Drive non connecté — cliquez sur 'Connecter Drive' d'abord.")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _safe_folder_name(name: str, fallback: str = "Misc") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]+', " ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:80] or fallback


def _escape_q(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


def _ensure_folder(service, name: str, parent_id: Optional[str] = None) -> str:
    cache_key = f"{parent_id or 'root'}::{name}"
    with _FOLDER_LOCK:
        if cache_key in _FOLDER_CACHE:
            return _FOLDER_CACHE[cache_key]

    q_parts = [
        f"name = '{_escape_q(name)}'",
        "mimeType = 'application/vnd.google-apps.folder'",
        "trashed = false",
    ]
    if parent_id:
        q_parts.append(f"'{parent_id}' in parents")
    res = service.files().list(q=" and ".join(q_parts), spaces="drive", fields="files(id, name)", pageSize=5).execute()
    files = res.get("files") or []
    if files:
        fid = files[0]["id"]
    else:
        body: Dict[str, Any] = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent_id:
            body["parents"] = [parent_id]
        created = service.files().create(body=body, fields="id").execute()
        fid = created["id"]

    with _FOLDER_LOCK:
        _FOLDER_CACHE[cache_key] = fid
    return fid


def _normalize_series_name(raw_name: str, fallback: str = "Unsorted") -> str:
    """Strip leading/trailing chapter labels so chapters group under their true manhwa folder."""
    s = (raw_name or "").strip()
    if not s:
        return fallback
    # Strip patterns like "第23話 - 23 ", "第15話 - ", "Chapter 10 - ", "Ep. 5 — ", "12화 - "
    s = re.sub(r"^(?:第\s*\d+(?:\.\d+)?\s*[話话回章]\s*[-–—:：]?\s*(?:\d+(?:\.\d+)?\s*)?)", "", s)
    s = re.sub(r"^(?:ch(?:apter)?|ep(?:isode)?)\s*\.?\s*\d+(?:\.\d+)?\s*[-–—:：|]\s*", "", s, flags=re.I)
    s = re.sub(r"^\d+(?:\.\d+)?\s*[화회]\s*[-–—:：|]\s*", "", s)
    s = re.sub(r"\s*[-–—|]\s*(?:ch(?:apter)?|ep(?:isode)?)\s*\.?\s*\d+(?:\.\d+)?.*$", "", s, flags=re.I)
    s = re.sub(r"^\s*[-–—_:]+\s*", "", s).strip()
    return _safe_folder_name(s, fallback)


def upload_or_replace_vault(
    vault_path: Path,
    series_name: str,
    chapter_folder_name: str,
    existing_file_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Upload `chapter_vault.sflow` to `ScanFlow_Vault/<series>/<folder>.sflow`, replacing old file in-place."""
    if not vault_path.exists():
        raise FileNotFoundError(f"Vault file missing: {vault_path}")

    from googleapiclient.http import MediaFileUpload

    service = _build_service()
    root_id = _ensure_folder(service, ROOT_FOLDER_NAME, parent_id=None)
    series_folder = _normalize_series_name(series_name or "Unsorted", "Unsorted")
    series_id = _ensure_folder(service, series_folder, parent_id=root_id)

    remote_name = f"{chapter_folder_name}.sflow"
    media = MediaFileUpload(str(vault_path), mimetype="application/octet-stream", resumable=True)

    target_id = (existing_file_id or "").strip() or None
    if not target_id:
        q = (
            f"name = '{_escape_q(remote_name)}' and '{series_id}' in parents "
            "and trashed = false"
        )
        found = service.files().list(q=q, spaces="drive", fields="files(id)", pageSize=1).execute().get("files") or []
        if found:
            target_id = found[0]["id"]

    if target_id:
        try:
            updated = service.files().update(
                fileId=target_id,
                body={"name": remote_name},
                media_body=media,
                fields="id, name, size, modifiedTime",
            ).execute()
            return {
                "file_id": updated["id"],
                "name": updated.get("name", remote_name),
                "size": int(updated.get("size") or vault_path.stat().st_size),
                "modified_time": updated.get("modifiedTime", ""),
                "replaced": True,
            }
        except Exception as exc:
            # Only fall back to creating a fresh file if the old file_id was deleted on Drive (HTTP 404).
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status != 404:
                raise
            media = MediaFileUpload(str(vault_path), mimetype="application/octet-stream", resumable=True)

    created = service.files().create(
        body={"name": remote_name, "parents": [series_id]},
        media_body=media,
        fields="id, name, size, modifiedTime",
    ).execute()
    return {
        "file_id": created["id"],
        "name": created.get("name", remote_name),
        "size": int(created.get("size") or vault_path.stat().st_size),
        "modified_time": created.get("modifiedTime", ""),
        "replaced": False,
    }


def download_vault(file_id: str, dest_vault_path: Path) -> int:
    """Download `chapter_vault.sflow` from Google Drive atomically to local chapter directory."""
    from googleapiclient.http import MediaIoBaseDownload

    service = _build_service()
    request = service.files().get_media(fileId=file_id)
    dest_vault_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_vault_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.sflow.tmp")
    try:
        with open(tmp_path, "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request, chunksize=8 * 1024 * 1024)
            done = False
            while not done:
                _, done = downloader.next_chunk()
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    _replace_with_retry(tmp_path, dest_vault_path)
    return dest_vault_path.stat().st_size


def upload_data_file(local_path: Path, category: str = "ocr", remote_name: Optional[str] = None) -> Dict[str, Any]:
    """Upload or replace a dataset file inside `ScanFlow_Data/<category>/` on Google Drive."""
    if not local_path.exists():
        raise FileNotFoundError(f"Data file missing: {local_path}")

    from googleapiclient.http import MediaFileUpload

    service = _build_service()
    data_root_id = _ensure_folder(service, DATA_ROOT_FOLDER_NAME, parent_id=None)
    cat_folder = _safe_folder_name(category, "misc")
    cat_id = _ensure_folder(service, cat_folder, parent_id=data_root_id)

    name = remote_name or local_path.name
    mimetype = "application/json" if local_path.suffix.lower() == ".json" else "application/octet-stream"
    media = MediaFileUpload(str(local_path), mimetype=mimetype, resumable=True)

    q = f"name = '{_escape_q(name)}' and '{cat_id}' in parents and trashed = false"
    found = service.files().list(q=q, spaces="drive", fields="files(id)", pageSize=1).execute().get("files") or []
    if found:
        updated = service.files().update(
            fileId=found[0]["id"],
            body={"name": name},
            media_body=media,
            fields="id, name, size, modifiedTime",
        ).execute()
        return {"file_id": updated["id"], "name": name, "category": cat_folder, "replaced": True}

    created = service.files().create(
        body={"name": name, "parents": [cat_id]},
        media_body=media,
        fields="id, name, size, modifiedTime",
    ).execute()
    return {"file_id": created["id"], "name": name, "category": cat_folder, "replaced": False}


def sync_training_data_to_drive(data_dir: Path = Path("data")) -> Dict[str, Any]:
    """Sync OCR and LLM training dataset manifests/archives to `ScanFlow_Data/{ocr,llm}/` on Drive."""
    if not is_authorized():
        return {"ok": False, "reason": "Google Drive non connecté", "uploaded": []}

    import zipfile

    uploaded: List[Dict[str, Any]] = []
    td = data_dir / "training_dataset"
    samples_json = td / "samples.json"
    if samples_json.exists():
        uploaded.append(upload_data_file(samples_json, category="ocr", remote_name="samples.json"))

    # Zip OCR & LLM dataset subfolders into ScanFlow_Data/ocr and ScanFlow_Data/llm
    bundle_specs = [
        ("ocr", "ocr_det.zip", td / "ocr_det"),
        ("ocr", "ocr_rec.zip", td / "ocr_rec"),
        ("llm", "translation.zip", td / "translation"),
        ("llm", "glossaries.zip", data_dir / "training_data" / "glossaries"),
    ]
    tmp_dir = data_dir / "_drive_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        for cat, zip_name, src_dir in bundle_specs:
            if not src_dir.exists():
                continue
            files = [p for p in src_dir.rglob("*") if p.is_file()]
            if not files:
                continue
            zp = tmp_dir / zip_name
            with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_STORED) as zf:
                for fp in files:
                    zf.write(fp, arcname=fp.relative_to(src_dir).as_posix())
            uploaded.append(upload_data_file(zp, category=cat, remote_name=zip_name))
            try:
                zp.unlink()
            except Exception:
                pass
    finally:
        try:
            tmp_dir.rmdir()
        except Exception:
            pass

    return {"ok": True, "uploaded": uploaded, "count": len(uploaded)}


def compute_file_hashes(file_path: Path, chunk_size: int = 1024 * 1024) -> Tuple[str, str]:
    """Stream file in chunks and return (md5_hex, sha256_hex)."""
    import hashlib

    md5_h = hashlib.md5()
    sha256_h = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            md5_h.update(chunk)
            sha256_h.update(chunk)
    return md5_h.hexdigest(), sha256_h.hexdigest()


def _ensure_folder_path(
    service,
    rel_parent_parts: List[str],
    root_name: str = AUTO_DATASET_ROOT_FOLDER_NAME,
) -> Tuple[str, str]:
    """Ensure `<root_name>/<part1>/<part2>/...` exists on Drive and return (leaf_id, folder_path)."""
    root_id = _ensure_folder(service, root_name, parent_id=None)
    curr_id = root_id
    sanitized_parts: List[str] = []
    for raw_part in rel_parent_parts:
        cleaned = _safe_folder_name(raw_part, "")
        if not cleaned or cleaned in (".", ".."):
            continue
        curr_id = _ensure_folder(service, cleaned, parent_id=curr_id)
        sanitized_parts.append(cleaned)
    full_path = "/".join([root_name, *sanitized_parts]) if sanitized_parts else root_name
    return curr_id, full_path


def upload_auto_dataset_archive(
    zip_path: Path,
    rel_path: str,
    existing_file_id: Optional[str] = None,
    *,
    max_retries: int = 3,
) -> Dict[str, Any]:
    """Upload or replace an auto_dataset ZIP under `ScanFlow_AutoDataset/<rel_parent>/<name>`.

    Performs strict post-upload verification: non-empty `id`, exact remote `size`,
    and matching `md5Checksum` (when provided by Drive API).
    """
    if not zip_path.is_file():
        raise FileNotFoundError(f"Archive missing: {zip_path}")
    local_size = zip_path.stat().st_size
    if local_size <= 0:
        raise ValueError(f"Archive is empty (0 bytes): {zip_path}")

    local_md5, local_sha256 = compute_file_hashes(zip_path)
    norm_rel = (rel_path or zip_path.name).replace("\\", "/").strip("/")
    parts = [p for p in norm_rel.split("/") if p and p not in (".", "..")]
    parent_parts = parts[:-1] if len(parts) > 1 else []
    remote_name = zip_path.name

    from googleapiclient.http import MediaFileUpload

    service = _build_service()
    parent_id, drive_folder_path = _ensure_folder_path(
        service, parent_parts, root_name=AUTO_DATASET_ROOT_FOLDER_NAME
    )

    target_id = (existing_file_id or "").strip() or None
    if not target_id:
        q = (
            f"name = '{_escape_q(remote_name)}' and '{parent_id}' in parents "
            "and trashed = false"
        )
        found = (
            service.files()
            .list(q=q, spaces="drive", fields="files(id)", pageSize=1)
            .execute()
            .get("files")
            or []
        )
        if found:
            target_id = found[0]["id"]

    fields = "id, name, size, md5Checksum, modifiedTime"
    attempts = max(1, int(max_retries))
    last_exc: Optional[Exception] = None
    result: Optional[Dict[str, Any]] = None
    replaced = False

    for attempt in range(attempts):
        try:
            media = MediaFileUpload(
                str(zip_path),
                mimetype="application/zip",
                resumable=True,
                chunksize=8 * 1024 * 1024,
            )
            if target_id:
                try:
                    result = (
                        service.files()
                        .update(
                            fileId=target_id,
                            body={"name": remote_name},
                            media_body=media,
                            fields=fields,
                        )
                        .execute()
                    )
                    replaced = True
                    break
                except Exception as exc:
                    status = getattr(getattr(exc, "resp", None), "status", None)
                    if status != 404:
                        raise
                    target_id = None
                    media = MediaFileUpload(
                        str(zip_path),
                        mimetype="application/zip",
                        resumable=True,
                        chunksize=8 * 1024 * 1024,
                    )

            result = (
                service.files()
                .create(
                    body={"name": remote_name, "parents": [parent_id]},
                    media_body=media,
                    fields=fields,
                )
                .execute()
            )
            replaced = False
            break
        except Exception as exc:
            last_exc = exc
            if attempt < attempts - 1:
                time.sleep(min(4.0, 0.5 * (2 ** attempt)))

    if result is None:
        raise RuntimeError(f"Drive upload failed after {attempts} attempt(s): {last_exc}")

    file_id = str(result.get("id") or "").strip()
    if not file_id:
        raise RuntimeError(f"Drive upload returned empty file_id for {norm_rel}")

    remote_size = int(result.get("size") or 0)
    if remote_size != local_size:
        raise RuntimeError(
            f"Drive size verification failed for {norm_rel}: local={local_size} != remote={remote_size}"
        )

    remote_md5 = str(result.get("md5Checksum") or "").strip().lower()
    if remote_md5 and remote_md5 != local_md5.lower():
        raise RuntimeError(
            f"Drive MD5 verification failed for {norm_rel}: local={local_md5} != remote={remote_md5}"
        )

    return {
        "ok": True,
        "verified": True,
        "file_id": file_id,
        "name": result.get("name", remote_name),
        "drive_folder_path": drive_folder_path,
        "size_bytes": remote_size,
        "md5": local_md5,
        "sha256": local_sha256,
        "remote_md5": remote_md5,
        "modified_time": result.get("modifiedTime", ""),
        "replaced": replaced,
    }


def _drive_range_get(file_id: str, start: int, end: int, *, token: str, timeout: float = 30.0) -> bytes:
    """Download inclusive byte range [start, end] from a Google Drive file via alt=media."""
    import urllib.request

    url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Range": f"bytes={start}-{end}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _parse_zip_central_directory(cd_bytes: bytes) -> List[Dict[str, Any]]:
    """Parse ZIP Central Directory headers into entry metadata dicts."""
    import struct

    entries: List[Dict[str, Any]] = []
    pos = 0
    total = len(cd_bytes)
    while pos + 46 <= total:
        sig = cd_bytes[pos : pos + 4]
        if sig != b"PK\x01\x02":
            break
        (
            _sig,
            _ver_made,
            _ver_need,
            _flags,
            method,
            _mod_time,
            _mod_date,
            crc32,
            comp_size,
            uncomp_size,
            name_len,
            extra_len,
            comment_len,
            _disk_start,
            _int_attr,
            _ext_attr,
            local_offset,
        ) = struct.unpack("<4sHHHHHHIIIHHHHHII", cd_bytes[pos : pos + 46])
        pos += 46
        name_bytes = cd_bytes[pos : pos + name_len]
        pos += name_len + extra_len + comment_len
        if pos > total:
            break
        try:
            name = name_bytes.decode("utf-8")
        except UnicodeDecodeError:
            name = name_bytes.decode("cp437", errors="replace")
        entries.append(
            {
                "name": name,
                "method": method,
                "crc32": crc32,
                "comp_size": comp_size,
                "uncomp_size": uncomp_size,
                "local_offset": local_offset,
            }
        )
    return entries


def extract_json_files_from_drive_zip(
    file_id: str,
    dest_dir: Path,
    *,
    file_size: Optional[int] = None,
    overwrite: bool = False,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """Fetch and extract ONLY *.json members from a Drive ZIP using HTTP Range requests.

    Avoids downloading images inside the archive by reading the EOCD/Central Directory
    at the end of the file and fetching only the compressed byte ranges of JSON entries.
    """
    import struct
    import zlib

    fid = str(file_id or "").strip()
    if not fid:
        raise ValueError("Missing Drive file_id")

    creds = _load_credentials()
    if creds is None:
        raise RuntimeError("Google Drive is not authorized.")
    token = creds.token

    size = int(file_size or 0)
    if size <= 0:
        service = _get_service()
        meta = service.files().get(fileId=fid, fields="size").execute()
        size = int(meta.get("size") or 0)
    if size < 22:
        raise ValueError(f"Remote ZIP too small ({size} bytes) for file_id={fid}")

    bytes_downloaded = 0
    tail_len = min(size, 65536 + 22)
    tail_start = size - tail_len
    tail = _drive_range_get(fid, tail_start, size - 1, token=token, timeout=timeout)
    bytes_downloaded += len(tail)

    eocd_pos = tail.rfind(b"PK\x05\x06")
    if eocd_pos == -1 or eocd_pos + 22 > len(tail):
        raise ValueError(f"ZIP EOCD not found in last {tail_len} bytes for file_id={fid}")

    (
        _sig,
        _disk_no,
        _cd_disk,
        _entries_disk,
        _entries_total,
        cd_size,
        cd_offset,
        _comment_len,
    ) = struct.unpack("<4sHHHHIIH", tail[eocd_pos : eocd_pos + 22])

    if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
        raise ValueError(f"ZIP64 archives are not supported by range extractor (file_id={fid})")

    if cd_offset >= tail_start and (cd_offset - tail_start + cd_size) <= len(tail):
        cd_start_rel = cd_offset - tail_start
        cd_bytes = tail[cd_start_rel : cd_start_rel + cd_size]
    else:
        cd_bytes = _drive_range_get(fid, cd_offset, cd_offset + cd_size - 1, token=token, timeout=timeout)
        bytes_downloaded += len(cd_bytes)

    all_entries = _parse_zip_central_directory(cd_bytes)
    json_entries = [
        e for e in all_entries
        if not e["name"].endswith("/") and e["name"].lower().endswith(".json")
    ]

    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: List[str] = []
    skipped: List[str] = []

    for ent in json_entries:
        rel_name = ent["name"].replace("\\", "/").lstrip("/")
        parts = [p for p in rel_name.split("/") if p and p != "."]
        if not parts or any(p == ".." for p in parts):
            continue
        out_path = dest_dir.joinpath(*parts)
        if out_path.is_file() and out_path.stat().st_size > 0 and not overwrite:
            skipped.append(rel_name)
            continue

        l_off = int(ent["local_offset"])
        comp_size = int(ent["comp_size"])
        uncomp_size = int(ent["uncomp_size"])
        name_len_cd = len(ent["name"].encode("utf-8"))
        # Read local header + likely extra field + compressed payload in one request
        est_end = min(size - 1, l_off + 30 + name_len_cd + 256 + comp_size - 1)
        buf = _drive_range_get(fid, l_off, est_end, token=token, timeout=timeout)
        bytes_downloaded += len(buf)
        if len(buf) < 30 or buf[:4] != b"PK\x03\x04":
            raise ValueError(f"Invalid local ZIP header for {rel_name} (file_id={fid})")

        l_name_len, l_extra_len = struct.unpack("<HH", buf[26:30])
        data_start = 30 + l_name_len + l_extra_len
        data_end = data_start + comp_size
        if len(buf) < data_end:
            missing_start = l_off + len(buf)
            missing_end = l_off + data_end - 1
            extra = _drive_range_get(fid, missing_start, missing_end, token=token, timeout=timeout)
            bytes_downloaded += len(extra)
            buf += extra
        comp_data = buf[data_start:data_end]

        method = int(ent["method"])
        if method == 0:
            raw = comp_data
        elif method == 8:
            raw = zlib.decompress(comp_data, -zlib.MAX_WBITS)
        else:
            raise ValueError(f"Unsupported ZIP compression method {method} for {rel_name}")

        if len(raw) != uncomp_size:
            raise ValueError(
                f"Size mismatch for {rel_name}: expected {uncomp_size}, got {len(raw)}"
            )
        actual_crc = zlib.crc32(raw) & 0xFFFFFFFF
        if actual_crc != int(ent["crc32"]):
            raise ValueError(
                f"CRC32 mismatch for {rel_name}: expected {ent['crc32']:#x}, got {actual_crc:#x}"
            )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(out_path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(raw)
        _replace_with_retry(tmp, out_path)
        extracted.append(rel_name)

    return {
        "ok": True,
        "file_id": fid,
        "extracted": extracted,
        "skipped": skipped,
        "json_count": len(json_entries),
        "bytes_downloaded": bytes_downloaded,
        "archive_size": size,
    }
