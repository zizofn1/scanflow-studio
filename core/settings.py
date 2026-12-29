"""Persistent user settings (data/settings.json) and LLM profile definitions."""

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import core.config as core_config
from core.storage import atomic_write_json

try:
    import psutil
except Exception:
    psutil = None  # type: ignore[assignment]

_settings_lock = threading.Lock()
SETTINGS_PATH = core_config.SETTINGS_PATH
MODELS_DIR = Path("models")

VALID_LLM_SLOTS = (2, 4, 6)
GLINER_NER_PREFIX = "gliner:"
_GLINER_PRIORITY = ("gliner_large-v2.1", "gliner_medium-v2.1", "gliner_multi-v2.1")
_GLINER_LABELS: Dict[str, str] = {
    "gliner_large-v2.1": "GLiNER Large v2.1 Manhwa v2 (Fine-Tuned · 0s swap · EN + Auto-Multi)",
    "gliner_medium-v2.1": "GLiNER Medium v2.1 (Ultra-rapide · 0s swap)",
    "gliner_multi-v2.1": "GLiNER Multi v2.1 (Multilingue KR/ZH/EN · 0s swap)",
}


def parse_gliner_ner_value(value: str) -> Optional[str]:
    """Extract a validated GLiNER model_key from 'gliner:<model_key>', or return None."""
    raw = str(value or "").strip()
    if not raw.lower().startswith(GLINER_NER_PREFIX):
        return None
    key = raw[len(GLINER_NER_PREFIX):].strip()
    if not key or "/" in key or "\\" in key or ".." in key or Path(key).name != key:
        return None
    try:
        from gliner_ner.labels import MODEL_REGISTRY

        if key in MODEL_REGISTRY:
            return key
    except Exception:
        return None
    return None

LLM_PROFILES: Dict[str, Dict[str, Any]] = {
    "turbo": {
        "id": "turbo",
        "label": "Turbo (1.8B Q4_K_M)",
        "model_name": "Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf",
        "model_path": "models/Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf",
        "slots": 2,
        "ctx_size": 3072,
        "description": "Rapide · Léger en RAM · 1.8B Q4_K_M",
    },
    "q8": {
        "id": "q8",
        "label": "Équilibré (1.8B Q8_0)",
        "model_name": "Hy-MT3-1.8B-MangaAR-v2-Q8_0.gguf",
        "model_path": "models/Hy-MT3-1.8B-MangaAR-v2-Q8_0.gguf",
        "slots": 2,
        "ctx_size": 3072,
        "description": "Précision améliorée · 1.8B Q8_0",
    },
    "quality": {
        "id": "quality",
        "label": "Qualité (7B Q4_K_M)",
        "model_name": "Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf",
        "model_path": "models/Hy-MT3-7B-MangaAR-v2-Q4_K_M.gguf",
        "slots": 2,
        "ctx_size": 3072,
        "description": "Qualité supérieure · Plus lourd en RAM · 7B Q4_K_M",
    },
}

