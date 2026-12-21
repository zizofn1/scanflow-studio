"""Persistent user settings (data/settings.json) and LLM profile definitions."""

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import core.config as core_config
from core.storage import atomic_write_json

_settings_lock = threading.Lock()
SETTINGS_PATH = core_config.SETTINGS_PATH

VALID_LLM_SLOTS = (2, 4, 6)

LLM_PROFILES: Dict[str, Dict[str, Any]] = {
    "turbo": {
        "id": "turbo",
        "label": "Turbo (1.8B Q4_K_M)",
        "model_name": "Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf",
        "model_path": "models/Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf",
        "fallback_model_path": "models/Hy-MT3-1.8B-MangaAR-Q8_0.gguf",
        "slots": 2,
        "ctx_size": 3072,
        "description": "Rapide · Léger en RAM · 1.8B Q4_K_M",
    },
    "q8": {
        "id": "q8",
        "label": "Équilibré (1.8B Q8_0)",
        "model_name": "Hy-MT3-1.8B-MangaAR-Q8_0.gguf",
        "model_path": "models/Hy-MT3-1.8B-MangaAR-Q8_0.gguf",
        "fallback_model_path": "models/Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf",
        "slots": 2,
        "ctx_size": 3072,
        "description": "Précision améliorée · 1.8B Q8_0",
    },
    "quality": {
        "id": "quality",
        "label": "Qualité (7B Q4_K_M)",
        "model_name": "Hy-MT3-7B-MangaAR-Q4_K_M.gguf",
        "model_path": "models/Hy-MT3-7B-MangaAR-Q4_K_M.gguf",
        "fallback_model_path": "",
        "slots": 2,
        "ctx_size": 3072,
        "description": "Qualité supérieure · Plus lourd en RAM · 7B Q4_K_M",
    },
}

DEFAULT_SETTINGS: Dict[str, Any] = {
    "llm_profile": "turbo",
    "llm_slots": 2,
    "auto_purge_enabled": False,
    "purge_after_days": 3,
    "auto_dataset_drive_offload": True,
}


def _sanitize_settings(raw: Dict[str, Any]) -> Dict[str, Any]:
    profile = str(raw.get("llm_profile") or DEFAULT_SETTINGS["llm_profile"]).strip().lower()
    if profile not in LLM_PROFILES:
        profile = DEFAULT_SETTINGS["llm_profile"]

    try:
        llm_slots = int(raw.get("llm_slots", DEFAULT_SETTINGS["llm_slots"]))
    except (TypeError, ValueError):
        llm_slots = DEFAULT_SETTINGS["llm_slots"]
    if llm_slots not in VALID_LLM_SLOTS:
        llm_slots = DEFAULT_SETTINGS["llm_slots"]

    auto_purge_raw = raw.get("auto_purge_enabled", DEFAULT_SETTINGS["auto_purge_enabled"])
    auto_purge_enabled = bool(auto_purge_raw)

    try:
        purge_days = int(raw.get("purge_after_days", DEFAULT_SETTINGS["purge_after_days"]))
    except (TypeError, ValueError):
        purge_days = DEFAULT_SETTINGS["purge_after_days"]
    purge_days = max(1, min(365, purge_days))

    auto_offload_raw = raw.get("auto_dataset_drive_offload", DEFAULT_SETTINGS["auto_dataset_drive_offload"])
    auto_dataset_drive_offload = bool(auto_offload_raw)

    return {
        "llm_profile": profile,
        "llm_slots": llm_slots,
        "auto_purge_enabled": auto_purge_enabled,
        "purge_after_days": purge_days,
        "auto_dataset_drive_offload": auto_dataset_drive_offload,
    }


def load_settings() -> Dict[str, Any]:
    """Load persisted settings from data/settings.json, falling back to defaults."""
    settings_path = core_config.SETTINGS_PATH
    with _settings_lock:
        if not settings_path.exists():
            return dict(DEFAULT_SETTINGS)
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return dict(DEFAULT_SETTINGS)
            return _sanitize_settings(data)
        except Exception:
            return dict(DEFAULT_SETTINGS)


