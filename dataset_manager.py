"""
dataset_manager.py — OCR & Translation Training Dataset Collector and Exporter.

Folder layout under `data/training_dataset/`:
  - ocr_rec/crops/*.png       Cropped text/bubble regions
  - ocr_rec/rec_gt.txt        PaddleOCR/RapidOCR recognition format: `crops/xxx.png\t<text>`
  - ocr_det/images/*.png      Full slice/page images
  - ocr_det/det_gt.txt        PaddleOCR detection format: `images/xxx.png\t[{transcription, points}, ...]`
  - translation/pairs.jsonl   JSONL parallel corpus `{src, ar, script, folder}`
  - samples.json              Master editable index for ScanFlow Studio UI
"""

import hashlib
import io
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional

import cv2
import numpy as np

import vault
from core.categories import (
    UNCATEGORIZED_ID,
    category_key_for_stats,
    get_category_definitions,
    get_target_totals,
    normalize_category,
)
from smart_stitcher import load_image_safe, save_image_safe

DATASET_ROOT = Path("data") / "training_dataset"
RAW_ORGANIZED_ROOT = DATASET_ROOT / "dataset_raw"
REC_DIR = DATASET_ROOT / "ocr_rec"
REC_CROPS_DIR = REC_DIR / "crops"
DET_DIR = DATASET_ROOT / "ocr_det"
DET_IMGS_DIR = DET_DIR / "images"
TR_DIR = DATASET_ROOT / "translation"
SAMPLES_INDEX = DATASET_ROOT / "samples.json"
DATASET_CATEGORIES_MAP_PATH = Path("data") / "dataset_categories_map.json"
_DEFAULT_AUTO_DATASET_DIR = Path("data") / "auto_dataset"
_DEFAULT_DRIVE_INDEX_PATH = Path("data") / "auto_dataset_drive_index.json"
AUTO_DATASET_DRIVE_INDEX_PATH = _DEFAULT_DRIVE_INDEX_PATH
MIN_VALID_ARCHIVE_BYTES = 10 * 1024

_INDEX_LOCK = threading.RLock()
_CATEGORIES_MAP_LOCK = threading.RLock()
_DRIVE_INDEX_LOCK = threading.RLock()
_LANG_PREFIX_RE = re.compile(r"^(?:en|kr|cn|zh)[_\s-]+", re.I)
_LOGGER = logging.getLogger(__name__)


def ensure_dataset_dirs() -> None:
    for d in (DATASET_ROOT, RAW_ORGANIZED_ROOT, REC_DIR, REC_CROPS_DIR, DET_DIR, DET_IMGS_DIR, TR_DIR):
        d.mkdir(parents=True, exist_ok=True)
    for ldir in ("kr", "cn", "en", "jp"):
        (RAW_ORGANIZED_ROOT / ldir).mkdir(parents=True, exist_ok=True)
    if not SAMPLES_INDEX.exists():
        _atomic_write_json(SAMPLES_INDEX, {"samples": [], "det_pages": {}})


def _atomic_write_json(path: Path, data: dict) -> None:
    from core.storage import atomic_write_json

    atomic_write_json(path, data)


def _atomic_write_text(path: Path, text: str) -> None:
    from core.storage import atomic_write_text

    atomic_write_text(path, text)


