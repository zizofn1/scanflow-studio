"""Settings, LLM profile/speed selection, memory control, restart, disk usage, backup, TM cache, and purge router."""

import asyncio
import hashlib
import json
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

import translator as tr
import vault
from core.captures_cache import invalidate_captures_cache
from core.config import (
    AUTO_DATASET_DIR,
    CAPTURES_DIR,
    CATALOG_TAGS_PATH,
    CHAPTERS_INDEX_PATH,
    DATASET_DIR,
    DISCOVER_SOURCES_PATH,
    GLOSSARIES_DIR,
    LIBRARY_SERIES_PATH,
    LLAMA_SERVER_URL,
    READING_STATE_PATH,
    SETTINGS_PATH,
    THUMBS_CACHE_DIR,
)
from core.llama_manager import (
    RESTART_EXIT_CODE,
    get_memory_stats,
    start_llm,
    stop_llm,
    trigger_system_restart,
    trim_process_memory,
)
from core.pipeline_runtime import (
    JOBS_STATE_PATH,
    get_captures_disk_usage_sync,
    is_any_pipeline_job_active,
    preview_purge_local_images_sync,
    purge_expired_local_images_sync,
    unload_ocr_engines,
)
from core.settings import (
    detect_profile_from_model_path,
    get_profiles_info,
    list_available_ner_models,
    load_settings,
    resolve_active_ner_config,
    save_settings,
    validate_ner_model_value,
)
from ocr_engine import inspect_ov_cache, prune_dead_ov_gpu_cache

router = APIRouter()

VAULT_KEY_PATH = vault.VAULT_KEY_PATH
ROOT_GLOSSARY_PATH = Path("glossary.json")
OV_MODELS_DIR = Path("models_ov")

_ACTIVE_JOB_MSG = (
    "Une tâche OCR ou de traduction est en cours. Patientez ou annulez-la avant de continuer."
)


class SettingsUpdateRequest(BaseModel):
    llm_profile: Optional[Literal["turbo", "q8", "quality"]] = None
    llm_slots: Optional[Literal[2, 4, 6]] = None
    ner_model: Optional[str] = None
    auto_purge_enabled: Optional[bool] = None
    purge_after_days: Optional[int] = Field(default=None, ge=1, le=365)
    auto_dataset_drive_offload: Optional[bool] = None
    vlm_ocr_fallback: Optional[bool] = None


class SystemRestartRequest(BaseModel):
    llm_profile: Optional[Literal["turbo", "q8", "quality"]] = None
    llm_slots: Optional[Literal[2, 4, 6]] = None


class TmCachePurgeRequest(BaseModel):
    mode: Literal["model", "legacy", "all"]
    model: Optional[str] = None


def _assert_no_active_jobs() -> None:
    if is_any_pipeline_job_active():
        raise HTTPException(status_code=409, detail=_ACTIVE_JOB_MSG)


def _compute_restart_required(settings: dict, llama_live: dict) -> bool:
    if not llama_live.get("online"):
        return False
    detected = llama_live.get("detected_profile")
    profile_mismatch = bool(detected and detected != settings.get("llm_profile"))
    live_slots = int(llama_live.get("total_slots") or 0)
    slots_mismatch = bool(live_slots and live_slots != int(settings.get("llm_slots") or 2))
    return profile_mismatch or slots_mismatch


_DISK_USAGE_TTL = 60.0
_disk_usage_cache: Dict[Tuple[str, Any], Tuple[float, Dict[str, Any]]] = {}


def _invalidate_disk_usage_cache() -> None:
    _disk_usage_cache.clear()


def _get_cached_disk_usage_sync(purge_after_days: Optional[int] = None) -> Dict[str, Any]:
    key = (str(CAPTURES_DIR.resolve()), purge_after_days)
    now = time.monotonic()
    cached = _disk_usage_cache.get(key)
    if cached is not None and (now - cached[0]) < _DISK_USAGE_TTL:
        return dict(cached[1])
    usage = get_captures_disk_usage_sync(purge_after_days)
    _disk_usage_cache[key] = (now, usage)
    return dict(usage)


