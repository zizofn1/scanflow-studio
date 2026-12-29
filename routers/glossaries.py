"""Series & general glossary management + LLM auto-glossary extraction."""

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
from fastapi import APIRouter, HTTPException

import vault
import translator as tr
from core.config import GLOSSARIES_DIR, LLAMA_SERVER_URL, PRIVATE_GLOSSARIES_DIR
from core.storage import atomic_write_json, read_capture_json, resolve_capture_dir, safe_segment

router = APIRouter()


def is_private_site(url: str = "", title: str = "") -> bool:
    hint = f"{url} {title}".lower()
    return bool(re.search(r"hentai20\.io|manhwa18|hentai|18\+|nsfw|adult", hint))


def _find_glossary_file_ci(directory: Path, stem: str) -> Optional[Path]:
    """Find a .json glossary file in `directory` matching `stem` case-insensitively or by slug."""
    if not directory.is_dir() or not stem:
        return None
    direct = directory / f"{stem}.json"
    if direct.exists():
        return direct
    target_low = stem.lower()
    target_slug = re.sub(r"[^a-z0-9]+", "", target_low)
    for p in directory.glob("*.json"):
        p_low = p.stem.lower()
        if p_low == target_low:
            return p
        if target_slug and re.sub(r"[^a-z0-9]+", "", p_low) == target_slug:
            return p
    return None


def resolve_series_glossary(series: Optional[str], glossary_path: Optional[str] = None) -> Dict[str, Any]:
    if glossary_path:
        cand = Path(glossary_path).resolve()
        allowed_dir = GLOSSARIES_DIR.resolve()
        default_glossary = Path("glossary.json").resolve()
        if cand != default_glossary and not cand.is_relative_to(allowed_dir):
            raise ValueError(f"Invalid glossary_path outside glossaries/: {glossary_path}")
        if cand.exists():
            return tr.normalize_glossary_dict(vault.read_json_locked(cand, {}) or {})
    merged: Dict[str, Any] = {}
    if Path("glossary.json").exists():
        merged.update(tr.normalize_glossary_dict(vault.read_json_locked(Path("glossary.json"), {}) or {}))
    if series:
        safe_s = safe_segment(series.removeprefix("private:"), "")
        training_glossaries_dir = Path("data") / "training_data" / "glossaries"
        for d in (PRIVATE_GLOSSARIES_DIR, GLOSSARIES_DIR, training_glossaries_dir):
            hit = _find_glossary_file_ci(d, safe_s)
            if hit is not None:
                merged.update(tr.normalize_glossary_dict(vault.read_json_locked(hit, {}) or {}))
                break
    return merged


def _glossary_file_for(series: str, force_private: bool = False) -> tuple[Path, bool]:
    if series == "default":
        return Path("glossary.json"), False
    if force_private or series.startswith("private:"):
        clean = safe_segment(series.removeprefix("private:"), "default")
        PRIVATE_GLOSSARIES_DIR.mkdir(parents=True, exist_ok=True)
        hit = _find_glossary_file_ci(PRIVATE_GLOSSARIES_DIR, clean)
        return (hit if hit is not None else PRIVATE_GLOSSARIES_DIR / f"{clean}.json"), True
    clean = safe_segment(series, "default")
    priv_hit = _find_glossary_file_ci(PRIVATE_GLOSSARIES_DIR, clean)
    if priv_hit is not None:
        return priv_hit, True
    GLOSSARIES_DIR.mkdir(parents=True, exist_ok=True)
    pub_hit = _find_glossary_file_ci(GLOSSARIES_DIR, clean)
    return (pub_hit if pub_hit is not None else GLOSSARIES_DIR / f"{clean}.json"), False


@router.get("/api/glossaries")
def list_glossaries():
    GLOSSARIES_DIR.mkdir(parents=True, exist_ok=True)
    PRIVATE_GLOSSARIES_DIR.mkdir(parents=True, exist_ok=True)
    pub = sorted(p.stem for p in GLOSSARIES_DIR.glob("*.json"))
    priv = sorted(f"private:{p.stem}" for p in PRIVATE_GLOSSARIES_DIR.glob("*.json"))
    return {
        "series": pub + priv,
        "public_series": pub,
        "private_series": priv,
        "has_default": Path("glossary.json").exists(),
    }