def _load_index() -> dict:
    ensure_dataset_dirs()
    try:
        data = json.loads(SAMPLES_INDEX.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("samples", [])
            data.setdefault("det_pages", {})
            return data
    except Exception:
        pass
    return {"samples": [], "det_pages": {}}


def normalize_script_filter(script: Optional[str]) -> str:
    s = (script or "all").strip().lower()
    if s in ("kr", "korean"):
        return "korean"
    if s in ("cn", "ch", "zh"):
        return "ch"
    if s in ("en", "eng", "english"):
        return "en"
    return "all"


def rebuild_export_manifests(index_data: Optional[dict] = None) -> dict:
    """Rebuilds `rec_gt.txt`, per-script `rec_gt_<script>.txt`, `det_gt.txt`, and `pairs.jsonl`."""
    with _INDEX_LOCK:
        ensure_dataset_dirs()
        idx = index_data if index_data is not None else _load_index()
        samples: List[dict] = idx.get("samples", [])
        det_pages: Dict[str, dict] = idx.get("det_pages", {})

        rec_lines: List[str] = []
        rec_by_script: Dict[str, List[str]] = {"korean": [], "ch": [], "en": []}
        tr_lines: List[str] = []
        tr_by_script: Dict[str, List[str]] = {"korean": [], "ch": [], "en": []}

        for s in samples:
            txt = (s.get("text") or "").replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
            crop_rel = s.get("crop_rel", "")
            sc = normalize_script_filter(s.get("script", "korean"))
            if sc == "all":
                sc = "korean"
            if txt and crop_rel and (REC_DIR / crop_rel).exists():
                line = f"{crop_rel}\t{txt}"
                rec_lines.append(line)
                rec_by_script.setdefault(sc, []).append(line)
            ar = (s.get("translation") or "").strip()
            if txt and ar:
                jline = json.dumps({
                    "id": s.get("id"),
                    "src": txt,
                    "ar": ar,
                    "script": sc,
                    "folder": s.get("folder", ""),
                    "category": normalize_category(s.get("category"), strict=False),
                }, ensure_ascii=False)
                tr_lines.append(jline)
                tr_by_script.setdefault(sc, []).append(jline)

        det_lines: List[str] = []
        for _key, dp in det_pages.items():
            img_rel = dp.get("img_rel", "")
            annots = dp.get("annotations", [])
            if img_rel and annots and (DET_DIR / img_rel).exists():
                det_lines.append(f"{img_rel}\t{json.dumps(annots, ensure_ascii=False)}")

        _atomic_write_text(REC_DIR / "rec_gt.txt", "\n".join(rec_lines) + ("\n" if rec_lines else ""))
        for sc_k, lines in rec_by_script.items():
            _atomic_write_text(REC_DIR / f"rec_gt_{sc_k}.txt", "\n".join(lines) + ("\n" if lines else ""))

        _atomic_write_text(DET_DIR / "det_gt.txt", "\n".join(det_lines) + ("\n" if det_lines else ""))
        _atomic_write_text(TR_DIR / "pairs.jsonl", "\n".join(tr_lines) + ("\n" if tr_lines else ""))
        for sc_k, lines in tr_by_script.items():
            _atomic_write_text(TR_DIR / f"pairs_{sc_k}.jsonl", "\n".join(lines) + ("\n" if lines else ""))

        return {
            "rec_samples": len(rec_lines),
            "det_pages": len(det_lines),
            "translation_pairs": len(tr_lines),
        }


def _make_sample_id(folder: str, page_name: str, box: List[int]) -> str:
    raw = f"{folder}:{page_name}:{box[0]},{box[1]},{box[2]},{box[3]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:14]


def _script_to_lang_dir(script: str) -> str:
    s = normalize_script_filter(script)
    if s == "korean":
        return "kr"
    if s == "ch":
        return "cn"
    if s == "en":
        return "en"
    if (script or "").lower() in ("jp", "ja", "japanese"):
        return "jp"
    return "kr"


def _slugify(name: str, fallback: str = "unknown_manga") -> str:
    import re
    s = re.sub(r"[^a-z0-9\u0600-\u06FF\uAC00-\uD7AF\u4E00-\u9FFF]+", "_", (name or "").lower()).strip("_")
    return s[:60] or fallback


def extract_series_and_chapter(folder_name: str, meta: Optional[dict] = None) -> tuple:
    import re
    meta = meta or {}
    clean_folder = re.sub(r"_20\d{2}-\d{2}-\d{2}(?:-\d{2}-\d{2})?$", "", folder_name or "").strip("_ ")

    # 1. Extract chapter number
    chapter = str(meta.get("chapter") or "").strip()
    if not chapter:
        src_for_ch = f"{meta.get('title', '')} {clean_folder} {meta.get('url', '')}"
        m = (
            re.search(r"第\s*(\d+)\s*[話话回章]", src_for_ch)
            or re.search(r"episode_no=(\d+)", src_for_ch, re.I)
            or re.search(r"(?:ch(?:apter)?|ep(?:isode)?)[-_ ]*(\d+)", src_for_ch, re.I)
            or re.search(r"(?:^|[_\s-])(\d{1,4})(?:[_\s-]|$)", clean_folder)
        )
        chapter = m.group(1) if m else "01"
    ch_tag = f"ch{int(chapter):02d}" if chapter.isdigit() else _slugify(chapter, "ch01")

    # 2. Extract series name (strip leading 第X話_X_ prefixes and trailing chapter/site tags)
    series = (meta.get("series") or "").strip()
    if series and re.match(r"^第\s*\d+\s*[話话回章]", series):
        series = ""
    if not series:
        raw_name = (meta.get("title") or clean_folder).strip()
        raw_name = re.sub(r"\s*[-|]\s*(?:مانجا ليك|Mangalek|Webtoon|WEBTOON|LINE Webtoon).*$", "", raw_name, flags=re.I)
        raw_name = re.sub(r"\s*مترجم.*$", "", raw_name)
        # Strip leading Chinese/Japanese chapter prefix e.g. "第15話_-_15_" or "第15話 | "
        raw_name = re.sub(r"^第\s*\d+\s*[話话回章](?:[\s_|:-]*\d+)?[\s_|:-]*", "", raw_name).strip()
        # Strip leading "ch 15 -" or "15 -"
        raw_name = re.sub(r"^(?:ch(?:apter)?|ep(?:isode)?)?[\s_-]*\d+[\s_|:-]+", "", raw_name, flags=re.I).strip()
        # Strip trailing chapter number e.g. "The S Rank Butler 59" or "Solo Leveling Ch 10"
        raw_name = re.sub(r"[\s_-]*(?:ch(?:apter)?|ep(?:isode)?|第\s*\d+\s*[話话回章])[\s_-]*\d*$", "", raw_name, flags=re.I).strip()
        raw_name = re.sub(r"[\s_-]+\d{1,4}$", "", raw_name).strip()
        series = raw_name

    if not series:
        url = meta.get("url") or ""
        m_wt = re.search(r"webtoons\.com/[^/]+/[^/]+/([^/]+)/", url, re.I)
        if m_wt:
            series = m_wt.group(1).replace("-", " ")

    return _slugify(series or clean_folder or "unknown_manga"), ch_tag


def _script_to_ui_lang(script: str) -> str:
    s = normalize_script_filter(script)
    if s == "ch":
        return "CN"
    if s == "en":
        return "EN"
    return "KR"


def _compute_by_lang(samples: List[dict]) -> Dict[str, int]:
    counts: Dict[str, int] = {"KR": 0, "CN": 0, "EN": 0}
    for s in samples:
        lg = _script_to_ui_lang(s.get("script", "korean"))
        counts[lg] = counts.get(lg, 0) + 1
    return counts


def _lang_to_quota_key(raw: object) -> str:
    try:
        from core.models import resolve_lang, to_translator_lang

        return to_translator_lang(resolve_lang(raw, allow_auto=False))
    except Exception:
        return "kr"


def strip_series_lang_prefix(name: str) -> str:
    """Strip leading legacy language prefixes (en_, kr_, cn_, zh_) from a series name or folder."""
    s = (name or "").strip()
    while True:
        nxt = _LANG_PREFIX_RE.sub("", s, count=1).strip()
        if nxt == s:
            return s
        s = nxt


def normalize_auto_series_key(name: str) -> str:
    """Normalize an auto-dataset series key with legacy language prefixes stripped."""
    stripped = strip_series_lang_prefix(name)
    if not stripped:
        return ""
    try:
        from core.library_series import normalize_series_key

        norm = normalize_series_key(stripped)
        if norm and norm != "untitled series":
            return norm
    except Exception:
        pass
    return _slugify(stripped, "")


def _infer_archive_lang(dir_name: str, meta: dict) -> str:
    """Infer quota language ('kr'|'cn'|'en') for an auto_dataset ZIP archive.

    Historical auto-collector runs stored PaddleOCR's model code ('ch') for English too,
    so we check legacy folder prefixes and '/en/' URLs when meta['lang'] == 'ch'.
    """
    low_dir = (dir_name or "").strip().lower()
    if low_dir.startswith(("en_", "en-")):
        return "en"
    if low_dir.startswith(("kr_", "kr-")):
        return "kr"
    if low_dir.startswith(("cn_", "cn-", "zh_", "zh-")):
        return "cn"
    raw_lang = str((meta or {}).get("lang") or "").strip()
    if not raw_lang:
        return "kr"
    q_lang = _lang_to_quota_key(raw_lang)
    if q_lang == "cn":
        url = str((meta or {}).get("url") or "").lower()
        if "/en/" in url or "webtoons.com/en" in url:
            return "en"
    return q_lang


def load_dataset_categories_map(map_path: Optional[Path] = None) -> dict:
    """Load the external read-only-v1 sidecar category map."""
    target = map_path if map_path is not None else DATASET_CATEGORIES_MAP_PATH
    with _CATEGORIES_MAP_LOCK:
        if not target.exists():
            return {"version": 1, "entries": {}}
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                entries = data.get("entries")
                if not isinstance(entries, dict):
                    entries = {}
                return {"version": int(data.get("version") or 1), "entries": dict(entries)}
        except Exception:
            pass
        return {"version": 1, "entries": {}}


def save_dataset_categories_map(data: dict, map_path: Optional[Path] = None) -> None:
    """Atomically write the external dataset categories sidecar map."""
    target = map_path if map_path is not None else DATASET_CATEGORIES_MAP_PATH
    payload = {
        "version": int(data.get("version") or 1),
        "entries": data.get("entries") if isinstance(data.get("entries"), dict) else {},
    }
    with _CATEGORIES_MAP_LOCK:
        _atomic_write_json(target, payload)


def set_sidecar_series_category(
    key: str,
    category: str,
    *,
    source: str = "manual",
    series_key: str = "",
    overwrite_manual: bool = True,
    map_path: Optional[Path] = None,
) -> bool:
    """Set a sidecar category entry, respecting manual override precedence over auto tags."""
    norm_cat = normalize_category(category, strict=True)
    clean_key = (key or "").strip().replace("\\", "/")
    if not clean_key:
        return False
    eff_source = "manual" if source == "manual" else "auto"
    eff_skey = series_key or normalize_auto_series_key(Path(clean_key).name)
    target = map_path if map_path is not None else DATASET_CATEGORIES_MAP_PATH
    with _CATEGORIES_MAP_LOCK:
        data = load_dataset_categories_map(target)
        entries = data.setdefault("entries", {})
        existing = entries.get(clean_key)
        if (
            eff_source == "auto"
            and isinstance(existing, dict)
            and existing.get("source") == "manual"
            and not overwrite_manual
        ):
            return False
        entries[clean_key] = {
            "category": norm_cat,
            "source": eff_source,
            "series_key": eff_skey,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        save_dataset_categories_map(data, target)
        return True


def _resolve_sidecar_category(entries: dict, dir_rel: str, series_key: str) -> tuple:
    """Return (manual_cat_or_None, auto_cat_or_None) checking dir_rel before series_key."""
    manual_cat: Optional[str] = None
    auto_cat: Optional[str] = None
    for k in (dir_rel, series_key):
        if not k:
            continue
        rec = entries.get(k)
        if not isinstance(rec, dict):
            continue
        cat = normalize_category(rec.get("category"), strict=False)
        src = str(rec.get("source") or "auto").strip().lower()
        if src == "manual":
            if manual_cat is None:
                manual_cat = cat
        else:
            if auto_cat is None and cat:
                auto_cat = cat
    return manual_cat, auto_cat


def _resolve_chapter_meta(capture_dir: Path, pages: List[dict]) -> tuple:
    from core.library_series import get_series_category

    meta_p = capture_dir / "chapter_info.json"
    meta = {}
    if meta_p.exists():
        try:
            loaded = vault.read_json_locked(meta_p, {})
            if isinstance(loaded, dict):
                meta = loaded
        except Exception:
            pass
    series_slug, ch_tag = extract_series_and_chapter(capture_dir.name, meta)
    script = meta.get("lang") or "korean"
    for p in pages:
        bs = p.get("bubbles") or []
        if bs:
            script = bs[0].get("script", script)
            break
    category = normalize_category(meta.get("category"), strict=False)
    if not category:
        series_name = str(meta.get("series") or meta.get("title") or capture_dir.name).strip()
        category = get_series_category(series_name)
    return _script_to_lang_dir(script), series_slug, ch_tag, category


def _load_chapter_page_image(
    capture_dir: Path,
    img_path_str: str,
    vault_reader: Optional[vault.ChapterVaultReader] = None,
):
    """Load a chapter page image from loose disk files or encrypted `chapter_vault.sflow`."""
    img_path = Path(img_path_str) if img_path_str else Path("")
    img_name = img_path.name if img_path_str else ""

    disk_candidates: List[Path] = []
    if img_path_str:
        disk_candidates.append(img_path)
    if img_name:
        disk_candidates.append(capture_dir / "prepared" / img_name)
        disk_candidates.append(capture_dir / img_name)

    for cand in disk_candidates:
        try:
            if cand.is_file():
                return load_image_safe(str(cand))
        except Exception:
            continue

    rel_candidates: List[str] = []
    if img_path_str:
        norm = img_path_str.replace("\\", "/").lstrip("/")
        try:
            rel_to_cap = Path(img_path_str).resolve().relative_to(capture_dir.resolve()).as_posix()
            rel_candidates.append(rel_to_cap)
        except Exception:
            pass
        if "/" in norm and not norm.startswith(("data/", "http://", "https://")) and ":" not in norm.split("/")[0]:
            rel_candidates.append(norm)
    if img_name:
        rel_candidates.append(f"prepared/{img_name}")
        rel_candidates.append(img_name)

    seen: set = set()
    for rel in rel_candidates:
        if not rel or rel in seen:
            continue
        seen.add(rel)
        raw = None
        if vault_reader is not None:
            raw = vault_reader.read_file(rel)
        else:
            raw = vault.read_vault_file(capture_dir, rel)
        if not raw:
            continue
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            return img
    return None


def _remove_raw_dir_if_inside_root(rel_or_path: Path) -> None:
    """Safely delete a per-chapter directory under RAW_ORGANIZED_ROOT and prune empty parent series dirs."""
    try:
        root_resolved = RAW_ORGANIZED_ROOT.resolve()
        target = rel_or_path.resolve()
        if target == root_resolved or root_resolved not in target.parents:
            return
        if target.exists() and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        # Prune empty parent series dir, but never remove language dirs directly under RAW_ORGANIZED_ROOT
        parent = target.parent
        while parent != root_resolved and parent.parent != root_resolved and root_resolved in parent.parents:
            if parent.exists() and parent.is_dir():
                try:
                    if not any(parent.iterdir()):
                        parent.rmdir()
                    else:
                        break
                except OSError:
                    break
            parent = parent.parent
    except Exception:
        pass


def collect_from_chapter(
    capture_dir: Path,
    pages: List[dict],
    page_idx: Optional[int] = None,
    bubble_idx: Optional[int] = None,
    pad: int = 6,
) -> dict:
    """
    Crops OCR bubbles into canonical `ocr_rec/crops/` & `ocr_det/images/` (reading loose files
    or `chapter_vault.sflow`), writes lightweight per-chapter manifests under `dataset_raw/`,
    and updates the global merged manifests (`ocr_rec/`, `ocr_det/`, `translation/`).
    """
    with _INDEX_LOCK:
        ensure_dataset_dirs()
        idx = _load_index()
        samples_by_id: Dict[str, dict] = {s["id"]: s for s in idx["samples"]}
        det_pages: Dict[str, dict] = idx["det_pages"]

        folder = capture_dir.name
        lang_dir, series_slug, ch_tag, category = _resolve_chapter_meta(capture_dir, pages)
        org_ch_dir = RAW_ORGANIZED_ROOT / lang_dir / series_slug / ch_tag
        org_ch_dir.mkdir(parents=True, exist_ok=True)
        raw_dir_rel = org_ch_dir.relative_to(DATASET_ROOT).as_posix()
        org_rec_lines: List[str] = []
        org_det_lines: List[str] = []
        org_tr_lines: List[str] = []

        added = 0
        updated = 0

        # When collecting an entire chapter, purge old samples for this folder so stale split-line crops are replaced
        if page_idx is None and bubble_idx is None:
            old_sids = [sid for sid, s in samples_by_id.items() if s.get("folder") == folder]
            for sid in old_sids:
                old = samples_by_id.pop(sid, None)
                if old:
                    crop_rel = old.get("crop_rel", "")
                    if crop_rel:
                        p1 = REC_CROPS_DIR.parent / crop_rel
                        if p1.exists():
                            try:
                                p1.unlink()
                            except Exception:
                                pass
                    # Remove any legacy duplicated crop if present
                    p2 = org_ch_dir / "crops" / Path(crop_rel).name if crop_rel else None
                    if p2 and p2.exists():
                        try:
                            p2.unlink()
                        except Exception:
                            pass

        target_page_indices = [page_idx] if page_idx is not None else list(range(len(pages)))

        with vault.open_chapter_vault(capture_dir) as vreader:
            for p_i in target_page_indices:
                if p_i < 0 or p_i >= len(pages):
                    continue
                page = pages[p_i]
                img_path_str = page.get("image", "")
                img_name = Path(img_path_str).name if img_path_str else f"{p_i + 1:03d}.png"
                img_stem = Path(img_name).stem

                img = _load_chapter_page_image(capture_dir, img_path_str, vreader)
                if img is None:
                    continue

                h, w = img.shape[:2]
                bubbles = page.get("bubbles", [])

                b_indices = [bubble_idx] if bubble_idx is not None else list(range(len(bubbles)))
                det_annots = []

                for b_i in b_indices:
                    if b_i < 0 or b_i >= len(bubbles):
                        continue
                    b = bubbles[b_i]
                    txt = (b.get("text") or "").strip()
                    if not txt:
                        continue
                    box = b.get("bubble_box")
                    if not box or len(box) < 4:
                        continue

                    ar_tr = (b.get("translation") or b.get("translated") or "").strip()
                    script = b.get("script", "korean")
                    polys = b.get("polys") or []

                    # Save the FULL speech bubble crop (single canonical store in ocr_rec/crops/)
                    x1 = max(0, int(box[0]) - pad)
                    y1 = max(0, int(box[1]) - pad)
                    x2 = min(w, int(box[2]) + pad)
                    y2 = min(h, int(box[3]) + pad)
                    if x2 - x1 < 8 or y2 - y1 < 8:
                        continue

                    sid = _make_sample_id(folder, img_name, [int(box[0]), int(box[1]), int(box[2]), int(box[3])])
                    crop_name = f"{sid}.png"
                    crop_rel = f"crops/{crop_name}"
                    crop_out = REC_CROPS_DIR / crop_name
                    crop_img = img[y1:y2, x1:x2]
                    save_image_safe(crop_img, str(crop_out))
                    org_rec_lines.append(f"ocr_rec/{crop_rel}\t{txt}")
                    if ar_tr:
                        org_tr_lines.append(json.dumps({"src": txt, "ar": ar_tr, "script": script, "category": category}, ensure_ascii=False))

                    entry = {
                        "id": sid,
                        "folder": folder,
                        "series": series_slug,
                        "chapter": ch_tag,
                        "category": category,
                        "raw_dir": raw_dir_rel,
                        "page_name": img_name,
                        "page_idx": p_i,
                        "bubble_id": b.get("id", b_i + 1),
                        "box": [int(box[0]), int(box[1]), int(box[2]), int(box[3])],
                        "crop_rel": crop_rel,
                        "crop_url": f"/dataset/ocr_rec/{crop_rel}",
                        "text": txt,
                        "translation": ar_tr,
                        "script": script,
                        "score": float(b.get("avg_score", 0.0)),
                        "verified": bool(b.get("edited_by") == "user"),
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    if sid in samples_by_id:
                        updated += 1
                    else:
                        added += 1
                    samples_by_id[sid] = entry

                    if polys and len(polys) == 1:
                        det_annots.append({"transcription": txt, "points": polys[0]})
                    else:
                        bx1, by1, bx2, by2 = int(box[0]), int(box[1]), int(box[2]), int(box[3])
                        det_annots.append({
                            "transcription": txt,
                            "points": [[bx1, by1], [bx2, by1], [bx2, by2], [bx1, by2]],
                        })

                # Save full page once in canonical ocr_det/images/ for detection training
                if bubble_idx is None and det_annots:
                    det_key = f"{folder}__{img_stem}"
                    det_img_name = f"{det_key}.png"
                    det_out = DET_IMGS_DIR / det_img_name
                    if not det_out.exists():
                        save_image_safe(img, str(det_out))
                    org_det_lines.append(f"ocr_det/images/{det_img_name}\t{json.dumps(det_annots, ensure_ascii=False)}")
                    det_pages[det_key] = {
                        "folder": folder,
                        "img_rel": f"images/{det_img_name}",
                        "annotations": det_annots,
                    }

        if org_rec_lines:
            _atomic_write_text(org_ch_dir / "ocr_rec.txt", "\n".join(org_rec_lines) + "\n")
        if org_det_lines:
            _atomic_write_text(org_ch_dir / "ocr_det.txt", "\n".join(org_det_lines) + "\n")
        if org_tr_lines:
            _atomic_write_text(org_ch_dir / "pairs.jsonl", "\n".join(org_tr_lines) + "\n")

        idx["samples"] = list(samples_by_id.values())
        idx["det_pages"] = det_pages
        _atomic_write_json(SAMPLES_INDEX, idx)
        counts = rebuild_export_manifests(idx)
        return {"ok": True, "added": added, "updated": updated, **counts}


def collect_all_chapters(captures_root: Path) -> dict:
    """Batch-collects every chapter in `data/captures/` that has `ocr_bubbles.json` or `translated_bubbles.json`."""
    ensure_dataset_dirs()
    if not captures_root.exists():
        return {"ok": True, "chapters_collected": 0, **get_dataset_summary(0)}

    chapters_collected = 0
    total_added = 0
    total_updated = 0
    for d in sorted(captures_root.iterdir()):
        if not d.is_dir():
            continue
        tr_p = d / "translated_bubbles.json"
        ocr_p = d / "ocr_bubbles.json"
        src_p = tr_p if tr_p.exists() else (ocr_p if ocr_p.exists() else None)
        if not src_p:
            continue
        try:
            pages = vault.read_json_locked(src_p, None)
            if not isinstance(pages, list):
                continue
            res = collect_from_chapter(d, pages)
            chapters_collected += 1
            total_added += res.get("added", 0)
            total_updated += res.get("updated", 0)
        except Exception:
            continue

    summary = get_dataset_summary(120)
    return {
        "ok": True,
        "chapters_collected": chapters_collected,
        "added": total_added,
        "updated": total_updated,
        **summary,
    }


def delete_chapter_from_dataset(folder: str) -> dict:
    """Removes all crops, detection pages, and `dataset_raw/` artifacts belonging to `folder`."""
    with _INDEX_LOCK:
        idx = _load_index()
        removed_samples = [s for s in idx["samples"] if s.get("folder") == folder]
        idx["samples"] = [s for s in idx["samples"] if s.get("folder") != folder]

        raw_dirs_to_remove: set = set()
        for r in removed_samples:
            cf = REC_DIR / r.get("crop_rel", "")
            if cf.is_file():
                try:
                    cf.unlink()
                except Exception:
                    pass
            raw_dir_rel = r.get("raw_dir")
            if raw_dir_rel:
                raw_dirs_to_remove.add(DATASET_ROOT / raw_dir_rel)
            else:
                ser = r.get("series")
                ch_tag = r.get("chapter")
                if ser and ch_tag:
                    lang_dir = _script_to_lang_dir(r.get("script", "korean"))
                    raw_dirs_to_remove.add(RAW_ORGANIZED_ROOT / lang_dir / ser / ch_tag)

        # Avoid deleting a raw_dir still referenced by another folder's sample
        remaining_raw_dirs: set = set()
        for s in idx["samples"]:
            rd = s.get("raw_dir")
            if rd:
                remaining_raw_dirs.add((DATASET_ROOT / rd).resolve())
            elif s.get("series") and s.get("chapter"):
                lang_dir = _script_to_lang_dir(s.get("script", "korean"))
                remaining_raw_dirs.add((RAW_ORGANIZED_ROOT / lang_dir / s["series"] / s["chapter"]).resolve())

        for rd in raw_dirs_to_remove:
            if rd.resolve() not in remaining_raw_dirs:
                _remove_raw_dir_if_inside_root(rd)

        det_pages = idx.get("det_pages", {})
        to_del_keys = [k for k, v in det_pages.items() if v.get("folder") == folder]
        for k in to_del_keys:
            df = DET_DIR / det_pages[k].get("img_rel", "")
            if df.is_file():
                try:
                    df.unlink()
                except Exception:
                    pass
            del det_pages[k]

        _atomic_write_json(SAMPLES_INDEX, idx)
        counts = rebuild_export_manifests(idx)
        return {
            "ok": True,
            "deleted_folder": folder,
            "removed_crops": len(removed_samples),
            "by_lang": _compute_by_lang(idx["samples"]),
            **counts,
        }


_DATASET_FOLDERS_CACHE_LOCK = threading.Lock()
_DATASET_FOLDERS_CACHE: tuple = (None, set())


def get_dataset_folders_set() -> set:
    global _DATASET_FOLDERS_CACHE
    try:
        resolved = str(SAMPLES_INDEX.resolve())
        st = os.stat(SAMPLES_INDEX)
        key = (resolved, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(SAMPLES_INDEX.resolve()), None)
    with _DATASET_FOLDERS_CACHE_LOCK:
        if _DATASET_FOLDERS_CACHE[0] == key:
            return set(_DATASET_FOLDERS_CACHE[1])
    idx = _load_index()
    folders = {s.get("folder", "") for s in idx.get("samples", []) if s.get("folder")}
    with _DATASET_FOLDERS_CACHE_LOCK:
        _DATASET_FOLDERS_CACHE = (key, folders)
    return set(folders)


def get_dataset_summary(
    limit: int = 120,
    script: str = "all",
    series: str = "all",
    chapter_folder: str = "all",
    category: str = "all",
) -> dict:
    idx = _load_index()
    all_samples = idx.get("samples", [])
    det_pages = idx.get("det_pages", {})
    sc_filter = normalize_script_filter(script)
    series_filter = (series or "all").strip()
    ch_filter = (chapter_folder or "all").strip()
    cat_filter_raw = (category or "all").strip().lower()
    cat_filter = "all" if cat_filter_raw in ("", "all") else category_key_for_stats(cat_filter_raw)
    from core.library_series import get_series_category_map, normalize_series_key

    series_cat_map = get_series_category_map()

    def _norm_sample_series(s: dict) -> tuple:
        f = s.get("folder", "unknown")
        ser = s.get("series") or ""
        ch_tag = s.get("chapter") or ""
        if not ser or ser.startswith("第"):
            ser, ch_parsed = extract_series_and_chapter(f)
            if not ch_tag or ch_tag == "ch":
                ch_tag = ch_parsed
        return f, ser, ch_tag or "ch01"

    def _norm_sample_cat(s: dict, ser: str) -> str:
        c = normalize_category(s.get("category"), strict=False)
        if c:
            return c
        return series_cat_map.get(normalize_series_key(ser), "")

    by_script: Dict[str, int] = {}
    series_map: Dict[str, dict] = {}
    for s in all_samples:
        sc = normalize_script_filter(s.get("script", "korean"))
        if sc == "all":
            sc = "korean"
        by_script[sc] = by_script.get(sc, 0) + 1

        f, ser, ch_tag = _norm_sample_series(s)
        if sc_filter != "all" and sc != sc_filter:
            continue
        sm = series_map.setdefault(ser, {"series": ser, "chapters": {}, "bubbles": 0})
        sm["bubbles"] += 1
        ch_entry = sm["chapters"].setdefault(f, {"folder": f, "chapter": ch_tag, "bubbles": 0, "tr_pairs": 0})
        ch_entry["bubbles"] += 1
        if (s.get("translation") or "").strip():
            ch_entry["tr_pairs"] += 1

    filtered_samples = []
    for s in all_samples:
        sc = normalize_script_filter(s.get("script", "korean"))
        if sc == "all":
            sc = "korean"
        if sc_filter != "all" and sc != sc_filter:
            continue
        f, ser, _ = _norm_sample_series(s)
        if series_filter != "all" and ser != series_filter:
            continue
        if ch_filter != "all" and f != ch_filter:
            continue
        s_cat = _norm_sample_cat(s, ser)
        if cat_filter != "all" and category_key_for_stats(s_cat) != cat_filter:
            continue
        filtered_samples.append((s, s_cat))

    by_chapter: Dict[str, dict] = {}
    unique_bubbles = set()
    tr_count = 0
    matching_folders = set()

    for s, s_cat in filtered_samples:
        f, ser, ch_tag = _norm_sample_series(s)
        matching_folders.add(f)
        ch = by_chapter.setdefault(
            f,
            {
                "folder": f,
                "series": ser,
                "chapter": ch_tag,
                "category": s_cat,
                "crops": 0,
                "bubbles": 0,
                "pages": 0,
                "tr_pairs": 0,
                "_bset": set(),
            },
        )
        if s_cat and not ch.get("category"):
            ch["category"] = s_cat
        ch["crops"] += 1
        b_key = (f, s.get("page_name", ""), s.get("bubble_id", s.get("id")))
        unique_bubbles.add(b_key)
        ch["_bset"].add(b_key)
        if (s.get("translation") or "").strip():
            ch["tr_pairs"] += 1
            tr_count += 1

    det_count = 0
    for dp in det_pages.values():
        f = dp.get("folder", "unknown")
        if (sc_filter != "all" or series_filter != "all" or ch_filter != "all" or cat_filter != "all") and f not in matching_folders:
            continue
        det_count += 1
        if f in by_chapter:
            by_chapter[f]["pages"] += 1

    chapters_out = []
    for ch in by_chapter.values():
        ch["bubbles"] = len(ch.pop("_bset"))
        chapters_out.append(ch)

    series_list = [
        {"series": k, "bubbles": v["bubbles"], "chapters": sorted(v["chapters"].values(), key=lambda x: x["chapter"])}
        for k, v in sorted(series_map.items())
    ]

    samples_rev = list(reversed(filtered_samples))
    normalized_samples = []
    for s, s_cat in samples_rev[:limit]:
        txt = s.get("text") or s.get("ground_truth") or ""
        normalized_samples.append({
            **s,
            "category": s_cat,
            "lang": s.get("lang") or _script_to_ui_lang(s.get("script", "korean")),
            "ocr_text": s.get("ocr_text", txt),
            "ground_truth": s.get("ground_truth", txt),
            "confidence": float(s.get("confidence", s.get("score", 0.0))),
            "verified": bool(s.get("verified", False)),
        })

    by_lang = _compute_by_lang(all_samples)
    verified_count = sum(1 for s, _ in filtered_samples if s.get("verified"))

    return {
        "ok": True,
        "script": sc_filter,
        "dataset_dir": str(DATASET_ROOT),
        "rec_samples": len(filtered_samples),
        "det_pages": det_count,
        "translation_pairs": tr_count,
        "total_bubbles": len(unique_bubbles),
        "total_sentences": len(filtered_samples),
        "total_crops": len(filtered_samples),
        "total_chapters": len(chapters_out),
        "verified_count": verified_count,
        "by_script": by_script,
        "by_lang": by_lang,
        "series_list": series_list,
        "chapters": chapters_out,
        "total_samples": len(samples_rev),
        "samples": normalized_samples,
    }


def update_sample(sample_id: str, text: str, translation: Optional[str] = None, verified: bool = True) -> dict:
    with _INDEX_LOCK:
        idx = _load_index()
        found = None
        for s in idx["samples"]:
            if s.get("id") == sample_id:
                s["text"] = text.strip()
                if translation is not None:
                    s["translation"] = translation.strip()
                s["verified"] = bool(verified)
                s["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                found = s
                break
        if not found:
            raise KeyError(f"Sample not found: {sample_id}")
        _atomic_write_json(SAMPLES_INDEX, idx)
        counts = rebuild_export_manifests(idx)
        return {"ok": True, "sample": found, "by_lang": _compute_by_lang(idx["samples"]), **counts}


def delete_sample(sample_id: str) -> dict:
    with _INDEX_LOCK:
        idx = _load_index()
        before = len(idx["samples"])
        removed = [s for s in idx["samples"] if s.get("id") == sample_id]
        idx["samples"] = [s for s in idx["samples"] if s.get("id") != sample_id]
        if len(idx["samples"]) == before:
            raise KeyError(f"Sample not found: {sample_id}")
        for r in removed:
            crop_file = REC_DIR / r.get("crop_rel", "")
            if crop_file.is_file():
                try:
                    crop_file.unlink()
                except Exception:
                    pass
        _atomic_write_json(SAMPLES_INDEX, idx)
        counts = rebuild_export_manifests(idx)
        return {
            "ok": True,
            "deleted": sample_id,
            "by_lang": _compute_by_lang(idx["samples"]),
            **counts,
        }


def sync_manual_edits_to_dataset(captures_root: Path) -> dict:
    """Export deduplicated `edited_by == 'user'` `(src, ar)` pairs into `translation/pairs.jsonl`."""
    with _INDEX_LOCK:
        ensure_dataset_dirs()
        pairs_path = TR_DIR / "pairs.jsonl"

        existing_records: Dict[tuple, dict] = {}
        if pairs_path.exists():
            try:
                for raw_line in pairs_path.read_text(encoding="utf-8").splitlines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    src = (obj.get("src") or "").replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
                    ar = (obj.get("ar") or "").strip()
                    if src and ar:
                        existing_records.setdefault((src, ar), obj)
            except Exception:
                pass

        chapters_scanned = 0
        manual_unique: Dict[tuple, dict] = {}
        added = 0
        from core.library_series import get_series_category_map, normalize_series_key

        series_cat_map = get_series_category_map()

        if captures_root.exists():
            for d in sorted(captures_root.iterdir()):
                if not d.is_dir():
                    continue
                tr_p = d / "translated_bubbles.json"
                ocr_p = d / "ocr_bubbles.json"
                src_p = tr_p if tr_p.exists() else (ocr_p if ocr_p.exists() else None)
                if not src_p:
                    continue
                try:
                    pages = vault.read_json_locked(src_p, None)
                    if not isinstance(pages, list):
                        continue
                    meta = vault.read_json_locked(d / "chapter_info.json", {})
                    if not isinstance(meta, dict):
                        meta = {}
                except Exception:
                    continue
                chapters_scanned += 1
                ch_cat = normalize_category(meta.get("category"), strict=False)
                if not ch_cat:
                    series_name = str(meta.get("series") or meta.get("title") or d.name).strip()
                    ch_cat = series_cat_map.get(normalize_series_key(series_name), "")

                for page in pages:
                    if not isinstance(page, dict):
                        continue
                    for b in page.get("bubbles") or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("edited_by") != "user" or b.get("skip"):
                            continue
                        src = (b.get("text") or "").replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
                        ar = (b.get("translation") or b.get("translated") or "").strip()
                        if not src or not ar:
                            continue
                        sc = normalize_script_filter(b.get("script") or meta.get("lang") or "korean")
                        if sc == "all":
                            sc = "korean"
                        key = (src, ar)
                        rec = {
                            "src": src,
                            "ar": ar,
                            "script": sc,
                            "folder": d.name,
                            "category": ch_cat,
                            "source": "manual_edit",
                        }
                        if key not in manual_unique:
                            manual_unique[key] = rec
                        if key not in existing_records:
                            existing_records[key] = rec
                            added += 1
                        elif ch_cat and not normalize_category(existing_records[key].get("category"), strict=False):
                            existing_records[key]["category"] = ch_cat

        all_lines = [json.dumps(rec, ensure_ascii=False) for rec in existing_records.values()]
        by_script: Dict[str, List[str]] = {"korean": [], "ch": [], "en": []}
        for rec in existing_records.values():
            sc = normalize_script_filter(rec.get("script", "korean"))
            if sc == "all":
                sc = "korean"
            by_script.setdefault(sc, []).append(json.dumps(rec, ensure_ascii=False))

        _atomic_write_text(pairs_path, "\n".join(all_lines) + ("\n" if all_lines else ""))
        for sc_k, lines in by_script.items():
            _atomic_write_text(TR_DIR / f"pairs_{sc_k}.jsonl", "\n".join(lines) + ("\n" if lines else ""))

        return {
            "ok": True,
            "exported": len(manual_unique),
            "added": added,
            "total_pairs": len(all_lines),
            "chapters_scanned": chapters_scanned,
            "path": str(pairs_path),
        }


def get_category_progress(
    captures_root: Path,
    auto_dataset_dir: Optional[Path] = None,
    *,
    drive_index_path: Optional[Path] = None,
) -> dict:
    """Compute live (category, lang) chapter & unique series progress for Library and Dataset."""
    categories = get_category_definitions()
    targets = get_target_totals()
    all_cat_keys = [c["id"] for c in categories] + [UNCATEGORIZED_ID]
    from core.library_series import get_series_category_map, normalize_series_key

    series_cat_map = get_series_category_map()
    sidecar_entries = load_dataset_categories_map().get("entries", {})
    drive_entries = load_auto_dataset_drive_index(
        index_path=drive_index_path,
        auto_dataset_dir=auto_dataset_dir,
    ).get("entries", {})

    def _new_matrix() -> Dict[str, dict]:
        return {
            ck: {
                "chapters": {"kr": 0, "cn": 0, "en": 0, "total": 0},
                "series": {"kr": 0, "cn": 0, "en": 0, "total": 0},
            }
            for ck in all_cat_keys
        }

    def _new_series_sets() -> Dict[str, Dict[str, set]]:
        return {ck: {"kr": set(), "cn": set(), "en": set(), "all": set()} for ck in all_cat_keys}

    lib_matrix = _new_matrix()
    lib_series = _new_series_sets()
    lib_all_series: Dict[str, set] = {"kr": set(), "cn": set(), "en": set(), "all": set()}
    lib_ch_totals = {"kr": 0, "cn": 0, "en": 0, "total": 0}
    lib_series_items: Dict[str, Dict[str, dict]] = {ck: {} for ck in all_cat_keys}

    if captures_root and captures_root.exists():
        for d in sorted(captures_root.iterdir()):
            if not d.is_dir():
                continue
            meta_p = d / "chapter_info.json"
            meta = {}
            if meta_p.exists():
                try:
                    loaded = vault.read_json_locked(meta_p, {})
                    if isinstance(loaded, dict):
                        meta = loaded
                except Exception:
                    meta = {}
            series_slug, _ch_tag = extract_series_and_chapter(d.name, meta)
            raw_series = str(meta.get("series") or meta.get("title") or d.name).strip()
            cat_raw = normalize_category(meta.get("category"), strict=False) or series_cat_map.get(
                normalize_series_key(raw_series), ""
            )
            ck = category_key_for_stats(cat_raw)
            lg = _lang_to_quota_key(meta.get("lang") or "kr")
            lib_matrix[ck]["chapters"][lg] += 1
            lib_matrix[ck]["chapters"]["total"] += 1
            lib_ch_totals[lg] += 1
            lib_ch_totals["total"] += 1
            s_key = normalize_series_key(raw_series) or series_slug
            lib_series[ck][lg].add(s_key)
            lib_series[ck]["all"].add(s_key)
            lib_all_series[lg].add(s_key)
            lib_all_series["all"].add(s_key)

            item_id = f"{s_key}::{lg}"
            existing_item = lib_series_items[ck].get(item_id)
            if existing_item is None:
                lib_series_items[ck][item_id] = {
                    "series": raw_series,
                    "series_key": s_key,
                    "dir_rel": s_key,
                    "lang": lg,
                    "chapters": 1,
                    "from_v1": False,
                    "source_type": "library",
                    "category": cat_raw,
                }
            else:
                existing_item["chapters"] += 1

    ds_matrix = _new_matrix()
    ds_series = _new_series_sets()
    ds_all_series: Dict[str, set] = {"kr": set(), "cn": set(), "en": set(), "all": set()}
    ds_ch_totals = {"kr": 0, "cn": 0, "en": 0, "total": 0}
    ds_series_items: Dict[str, Dict[str, dict]] = {ck: {} for ck in all_cat_keys}
    seen_ds_keys: set = set()
    skipped_invalid_zips = 0

    # 1. Count unique chapters indexed in samples.json
    idx = _load_index()
    samples_by_folder: Dict[str, dict] = {}
    for s in idx.get("samples", []):
        folder = str(s.get("folder") or "").strip()
        if not folder:
            continue
        existing = samples_by_folder.get(folder)
        if existing is None or (not existing.get("category") and s.get("category")):
            samples_by_folder[folder] = s

    for folder, s in samples_by_folder.items():
        meta = {}
        if captures_root and captures_root.exists():
            meta_p = captures_root / folder / "chapter_info.json"
            if meta_p.exists():
                try:
                    loaded = vault.read_json_locked(meta_p, {})
                    if isinstance(loaded, dict):
                        meta = loaded
                except Exception:
                    meta = {}
        series_slug, ch_tag = extract_series_and_chapter(folder, meta)
        raw_series = str(meta.get("series") or s.get("series") or meta.get("title") or folder).strip()
        s_key = normalize_auto_series_key(raw_series) or normalize_series_key(raw_series) or series_slug
        manual_cat, auto_cat = _resolve_sidecar_category(sidecar_entries, "", s_key)
        if manual_cat is not None:
            cat_raw = manual_cat
        else:
            cat_raw = (
                normalize_category(s.get("category"), strict=False)
                or normalize_category(meta.get("category"), strict=False)
                or series_cat_map.get(s_key, "")
                or (auto_cat or "")
            )
        ck = category_key_for_stats(cat_raw)
        lg = _lang_to_quota_key(s.get("script") or meta.get("lang") or "kr")
        dedupe_key = (s_key, lg, ch_tag)
        seen_ds_keys.add(dedupe_key)
        ds_matrix[ck]["chapters"][lg] += 1
        ds_matrix[ck]["chapters"]["total"] += 1
        ds_ch_totals[lg] += 1
        ds_ch_totals["total"] += 1
        ds_series[ck][lg].add(s_key)
        ds_series[ck]["all"].add(s_key)
        ds_all_series[lg].add(s_key)
        ds_all_series["all"].add(s_key)

        item_id = f"samples::{s_key}::{lg}"
        existing_item = ds_series_items[ck].get(item_id)
        if existing_item is None:
            ds_series_items[ck][item_id] = {
                "series": raw_series,
                "series_key": s_key,
                "dir_rel": "",
                "lang": lg,
                "chapters": 1,
                "from_v1": False,
                "source_type": "samples",
                "category": cat_raw,
            }
        else:
            existing_item["chapters"] += 1

    # 2. Recursively scan auto-collector ZIP archives (direct root wins over v1/)
    if auto_dataset_dir and auto_dataset_dir.exists():
        direct_zips: List[Path] = []
        v1_zips: List[Path] = []
        for zp in sorted(auto_dataset_dir.rglob("*.zip"), key=lambda p: p.relative_to(auto_dataset_dir).as_posix()):
            rel_posix = zp.relative_to(auto_dataset_dir).as_posix()
            if rel_posix.startswith("v1/"):
                v1_zips.append(zp)
            else:
                direct_zips.append(zp)

        for zf_path in (*direct_zips, *v1_zips):
            try:
                if zf_path.stat().st_size < MIN_VALID_ARCHIVE_BYTES:
                    skipped_invalid_zips += 1
                    continue
                meta = {}
                with zipfile.ZipFile(zf_path, "r") as zf:
                    if "chapter_info.json" in zf.namelist():
                        loaded = json.loads(zf.read("chapter_info.json").decode("utf-8"))
                        if isinstance(loaded, dict):
                            meta = loaded
            except (zipfile.BadZipFile, OSError):
                skipped_invalid_zips += 1
                continue
            except Exception:
                meta = {}

            dir_rel = zf_path.parent.relative_to(auto_dataset_dir).as_posix()
            from_v1 = dir_rel == "v1" or dir_rel.startswith("v1/")
            raw_series = str(meta.get("series") or zf_path.parent.name).strip()
            s_key = normalize_auto_series_key(raw_series) or normalize_auto_series_key(zf_path.parent.name)
            _, ch_tag = extract_series_and_chapter(zf_path.stem, meta)
            lg = _infer_archive_lang(zf_path.parent.name, meta)
            dedupe_key = (s_key, lg, ch_tag)
            if dedupe_key in seen_ds_keys:
                continue
            seen_ds_keys.add(dedupe_key)

            # Resolution priority: sidecar manual > chapter_info > library_series > sidecar auto > ""
            manual_cat, auto_cat = _resolve_sidecar_category(sidecar_entries, dir_rel, s_key)
            if manual_cat is not None:
                cat_raw = manual_cat
            else:
                cat_raw = (
                    normalize_category(meta.get("category"), strict=False)
                    or series_cat_map.get(s_key, "")
                    or (auto_cat or "")
                )

            ck = category_key_for_stats(cat_raw)
            ds_matrix[ck]["chapters"][lg] += 1
            ds_matrix[ck]["chapters"]["total"] += 1
            ds_ch_totals[lg] += 1
            ds_ch_totals["total"] += 1
            ds_series[ck][lg].add(s_key)
            ds_series[ck]["all"].add(s_key)
            ds_all_series[lg].add(s_key)
            ds_all_series["all"].add(s_key)

            item_id = dir_rel
            rel_posix = zf_path.relative_to(auto_dataset_dir).as_posix()
            d_entry = drive_entries.get(rel_posix)
            is_drive_synced = bool(isinstance(d_entry, dict) and str(d_entry.get("drive_file_id") or "").strip())
            existing_item = ds_series_items[ck].get(item_id)
            if existing_item is None:
                display_series = strip_series_lang_prefix(raw_series) or raw_series
                ds_series_items[ck][item_id] = {
                    "series": display_series,
                    "series_key": s_key,
                    "dir_rel": dir_rel,
                    "lang": lg,
                    "chapters": 1,
                    "from_v1": from_v1,
                    "source_type": "auto_v1" if from_v1 else "auto_direct",
                    "category": cat_raw,
                    "drive_synced": is_drive_synced,
                    "offloaded_chapters": 0,
                }
            else:
                existing_item["chapters"] += 1
                if is_drive_synced:
                    existing_item["drive_synced"] = True

    # 3. Include verified Drive-offloaded entries (direct wins over v1/; deduplicated against local!)
    if drive_entries:
        direct_drive: List[tuple] = []
        v1_drive: List[tuple] = []
        for raw_rel, entry in sorted(drive_entries.items(), key=lambda kv: kv[0]):
            if not isinstance(entry, dict):
                continue
            if not str(entry.get("drive_file_id") or "").strip():
                continue
            norm_rel = normalize_auto_rel_path(raw_rel)
            if not norm_rel:
                continue
            if bool(entry.get("is_v1")) or _is_under_v1(norm_rel):
                v1_drive.append((norm_rel, entry))
            else:
                direct_drive.append((norm_rel, entry))

        for norm_rel, entry in (*direct_drive, *v1_drive):
            rel_p = Path(norm_rel)
            dir_rel = rel_p.parent.as_posix()
            if dir_rel == ".":
                dir_rel = ""
            from_v1 = bool(entry.get("is_v1")) or _is_under_v1(dir_rel)
            raw_series = str(entry.get("series") or rel_p.parent.name).strip()
            s_key = (
                str(entry.get("series_key") or "").strip()
                or normalize_auto_series_key(raw_series)
                or normalize_auto_series_key(rel_p.parent.name)
            )
            ch_raw = str(entry.get("chapter") or rel_p.stem).strip()
            _, ch_tag = extract_series_and_chapter(ch_raw, {"chapter": ch_raw})
            lg = _infer_archive_lang(rel_p.parent.name, {"lang": entry.get("lang", "kr"), "url": entry.get("source_url", "")})
            dedupe_key = (s_key, lg, ch_tag)
            if dedupe_key in seen_ds_keys:
                continue
            seen_ds_keys.add(dedupe_key)

            manual_cat, auto_cat = _resolve_sidecar_category(sidecar_entries, dir_rel, s_key)
            if manual_cat is not None:
                cat_raw = manual_cat
            else:
                cat_raw = (
                    normalize_category(entry.get("category"), strict=False)
                    or series_cat_map.get(s_key, "")
                    or (auto_cat or "")
                )

            ck = category_key_for_stats(cat_raw)
            ds_matrix[ck]["chapters"][lg] += 1
            ds_matrix[ck]["chapters"]["total"] += 1
            ds_ch_totals[lg] += 1
            ds_ch_totals["total"] += 1
            ds_series[ck][lg].add(s_key)
            ds_series[ck]["all"].add(s_key)
            ds_all_series[lg].add(s_key)
            ds_all_series["all"].add(s_key)

            is_offloaded = str(entry.get("local_status") or "") == "offloaded_deleted"
            item_id = dir_rel
            existing_item = ds_series_items[ck].get(item_id)
            if existing_item is None:
                display_series = strip_series_lang_prefix(raw_series) or raw_series
                ds_series_items[ck][item_id] = {
                    "series": display_series,
                    "series_key": s_key,
                    "dir_rel": dir_rel,
                    "lang": lg,
                    "chapters": 1,
                    "from_v1": from_v1,
                    "source_type": "auto_v1" if from_v1 else "auto_direct",
                    "category": cat_raw,
                    "drive_synced": True,
                    "offloaded_chapters": 1 if is_offloaded else 0,
                }
            else:
                existing_item["chapters"] += 1
                existing_item["drive_synced"] = True
                if is_offloaded:
                    existing_item["offloaded_chapters"] = int(existing_item.get("offloaded_chapters") or 0) + 1

    for ck in all_cat_keys:
        lib_matrix[ck]["series"] = {
            "kr": len(lib_series[ck]["kr"]),
            "cn": len(lib_series[ck]["cn"]),
            "en": len(lib_series[ck]["en"]),
            "total": len(lib_series[ck]["all"]),
        }
        ds_matrix[ck]["series"] = {
            "kr": len(ds_series[ck]["kr"]),
            "cn": len(ds_series[ck]["cn"]),
            "en": len(ds_series[ck]["en"]),
            "total": len(ds_series[ck]["all"]),
        }

    total_target = max(1, targets["total"])
    lib_uncat = lib_matrix[UNCATEGORIZED_ID]["chapters"]["total"]
    lib_classified = max(0, lib_ch_totals["total"] - lib_uncat)
    ds_uncat = ds_matrix[UNCATEGORIZED_ID]["chapters"]["total"]
    ds_classified = max(0, ds_ch_totals["total"] - ds_uncat)

    lib_series_by_cat = {
        ck: sorted(items.values(), key=lambda x: (x["series"].lower(), x["lang"]))
        for ck, items in lib_series_items.items()
    }
    ds_series_by_cat = {
        ck: sorted(items.values(), key=lambda x: (x["series"].lower(), x["dir_rel"]))
        for ck, items in ds_series_items.items()
    }

    return {
        "ok": True,
        "categories": categories,
        "library_matrix": lib_matrix,
        "dataset_matrix": ds_matrix,
        "library_series_by_category": lib_series_by_cat,
        "dataset_series_by_category": ds_series_by_cat,
        "skipped_invalid_zips": skipped_invalid_zips,
        "totals": {
            "targets": targets,
            "library": {
                "chapters": lib_ch_totals,
                "series": {
                    "kr": len(lib_all_series["kr"]),
                    "cn": len(lib_all_series["cn"]),
                    "en": len(lib_all_series["en"]),
                    "total": len(lib_all_series["all"]),
                },
                "uncategorized_chapters": lib_uncat,
                "classified_chapters": lib_classified,
                "classified_pct": round((lib_classified / total_target) * 100, 1),
                "uncategorized_pct": round((lib_uncat / total_target) * 100, 1),
                "total_pct": round((lib_ch_totals["total"] / total_target) * 100, 1),
                "pct": round((lib_ch_totals["total"] / total_target) * 100, 1),
            },
            "dataset": {
                "chapters": ds_ch_totals,
                "series": {
                    "kr": len(ds_all_series["kr"]),
                    "cn": len(ds_all_series["cn"]),
                    "en": len(ds_all_series["en"]),
                    "total": len(ds_all_series["all"]),
                },
                "uncategorized_chapters": ds_uncat,
                "classified_chapters": ds_classified,
                "classified_pct": round((ds_classified / total_target) * 100, 1),
                "uncategorized_pct": round((ds_uncat / total_target) * 100, 1),
                "total_pct": round((ds_ch_totals["total"] / total_target) * 100, 1),
                "pct": round((ds_ch_totals["total"] / total_target) * 100, 1),
                "skipped_invalid_zips": skipped_invalid_zips,
            },
        },
    }


def _is_under_v1(rel_posix: str) -> bool:
    norm = (rel_posix or "").replace("\\", "/").strip("/")
    return norm == "v1" or norm.startswith("v1/")


def _update_zip_chapter_info_category(zip_path: Path, category: str, auto_dataset_dir: Path) -> bool:
    """Atomically update chapter_info.json['category'] inside a direct auto_dataset ZIP.

    STRICTLY refuses to touch any archive inside v1/.
    """
    try:
        rel_posix = zip_path.resolve().relative_to(auto_dataset_dir.resolve()).as_posix()
    except Exception:
        return False
    if _is_under_v1(rel_posix):
        raise ValueError(f"Refusing to modify read-only v1 archive: {rel_posix}")

    try:
        if not zip_path.is_file() or zip_path.stat().st_size < MIN_VALID_ARCHIVE_BYTES:
            return False
    except OSError:
        return False

    tmp_zip = zip_path.with_name(f"{zip_path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.zip.tmp")
    try:
        with zipfile.ZipFile(zip_path, "r") as zin:
            names = zin.namelist()
            if "chapter_info.json" in names:
                try:
                    meta = json.loads(zin.read("chapter_info.json").decode("utf-8"))
                    if not isinstance(meta, dict):
                        meta = {}
                except Exception:
                    meta = {}
            else:
                meta = {}
            meta["category"] = category

            with zipfile.ZipFile(tmp_zip, "w") as zout:
                for item in zin.infolist():
                    if item.filename == "chapter_info.json":
                        continue
                    data = zin.read(item.filename)
                    zout.writestr(item, data, compress_type=item.compress_type)
                zout.writestr(
                    "chapter_info.json",
                    json.dumps(meta, ensure_ascii=False, indent=2),
                    compress_type=zipfile.ZIP_DEFLATED,
                )

        for _attempt in range(6):
            try:
                os.replace(tmp_zip, zip_path)
                break
            except PermissionError:
                if _attempt == 5:
                    raise
                time.sleep(0.25)
        return True
    except (zipfile.BadZipFile, OSError):
        return False
    finally:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass


def update_auto_series_category(
    auto_dataset_dir: Path,
    captures_root: Path,
    dir_rels: List[str],
    series_keys: List[str],
    category: str,
    *,
    source: str = "manual",
) -> dict:
    """Assign a canonical category (or '' to clear) to auto_dataset series.

    - v1/ entries: written ONLY to DATASET_CATEGORIES_MAP_PATH (never touches v1/ ZIPs).
    - Direct auto_dataset/ entries: atomically updates chapter_info.json inside matching ZIPs.
    - Also syncs matching entries in samples.json and updates library_series.json if present.
    """
    norm_cat = normalize_category(category, strict=True)
    eff_source = "manual" if source == "manual" else "auto"

    clean_dir_rels: List[str] = []
    for raw in dir_rels or []:
        d = str(raw or "").replace("\\", "/").strip("/")
        if not d:
            continue
        if ".." in d.split("/"):
            raise ValueError(f"Invalid dir_rel: {raw!r}")
        if d not in clean_dir_rels:
            clean_dir_rels.append(d)

    target_series_keys = set()
    for raw in series_keys or []:
        sk = normalize_auto_series_key(str(raw or ""))
        if sk:
            target_series_keys.add(sk)

    if not clean_dir_rels and not target_series_keys:
        raise ValueError("At least one dir_rel or series_key is required")

    auto_resolved = auto_dataset_dir.resolve() if auto_dataset_dir else None
    matched_v1_dirs: set = set()
    matched_direct_dirs: set = set()

    for d_rel in clean_dir_rels:
        if _is_under_v1(d_rel):
            matched_v1_dirs.add(d_rel)
        else:
            matched_direct_dirs.add(d_rel)
        skey = normalize_auto_series_key(Path(d_rel).name)
        if skey:
            target_series_keys.add(skey)

    # Expand series_keys to matching directories under auto_dataset_dir
    if auto_dataset_dir and auto_dataset_dir.exists() and target_series_keys:
        for p in sorted(auto_dataset_dir.rglob("*.zip"), key=lambda x: x.relative_to(auto_dataset_dir).as_posix()):
            d_rel = p.parent.relative_to(auto_dataset_dir).as_posix()
            skey = normalize_auto_series_key(p.parent.name)
            if skey not in target_series_keys:
                continue
            if _is_under_v1(d_rel):
                matched_v1_dirs.add(d_rel)
            else:
                matched_direct_dirs.add(d_rel)

    updated_v1_series = 0
    for d_rel in sorted(matched_v1_dirs):
        skey = normalize_auto_series_key(Path(d_rel).name)
        if set_sidecar_series_category(d_rel, norm_cat, source=eff_source, series_key=skey):
            updated_v1_series += 1

    updated_direct_series = 0
    updated_zips = 0
    skipped_corrupt_zips: List[str] = []

    if auto_dataset_dir and auto_dataset_dir.exists() and auto_resolved is not None:
        for d_rel in sorted(matched_direct_dirs):
            target_dir = (auto_dataset_dir / d_rel).resolve()
            if auto_resolved not in target_dir.parents or not target_dir.is_dir():
                continue
            dir_had_update = False
            for zp in sorted(target_dir.glob("*.zip")):
                ok = _update_zip_chapter_info_category(zp, norm_cat, auto_dataset_dir)
                if ok:
                    updated_zips += 1
                    dir_had_update = True
                else:
                    skipped_corrupt_zips.append(zp.relative_to(auto_dataset_dir).as_posix())
            if dir_had_update:
                updated_direct_series += 1
                # Remove any stale sidecar override for this direct dir when manually updated
                if eff_source == "manual":
                    with _CATEGORIES_MAP_LOCK:
                        smap = load_dataset_categories_map()
                        entries = smap.get("entries", {})
                        if d_rel in entries:
                            del entries[d_rel]
                            save_dataset_categories_map(smap)

    # Sync matching direct entries in auto_dataset_drive_index.json (never touches v1/ ZIPs)
    if target_series_keys or matched_direct_dirs:
        didx_path = _resolve_drive_index_path(auto_dataset_dir=auto_dataset_dir)
        with _DRIVE_INDEX_LOCK:
            didx = load_auto_dataset_drive_index(index_path=didx_path, auto_dataset_dir=auto_dataset_dir)
            d_entries = didx.get("entries", {})
            d_changed = False
            for rel_k, rec in d_entries.items():
                if not isinstance(rec, dict):
                    continue
                if bool(rec.get("is_v1")) or _is_under_v1(rel_k):
                    continue
                rec_dir = Path(normalize_auto_rel_path(rel_k)).parent.as_posix()
                rec_skey = str(rec.get("series_key") or "").strip() or normalize_auto_series_key(rec.get("series", ""))
                if rec_dir in matched_direct_dirs or (rec_skey and rec_skey in target_series_keys):
                    if normalize_category(rec.get("category"), strict=False) != norm_cat:
                        rec["category"] = norm_cat
                        d_changed = True
            if d_changed:
                save_auto_dataset_drive_index(didx, index_path=didx_path, auto_dataset_dir=auto_dataset_dir)

    # Sync matching entries in samples.json
    updated_samples = 0
    if target_series_keys:
        with _INDEX_LOCK:
            if SAMPLES_INDEX.exists():
                idx = _load_index()
                changed_samples = False
                for s in idx.get("samples", []):
                    raw_s = str(s.get("series") or "").strip()
                    if not raw_s:
                        continue
                    if normalize_auto_series_key(raw_s) in target_series_keys:
                        if normalize_category(s.get("category"), strict=False) != norm_cat:
                            s["category"] = norm_cat
                            updated_samples += 1
                            changed_samples = True
                if changed_samples:
                    _atomic_write_json(SAMPLES_INDEX, idx)
                    rebuild_export_manifests(idx)

    # Update library_series.json ONLY if the series already exists there
    updated_library_series = 0
    if target_series_keys:
        from core.library_series import _library_series_lock, _read_registry_unlocked, normalize_series_key, set_series_category

        existing_names: List[str] = []
        with _library_series_lock:
            reg = _read_registry_unlocked()
            for k, entry in reg.items():
                if not isinstance(entry, dict):
                    continue
                ename = str(entry.get("name") or k).strip()
                if normalize_series_key(ename) in target_series_keys or normalize_auto_series_key(ename) in target_series_keys:
                    existing_names.append(ename)
        for ename in existing_names:
            set_series_category(ename, norm_cat)
            updated_library_series += 1

    progress = get_category_progress(captures_root, auto_dataset_dir)
    return {
        "ok": True,
        "category": norm_cat,
        "updated_v1_series": updated_v1_series,
        "updated_direct_series": updated_direct_series,
        "updated_zips": updated_zips,
        "updated_samples": updated_samples,
        "updated_library_series": updated_library_series,
        "skipped_corrupt_zips": skipped_corrupt_zips,
        "progress": progress,
    }


def build_dataset_zip_bytes(script: str = "all") -> bytes:
    """Packages `data/training_dataset/` (all or filtered by `korean`/`ch`/`en`) into a ZIP archive."""
    ensure_dataset_dirs()
    idx = _load_index()
    rebuild_export_manifests(idx)
    sc_filter = normalize_script_filter(script)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if sc_filter == "all":
            for file_path in sorted(DATASET_ROOT.rglob("*")):
                if file_path.is_file() and not file_path.name.endswith(".tmp"):
                    arcname = file_path.relative_to(DATASET_ROOT).as_posix()
                    zf.write(file_path, arcname=f"training_dataset/{arcname}")
        else:
            samples = [
                s for s in idx.get("samples", [])
                if normalize_script_filter(s.get("script", "korean")) == sc_filter
            ]
            rec_gt = REC_DIR / f"rec_gt_{sc_filter}.txt"
            if rec_gt.exists():
                zf.write(rec_gt, arcname="training_dataset/ocr_rec/rec_gt.txt")
            pairs_f = TR_DIR / f"pairs_{sc_filter}.jsonl"
            if pairs_f.exists():
                zf.write(pairs_f, arcname="training_dataset/translation/pairs.jsonl")
            for s in samples:
                crop_rel = s.get("crop_rel", "")
                crop_p = REC_DIR / crop_rel
                if crop_rel and crop_p.is_file():
                    zf.write(crop_p, arcname=f"training_dataset/ocr_rec/{crop_rel}")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Google Drive Auto-Dataset Index & Safe Offload Engine
# ---------------------------------------------------------------------------

def normalize_auto_rel_path(rel_path: str) -> str:
    """Normalize an auto_dataset archive relative path to forward slashes without leading/trailing '/'."""
    return (rel_path or "").replace("\\", "/").strip("/")


def _resolve_drive_index_path(
    auto_dataset_dir: Optional[Path] = None,
    index_path: Optional[Path] = None,
) -> Path:
    if index_path is not None:
        return index_path
    if AUTO_DATASET_DRIVE_INDEX_PATH != _DEFAULT_DRIVE_INDEX_PATH:
        return AUTO_DATASET_DRIVE_INDEX_PATH
    if auto_dataset_dir is not None:
        try:
            if auto_dataset_dir.resolve() != _DEFAULT_AUTO_DATASET_DIR.resolve():
                return auto_dataset_dir.parent / "auto_dataset_drive_index.json"
        except Exception:
            pass
    return AUTO_DATASET_DRIVE_INDEX_PATH


def load_auto_dataset_drive_index(
    index_path: Optional[Path] = None,
    auto_dataset_dir: Optional[Path] = None,
) -> dict:
    """Load `data/auto_dataset_drive_index.json` under lock."""
    target = _resolve_drive_index_path(auto_dataset_dir=auto_dataset_dir, index_path=index_path)
    with _DRIVE_INDEX_LOCK:
        if not target.exists():
            return {"version": 1, "entries": {}}
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                entries = data.get("entries")
                if not isinstance(entries, dict):
                    entries = {}
                return {"version": int(data.get("version") or 1), "entries": dict(entries)}
        except Exception:
            pass
        return {"version": 1, "entries": {}}


def save_auto_dataset_drive_index(
    data: dict,
    index_path: Optional[Path] = None,
    auto_dataset_dir: Optional[Path] = None,
) -> None:
    """Atomically write `data/auto_dataset_drive_index.json` under lock."""
    target = _resolve_drive_index_path(auto_dataset_dir=auto_dataset_dir, index_path=index_path)
    payload = {
        "version": int(data.get("version") or 1),
        "entries": data.get("entries") if isinstance(data.get("entries"), dict) else {},
    }
    with _DRIVE_INDEX_LOCK:
        _atomic_write_json(target, payload)


def upsert_auto_dataset_drive_entry(
    rel_path: str,
    entry: dict,
    *,
    index_path: Optional[Path] = None,
    auto_dataset_dir: Optional[Path] = None,
) -> dict:
    """Atomically insert or update a single archive entry in the Drive index."""
    norm_rel = normalize_auto_rel_path(rel_path)
    if not norm_rel:
        raise ValueError("rel_path must not be empty")
    target = _resolve_drive_index_path(auto_dataset_dir=auto_dataset_dir, index_path=index_path)
    with _DRIVE_INDEX_LOCK:
        data = load_auto_dataset_drive_index(index_path=target, auto_dataset_dir=auto_dataset_dir)
        entries = data.setdefault("entries", {})
        merged = dict(entries.get(norm_rel) or {})
        merged.update(entry)
        entries[norm_rel] = merged
        save_auto_dataset_drive_index(data, index_path=target, auto_dataset_dir=auto_dataset_dir)
        return merged


def auto_dataset_chapter_exists(
    auto_dataset_dir: Path,
    series_slug: str,
    ch_tag: str,
    *,
    fallback_category: str = "",
    index_path: Optional[Path] = None,
) -> Optional[dict]:
    """Check if an auto_dataset chapter already exists locally OR in the verified Drive index."""
    filename = f"{ch_tag}.zip"
    zip_out = auto_dataset_dir / series_slug / filename
    if zip_out.is_file():
        try:
            sz = zip_out.stat().st_size
        except OSError:
            sz = 0
        if sz > 0:
            meta: dict = {}
            try:
                with zipfile.ZipFile(zip_out, "r") as zf:
                    if "chapter_info.json" in zf.namelist():
                        loaded = json.loads(zf.read("chapter_info.json").decode("utf-8"))
                        if isinstance(loaded, dict):
                            meta = loaded
            except Exception:
                pass
            return {
                "ok": True,
                "skipped": True,
                "source": "local",
                "series": series_slug,
                "filename": filename,
                "category": meta.get("category", fallback_category),
                "total_pages": int(meta.get("total_pages", 0) or 0),
                "total_bubbles": int(meta.get("total_bubbles", 0) or 0),
                "zip_bytes": sz,
                "download_url": f"/api/auto-collector/download/{series_slug}/{filename}",
            }

    drive_entries = load_auto_dataset_drive_index(
        index_path=index_path, auto_dataset_dir=auto_dataset_dir
    ).get("entries", {})
    if not drive_entries:
        return None

    exact_key = normalize_auto_rel_path(f"{series_slug}/{filename}")
    target_skey = normalize_auto_series_key(series_slug)
    matched: Optional[dict] = None
    cand = drive_entries.get(exact_key)
    if isinstance(cand, dict) and str(cand.get("drive_file_id") or "").strip():
        matched = cand
    else:
        for rel_k, entry in drive_entries.items():
            if not isinstance(entry, dict):
                continue
            if not str(entry.get("drive_file_id") or "").strip():
                continue
            if bool(entry.get("is_v1")) or _is_under_v1(rel_k):
                continue
            e_skey = str(entry.get("series_key") or "").strip() or normalize_auto_series_key(entry.get("series", ""))
            e_ch = str(entry.get("chapter") or "").strip()
            if e_skey == target_skey and e_ch == ch_tag:
                matched = entry
                break

    if matched is None:
        return None

    return {
        "ok": True,
        "skipped": True,
        "source": "drive",
        "drive_status": "synced",
        "drive_file_id": str(matched.get("drive_file_id") or ""),
        "local_status": str(matched.get("local_status") or "offloaded_deleted"),
        "series": series_slug,
        "filename": filename,
        "category": matched.get("category", fallback_category),
        "total_pages": int(matched.get("total_pages", 0) or 0),
        "total_bubbles": int(matched.get("bubble_count", 0) or 0),
        "zip_bytes": int(matched.get("size_bytes", 0) or 0),
        "download_url": f"/api/auto-collector/download/{series_slug}/{filename}",
    }


def _extract_auto_zip_metadata(zip_path: Path, auto_dataset_dir: Path) -> dict:
    """Read-only inspection of an auto_dataset ZIP archive (never mutates bytes)."""
    rel_posix = normalize_auto_rel_path(zip_path.relative_to(auto_dataset_dir).as_posix())
    dir_rel = zip_path.parent.relative_to(auto_dataset_dir).as_posix()
    if dir_rel == ".":
        dir_rel = ""
    is_v1 = _is_under_v1(rel_posix)
    size_bytes = zip_path.stat().st_size

    meta: dict = {}
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            if "chapter_info.json" in zf.namelist():
                loaded = json.loads(zf.read("chapter_info.json").decode("utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
    except Exception:
        meta = {}

    raw_series = str(meta.get("series") or zip_path.parent.name).strip()
    series_key = normalize_auto_series_key(raw_series) or normalize_auto_series_key(zip_path.parent.name)
    _, ch_tag = extract_series_and_chapter(zip_path.stem, meta)
    lang = _infer_archive_lang(zip_path.parent.name, meta)
    category = normalize_category(meta.get("category"), strict=False)

    return {
        "rel_path": rel_posix,
        "dir_rel": dir_rel,
        "filename": zip_path.name,
        "series": raw_series,
        "series_key": series_key,
        "chapter": ch_tag,
        "title": str(meta.get("title") or zip_path.stem),
        "lang": lang,
        "category": category,
        "total_pages": int(meta.get("total_pages", 0) or 0),
        "bubble_count": int(meta.get("total_bubbles", 0) or 0),
        "source_url": str(meta.get("url") or ""),
        "is_v1": is_v1,
        "size_bytes": size_bytes,
    }


def _prune_empty_auto_parent_dirs(folder: Path, auto_dataset_dir: Path) -> None:
    """Remove empty series folders strictly inside auto_dataset_dir (never removes root or v1/)."""
    try:
        root_resolved = auto_dataset_dir.resolve()
        v1_resolved = (auto_dataset_dir / "v1").resolve()
        curr = folder.resolve()
        while curr != root_resolved and curr != v1_resolved and root_resolved in curr.parents:
            if curr.exists() and curr.is_dir():
                try:
                    if not any(curr.iterdir()):
                        curr.rmdir()
                    else:
                        break
                except OSError:
                    break
            curr = curr.parent
    except Exception:
        pass


def _extract_local_zip_jsons(zip_path: Path, dest_dir: Path) -> List[str]:
    """Extract only *.json members from a local ZIP into dest_dir (preserving relative paths)."""
    extracted: List[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        json_names = [
            info.filename
            for info in zf.infolist()
            if not info.is_dir() and info.filename.lower().endswith(".json")
        ]
        if not json_names:
            return extracted
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in json_names:
            rel_name = name.replace("\\", "/").lstrip("/")
            parts = [p for p in rel_name.split("/") if p and p != "."]
            if not parts or any(p == ".." for p in parts):
                continue
            out_path = dest_dir.joinpath(*parts)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            data = zf.read(name)
            tmp = out_path.with_suffix(out_path.suffix + f".{os.getpid()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, out_path)
            extracted.append(rel_name)
    return extracted


def offload_single_archive_to_drive(
    zip_path: Path,
    auto_dataset_dir: Path,
    *,
    delete_local: bool = True,
    delete_local_v1: bool = False,
    keep_json_local: bool = True,
    index_path: Optional[Path] = None,
    uploader=None,
) -> dict:
    """Upload a single auto_dataset ZIP to Drive, verify it, update index, and optionally remove local file.

    Strictly refuses to delete local file unless upload succeeded AND remote size matches local size.
    v1/ archives require explicit `delete_local_v1=True` to be deleted locally.
    """
    if not zip_path.is_file():
        return {
            "ok": False,
            "drive_status": "error",
            "error": f"Archive missing: {zip_path}",
            "reclaimed_bytes": 0,
            "local_status": "missing",
        }
    local_size = zip_path.stat().st_size
    if local_size <= 0:
        return {
            "ok": False,
            "drive_status": "error",
            "error": f"Archive empty (0 bytes): {zip_path}",
            "reclaimed_bytes": 0,
            "local_status": "full",
        }

    meta = _extract_auto_zip_metadata(zip_path, auto_dataset_dir)
    rel_path = meta["rel_path"]
    is_v1 = bool(meta["is_v1"])

    if uploader is None:
        import gdrive_sync

        uploader = gdrive_sync.upload_auto_dataset_archive

    existing_entries = load_auto_dataset_drive_index(
        index_path=index_path, auto_dataset_dir=auto_dataset_dir
    ).get("entries", {})
    existing_fid = ""
    if isinstance(existing_entries.get(rel_path), dict):
        existing_fid = str(existing_entries[rel_path].get("drive_file_id") or "").strip()

    try:
        up_res = uploader(zip_path, rel_path, existing_file_id=existing_fid or None)
    except Exception as exc:
        _LOGGER.warning("Drive offload failed for %s: %s", rel_path, exc)
        return {
            "ok": False,
            "drive_status": "error",
            "error": str(exc),
            "rel_path": rel_path,
            "reclaimed_bytes": 0,
            "local_status": "full",
        }

    file_id = str((up_res or {}).get("file_id") or "").strip()
    verified = bool((up_res or {}).get("verified"))
    remote_size = int((up_res or {}).get("size_bytes") or 0)
    if not file_id or not verified or remote_size != local_size:
        msg = (
            f"Drive verification failed for {rel_path}: "
            f"file_id={file_id!r}, verified={verified}, local={local_size}, remote={remote_size}"
        )
        _LOGGER.warning("%s", msg)
        return {
            "ok": False,
            "drive_status": "error",
            "error": msg,
            "rel_path": rel_path,
            "reclaimed_bytes": 0,
            "local_status": "full",
        }

    entry = {
        "series": meta["series"],
        "series_key": meta["series_key"],
        "chapter": meta["chapter"],
        "title": meta["title"],
        "lang": meta["lang"],
        "category": meta["category"],
        "total_pages": meta["total_pages"],
        "bubble_count": meta["bubble_count"],
        "source_url": meta["source_url"],
        "is_v1": is_v1,
        "drive_file_id": file_id,
        "drive_folder_path": str(up_res.get("drive_folder_path") or "ScanFlow_AutoDataset"),
        "size_bytes": local_size,
        "md5": str(up_res.get("md5") or ""),
        "sha256": str(up_res.get("sha256") or ""),
        "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "local_status": "full",
    }
    # Crash-safe: persist verified Drive entry BEFORE deleting local file
    upsert_auto_dataset_drive_entry(
        rel_path, entry, index_path=index_path, auto_dataset_dir=auto_dataset_dir
    )

    should_delete = delete_local_v1 if is_v1 else delete_local
    reclaimed_bytes = 0
    local_status = "full"
    extracted_jsons: List[str] = []
    if should_delete:
        try:
            if keep_json_local:
                extracted_jsons = _extract_local_zip_jsons(zip_path, zip_path.with_suffix(""))
            zip_path.unlink()
            reclaimed_bytes = local_size
            local_status = "offloaded_deleted"
            _prune_empty_auto_parent_dirs(zip_path.parent, auto_dataset_dir)
            upsert_auto_dataset_drive_entry(
                rel_path,
                {"local_status": "offloaded_deleted"},
                index_path=index_path,
                auto_dataset_dir=auto_dataset_dir,
            )
            _LOGGER.info(
                "Drive offload reclaimed %d bytes for %s (file_id=%s, kept_jsons=%d)",
                reclaimed_bytes,
                rel_path,
                file_id,
                len(extracted_jsons),
            )
        except Exception as exc:
            _LOGGER.warning("Verified on Drive but failed to extract JSON / delete local %s: %s", rel_path, exc)

    return {
        "ok": True,
        "drive_status": "synced",
        "rel_path": rel_path,
        "drive_file_id": file_id,
        "drive_folder_path": entry["drive_folder_path"],
        "size_bytes": local_size,
        "reclaimed_bytes": reclaimed_bytes,
        "local_status": local_status,
        "is_v1": is_v1,
        "kept_jsons": extracted_jsons,
    }


def get_auto_dataset_drive_status(
    auto_dataset_dir: Path,
    *,
    index_path: Optional[Path] = None,
) -> dict:
    """Return local vs Drive-synced/offloaded counts and byte totals for auto_dataset."""
    import gdrive_sync

    drive_entries = load_auto_dataset_drive_index(
        index_path=index_path, auto_dataset_dir=auto_dataset_dir
    ).get("entries", {})

    local_total_count = 0
    local_direct_count = 0
    local_v1_count = 0
    local_total_bytes = 0
    local_direct_bytes = 0
    local_v1_bytes = 0
    pending_upload_count = 0
    pending_upload_bytes = 0
    reclaimable_direct_bytes = 0
    reclaimable_v1_bytes = 0

    if auto_dataset_dir and auto_dataset_dir.exists():
        for zp in sorted(auto_dataset_dir.rglob("*.zip")):
            try:
                sz = zp.stat().st_size
            except OSError:
                continue
            if sz <= 0:
                continue
            rel_posix = normalize_auto_rel_path(zp.relative_to(auto_dataset_dir).as_posix())
            is_v1 = _is_under_v1(rel_posix)
            local_total_count += 1
            local_total_bytes += sz
            if is_v1:
                local_v1_count += 1
                local_v1_bytes += sz
                reclaimable_v1_bytes += sz
            else:
                local_direct_count += 1
                local_direct_bytes += sz
                reclaimable_direct_bytes += sz

            d_entry = drive_entries.get(rel_posix)
            already_verified = bool(
                isinstance(d_entry, dict)
                and str(d_entry.get("drive_file_id") or "").strip()
                and int(d_entry.get("size_bytes") or 0) == sz
            )
            if not already_verified:
                pending_upload_count += 1
                pending_upload_bytes += sz

    drive_synced_count = sum(
        1 for e in drive_entries.values()
        if isinstance(e, dict) and str(e.get("drive_file_id") or "").strip()
    )
    offloaded_deleted_count = sum(
        1 for e in drive_entries.values()
        if isinstance(e, dict)
        and str(e.get("drive_file_id") or "").strip()
        and str(e.get("local_status") or "") == "offloaded_deleted"
    )

    return {
        "ok": True,
        "drive_authorized": gdrive_sync.is_authorized(),
        "local_total_count": local_total_count,
        "local_direct_count": local_direct_count,
        "local_v1_count": local_v1_count,
        "local_total_bytes": local_total_bytes,
        "local_direct_bytes": local_direct_bytes,
        "local_v1_bytes": local_v1_bytes,
        "drive_synced_count": drive_synced_count,
        "offloaded_deleted_count": offloaded_deleted_count,
        "pending_upload_count": pending_upload_count,
        "pending_upload_bytes": pending_upload_bytes,
        "reclaimable_direct_bytes": reclaimable_direct_bytes,
        "reclaimable_v1_bytes": reclaimable_v1_bytes,
        "reclaimable_total_bytes": reclaimable_direct_bytes + reclaimable_v1_bytes,
    }


def offload_auto_dataset_batch(
    auto_dataset_dir: Path,
    *,
    dry_run: bool = True,
    include_v1: bool = True,
    delete_local: bool = False,
    delete_local_v1: bool = False,
    limit: Optional[int] = None,
    index_path: Optional[Path] = None,
    uploader=None,
    progress_cb: Optional[Callable[[dict], None]] = None,
) -> dict:
    """Dry-run preview or resumable batch offload of local auto_dataset ZIPs to Google Drive."""
    drive_entries = load_auto_dataset_drive_index(
        index_path=index_path, auto_dataset_dir=auto_dataset_dir
    ).get("entries", {})

    direct_zips: List[tuple] = []
    v1_zips: List[tuple] = []
    if auto_dataset_dir and auto_dataset_dir.exists():
        for zp in sorted(auto_dataset_dir.rglob("*.zip"), key=lambda p: p.relative_to(auto_dataset_dir).as_posix()):
            try:
                sz = zp.stat().st_size
            except OSError:
                continue
            if sz <= 0:
                continue
            rel_posix = normalize_auto_rel_path(zp.relative_to(auto_dataset_dir).as_posix())
            if _is_under_v1(rel_posix):
                if include_v1:
                    v1_zips.append((rel_posix, zp, sz, True))
            else:
                direct_zips.append((rel_posix, zp, sz, False))

    all_items = [*direct_zips, *v1_zips]
    if limit is not None and limit >= 0:
        all_items = all_items[:limit]

    already_synced_count = 0
    to_upload_count = 0
    to_upload_bytes = 0
    reclaimable_direct_bytes = 0
    reclaimable_v1_bytes = 0

    for rel_posix, _zp, sz, is_v1 in all_items:
        d_entry = drive_entries.get(rel_posix)
        is_verified = bool(
            isinstance(d_entry, dict)
            and str(d_entry.get("drive_file_id") or "").strip()
            and int(d_entry.get("size_bytes") or 0) == sz
        )
        if is_verified:
            already_synced_count += 1
        else:
            to_upload_count += 1
            to_upload_bytes += sz
        if is_v1:
            reclaimable_v1_bytes += sz
        else:
            reclaimable_direct_bytes += sz

    reclaimable_bytes = (
        (reclaimable_direct_bytes if delete_local else 0)
        + (reclaimable_v1_bytes if delete_local_v1 else 0)
    )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "include_v1": include_v1,
            "delete_local": delete_local,
            "delete_local_v1": delete_local_v1,
            "total_zips": len(all_items),
            "direct_count": sum(1 for x in all_items if not x[3]),
            "v1_count": sum(1 for x in all_items if x[3]),
            "already_synced_count": already_synced_count,
            "to_upload_count": to_upload_count,
            "to_upload_bytes": to_upload_bytes,
            "reclaimable_direct_bytes": reclaimable_direct_bytes,
            "reclaimable_v1_bytes": reclaimable_v1_bytes,
            "reclaimable_bytes": reclaimable_bytes,
            "uploaded_count": 0,
            "deleted_local_count": 0,
            "reclaimed_bytes": 0,
            "errors": [],
        }

    uploaded_count = 0
    skipped_already_synced = 0
    deleted_local_count = 0
    reclaimed_bytes_actual = 0
    errors: List[dict] = []

    for idx, (rel_posix, zp, sz, is_v1) in enumerate(all_items, 1):
        d_entry = drive_entries.get(rel_posix)
        is_verified = bool(
            isinstance(d_entry, dict)
            and str(d_entry.get("drive_file_id") or "").strip()
            and int(d_entry.get("size_bytes") or 0) == sz
        )
        if is_verified:
            skipped_already_synced += 1
            should_delete = delete_local_v1 if is_v1 else delete_local
            if should_delete and zp.is_file():
                try:
                    _extract_local_zip_jsons(zp, zp.with_suffix(""))
                    zp.unlink()
                    deleted_local_count += 1
                    reclaimed_bytes_actual += sz
                    _prune_empty_auto_parent_dirs(zp.parent, auto_dataset_dir)
                    upsert_auto_dataset_drive_entry(
                        rel_posix,
                        {"local_status": "offloaded_deleted"},
                        index_path=index_path,
                        auto_dataset_dir=auto_dataset_dir,
                    )
                except Exception as exc:
                    errors.append({"rel_path": rel_posix, "error": str(exc)})
            if progress_cb:
                progress_cb({"index": idx, "total": len(all_items), "rel_path": rel_posix, "status": "already_synced"})
            continue

        res = offload_single_archive_to_drive(
            zp,
            auto_dataset_dir,
            delete_local=delete_local,
            delete_local_v1=delete_local_v1,
            index_path=index_path,
            uploader=uploader,
        )
        if res.get("ok"):
            uploaded_count += 1
            rec = int(res.get("reclaimed_bytes") or 0)
            if rec > 0:
                deleted_local_count += 1
                reclaimed_bytes_actual += rec
            if progress_cb:
                progress_cb({"index": idx, "total": len(all_items), "rel_path": rel_posix, "status": "uploaded", "reclaimed_bytes": rec})
        else:
            errors.append({"rel_path": rel_posix, "error": str(res.get("error") or "Upload failed")})
            if progress_cb:
                progress_cb({"index": idx, "total": len(all_items), "rel_path": rel_posix, "status": "error", "error": res.get("error")})

    return {
        "ok": len(errors) == 0,
        "dry_run": False,
        "include_v1": include_v1,
        "delete_local": delete_local,
        "delete_local_v1": delete_local_v1,
        "total_zips": len(all_items),
        "direct_count": sum(1 for x in all_items if not x[3]),
        "v1_count": sum(1 for x in all_items if x[3]),
        "already_synced_count": skipped_already_synced,
        "to_upload_count": to_upload_count,
        "to_upload_bytes": to_upload_bytes,
        "reclaimable_direct_bytes": reclaimable_direct_bytes,
        "reclaimable_v1_bytes": reclaimable_v1_bytes,
        "reclaimable_bytes": reclaimable_bytes,
        "uploaded_count": uploaded_count,
        "skipped_already_synced": skipped_already_synced,
        "deleted_local_count": deleted_local_count,
        "reclaimed_bytes": reclaimed_bytes_actual,
        "errors": errors,
    }