async def _fetch_llama_live() -> dict:
    try:
        import scraper_bridge

        cached = scraper_bridge.get_cached_llama_live()
        if cached.get("ts", 0.0) > 0 and (time.monotonic() - cached["ts"]) < 10.0:
            model_path = str(cached.get("model_path") or "")
            return {
                "online": bool(cached.get("online")),
                "url": str(cached.get("url") or LLAMA_SERVER_URL),
                "model_path": model_path,
                "total_slots": int(cached.get("total_slots") or 0),
                "detected_profile": detect_profile_from_model_path(model_path),
            }
    except Exception:
        pass
    online = False
    model_path = ""
    total_slots = 0
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{LLAMA_SERVER_URL}/health")
            if r.status_code == 200:
                online = True
                try:
                    pr = await client.get(f"{LLAMA_SERVER_URL}/props")
                    if pr.status_code == 200:
                        pdata = pr.json()
                        model_path = str(pdata.get("model_path") or "")
                        total_slots = int(pdata.get("total_slots") or 0)
                except Exception:
                    pass
    except Exception:
        pass
    return {
        "online": online,
        "url": LLAMA_SERVER_URL,
        "model_path": model_path,
        "total_slots": total_slots,
        "detected_profile": detect_profile_from_model_path(model_path),
    }


@router.get("/api/settings")
async def get_settings_endpoint():
    settings = await asyncio.to_thread(load_settings)
    profiles = await asyncio.to_thread(get_profiles_info)
    available_ner_models = await asyncio.to_thread(list_available_ner_models)
    resolved_ner_cfg = await asyncio.to_thread(resolve_active_ner_config)
    from core.vlm_ocr_fallback import is_vlm_ocr_available

    llama_live, disk_usage, vlm_available = await asyncio.gather(
        _fetch_llama_live(),
        asyncio.to_thread(_get_cached_disk_usage_sync, settings["purge_after_days"]),
        asyncio.to_thread(is_vlm_ocr_available),
    )
    restart_required = _compute_restart_required(settings, llama_live)
    return {
        "ok": True,
        "settings": settings,
        "ner_model": settings["ner_model"],
        "available_ner_models": available_ner_models,
        "resolved_ner_model": resolved_ner_cfg["display_name"] if resolved_ner_cfg is not None else None,
        "vlm_ocr_available": vlm_available,
        "profiles": profiles,
        "llama_live": llama_live,
        "disk_usage": disk_usage,
        "restart_required": restart_required,
    }


