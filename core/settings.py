"""Persistent user settings (data/settings.json) and LLM profile definitions."""

import json
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from core.config import SETTINGS_PATH
from core.storage import atomic_write_json

_settings_lock = threading.Lock()

LLM_PROFILES: Dict[str, Dict[str, Any]] = {
    "turbo": {
        "id": "turbo",
        "label": "Turbo (1.8B Q4_K_M)",
        "model_name": "Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf",
        "model_path": "models/Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf",
        "fallback_model_path": "models/Hy-MT3-1.8B-MangaAR-Q8_0.gguf",
        "slots": 6,
        "ctx_size": 3072,
        "description": "Rapide · 6 slots parallèles · 1.8B Q4_K_M",
    },
    "quality": {
        "id": "quality",
        "label": "Qualité (7B Q4_K_M)",
        "model_name": "Hy-MT3-7B-MangaAR-Q4_K_M.gguf",
        "model_path": "models/Hy-MT3-7B-MangaAR-Q4_K_M.gguf",
        "fallback_model_path": "",
        "slots": 3,
        "ctx_size": 3072,
        "description": "Qualité supérieure · 3 slots parallèles · 7B Q4_K_M",
    },
}

DEFAULT_SETTINGS: Dict[str, Any] = {
    "llm_profile": "turbo",
    "auto_purge_enabled": False,
    "purge_after_days": 3,
}


def _sanitize_settings(raw: Dict[str, Any]) -> Dict[str, Any]:
    profile = str(raw.get("llm_profile") or DEFAULT_SETTINGS["llm_profile"]).strip().lower()
    if profile not in LLM_PROFILES:
        profile = DEFAULT_SETTINGS["llm_profile"]

    auto_purge_raw = raw.get("auto_purge_enabled", DEFAULT_SETTINGS["auto_purge_enabled"])
    auto_purge_enabled = bool(auto_purge_raw)

    try:
        purge_days = int(raw.get("purge_after_days", DEFAULT_SETTINGS["purge_after_days"]))
    except (TypeError, ValueError):
        purge_days = DEFAULT_SETTINGS["purge_after_days"]
    purge_days = max(1, min(365, purge_days))

    return {
        "llm_profile": profile,
        "auto_purge_enabled": auto_purge_enabled,
        "purge_after_days": purge_days,
    }


def load_settings() -> Dict[str, Any]:
    """Load persisted settings from data/settings.json, falling back to defaults."""
    with _settings_lock:
        if not SETTINGS_PATH.exists():
            return dict(DEFAULT_SETTINGS)
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return dict(DEFAULT_SETTINGS)
            return _sanitize_settings(data)
        except Exception:
            return dict(DEFAULT_SETTINGS)


def save_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    """Merge and atomically persist settings to data/settings.json."""
    with _settings_lock:
        current = dict(DEFAULT_SETTINGS)
        if SETTINGS_PATH.exists():
            try:
                existing = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                if isinstance(existing, dict):
                    current = _sanitize_settings(existing)
            except Exception:
                pass
        merged = {**current, **{k: v for k, v in updates.items() if v is not None}}
        sanitized = _sanitize_settings(merged)
        atomic_write_json(SETTINGS_PATH, sanitized)
        return sanitized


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
    """Infer active LLM profile ('turbo' or 'quality') from a llama-server model path."""
    if not model_path:
        return None
    low = model_path.lower()
    if "7b" in low:
        return "quality"
    if "1.8b" in low:
        return "turbo"
    return None