@router.get("/api/glossaries/{series}")
def get_glossary(series: str):
    p, is_priv = _glossary_file_for(series)
    if not p.exists():
        return {"series": series, "entries": {}, "private": is_priv}
    raw = vault.read_json_locked(p, {}) or {}
    if (
        isinstance(raw, dict)
        and not isinstance(raw.get("ar"), str)
        and any(isinstance(raw.get(k), dict) for k in ("characters", "terms", "flat_map"))
    ):
        raw = tr.normalize_glossary_dict(raw)
    return {"series": series, "entries": raw, "private": is_priv}


@router.put("/api/glossaries/{series}")
def save_glossary(series: str, payload: dict):
    if "entries" in payload:
        entries = payload["entries"]
    else:
        entries = {k: v for k, v in payload.items() if k not in ("private", "series", "entries")}
    if not isinstance(entries, dict):
        raise HTTPException(status_code=400, detail="Glossary must be a JSON object")
    p, is_priv = _glossary_file_for(series, force_private=bool(payload.get("private")))
    if is_priv:
        vault.write_json_locked(p, entries)
    else:
        atomic_write_json(p, entries)
    from core.events import publish_event
    publish_event("glossaries_changed", {"series": series})
    return {"ok": True, "series": series, "count": len(entries), "private": is_priv}


@router.delete("/api/glossaries/{series}")
def delete_glossary(series: str):
    if series.strip().lower() == "default":
        raise HTTPException(status_code=400, detail="Impossible de supprimer le glossaire par défaut.")
    p, _is_priv = _glossary_file_for(series)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"Glossaire introuvable : {series}")
    p.unlink()
    from core.events import publish_event
    publish_event("glossaries_changed", {"series": series})
    return {"ok": True, "deleted": series}


@router.post("/api/glossaries/{series}/audit")
def audit_glossary(series: str):
    from core.glossary_extractor import audit_glossary_entries

    p, is_priv = _glossary_file_for(series)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"Glossaire introuvable : {series}")
    raw = vault.read_json_locked(p, {}) or {}
    if (
        isinstance(raw, dict)
        and not isinstance(raw.get("ar"), str)
        and any(isinstance(raw.get(k), dict) for k in ("characters", "terms", "flat_map"))
    ):
        raw = tr.normalize_glossary_dict(raw)
    report = audit_glossary_entries(raw)
    return {"series": series, "private": is_priv, **report}


def _read_glossary_auto_inputs_sync(folder: str) -> tuple[dict, Any]:
    target_dir = resolve_capture_dir(folder)
    meta = read_capture_json(target_dir / "chapter_info.json", {}) or {}
    pages = read_capture_json(target_dir / "translated_bubbles.json") or read_capture_json(target_dir / "ocr_bubbles.json")
    return meta, pages


def _read_existing_glossary_sync(series: str, is_priv_site: bool) -> tuple[Path, bool, dict, set]:
    p, is_priv = _glossary_file_for(series, force_private=is_priv_site)
    existing = vault.read_json_locked(p, {}) or {}
    general_keys = set((vault.read_json_locked(Path("glossary.json"), {}) or {}).keys())
    return p, is_priv, existing, general_keys