@router.put("/api/settings")
async def update_settings_endpoint(req: SettingsUpdateRequest):
    updates = req.model_dump(exclude_none=True)
    if "ner_model" in updates:
        try:
            updates["ner_model"] = await asyncio.to_thread(
                validate_ner_model_value, updates["ner_model"]
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    saved = await asyncio.to_thread(save_settings, updates)
    profiles = await asyncio.to_thread(get_profiles_info)
    available_ner_models = await asyncio.to_thread(list_available_ner_models)
    resolved_ner_cfg = await asyncio.to_thread(resolve_active_ner_config)
    from core.vlm_ocr_fallback import is_vlm_ocr_available

    llama_live, disk_usage, vlm_available = await asyncio.gather(
        _fetch_llama_live(),
        asyncio.to_thread(get_captures_disk_usage_sync, saved["purge_after_days"]),
        asyncio.to_thread(is_vlm_ocr_available),
    )
    restart_required = _compute_restart_required(saved, llama_live)
    return {
        "ok": True,
        "settings": saved,
        "ner_model": saved["ner_model"],
        "available_ner_models": available_ner_models,
        "resolved_ner_model": resolved_ner_cfg["display_name"] if resolved_ner_cfg is not None else None,
        "vlm_ocr_available": vlm_available,
        "profiles": profiles,
        "llama_live": llama_live,
        "disk_usage": disk_usage,
        "restart_required": restart_required,
    }


@router.get("/api/settings/memory")
async def get_memory_endpoint():
    stats = await asyncio.to_thread(get_memory_stats)
    return {"ok": True, **stats}


@router.post("/api/settings/memory/free")
async def free_memory_endpoint():
    _assert_no_active_jobs()

    def _free_sync() -> dict:
        before = get_memory_stats()
        before_mb = round(before["backend_ram_mb"] + before["llm_ram_mb"], 1)
        llm_stopped = stop_llm()
        ocr_unloaded = unload_ocr_engines()
        invalidate_captures_cache(None, CAPTURES_DIR)
        trim_process_memory()
        after = get_memory_stats()
        after_mb = round(after["backend_ram_mb"] + after["llm_ram_mb"], 1)
        freed_mb = round(max(0.0, before_mb - after_mb), 1)
        return {
            "ok": True,
            "status": "ok",
            "before_mb": before_mb,
            "after_mb": after_mb,
            "freed_mb": freed_mb,
            "llm_stopped": llm_stopped,
            "ocr_unloaded": ocr_unloaded,
            "memory": after,
        }

    return await asyncio.to_thread(_free_sync)


@router.post("/api/settings/llm/start")
async def start_llm_endpoint():
    settings = await asyncio.to_thread(load_settings)
    res = await asyncio.to_thread(
        start_llm,
        settings["llm_profile"],
        settings["llm_slots"],
        True,
        60.0,
    )
    if not res.get("ok"):
        raise HTTPException(
            status_code=502,
            detail=res.get("error") or "Impossible de démarrer llama-server.",
        )
    try:
        import scraper_bridge

        scraper_bridge.refresh_cached_llama_live({"online": True, **res})
    except Exception:
        pass
    memory = await asyncio.to_thread(get_memory_stats)
    return {"ok": True, **res, "memory": memory}


@router.post("/api/settings/llm/stop")
async def stop_llm_endpoint():
    _assert_no_active_jobs()
    stopped = await asyncio.to_thread(stop_llm)
    try:
        import scraper_bridge

        scraper_bridge.refresh_cached_llama_live({"online": False, "model_path": "", "total_slots": 0})
    except Exception:
        pass
    memory = await asyncio.to_thread(get_memory_stats)
    return {"ok": True, "stopped": stopped, "memory": memory}


@router.post("/api/settings/llm/switch")
async def switch_llm_live_endpoint(req: Optional[SystemRestartRequest] = None):
    """Hot-switch llama-server model profile / slots without restarting the FastAPI backend."""
    _assert_no_active_jobs()
    updates = req.model_dump(exclude_none=True) if req is not None else {}
    saved = await asyncio.to_thread(save_settings, updates) if updates else await asyncio.to_thread(load_settings)
    await asyncio.to_thread(stop_llm)
    res = await asyncio.to_thread(
        start_llm,
        saved["llm_profile"],
        saved["llm_slots"],
        True,
        90.0,
        True,
    )
    if not res.get("ok"):
        try:
            import scraper_bridge

            scraper_bridge.refresh_cached_llama_live({"online": False, "model_path": "", "total_slots": 0})
        except Exception:
            pass
        raise HTTPException(
            status_code=502,
            detail=res.get("error") or "Échec du basculement à chaud de llama-server.",
        )
    try:
        import scraper_bridge

        scraper_bridge.refresh_cached_llama_live({"online": True, **res})
    except Exception:
        pass
    llama_live = await _fetch_llama_live()
    memory = await asyncio.to_thread(get_memory_stats)
    return {
        "ok": True,
        "settings": saved,
        "llama_live": llama_live,
        "restart_required": False,
        "memory": memory,
    }


@router.post("/api/settings/system/restart")
async def restart_system_endpoint(req: Optional[SystemRestartRequest] = None):
    _assert_no_active_jobs()
    updates = req.model_dump(exclude_none=True) if req is not None else {}
    if updates:
        saved = await asyncio.to_thread(save_settings, updates)
    else:
        saved = await asyncio.to_thread(load_settings)
    await asyncio.to_thread(stop_llm)
    timer = threading.Timer(0.35, trigger_system_restart)
    timer.daemon = True
    timer.start()
    return {
        "ok": True,
        "status": "restarting",
        "settings": saved,
        "exit_code": RESTART_EXIT_CODE,
    }


def _dir_stats(path: Path) -> Tuple[int, int]:
    """Return (total_bytes, file_count) for a directory tree safely."""
    if not path.exists() or not path.is_dir():
        return 0, 0
    total_bytes = 0
    file_count = 0
    for p in path.rglob("*"):
        if not p.is_file():
            continue
        try:
            total_bytes += p.stat().st_size
            file_count += 1
        except OSError:
            continue
    return total_bytes, file_count


def _build_storage_breakdown_sync() -> Dict[str, Any]:
    """Compute detailed disk breakdown across captures, OV cache, datasets, jobs, thumbs, and TM cache."""
    cap_bytes, _cap_files = _dir_stats(CAPTURES_DIR)
    cap_chapters = 0
    compactable_chapters = 0
    reclaimable_raw_bytes = 0
    reclaimable_raw_files = 0
    if CAPTURES_DIR.exists() and CAPTURES_DIR.is_dir():
        for d in CAPTURES_DIR.iterdir():
            if not d.is_dir():
                continue
            cap_chapters += 1
            insp = vault.inspect_chapter_vault_reclaimable(d)
            if insp["has_redundant_raw"]:
                compactable_chapters += 1
                reclaimable_raw_bytes += insp["reclaimable_bytes"]
                reclaimable_raw_files += insp["redundant_raw_count"]

    ov_info = inspect_ov_cache(str(OV_MODELS_DIR))
    auto_bytes, auto_files = _dir_stats(AUTO_DATASET_DIR)
    train_bytes, train_files = _dir_stats(DATASET_DIR)
    thumbs_bytes, thumbs_files = _dir_stats(THUMBS_CACHE_DIR)

    jobs_exists = JOBS_STATE_PATH.exists() and JOBS_STATE_PATH.is_file()
    jobs_bytes = JOBS_STATE_PATH.stat().st_size if jobs_exists else 0

    tm_path = Path(tr.ensure_tm_cache_path(tr.DEFAULT_TM_CACHE_PATH))
    tm_exists = tm_path.exists() and tm_path.is_file()
    tm_bytes = tm_path.stat().st_size if tm_exists else 0
    tm_entries = 0
    if tm_exists:
        tm_data = tr.load_json_dict(str(tm_path))
        tm_entries = len(tm_data)

    total_tracked = (
        cap_bytes
        + ov_info["total_bytes"]
        + auto_bytes
        + train_bytes
        + jobs_bytes
        + thumbs_bytes
        + tm_bytes
    )

    return {
        "captures": {
            "bytes": cap_bytes,
            "chapters": cap_chapters,
            "compactable_chapters": compactable_chapters,
            "reclaimable_raw_bytes": reclaimable_raw_bytes,
            "reclaimable_raw_files": reclaimable_raw_files,
        },
        "ov_cache": {
            "bytes": ov_info["total_bytes"],
            "files": ov_info["total_files"],
            "dead_cl_cache_count": ov_info["dead_cl_cache_count"],
            "dead_cl_cache_bytes": ov_info["dead_cl_cache_bytes"],
            "blob_count": ov_info["blob_count"],
            "blob_bytes": ov_info["blob_bytes"],
        },
        "auto_dataset": {"bytes": auto_bytes, "files": auto_files},
        "training_dataset": {"bytes": train_bytes, "files": train_files},
        "jobs_state": {"bytes": jobs_bytes, "exists": jobs_exists},
        "thumbs_cache": {"bytes": thumbs_bytes, "files": thumbs_files},
        "tm_cache": {"bytes": tm_bytes, "entries": tm_entries, "exists": tm_exists},
        "total_tracked_bytes": total_tracked,
    }


def _collect_backup_files() -> List[Tuple[str, Path]]:
    """Collect whitelisted config/metadata files for backup ZIP (excludes captures & models)."""
    static_items: List[Tuple[str, Path]] = [
        ("data/.vault_key", VAULT_KEY_PATH),
        ("data/settings.json", SETTINGS_PATH),
        ("glossary.json", ROOT_GLOSSARY_PATH),
        ("data/catalog_tags.json", CATALOG_TAGS_PATH),
        ("data/discover_sources.json", DISCOVER_SOURCES_PATH),
        ("data/chapters_index.json", CHAPTERS_INDEX_PATH),
        ("data/library_series.json", LIBRARY_SERIES_PATH),
        ("data/reading_state.json", READING_STATE_PATH),
    ]
    out: List[Tuple[str, Path]] = []
    for arcname, path in static_items:
        if path.exists() and path.is_file():
            out.append((arcname, path))

    if GLOSSARIES_DIR.exists() and GLOSSARIES_DIR.is_dir():
        for p in sorted(GLOSSARIES_DIR.rglob("*")):
            if not p.is_file() or p.suffix.lower() == ".tmp":
                continue
            rel = p.relative_to(GLOSSARIES_DIR).as_posix()
            out.append((f"glossaries/{rel}", p))

    return out


def _build_backup_zip_spool() -> Tuple[Any, str]:
    """Create a SpooledTemporaryFile ZIP containing whitelisted config/metadata files + manifest.json."""
    files = _collect_backup_files()
    stamp = time.strftime("%Y%m%d_%H%M", time.localtime())
    filename = f"scanflow_backup_{stamp}.zip"

    spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    manifest_entries: List[Dict[str, Any]] = []
    total_bytes = 0

    try:
        with zipfile.ZipFile(spool, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arcname, path in files:
                try:
                    raw = path.read_bytes()
                except OSError:
                    continue
                sha = hashlib.sha256(raw).hexdigest()
                zf.writestr(arcname, raw)
                manifest_entries.append(
                    {
                        "path": arcname,
                        "size_bytes": len(raw),
                        "sha256": sha,
                    }
                )
                total_bytes += len(raw)

            manifest = {
                "version": 1,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "file_count": len(manifest_entries),
                "total_bytes": total_bytes,
                "files": manifest_entries,
            }
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        spool.seek(0)
        return spool, filename
    except Exception:
        spool.close()
        raise


def _iter_spool(spool: Any, chunk_size: int = 64 * 1024):
    while True:
        chunk = spool.read(chunk_size)
        if not chunk:
            break
        yield chunk


@router.get("/api/settings/storage")
async def get_storage_stats_endpoint():
    stats, breakdown = await asyncio.gather(
        asyncio.to_thread(get_captures_disk_usage_sync),
        asyncio.to_thread(_build_storage_breakdown_sync),
    )
    return {"ok": True, **stats, "breakdown": breakdown}


@router.post("/api/settings/storage/compact-vaults")
async def compact_vaults_endpoint(dry_run: bool = Query(default=True)):
    if not dry_run:
        _assert_no_active_jobs()

    def _run() -> Dict[str, Any]:
        candidates: List[Dict[str, Any]] = []
        total_raw_files = 0
        total_reclaimable = 0

        if CAPTURES_DIR.exists() and CAPTURES_DIR.is_dir():
            for d in sorted(CAPTURES_DIR.iterdir()):
                if not d.is_dir():
                    continue
                insp = vault.inspect_chapter_vault_reclaimable(d)
                if insp["has_redundant_raw"]:
                    candidates.append(
                        {
                            "folder": d.name,
                            "redundant_raw_count": insp["redundant_raw_count"],
                            "reclaimable_bytes": insp["reclaimable_bytes"],
                        }
                    )
                    total_raw_files += insp["redundant_raw_count"]
                    total_reclaimable += insp["reclaimable_bytes"]

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "chapters_count": len(candidates),
                "redundant_files": total_raw_files,
                "reclaimable_bytes": total_reclaimable,
                "reclaimed_bytes": 0,
                "chapters": candidates,
            }

        compacted = 0
        removed_files = 0
        reclaimed_bytes = 0
        errors: List[Dict[str, str]] = []

        for item in candidates:
            d = CAPTURES_DIR / item["folder"]
            if not d.exists() or not d.is_dir():
                continue
            try:
                before_bytes, _ = _dir_stats(d)
                res = vault.pack_chapter_vault(d, drop_root_raw_if_prepared=True)
                after_bytes, _ = _dir_stats(d)
                reclaimed_bytes += max(0, before_bytes - after_bytes)
                removed_files += int(res.get("dropped_raw", 0))
                compacted += 1
            except Exception as exc:
                errors.append({"folder": item["folder"], "error": str(exc)})

        if compacted > 0:
            invalidate_captures_cache(None, CAPTURES_DIR)
            _invalidate_disk_usage_cache()
            from core.events import publish_event
            publish_event("captures_changed", {"action": "bulk"})

        return {
            "ok": True,
            "dry_run": False,
            "chapters_count": compacted,
            "removed_files": removed_files,
            "reclaimable_bytes": total_reclaimable,
            "reclaimed_bytes": reclaimed_bytes,
            "errors": errors,
        }

    return await asyncio.to_thread(_run)


@router.post("/api/settings/storage/prune-ov-cache")
async def prune_ov_cache_endpoint(dry_run: bool = Query(default=True)):
    return await asyncio.to_thread(prune_dead_ov_gpu_cache, str(OV_MODELS_DIR), dry_run)


@router.get("/api/settings/backup/export")
async def export_backup_endpoint():
    spool, filename = await asyncio.to_thread(_build_backup_zip_spool)
    return StreamingResponse(
        _iter_spool(spool),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        background=BackgroundTask(spool.close),
    )


_MAX_BACKUP_BYTES = 100 * 1024 * 1024
_STATIC_BACKUP_TARGETS: Dict[str, Path] = {
    "data/.vault_key": VAULT_KEY_PATH,
    "data/settings.json": SETTINGS_PATH,
    "glossary.json": ROOT_GLOSSARY_PATH,
    "data/catalog_tags.json": CATALOG_TAGS_PATH,
    "data/discover_sources.json": DISCOVER_SOURCES_PATH,
    "data/chapters_index.json": CHAPTERS_INDEX_PATH,
    "data/library_series.json": LIBRARY_SERIES_PATH,
    "data/reading_state.json": READING_STATE_PATH,
}


def _resolve_backup_member_target(arcname: str) -> Optional[Path]:
    """Validate an archive member path and map it to its allowlisted local destination."""
    norm = arcname.replace("\\", "/")
    if not norm or norm.startswith("/") or ":" in norm:
        raise ValueError(f"Chemin interdit dans l'archive : {arcname}")
    parts = [p for p in norm.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"Traversée de chemin interdite : {arcname}")
    clean = "/".join(parts)
    if clean == "manifest.json":
        return None
    if clean in _STATIC_BACKUP_TARGETS:
        return _STATIC_BACKUP_TARGETS[clean]
    if clean.startswith("glossaries/"):
        rel = clean[len("glossaries/") :]
        if not rel or rel.endswith(".tmp"):
            return None
        dest = (GLOSSARIES_DIR / rel).resolve()
        if not dest.is_relative_to(GLOSSARIES_DIR.resolve()):
            raise ValueError(f"Chemin hors glossaries/ interdit : {arcname}")
        return dest
    return None


def _verify_backup_zip_bytes(raw_bytes: bytes) -> Dict[str, Any]:
    import io

    if not raw_bytes:
        raise ValueError("Archive vide.")
    if len(raw_bytes) > _MAX_BACKUP_BYTES:
        raise ValueError("Archive trop volumineuse (max 100 Mo).")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Fichier ZIP invalide : {exc}") from exc

    with zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise ValueError(f"Archive corrompue (membre : {bad_member}).")
        manifest: Optional[Dict[str, Any]] = None
        allowed_files: List[str] = []
        skipped_files: List[str] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            target = _resolve_backup_member_target(info.filename)
            if info.filename.replace("\\", "/").strip("/") == "manifest.json":
                try:
                    manifest = json.loads(zf.read(info.filename).decode("utf-8"))
                except Exception:
                    manifest = None
                continue
            if target is None:
                skipped_files.append(info.filename)
            else:
                allowed_files.append(info.filename.replace("\\", "/"))
        if not allowed_files:
            raise ValueError("Aucun fichier de sauvegarde ScanFlow reconnu dans l'archive.")
        if isinstance(manifest, dict) and isinstance(manifest.get("files"), list):
            allowed_set = set(allowed_files)
            for item in manifest["files"]:
                if not isinstance(item, dict):
                    continue
                m_path = str(item.get("path") or "").replace("\\", "/").strip("/")
                expected_sha = str(item.get("sha256") or "").strip().lower()
                if not m_path or not expected_sha or m_path not in allowed_set:
                    continue
                actual_sha = hashlib.sha256(zf.read(m_path)).hexdigest().lower()
                if actual_sha != expected_sha:
                    raise ValueError(f"Empreinte SHA-256 invalide : {m_path}")
        return {
            "ok": True,
            "valid": True,
            "file_count": len(allowed_files),
            "files": sorted(allowed_files),
            "skipped_count": len(skipped_files),
            "manifest": manifest,
        }


def _restore_backup_zip_bytes(raw_bytes: bytes) -> Dict[str, Any]:
    import io
    from core.storage import atomic_write_json

    verified = _verify_backup_zip_bytes(raw_bytes)
    restored: List[str] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        for arcname in verified["files"]:
            target = _resolve_backup_member_target(arcname)
            if target is None:
                continue
            payload = zf.read(arcname)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.suffix.lower() == ".json":
                parsed = json.loads(payload.decode("utf-8"))
                atomic_write_json(target, parsed)
            else:
                tmp_p = target.with_suffix(target.suffix + ".tmp")
                tmp_p.write_bytes(payload)
                tmp_p.replace(target)
            restored.append(arcname)
    invalidate_captures_cache(None, CAPTURES_DIR)
    _invalidate_disk_usage_cache()
    try:
        from core.events import publish_event

        publish_event("glossaries_changed", {"action": "restore"})
        publish_event("captures_changed", {"action": "bulk"})
    except Exception:
        pass
    return {
        "ok": True,
        "restored_count": len(restored),
        "files": restored,
    }


@router.post("/api/settings/backup/verify")
async def verify_backup_endpoint(request: Request):
    raw_bytes = await request.body()
    if len(raw_bytes) > _MAX_BACKUP_BYTES:
        raise HTTPException(status_code=413, detail="Archive trop volumineuse (max 100 Mo).")
    try:
        return await asyncio.to_thread(_verify_backup_zip_bytes, raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/settings/backup/restore")
async def restore_backup_endpoint(request: Request):
    _assert_no_active_jobs()
    raw_bytes = await request.body()
    if len(raw_bytes) > _MAX_BACKUP_BYTES:
        raise HTTPException(status_code=413, detail="Archive trop volumineuse (max 100 Mo).")
    try:
        return await asyncio.to_thread(_restore_backup_zip_bytes, raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/settings/tm-cache")
async def list_tm_cache_endpoint(
    q: str = Query(default=""),
    model: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    def _query() -> Dict[str, Any]:
        tm_path = Path(tr.ensure_tm_cache_path(tr.DEFAULT_TM_CACHE_PATH))
        size_bytes = tm_path.stat().st_size if tm_path.exists() and tm_path.is_file() else 0
        raw = tr.load_json_dict(str(tm_path))

        models_counts: Dict[str, int] = {}
        legacy_count = 0
        normalized: List[Dict[str, Any]] = []

        for k, v in raw.items():
            entry = tr.normalize_tm_entry(k, v)
            normalized.append(entry)
            if entry["legacy"]:
                legacy_count += 1
            else:
                m = entry["model"]
                models_counts[m] = models_counts.get(m, 0) + 1

        q_lower = q.strip().lower()
        model_filter = model.strip()
        model_filter_lower = model_filter.lower()

        filtered: List[Dict[str, Any]] = []
        for entry in normalized:
            if model_filter == "__legacy__":
                if not entry["legacy"]:
                    continue
            elif model_filter:
                if entry["model"].lower() != model_filter_lower:
                    continue
            if q_lower:
                if (
                    q_lower not in entry["key"].lower()
                    and q_lower not in entry["src"].lower()
                    and q_lower not in entry["ar"].lower()
                ):
                    continue
            filtered.append(entry)

        # Sort newest updated_at first, then deterministic key order
        filtered.sort(key=lambda e: (e["updated_at"], e["key"]), reverse=True)
        sorted_models = dict(sorted(models_counts.items(), key=lambda kv: (-kv[1], kv[0].lower())))

        return {
            "ok": True,
            "total": len(normalized),
            "filtered_total": len(filtered),
            "limit": limit,
            "offset": offset,
            "size_bytes": size_bytes,
            "legacy_untagged_count": legacy_count,
            "models": sorted_models,
            "entries": filtered[offset : offset + limit],
        }

    return await asyncio.to_thread(_query)


@router.delete("/api/settings/tm-cache/{key:path}")
async def delete_tm_cache_entry_endpoint(key: str):
    deleted = await asyncio.to_thread(tr.delete_tm_cache_entry, tr.DEFAULT_TM_CACHE_PATH, key)
    if not deleted:
        raise HTTPException(status_code=404, detail="Entrée TM introuvable.")
    return {"ok": True, "deleted": key}


@router.post("/api/settings/tm-cache/purge")
async def purge_tm_cache_endpoint(req: TmCachePurgeRequest):
    if req.mode == "model" and not (req.model or "").strip():
        raise HTTPException(
            status_code=400,
            detail="Le paramètre 'model' est requis pour mode='model'.",
        )
    try:
        return await asyncio.to_thread(
            tr.purge_tm_cache, tr.DEFAULT_TM_CACHE_PATH, req.mode, req.model
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/settings/purge-preview")
async def purge_preview_endpoint(days: Optional[int] = Query(default=None, ge=1, le=365)):
    preview = await asyncio.to_thread(preview_purge_local_images_sync, days)
    return {"ok": True, **preview}


@router.post("/api/settings/purge-execute")
async def purge_execute_endpoint(days: Optional[int] = Query(default=None, ge=1, le=365)):
    result = await asyncio.to_thread(purge_expired_local_images_sync, True, days)
    _invalidate_disk_usage_cache()
    if result.get("count", 0) > 0:
        invalidate_captures_cache(None, CAPTURES_DIR)
        from core.events import publish_event
        publish_event("captures_changed", {"action": "bulk"})
    disk_usage = await asyncio.to_thread(_get_cached_disk_usage_sync, days)
    return {**result, "disk_usage": disk_usage}
