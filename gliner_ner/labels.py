"""Zero-shot label sets and model registry for GLiNER manhwa glossary extraction."""

from __future__ import annotations

from typing import Dict, List

MANHWA_LABELS: List[str] = [
    "character",
    "person",
    "place",
    "organization",
    "title",
    "skill",
    "item",
]

LABEL_TO_TYPE: Dict[str, str] = {
    "person": "character",
    "character": "character",
    "kingdom or city": "place",
    "location": "place",
    "place": "place",
    "organization": "org",
    "noble house": "org",
    "guild": "org",
    "title or epithet": "title",
    "title": "title",
    "magical skill": "skill",
    "skill": "skill",
    "ability": "skill",
    "artifact": "item",
    "item": "item",
}

MODEL_REGISTRY: Dict[str, Dict[str, object]] = {
    "gliner_medium-v2.1": {
        "repo_id": "onnx-community/gliner_medium-v2.1",
        "onnx_file": "onnx/model_fp16.onnx",
        "files": ["tokenizer.json", "gliner_config.json", "onnx/model_fp16.onnx"],
        "langs": ["en"],
        "size_mb": 374.0,
        "est_ram_mb": 520,
        "backbone": "microsoft/deberta-v3-base",
        "description": "Fast balanced English GLiNER v2.1 (FP16 ONNX)",
    },
    "gliner_large-v2.1": {
        "repo_id": "onnx-community/gliner_large-v2.1",
        "onnx_file": "onnx/model_fp16.onnx",
        "files": ["tokenizer.json", "gliner_config.json", "onnx/model_fp16.onnx"],
        "langs": ["en"],
        "size_mb": 853.0,
        "est_ram_mb": 1050,
        "backbone": "microsoft/deberta-v3-large",
        "description": "Higher-accuracy English GLiNER v2.1 Large (FP16 ONNX)",
    },
    "gliner_multi-v2.1": {
        "repo_id": "onnx-community/gliner_multi-v2.1",
        "onnx_file": "onnx/model_fp16.onnx",
        "files": ["tokenizer.json", "gliner_config.json", "onnx/model_fp16.onnx"],
        "langs": ["en", "kr", "zh", "ja", "fr", "multi"],
        "size_mb": 552.9,
        "est_ram_mb": 780,
        "backbone": "microsoft/mdeberta-v3-base",
        "description": "Multilingual GLiNER v2.1 (EN/KR/ZH, FP16 ONNX)",
    },
}
