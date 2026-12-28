"""Download and local inventory helpers for GLiNER FP16 ONNX models."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from gliner_ner.labels import MODEL_REGISTRY

DEFAULT_MODELS_DIR = Path("models") / "gliner"


def get_model_dir(model_key: str, base_dir: Optional[Path] = None) -> Path:
    base = Path(base_dir) if base_dir is not None else DEFAULT_MODELS_DIR
    return base / model_key


def is_model_installed(model_key: str, base_dir: Optional[Path] = None) -> bool:
    meta = MODEL_REGISTRY.get(model_key)
    if not meta:
        return False
    mdir = get_model_dir(model_key, base_dir=base_dir)
    return all((mdir / str(f)).exists() for f in meta["files"])  # type: ignore[union-attr]


def list_installed_models(base_dir: Optional[Path] = None) -> List[Dict[str, object]]:
    out: List[Dict[str, object]] = []
    for key, meta in MODEL_REGISTRY.items():
        mdir = get_model_dir(key, base_dir=base_dir)
        installed = is_model_installed(key, base_dir=base_dir)
        size_mb = float(meta["size_mb"])  # type: ignore[arg-type]
        if installed:
            try:
                actual_mb = (mdir / str(meta["onnx_file"])).stat().st_size / (1024 * 1024)
                if actual_mb >= 1.0:
                    size_mb = round(actual_mb, 1)
            except OSError:
                pass
        out.append({
            "model_key": key,
            "path": str(mdir),
            "installed": installed,
            "langs": meta["langs"],
            "size_mb": size_mb,
            "est_ram_mb": meta["est_ram_mb"],
            "description": meta["description"],
        })
    return out


def ensure_model_downloaded(model_key: str, base_dir: Optional[Path] = None) -> Path:
    """Ensure the requested GLiNER FP16 ONNX model files exist locally."""
    if model_key not in MODEL_REGISTRY:
        raise ValueError(f"Unknown GLiNER model '{model_key}'. Choose from: {list(MODEL_REGISTRY)}")
    meta = MODEL_REGISTRY[model_key]
    mdir = get_model_dir(model_key, base_dir=base_dir)
    if is_model_installed(model_key, base_dir=base_dir):
        return mdir

    from huggingface_hub import hf_hub_download

    mdir.mkdir(parents=True, exist_ok=True)
    for fn in meta["files"]:  # type: ignore[union-attr]
        target = mdir / str(fn)
        if not target.exists():
            hf_hub_download(
                repo_id=str(meta["repo_id"]),
                filename=str(fn),
                local_dir=str(mdir),
            )
    return mdir