@router.post("/api/glossaries/{series}/auto")
async def auto_generate_glossary(series: str, payload: dict):
    """Extract character names, terms, and gender hints using GLiNER NER -> Hy-MT3 (or fallback LLM)."""
    from core.glossary_extractor import extract_glossary_for_chapters
    from core.llama_manager import is_ner_model_available
    from core.pipeline.progress import is_any_pipeline_job_active

    if is_any_pipeline_job_active():
        raise HTTPException(
            status_code=409,
            detail="Un pipeline est déjà en cours — impossible de lancer l'extraction du glossaire.",
        )

    raw_folders = payload.get("folders")
    folder_list: list[str] = []
    if isinstance(raw_folders, list):
        folder_list = [str(f).strip() for f in raw_folders if str(f).strip()]
    folder = (payload.get("folder") or "").strip()
    if folder and folder not in folder_list:
        folder_list.insert(0, folder)
    if not folder_list:
        raise HTTPException(status_code=400, detail="Missing 'folder' in request body")
    primary_folder = folder_list[0]

    chapter_batches: list[tuple[str, list[dict]]] = []
    is_priv_site = False
    primary_lang = str(payload.get("lang") or "en").strip().lower() or "en"
    for f_name in folder_list:
        meta, pages = await asyncio.to_thread(_read_glossary_auto_inputs_sync, f_name)
        if is_private_site(meta.get("url", ""), meta.get("title", "") + " " + f_name):
            is_priv_site = True
        if not pages:
            continue
        if f_name == primary_folder and meta.get("lang"):
            primary_lang = str(meta.get("lang")).strip().lower()
        bubbles: list[dict] = []
        for pg in pages:
            for b in pg.get("bubbles", []):
                if isinstance(b, dict):
                    bubbles.append(b)
        if bubbles:
            chapter_batches.append((f_name, bubbles))

    if not chapter_batches:
        raise HTTPException(status_code=400, detail="Run OCR on this chapter first before generating a glossary.")

    p, is_priv, existing, general_keys = await asyncio.to_thread(_read_existing_glossary_sync, series, is_priv_site)
    out_series = f"private:{p.stem}" if is_priv else p.stem

    # Preferred path: two-stage GLiNER CPU (0s swap) NER -> Hy-MT3 chained Arabic translation
    if is_ner_model_available():
        merged_existing: Dict[str, Any] = {}
        if isinstance(existing, dict):
            merged_existing.update(tr.normalize_glossary_dict(existing))
        for gk in general_keys:
            if gk not in merged_existing:
                merged_existing[gk] = {"ar": "", "type": "title", "gender": "N/A"}

        try:
            ext_res = await asyncio.to_thread(
                extract_glossary_for_chapters,
                out_series,
                chapter_batches,
                merged_existing,
                lang=primary_lang,
                persist_quarantine=False,
                hy_mt_url=LLAMA_SERVER_URL,
            )
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Glossary extractor failed: {e}")

        draft_entries = ext_res.get("draft_entries") or {}
        return {
            "ok": True,
            "draft": True,
            "engine": ext_res.get("engine") or "gliner_hymt3",
            "series": out_series,
            "folder": primary_folder,
            "added": len(draft_entries),
            "count": len(existing),
            "quarantined_count": int(ext_res.get("quarantined_count") or 0),
            "draft_entries": draft_entries,
            "existing_entries": existing,
            "private": is_priv,
        }

    # Graceful fallback when no GLiNER ONNX model is installed in models/gliner/
    lines = []
    for _label, bubbles in chapter_batches:
        for b in bubbles:
            src = (b.get("text") or "").strip()
            if len(src) >= 2:
                lines.append(src)
    if not lines:
        return {
            "ok": True,
            "draft": True,
            "engine": "fallback_llm",
            "series": out_series,
            "folder": primary_folder,
            "added": 0,
            "count": len(existing),
            "quarantined_count": 0,
            "draft_entries": {},
            "existing_entries": existing,
            "private": is_priv,
        }

    sample_block = "\n".join(lines[:90])
    prompt = (
        "Extract proper nouns, character names, titles, martial arts/skill names, and key recurring terms "
        "from the following webtoon dialogue lines, and provide their Arabic translation and gender (male/female/neutral).\n"
        "Return ONLY a valid JSON object mapping each source term to {\"ar\": \"...\", \"gender\": \"male|female|neutral\"}.\n\n"
        f"Dialogue:\n{sample_block}\n\nJSON:"
    )

    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                f"{LLAMA_SERVER_URL}/v1/chat/completions",
                json={
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2,
                    "max_tokens": 700,
                },
            )
            r.raise_for_status()
            raw_content = r.json()["choices"][0]["message"]["content"]
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"llama-server unavailable: {e}")

    m_json = re.search(r"\{.*\}", raw_content, re.S)
    extracted = {}
    if m_json:
        try:
            parsed = json.loads(m_json.group(0))
            if isinstance(parsed, dict):
                extracted = parsed
        except Exception:
            extracted = {}

    draft_entries: Dict[str, Any] = {}
    for k, v in extracted.items():
        k_clean = str(k).strip()
        if not k_clean or k_clean in existing or k_clean in general_keys:
            continue
        if isinstance(v, dict) and v.get("ar"):
            draft_entries[k_clean] = {"ar": str(v["ar"]).strip(), "gender": str(v.get("gender", "neutral")).lower()}
        elif isinstance(v, str) and v.strip():
            draft_entries[k_clean] = {"ar": v.strip(), "gender": "neutral"}
    return {
        "ok": True,
        "draft": True,
        "engine": "fallback_llm",
        "series": out_series,
        "folder": primary_folder,
        "added": len(draft_entries),
        "count": len(existing),
        "quarantined_count": 0,
        "draft_entries": draft_entries,
        "existing_entries": existing,
        "private": is_priv,
    }