DEFAULT_SETTINGS: Dict[str, Any] = {
    "llm_profile": "turbo",
    "llm_slots": 2,
    "ner_model": "auto",
    "auto_purge_enabled": False,
    "purge_after_days": 3,
    "auto_dataset_drive_offload": True,
    "vlm_ocr_fallback": False,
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

    vlm_fallback_raw = raw.get("vlm_ocr_fallback", DEFAULT_SETTINGS["vlm_ocr_fallback"])
    vlm_ocr_fallback = bool(vlm_fallback_raw)

    raw_ner = str(raw.get("ner_model") or DEFAULT_SETTINGS["ner_model"]).strip()
    gliner_key = parse_gliner_ner_value(raw_ner)
    ner_model = f"{GLINER_NER_PREFIX}{gliner_key}" if gliner_key is not None else "auto"

    return {
        "llm_profile": profile,
        "llm_slots": llm_slots,
        "ner_model": ner_model,
        "auto_purge_enabled": auto_purge_enabled,
        "purge_after_days": purge_days,
        "auto_dataset_drive_offload": auto_dataset_drive_offload,
        "vlm_ocr_fallback": vlm_ocr_fallback,
    }


def list_available_ner_models(models_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """List installed GLiNER FP16 ONNX models for NER glossary selection."""
    base = Path(models_dir) if models_dir is not None else MODELS_DIR
    out: List[Dict[str, Any]] = []

    gliner_base = base / "gliner"
    if gliner_base.exists() and gliner_base.is_dir():
        try:
            from gliner_ner.model_manager import list_installed_models

            for m in list_installed_models(base_dir=gliner_base):
                if not m.get("installed"):
                    continue
                key = str(m["model_key"])
                out.append({
                    "filename": f"{GLINER_NER_PREFIX}{key}",
                    "label": _GLINER_LABELS.get(key, f"GLiNER {key} (0s swap)"),
                    "engine": "gliner",
                    "model_key": key,
                    "size_mb": float(m.get("size_mb") or 0.0),
                    "recommended": key == _GLINER_PRIORITY[0],
                    "zero_swap": True,
                    "langs": list(m.get("langs") or []),
                })
        except Exception:
            pass

    out.sort(key=lambda m: (not m["recommended"], m["filename"].lower()))
    return out


def resolve_active_ner_config(models_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Resolve the active GLiNER NER backend config from saved settings."""
    base = Path(models_dir) if models_dir is not None else MODELS_DIR
    gliner_base = base / "gliner"
    selected = str(load_settings().get("ner_model", "auto") or "auto").strip()

    def _gliner_cfg(key: str) -> Optional[Dict[str, Any]]:
        try:
            from gliner_ner.model_manager import is_model_installed

            if is_model_installed(key, base_dir=gliner_base):
                return {
                    "engine": "gliner",
                    "model_key": key,
                    "display_name": f"{GLINER_NER_PREFIX}{key}",
                    "models_dir": gliner_base,
                }
        except Exception:
            return None
        return None

    sel_gliner = parse_gliner_ner_value(selected)
    if sel_gliner is not None:
        return _gliner_cfg(sel_gliner)

    for cand_key in _GLINER_PRIORITY:
        cfg = _gliner_cfg(cand_key)
        if cfg is not None:
            return cfg
    return None


def validate_ner_model_value(value: str, models_dir: Optional[Path] = None) -> str:
    """Validate ner_model setting value ('auto' or an installed 'gliner:<key>')."""
    val = str(value or "").strip()
    if not val or val.lower() == "auto":
        return "auto"
    base = Path(models_dir) if models_dir is not None else MODELS_DIR
    if val.lower().startswith(GLINER_NER_PREFIX):
        key = parse_gliner_ner_value(val)
        if key is None:
            raise ValueError(f"Modèle GLiNER invalide: {val}")
        from gliner_ner.model_manager import is_model_installed

        if not is_model_installed(key, base_dir=base / "gliner"):
            raise ValueError(f"Modèle GLiNER introuvable dans models/gliner/: {key}")
        return f"{GLINER_NER_PREFIX}{key}"
    raise ValueError("Le modèle NER doit être 'auto' ou un modèle gliner:<nom>.")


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
    """Return an existing GGUF path for the requested profile, or None."""
    pid = str(profile or "turbo").strip().lower()
    if pid not in LLM_PROFILES:
        pid = "turbo"
    cfg = LLM_PROFILES[pid]
    primary = Path(cfg["model_path"])
    if primary.exists() and primary.is_file():
        return cfg["model_path"]
    return None


def _detect_hardware_specs() -> Tuple[int, int, float]:
    """Return (physical_cores, logical_cores, total_ram_gb) with conservative fallback."""
    logical = max(1, int(os.cpu_count() or 4))
    physical: Optional[int] = None
    ram_gb = 8.0
    if psutil is not None:
        try:
            physical = psutil.cpu_count(logical=False)
        except Exception:
            physical = None
        try:
            ram_gb = float(psutil.virtual_memory().total) / float(1024 ** 3)
        except Exception:
            ram_gb = 8.0
    if not physical or physical <= 0:
        physical = max(1, logical // 2)
    return int(physical), int(logical), round(ram_gb, 2)


def _parse_int_env_opt(name: str) -> Optional[int]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def resolve_llm_runtime_plan(
    profile: str,
    slots: int,
    *,
    physical_cores: Optional[int] = None,
    logical_cores: Optional[int] = None,
    total_ram_gb: Optional[float] = None,
) -> Dict[str, Any]:
    """Resolve hardware-aware Vulkan llama-server plan with safe 2-core / low-RAM fallback.

    Empirically tuned on Intel Core Ultra 5 135U (12c/14t, 15.43 GB RAM, Vulkan0 Intel Xe iGPU)
    coexisting with Hybrid NPU+CPU OCR:
      - `-t 4 -b 256 -ub 256 -ctk q8_0 -ctv q8_0 -fa on -cb` beats -t 2/-t 6/-t 8 and -b 512.
      - `-cram 256 --cache-reuse 64 -sps 0.5` bounds host prompt cache RAM while maximizing KV reuse.
      - Always keeps `-np == eff_slots` (2, 4, or 6) so UI/restart-detection parity holds.
      - Bounds total `-c` unified KV pool for safe coexistence under ~13.5 GB on 15.43 GB laptops.
    """
    pid = str(profile or "turbo").strip().lower()
    if pid not in LLM_PROFILES:
        pid = "turbo"

    try:
        eff_slots = int(slots)
    except (TypeError, ValueError):
        eff_slots = 2
    if eff_slots not in VALID_LLM_SLOTS:
        eff_slots = 2

    det_phys, det_log, det_ram = _detect_hardware_specs()
    phys = det_phys if physical_cores is None else max(1, int(physical_cores))
    log = det_log if logical_cores is None else max(1, int(logical_cores))
    ram_gb = det_ram if total_ram_gb is None else max(1.0, float(total_ram_gb))

    if phys <= 2 or log <= 4 or ram_gb < 9.5:
        tier = "low_core_fallback"
        threads = 2
        batch_threads: Optional[int] = None
        batch_size = 256
        ubatch_size = 256
        kv_type = "q8_0"
        ctx_size = (4096 if eff_slots >= 4 else 3072) if pid == "quality" else eff_slots * 1536
        cache_ram_mb: Optional[int] = None
        cache_reuse: Optional[int] = None
        slot_prompt_similarity: Optional[float] = None
        extra_cache_flags = False
    elif phys >= 6 and ram_gb >= 12.0:
        tier = "meteor_lake_multicore"
        threads = 4
        batch_threads = None
        batch_size = 256
        ubatch_size = 256
        kv_type = "q8_0"
        if pid == "quality":
            if ram_gb <= 18.0:
                ctx_size = 2048 if eff_slots <= 2 else (3072 if eff_slots == 4 else 4096)
            else:
                ctx_size = eff_slots * 1024
        else:
            ctx_size = eff_slots * 1024
        cache_ram_mb = 256
        cache_reuse = 64
        slot_prompt_similarity = 0.5
        extra_cache_flags = True
    else:
        tier = "mid_tier_quadcore"
        threads = min(4, max(2, phys))
        batch_threads = None
        batch_size = 256
        ubatch_size = 256
        kv_type = "q8_0"
        if pid == "quality":
            ctx_size = 2048 if eff_slots <= 2 else (3072 if eff_slots == 4 else 4096)
        else:
            ctx_size = eff_slots * 1024
        cache_ram_mb = 128
        cache_reuse = 64
        slot_prompt_similarity = 0.5
        extra_cache_flags = True

    # Environment overrides
    env_t = _parse_int_env_opt("SCANFLOW_LLM_THREADS")
    if env_t is not None:
        threads = env_t
    env_tb = _parse_int_env_opt("SCANFLOW_LLM_BATCH_THREADS")
    if env_tb is not None:
        batch_threads = env_tb
    env_b = _parse_int_env_opt("SCANFLOW_LLM_BATCH")
    if env_b is not None:
        batch_size = env_b
        ubatch_size = env_b
    env_kv = os.environ.get("SCANFLOW_LLM_KV_TYPE", "").strip().lower()
    if env_kv in ("f16", "q8_0", "q4_0"):
        kv_type = env_kv
    env_ctx = _parse_int_env_opt("SCANFLOW_LLM_CTX_SIZE")
    if env_ctx is not None:
        ctx_size = env_ctx
    env_cram = os.environ.get("SCANFLOW_LLM_CACHE_RAM_MB", "").strip()
    if env_cram:
        try:
            cram_val = int(env_cram)
            if cram_val >= 0:
                cache_ram_mb = cram_val
                extra_cache_flags = True
        except ValueError:
            pass

    return {
        "profile": pid,
        "slots": eff_slots,
        "tier": tier,
        "physical_cores": phys,
        "logical_cores": log,
        "total_ram_gb": ram_gb,
        "threads": threads,
        "batch_threads": batch_threads,
        "batch_size": batch_size,
        "ubatch_size": ubatch_size,
        "kv_type": kv_type,
        "ctx_size": ctx_size,
        "cache_ram_mb": cache_ram_mb,
        "cache_reuse": cache_reuse,
        "slot_prompt_similarity": slot_prompt_similarity,
        "extra_cache_flags": extra_cache_flags,
    }


def build_llama_server_args(
    profile: str,
    slots: int,
    model_path: Optional[str] = None,
    port: int = 8080,
    *,
    physical_cores: Optional[int] = None,
    logical_cores: Optional[int] = None,
    total_ram_gb: Optional[float] = None,
) -> List[str]:
    """Build hardware-aware Vulkan llama-server CLI arguments (auto-tuned + 2-core fallback)."""
    plan = resolve_llm_runtime_plan(
        profile,
        slots,
        physical_cores=physical_cores,
        logical_cores=logical_cores,
        total_ram_gb=total_ram_gb,
    )
    pid = plan["profile"]
    eff_slots = plan["slots"]

    if model_path:
        mpath = str(model_path)
    else:
        resolved = resolve_model_path(pid)
        mpath = resolved if resolved else LLM_PROFILES[pid]["model_path"]

    args: List[str] = [
        "-m", mpath,
        "-ngl", "99",
        "-t", str(plan["threads"]),
    ]
    if plan["batch_threads"] and plan["batch_threads"] != plan["threads"]:
        args.extend(["-tb", str(plan["batch_threads"])])
    args.extend([
        "-fa", "on",
        "-ctk", plan["kv_type"],
        "-ctv", plan["kv_type"],
        "-np", str(eff_slots),
        "-c", str(plan["ctx_size"]),
        "-b", str(plan["batch_size"]),
        "-ub", str(plan["ubatch_size"]),
        "-cb",
    ])
    if plan["extra_cache_flags"]:
        if plan["cache_ram_mb"] is not None:
            args.extend(["-cram", str(plan["cache_ram_mb"])])
        if plan["cache_reuse"] is not None:
            args.extend(["--cache-reuse", str(plan["cache_reuse"])])
        if plan["slot_prompt_similarity"] is not None:
            args.extend(["-sps", str(plan["slot_prompt_similarity"])])
    args.extend(["--port", str(int(port))])
    return args


def get_profiles_info() -> Dict[str, Dict[str, Any]]:
    """Return LLM profile metadata enriched with on-disk GGUF availability and size."""
    info: Dict[str, Dict[str, Any]] = {}
    for pid, profile in LLM_PROFILES.items():
        primary = Path(profile["model_path"])
        resolved = ""
        size_bytes = 0
        available = False
        if primary.exists() and primary.is_file():
            available = True
            resolved = profile["model_path"]
            size_bytes = primary.stat().st_size
        info[pid] = {
            **profile,
            "model_name": Path(resolved).name if resolved else profile["model_name"],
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
