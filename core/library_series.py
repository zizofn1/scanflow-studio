"""Thread-safe persistent registry for library series and cached series covers."""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

import core.config as core_config
from core.categories import normalize_category
from core.storage import atomic_write_json, read_capture_json, safe_segment
from sites.utils import sanitize_synopsis
import vault

logger = logging.getLogger(__name__)

_library_series_lock = threading.Lock()
_seeded_roots: Set[Tuple[str, str]] = set()
_registry_cache: Dict[str, Tuple[Tuple[Optional[int], Optional[int]], Dict[str, Dict[str, Any]]]] = {}

_ALLOWED_COVER_EXTS = (".webp", ".jpg", ".jpeg", ".png")
_ADULT_KEYWORDS_RE = re.compile(
    r"hentai|18\+|nsfw|manhwa18|adult|drunken maniac|milf exchange|soeun|good at football|professor.*secret",
    re.I,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def clean_series_name(raw: str) -> str:
    """Mirror cleanSeriesSuffixes from frontend/src/utils/grouping.ts."""
    name = (raw or "").strip()
    if not name:
        return "Untitled Series"
    if "|" in name:
        parts = [p.strip() for p in name.split("|") if p.strip()]
        if len(parts) >= 2:
            first_looks_like_ep = bool(
                re.match(
                    r"^(ep\.?|episode|ch\.?|chapter|第\s*\d+|제\s*\d+|\d+\s*[화話话回]|\d+)",
                    parts[0],
                    re.I,
                )
            )
            name = parts[-1] if first_looks_like_ep else parts[0]

    cleaned = name.replace("_", " ")
    cleaned = re.sub(r"^第\s*\d+\s*[話话回]\s*[-–—]?\s*\d*\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^(?:ep\.?|episode|ch\.?|chapter)\s*\d+(?:\.\d+)?\s*[-–—:|]+\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\(\s*\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s*\)", "", cleaned)
    cleaned = re.sub(r"\b\d{4}[-/.]\d{2}[-/.]\d{2}(?:[-_]\d{2}[-_]\d{2})?\b", "", cleaned)
    cleaned = re.sub(r"\b\d{8}\b", "", cleaned)
    cleaned = re.sub(r"\s*:\s*Read\s+Webtoon.*$", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*[-–—:]\s*(?:ch\.?|chapter|ep\.?|episode|vol\.?)\s*\d+(?:\.\d+)?.*$", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+(?:ch\.?|chapter|ep\.?|episode)\s*\d+(?:\.\d+)?.*$", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+\d+화.*$", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or "Untitled Series"


def normalize_series_key(name: str) -> str:
    return clean_series_name(name).lower().strip()


def series_slug_id(name: str) -> str:
    return re.sub(
        r"[^a-z0-9\u0600-\u06ff\uac00-\ud7af\u4e00-\u9fff]+",
        "-",
        clean_series_name(name).lower(),
    )


def infer_adult_flag(name: str = "", source_url: str = "", source_id: str = "") -> bool:
    txt = f"{name or ''} {source_url or ''} {source_id or ''}"
    return bool(_ADULT_KEYWORDS_RE.search(txt))


def _derive_source_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        return ""
    try:
        from sites.utils import derive_series_url_from_chapter

        return derive_series_url_from_chapter(url) or url
    except Exception:
        return url


def _registry_stat_key(path: Path) -> Tuple[Optional[int], Optional[int]]:
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (None, None)


def _read_registry_unlocked() -> Dict[str, Dict[str, Any]]:
    path = core_config.LIBRARY_SERIES_PATH
    resolved_key = str(path.resolve())
    stat_key = _registry_stat_key(path)
    cached = _registry_cache.get(resolved_key)
    if cached is not None and cached[0] == stat_key:
        return cached[1]
    if stat_key == (None, None):
        _registry_cache[resolved_key] = (stat_key, {})
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to read library series registry %s: %s", path, exc)
        return {}
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, dict):
            out[k] = dict(v)
    _registry_cache[resolved_key] = (stat_key, out)
    return out


def _write_registry_unlocked(data: Dict[str, Dict[str, Any]]) -> None:
    path = core_config.LIBRARY_SERIES_PATH
    atomic_write_json(path, data)
    resolved_key = str(path.resolve())
    _registry_cache[resolved_key] = (_registry_stat_key(path), {k: dict(v) for k, v in data.items()})


def cache_series_cover_bytes(
    series_name: str,
    img_bytes: bytes,
    ext: str = ".jpg",
    overwrite: bool = False,
) -> Optional[str]:
    """Save series cover bytes into SERIES_COVERS_DIR and return the cached filename."""
    if not img_bytes:
        return None
    norm_ext = (ext or ".jpg").lower()
    if norm_ext not in _ALLOWED_COVER_EXTS:
        norm_ext = ".jpg"

    covers_dir = core_config.SERIES_COVERS_DIR
    covers_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_segment(clean_series_name(series_name), "series")

    if not overwrite:
        for existing_ext in _ALLOWED_COVER_EXTS:
            candidate = covers_dir / f"{stem}{existing_ext}"
            if candidate.is_file():
                return candidate.name
    else:
        for existing_ext in _ALLOWED_COVER_EXTS:
            if existing_ext != norm_ext:
                old = covers_dir / f"{stem}{existing_ext}"
                if old.is_file():
                    try:
                        old.unlink()
                    except OSError:
                        pass

    target = covers_dir / f"{stem}{norm_ext}"
    tmp = target.with_suffix(target.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(img_bytes)
        os.replace(tmp, target)
    except Exception as exc:
        logger.warning("Failed to cache series cover for '%s': %s", series_name, exc)
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return None
    return target.name


def cache_series_cover_from_chapter(
    series_name: str,
    chapter_dir: Path,
    overwrite: bool = False,
) -> Optional[str]:
    """Copy a chapter's cover.* (loose or inside vault) into SERIES_COVERS_DIR."""
    if not chapter_dir.exists() or not chapter_dir.is_dir():
        return None
    for cname in ("cover.webp", "cover.jpg", "cover.jpeg", "cover.png"):
        loose = chapter_dir / cname
        raw_bytes: Optional[bytes] = None
        if loose.is_file():
            try:
                raw_bytes = loose.read_bytes()
            except OSError:
                raw_bytes = None
        if raw_bytes is None:
            try:
                raw_bytes = vault.read_vault_file(chapter_dir, cname)
            except Exception:
                raw_bytes = None
        if raw_bytes:
            return cache_series_cover_bytes(
                series_name,
                raw_bytes,
                ext=Path(cname).suffix,
                overwrite=overwrite,
            )
    return None


def _merge_entry(
    existing: Optional[Dict[str, Any]],
    clean_name: str,
    *,
    cover_url: str = "",
    local_cover_file: str = "",
    source_url: str = "",
    source_id: str = "",
    lang: str = "",
    adult: Optional[bool] = None,
    synopsis: str = "",
    category: str = "",
    overwrite_category: bool = False,
    now_iso: str,
) -> Tuple[Dict[str, Any], bool]:
    prev = dict(existing) if isinstance(existing, dict) else {}
    eff_source_url = (source_url or "").strip() or str(prev.get("source_url") or "").strip()
    eff_source_id = (source_id or "").strip() or str(prev.get("source_id") or "").strip()
    eff_lang = (lang or "").strip() or str(prev.get("lang") or "").strip()
    eff_synopsis = sanitize_synopsis(synopsis) or sanitize_synopsis(str(prev.get("synopsis") or ""))
    eff_local_cover = (local_cover_file or "").strip() or str(prev.get("local_cover_file") or "").strip()
    prev_cat = normalize_category(prev.get("category"), strict=False)
    norm_cat = normalize_category(category, strict=False)
    eff_category = norm_cat if overwrite_category else (prev_cat or norm_cat)

    if eff_local_cover:
        eff_cover_url = f"/api/library/series-cover/{eff_local_cover}"
    else:
        eff_cover_url = (cover_url or "").strip() or str(prev.get("cover_url") or "").strip()

    eff_adult = bool(prev.get("adult")) or bool(adult) or infer_adult_flag(
        clean_name, eff_source_url, eff_source_id
    )

    entry = {
        "name": str(prev.get("name") or clean_name).strip() or clean_name,
        "cover_url": eff_cover_url,
        "local_cover_file": eff_local_cover,
        "source_url": eff_source_url,
        "source_id": eff_source_id,
        "lang": eff_lang,
        "category": eff_category,
        "adult": eff_adult,
        "synopsis": eff_synopsis,
        "added_at": str(prev.get("added_at") or now_iso),
        "updated_at": now_iso,
    }

    if not existing:
        return entry, True

    comparable_keys = (
        "name",
        "cover_url",
        "local_cover_file",
        "source_url",
        "source_id",
        "lang",
        "category",
        "adult",
        "synopsis",
    )
    changed = any(prev.get(k) != entry.get(k) for k in comparable_keys)
    if not changed:
        entry["updated_at"] = str(prev.get("updated_at") or now_iso)
    return entry, changed


def upsert_library_series(
    name: str,
    *,
    cover_url: str = "",
    local_cover_file: str = "",
    source_url: str = "",
    source_id: str = "",
    lang: str = "",
    adult: Optional[bool] = None,
    synopsis: str = "",
    category: str = "",
    overwrite_category: bool = False,
) -> Optional[Dict[str, Any]]:
    """Insert or merge a library series record in LIBRARY_SERIES_PATH."""
    clean_name = clean_series_name(name)
    if not clean_name or clean_name == "Untitled Series":
        return None
    key = clean_name.lower().strip()
    now_iso = _now_iso()

    with _library_series_lock:
        data = _read_registry_unlocked()
        entry, changed = _merge_entry(
            data.get(key),
            clean_name,
            cover_url=cover_url,
            local_cover_file=local_cover_file,
            source_url=source_url,
            source_id=source_id,
            lang=lang,
            adult=adult,
            synopsis=synopsis,
            category=category,
            overwrite_category=overwrite_category,
            now_iso=now_iso,
        )
        if changed:
            data[key] = entry
            _write_registry_unlocked(data)
        return dict(entry)


def upsert_series_from_chapter_dir(
    chapter_dir: Path,
    meta: Optional[dict] = None,
    fallback_cover_url: str = "",
) -> Optional[Dict[str, Any]]:
    """Extract metadata and cache cover from a chapter folder, then upsert into the registry."""
    if not chapter_dir.exists() or not chapter_dir.is_dir():
        return None
    if meta is None:
        meta = read_capture_json(chapter_dir / "chapter_info.json", {}, raise_on_error=False) or {}
    if not isinstance(meta, dict):
        meta = {}

    raw_name = str(meta.get("series") or meta.get("title") or chapter_dir.name).strip()
    clean_name = clean_series_name(raw_name)
    if not clean_name or clean_name == "Untitled Series":
        return None

    raw_url = str(meta.get("url") or "").strip()
    source_url = _derive_source_url(raw_url)
    lang = str(meta.get("lang") or "").strip()
    adult_val = meta.get("adult")
    adult = bool(adult_val) if adult_val is not None else None

    local_cover_file = cache_series_cover_from_chapter(clean_name, chapter_dir, overwrite=False) or ""
    return upsert_library_series(
        clean_name,
        cover_url=fallback_cover_url if not local_cover_file else "",
        local_cover_file=local_cover_file,
        source_url=source_url,
        lang=lang,
        adult=adult,
        category=normalize_category(meta.get("category"), strict=False),
    )


def seed_library_series_from_captures() -> Dict[str, Any]:
    """Idempotently scan CAPTURES_DIR and preserve all existing series + covers in the registry."""
    captures_dir = core_config.CAPTURES_DIR
    lib_path = core_config.LIBRARY_SERIES_PATH
    root_pair = (str(captures_dir.resolve()), str(lib_path.resolve()))

    discovered: List[Dict[str, Any]] = []
    if captures_dir.exists():
        for d in sorted(captures_dir.iterdir(), key=lambda p: p.name):
            if not d.is_dir():
                continue
            meta = read_capture_json(d / "chapter_info.json", {}, raise_on_error=False) or {}
            if not isinstance(meta, dict):
                continue
            raw_name = str(meta.get("series") or meta.get("title") or d.name).strip()
            clean_name = clean_series_name(raw_name)
            if not clean_name or clean_name == "Untitled Series":
                continue
            raw_url = str(meta.get("url") or "").strip()
            local_cover_file = cache_series_cover_from_chapter(clean_name, d, overwrite=False) or ""
            discovered.append({
                "key": clean_name.lower().strip(),
                "name": clean_name,
                "local_cover_file": local_cover_file,
                "source_url": _derive_source_url(raw_url),
                "lang": str(meta.get("lang") or "").strip(),
                "category": normalize_category(meta.get("category"), strict=False),
                "adult": bool(meta.get("adult")) if meta.get("adult") is not None else None,
            })

    now_iso = _now_iso()
    added_or_updated = 0
    with _library_series_lock:
        data = _read_registry_unlocked()
        changed_any = False
        for item in discovered:
            key = item["key"]
            entry, changed = _merge_entry(
                data.get(key),
                item["name"],
                local_cover_file=item["local_cover_file"],
                source_url=item["source_url"],
                lang=item["lang"],
                category=item["category"],
                adult=item["adult"],
                now_iso=now_iso,
            )
            if changed:
                data[key] = entry
                changed_any = True
                added_or_updated += 1
        if changed_any:
            _write_registry_unlocked(data)
        _seeded_roots.add(root_pair)
        total = len(data)

    return {"ok": True, "seeded": added_or_updated, "total": total}


def list_library_series() -> List[Dict[str, Any]]:
    """Return all persisted library series sorted by updated_at descending."""
    root_pair = (
        str(core_config.CAPTURES_DIR.resolve()),
        str(core_config.LIBRARY_SERIES_PATH.resolve()),
    )
    if root_pair not in _seeded_roots:
        try:
            seed_library_series_from_captures()
        except Exception as exc:
            logger.warning("Library series lazy seed failed: %s", exc)

    with _library_series_lock:
        data = _read_registry_unlocked()
        items = []
        for v in data.values():
            entry = dict(v)
            entry["synopsis"] = sanitize_synopsis(str(entry.get("synopsis") or ""))
            items.append(entry)

    items.sort(key=lambda x: str(x.get("updated_at") or x.get("added_at") or ""), reverse=True)
    return items


def get_series_category(series_name: str) -> str:
    """Return the saved canonical category for a series name, or '' if unset."""
    key = normalize_series_key(series_name)
    if not key or key == "untitled series":
        return ""
    with _library_series_lock:
        data = _read_registry_unlocked()
        entry = data.get(key)
        if not isinstance(entry, dict):
            return ""
        return normalize_category(entry.get("category"), strict=False)


def get_series_category_map() -> Dict[str, str]:
    """Return a dict mapping normalized series keys to non-empty canonical category IDs."""
    with _library_series_lock:
        data = _read_registry_unlocked()
        out: Dict[str, str] = {}
        for k, entry in data.items():
            if not isinstance(entry, dict):
                continue
            cat = normalize_category(entry.get("category"), strict=False)
            if cat:
                out[k] = cat
        return out


def set_series_category(series_name: str, category: str) -> Optional[Dict[str, Any]]:
    """Explicitly set (or clear to '') the canonical category for a series."""
    norm_cat = normalize_category(category, strict=True)
    return upsert_library_series(series_name, category=norm_cat, overwrite_category=True)


def delete_library_series(series_name: str) -> bool:
    """Explicitly remove a series from LIBRARY_SERIES_PATH and best-effort remove its cached cover."""
    raw = (series_name or "").strip()
    if not raw:
        return False
    norm_key = normalize_series_key(raw)
    raw_lower = raw.lower()
    raw_slug = series_slug_id(raw)

    removed_cover = ""
    with _library_series_lock:
        data = _read_registry_unlocked()
        target_key: Optional[str] = None
        for k, entry in data.items():
            ename = str(entry.get("name") or "")
            if (
                k == norm_key
                or k == raw_lower
                or ename.lower() == raw_lower
                or series_slug_id(ename) == raw_lower
                or series_slug_id(ename) == raw_slug
            ):
                target_key = k
                break
        if target_key is None:
            return False
        removed = data.pop(target_key)
        removed_cover = str(removed.get("local_cover_file") or "").strip()
        _write_registry_unlocked(data)

    if removed_cover:
        cover_path = resolve_series_cover_path(removed_cover)
        if cover_path is not None:
            try:
                cover_path.unlink()
            except OSError:
                pass
    return True


def get_series_cover_url(series_name: str) -> str:
    """Return the cached /api/library/series-cover/<file> URL for a series, or '' if missing."""
    clean_name = clean_series_name(series_name)
    if not clean_name or clean_name == "Untitled Series":
        return ""
    key = clean_name.lower().strip()
    with _library_series_lock:
        data = _read_registry_unlocked()
        entry = data.get(key)
        local_cover_file = str(entry.get("local_cover_file") or "").strip() if isinstance(entry, dict) else ""
    if local_cover_file and resolve_series_cover_path(local_cover_file) is not None:
        return f"/api/library/series-cover/{local_cover_file}"

    covers_dir = core_config.SERIES_COVERS_DIR
    stem = safe_segment(clean_name, "series")
    for ext in _ALLOWED_COVER_EXTS:
        candidate = covers_dir / f"{stem}{ext}"
        if candidate.is_file():
            return f"/api/library/series-cover/{candidate.name}"
    return ""


def resolve_series_cover_path(filename: str) -> Optional[Path]:
    """Safely resolve a cached series cover filename inside SERIES_COVERS_DIR."""
    clean = (filename or "").strip()
    if not clean or Path(clean).name != clean or ".." in clean or "/" in clean or "\\" in clean:
        return None
    root = core_config.SERIES_COVERS_DIR.resolve()
    target = (root / clean).resolve()
    if root not in target.parents or not target.is_file():
        return None
    return target