def save_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    """Merge and atomically persist settings to data/settings.json."""
    settings_path = core_config.SETTINGS_PATH
    with _settings_lock:
        current = dict(DEFAULT_SETTINGS)
        if settings_path.exists():
            try:
                existing = json.loads(settings_path.read_text(encoding="utf-8"))
                if isinstance(existing, dict):
                    current = _sanitize_settings(existing)
            except Exception:
                pass
        merged = {**current, **{k: v for k, v in updates.items() if v is not None}}
        sanitized = _sanitize_settings(merged)
        atomic_write_json(settings_path, sanitized)
        return sanitized


def resolve_model_path(profile: str) -> Optional[str]:
    """Return an existing GGUF path for the requested profile (primary or fallback), or None."""
    pid = str(profile or "turbo").strip().lower()
    if pid not in LLM_PROFILES:
        pid = "turbo"
    cfg = LLM_PROFILES[pid]
    primary = Path(cfg["model_path"])
    if primary.exists() and primary.is_file():
        return cfg["model_path"]
    fb_str = cfg.get("fallback_model_path") or ""
    if fb_str:
        fallback = Path(fb_str)
        if fallback.exists() and fallback.is_file():
            return fb_str
    return None


def build_llama_server_args(
    profile: str,
    slots: int,
    model_path: Optional[str] = None,
    port: int = 8080,
) -> List[str]:
    """Build hardware-safe Vulkan llama-server CLI arguments for 2C/4T + Intel iGPU."""
    pid = str(profile or "turbo").strip().lower()
    if pid not in LLM_PROFILES:
        pid = "turbo"

    try:
        eff_slots = int(slots)
    except (TypeError, ValueError):
        eff_slots = 2
    if eff_slots not in VALID_LLM_SLOTS:
        eff_slots = 2

    if model_path:
        mpath = str(model_path)
    else:
        resolved = resolve_model_path(pid)
        mpath = resolved if resolved else LLM_PROFILES[pid]["model_path"]

    if pid == "quality":
        ctx = 4096 if eff_slots >= 4 else 3072
    else:
        ctx = eff_slots * 1536

    return [
        "-m", mpath,
        "-ngl", "99",
        "-t", "2",
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "-np", str(eff_slots),
        "-c", str(ctx),
        "-b", "256",
        "-ub", "256",
        "-cb",
        "--port", str(int(port)),
    ]


def get_profiles_info() -> Dict[str, Dict[str, Any]]:
    """Return LLM profile metadata enriched with on-disk GGUF availability and size."""
    info: Dict[str, Dict[str, Any]] = {}
    for pid, profile in LLM_PROFILES.items():
        primary = Path(profile["model_path"])
        fallback = Path(profile["fallback_model_path"]) if profile.get("fallback_model_path") else None
        resolved = ""
        size_bytes = 0
        available = False
        if primary.exists() and primary.is_file():
            available = True
            resolved = profile["model_path"]
            size_bytes = primary.stat().st_size
        elif fallback and fallback.exists() and fallback.is_file():
            available = True
            resolved = profile["fallback_model_path"]
            size_bytes = fallback.stat().st_size
        info[pid] = {
            **profile,
            "available": available,
            "resolved_path": resolved,
            "size_bytes": size_bytes,
        }
    return info


def detect_profile_from_model_path(model_path: str) -> Optional[str]:
    """Infer active LLM profile ('turbo', 'q8', or 'quality') from a llama-server model path."""
    if not model_path:
        return None
    low = model_path.lower()
    if "7b" in low:
        return "quality"
    if "1.8b" in low and "q8" in low:
        return "q8"
    if "1.8b" in low:
        return "turbo"
    return None
