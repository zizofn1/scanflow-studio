"""Build data/training_data_2/ with every manhwa (including v1 & Drive-offloaded) in its own folder.

Output layout:
  data/training_data_2/
    <series_folder>/
      ch01.json          # Cleaned translation-ready list: [{id, page, lang, text, ar: ""}]
      ch05.json
      ...
      _info.json         # Series metadata (source, lang, category, chapters, bubble counts)
    _manifest.json       # Global summary & index across all series
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import dataset_manager as dm
import gdrive_sync

# Cleaning rules mirrored from data/training_data/corpus_cleaner.py
URL_RE = re.compile(r"(?:https?://|www\.|[\w.-]+\.(?:com|net|cn|kr)\b)", re.I)
SYMBOL_NUMBER_RE = re.compile(r"^[\W\d_]+$", re.UNICODE)
SITE_RE = re.compile(
    r"\b(?:line\s*)?web\s*toon\b|webtoons\.com|comic\.naver\.com|\bnaver\b|"
    r"네이버\s*웹툰|咚漫|dongmanmanhua|ac\.qq\.com|toonily",
    re.I,
)
HEADER_RE = re.compile(
    r"^(?:ep(?:isode)?\.?\s*\d*|chapter\s*\d*|ch\.?\s*\d*|제\s*\d+\s*화|第\s*\d+\s*[话話]|"
    r"creator|subscribe(?:d)?|rate|publish|terbitkan|buat\s+serial|about|beta|"
    r"genre\b.*|action|fantasy|romance|drama|thriller|martial\s+arts|"
    r"\d{1,2}\.\d{1,2}|(?:views?|likes?)\s*[:\d,]*|"
    r"\d+\s*(?:則貼文|位粉絲|追蹤中))$",
    re.I,
)
FOOTER_RE = re.compile(
    r"^(?:next(?:\s+episode)?|previous(?:\s+episode)?|prev|like|share|comment|top comments|"
    r"download the app|download on the app store|get it on google play|read on webtoon|"
    r"관심웹툰|별점주기|다음화|이전화|下一话|上一话|点赞|关注|评论|"
    r"translated by\b.*|scanlated by\b.*|discord\b.*|patreon\b.*)$",
    re.I,
)
STAFF_CREDIT_RE = re.compile(
    r"^(?:planning\s*/\s*production|production|original\s+story|adaptation|staff\s+team|"
    r"producer)\b.*|^©\s*[\w.-]+",
    re.I,
)
UI_BOILERPLATE_RE = re.compile(
    r"web\s*toon|webtoons\.com|line\s*web|app\s*store|google\s*play|canvas|acerca\s+de|"
    r"buat\s+serial|terbitkan|genre\s*\d*|download|(?:^|\b)about(?:\b|$)|"
    r"(?:^|\b)beta(?:\b|$)|(?:^|\b)sale(?:\b|$)|get\s+it\s+on|"
    r"info\s+info|(?:^|\b)subscribe(?:d)?(?:\b|$)|(?:^|\b)creator(?:\b|$)",
    re.I,
)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def infer_lang(series_folder: str, info: dict[str, Any], pages: list[dict[str, Any]]) -> str:
    url = str(info.get("url") or "").lower()
    raw_lang = str(info.get("lang") or "").strip().lower()
    sf = series_folder.lower()

    if "comic.naver.com" in url or sf.startswith("kr_") or sf.endswith("_kr") or raw_lang in ("kr", "ko", "korean"):
        return "kr"
    if "/zh-hant/" in url or "/zh-hans/" in url or "mihumh.com" in url or sf.startswith(("cn_", "zh_")) or sf.endswith(("_zh", "_cn")):
        return "zh"
    if "/en/" in url or sf.startswith("en_") or sf.endswith("_en") or raw_lang in ("en", "eng", "english"):
        return "en"

    # Fallback: script vote from extracted text
    hangul = cjk = latin = 0
    for p in pages:
        for b in p.get("bubbles", []):
            for ch in str(b.get("text") or ""):
                if "\uac00" <= ch <= "\ud7a3":
                    hangul += 1
                elif "\u4e00" <= ch <= "\u9fff":
                    cjk += 1
                elif "a" <= ch.lower() <= "z":
                    latin += 1
    if hangul >= cjk and hangul >= latin and hangul > 0:
        return "kr"
    if cjk >= hangul and cjk >= latin and cjk > 0:
        return "zh"
    if latin > 0:
        return "en"
    return "zh" if raw_lang in ("ch", "zh", "cn") else (raw_lang or "unknown")


def _is_garbage(text: str, bubble: dict[str, Any]) -> str | None:
    text = text.strip()
    if not text:
        return "empty"
    score = bubble.get("avg_score", bubble.get("confidence", bubble.get("score")))
    try:
        if score is not None and float(score) < 0.72:
            return "low_confidence"
    except (TypeError, ValueError):
        pass
    if URL_RE.search(text):
        return "watermark_url"
    if SITE_RE.search(text):
        return "site_watermark"
    if SYMBOL_NUMBER_RE.fullmatch(text):
        return "symbols_or_numbers"
    return None


def _is_title(text: str, series: str) -> bool:
    clean = re.sub(r"[^a-z0-9\u4e00-\u9fff\uac00-\ud7af]", "", text.casefold())
    title = re.sub(r"[^a-z0-9\u4e00-\u9fff\uac00-\ud7af]", "", series.casefold())
    return len(clean) >= 3 and (clean == title or (title and (clean in title or title in clean)))


def pages_to_flat_bubbles(pages: list[dict[str, Any]], lang: str) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for p_idx, page in enumerate(pages, 1):
        img_name = str(page.get("image") or "")
        m = re.search(r"(\d+)(?=\.\w+$)", img_name)
        page_num = int(m.group(1)) if m else p_idx
        b_idx = 0
        for b in page.get("bubbles", []):
            if not isinstance(b, dict):
                continue
            b_idx += 1
            txt = str(b.get("text") or "").strip()
            flat.append({
                "id": f"p{page_num:03d}_b{b_idx:02d}",
                "page": page_num,
                "lang": lang,
                "text": txt,
                "ar": "",
                "_score": b.get("avg_score", b.get("confidence", b.get("score"))),
            })
    return flat


def clean_flat_bubbles(flat: list[dict[str, Any]], series: str) -> tuple[list[dict[str, Any]], Counter[str], bool]:
    ui_count = sum(1 for b in flat if UI_BOILERPLATE_RE.search(b["text"]))
    if flat and (ui_count / len(flat)) > 0.40:
        return [], Counter({"ui_corrupted_chapter": len(flat)}), True

    kept: list[dict[str, Any]] = []
    removed_counts: Counter[str] = Counter()
    total = len(flat)
    for i, b in enumerate(flat):
        text = b["text"].strip()
        reason = _is_garbage(text, {"avg_score": b.get("_score")})
        if reason:
            removed_counts[reason] += 1
            continue
        norm = re.sub(r"\s+", " ", text).strip()
        if i < min(6, total) and (
            SITE_RE.search(norm) or HEADER_RE.fullmatch(norm) or (i <= 2 and _is_title(norm, series))
        ):
            removed_counts["header"] += 1
            continue
        if i >= max(0, total - 10) and (FOOTER_RE.fullmatch(norm) or STAFF_CREDIT_RE.search(norm)):
            removed_counts["footer"] += 1
            continue
        kept.append({
            "id": b["id"],
            "page": b["page"],
            "lang": b["lang"],
            "text": text,
            "ar": "",
        })
    return kept, removed_counts, False


def read_chapter_payload(
    auto_dir: Path,
    rel_key: str,
    local_json_dir: Path | None,
    local_zip: Path | None,
    drive_entry: dict[str, Any] | None,
    drive_authorized: bool,
    index_path: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    """Return (chapter_info, pages, origin)."""
    # 1. Local extracted JSON directory
    if local_json_dir and (local_json_dir / "ocr_bubbles.json").is_file():
        pages = json.loads((local_json_dir / "ocr_bubbles.json").read_text(encoding="utf-8-sig"))
        ci_path = local_json_dir / "chapter_info.json"
        info = json.loads(ci_path.read_text(encoding="utf-8-sig")) if ci_path.is_file() else {}
        return info, pages if isinstance(pages, list) else [], "local_json"

    # 2. Local ZIP (guard against concurrent offload deletion)
    if local_zip and local_zip.is_file():
        try:
            with zipfile.ZipFile(local_zip, "r") as zf:
                names = set(zf.namelist())
                info = json.loads(zf.read("chapter_info.json").decode("utf-8")) if "chapter_info.json" in names else {}
                pages = json.loads(zf.read("ocr_bubbles.json").decode("utf-8")) if "ocr_bubbles.json" in names else []
                return info, pages if isinstance(pages, list) else [], "local_zip"
        except FileNotFoundError:
            pass

    # 3. Restore JSONs from Drive via HTTP Range (only *.json, no images)
    if drive_authorized:
        ent = drive_entry
        if not ent:
            refreshed = dm.load_auto_dataset_drive_index(index_path=index_path, auto_dataset_dir=auto_dir).get("entries", {})
            ent = refreshed.get(rel_key)
        if isinstance(ent, dict) and str(ent.get("drive_file_id") or "").strip():
            fid = str(ent["drive_file_id"]).strip()
            fsize = int(ent.get("size_bytes") or 0)
            dest_dir = (auto_dir / rel_key).with_suffix("")
            gdrive_sync.extract_json_files_from_drive_zip(
                fid,
                dest_dir,
                file_size=fsize if fsize > 0 else None,
                overwrite=False,
            )
            if (dest_dir / "ocr_bubbles.json").is_file():
                pages = json.loads((dest_dir / "ocr_bubbles.json").read_text(encoding="utf-8-sig"))
                ci_path = dest_dir / "chapter_info.json"
                info = json.loads(ci_path.read_text(encoding="utf-8-sig")) if ci_path.is_file() else {}
                return info, pages if isinstance(pages, list) else [], "drive_range_json"

    raise FileNotFoundError(f"Could not locate JSON or ZIP for {rel_key}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auto-dir", type=Path, default=ROOT / "data" / "auto_dataset")
    parser.add_argument("--index-path", type=Path, default=ROOT / "data" / "auto_dataset_drive_index.json")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "data" / "training_data_2")
    args = parser.parse_args()

    auto_dir: Path = args.auto_dir
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    drive_authorized = gdrive_sync.is_authorized()
    drive_entries = dm.load_auto_dataset_drive_index(
        index_path=args.index_path, auto_dataset_dir=auto_dir
    ).get("entries", {})

    # Discover all chapters: key = (is_v1, series_folder, ch_stem)
    # Record: {rel_key, local_json_dir, local_zip, drive_entry}
    chapters: dict[tuple[bool, str, str], dict[str, Any]] = {}

    def _register(is_v1: bool, series_folder: str, ch_stem: str, **kwargs: Any) -> None:
        key = (is_v1, series_folder, ch_stem)
        rel_key = f"v1/{series_folder}/{ch_stem}.zip" if is_v1 else f"{series_folder}/{ch_stem}.zip"
        rec = chapters.setdefault(
            key,
            {
                "is_v1": is_v1,
                "series_folder": series_folder,
                "ch_stem": ch_stem,
                "rel_key": rel_key,
                "local_json_dir": None,
                "local_zip": None,
                "drive_entry": None,
            },
        )
        for k, v in kwargs.items():
            if v is not None:
                rec[k] = v

    # Scan direct series (non-v1)
    for s_dir in sorted(auto_dir.iterdir()):
        if not s_dir.is_dir() or s_dir.name == "v1":
            continue
        for zf in sorted(s_dir.glob("*.zip")):
            _register(False, s_dir.name, zf.stem, local_zip=zf)
        for ch_dir in sorted(s_dir.iterdir()):
            if ch_dir.is_dir() and (ch_dir / "ocr_bubbles.json").is_file():
                _register(False, s_dir.name, ch_dir.name, local_json_dir=ch_dir)

    # Scan v1/
    v1_dir = auto_dir / "v1"
    if v1_dir.is_dir():
        for s_dir in sorted(v1_dir.iterdir()):
            if not s_dir.is_dir():
                continue
            for zf in sorted(s_dir.glob("*.zip")):
                _register(True, s_dir.name, zf.stem, local_zip=zf)
            for ch_dir in sorted(s_dir.iterdir()):
                if ch_dir.is_dir() and (ch_dir / "ocr_bubbles.json").is_file():
                    _register(True, s_dir.name, ch_dir.name, local_json_dir=ch_dir)

    # Scan Drive index
    for rel_key, ent in sorted(drive_entries.items()):
        if not isinstance(ent, dict):
            continue
        parts = Path(rel_key).parts
        if len(parts) == 3 and parts[0] == "v1" and parts[2].endswith(".zip"):
            _register(True, parts[1], Path(parts[2]).stem, drive_entry=ent)
        elif len(parts) == 2 and parts[1].endswith(".zip"):
            _register(False, parts[0], Path(parts[1]).stem, drive_entry=ent)

    print(f"Discovered {len(chapters)} total chapters across direct + v1 + Drive index.", flush=True)

    series_meta: dict[str, dict[str, Any]] = {}
    origin_counts: Counter[str] = Counter()
    removed_totals: Counter[str] = Counter()
    lang_chapter_counts: Counter[str] = Counter()
    lang_bubble_counts: Counter[str] = Counter()
    skipped_empty: list[str] = []
    skipped_ui: list[str] = []
    errors: list[dict[str, str]] = []
    total_raw_bubbles = 0
    total_kept_bubbles = 0
    total_written_chapters = 0

    for idx, (key, rec) in enumerate(sorted(chapters.items()), 1):
        is_v1, series_folder, ch_stem = key
        try:
            info, pages, origin = read_chapter_payload(
                auto_dir=auto_dir,
                rel_key=rec["rel_key"],
                local_json_dir=rec["local_json_dir"],
                local_zip=rec["local_zip"],
                drive_entry=rec["drive_entry"],
                drive_authorized=drive_authorized,
                index_path=args.index_path,
            )
            origin_counts[origin] += 1
        except Exception as exc:
            errors.append({"rel_key": rec["rel_key"], "error": f"{type(exc).__name__}: {exc}"})
            print(f"  [ERROR] {rec['rel_key']}: {exc}", flush=True)
            continue

        lang = infer_lang(series_folder, info, pages)
        flat = pages_to_flat_bubbles(pages, lang)
        total_raw_bubbles += len(flat)
        series_display = str(info.get("series") or series_folder)
        cleaned, rem_counts, is_ui = clean_flat_bubbles(flat, series_display)
        removed_totals.update(rem_counts)

        if is_ui:
            skipped_ui.append(rec["rel_key"])
            continue
        if not cleaned:
            skipped_empty.append(rec["rel_key"])
            continue

        # Target folder: one folder per manhwa inside data/training_data_2/<series_folder>/
        target_series_dir = out_dir / series_folder
        target_chapter_file = target_series_dir / f"{ch_stem}.json"
        _save_json(target_chapter_file, cleaned)

        total_written_chapters += 1
        total_kept_bubbles += len(cleaned)
        lang_chapter_counts[lang] += 1
        lang_bubble_counts[lang] += len(cleaned)

        sm = series_meta.setdefault(
            series_folder,
            {
                "series_folder": series_folder,
                "series_name": series_display,
                "source": "v1" if is_v1 else "auto_dataset",
                "lang": lang,
                "category": str(info.get("category") or ""),
                "chapters": [],
                "total_chapters": 0,
                "total_bubbles": 0,
            },
        )
        sm["chapters"].append({
            "chapter_id": ch_stem,
            "file": f"{ch_stem}.json",
            "bubbles": len(cleaned),
            "raw_bubbles": len(flat),
            "origin": origin,
        })
        sm["total_chapters"] += 1
        sm["total_bubbles"] += len(cleaned)

        if idx % 150 == 0 or idx == len(chapters):
            print(
                f"  Progress: {idx}/{len(chapters)} | written={total_written_chapters} | "
                f"kept_bubbles={total_kept_bubbles:,} | drive_restored={origin_counts['drive_range_json']}",
                flush=True,
            )

    # Write _info.json inside each series folder
    for sf, sm in sorted(series_meta.items()):
        _save_json(out_dir / sf / "_info.json", sm)

    manifest = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "output_dir": str(out_dir),
        "total_series": len(series_meta),
        "v1_series": sum(1 for s in series_meta.values() if s["source"] == "v1"),
        "auto_dataset_series": sum(1 for s in series_meta.values() if s["source"] == "auto_dataset"),
        "total_chapters": total_written_chapters,
        "total_raw_bubbles": total_raw_bubbles,
        "total_kept_bubbles": total_kept_bubbles,
        "by_lang_chapters": dict(lang_chapter_counts),
        "by_lang_bubbles": dict(lang_bubble_counts),
        "origins": dict(origin_counts),
        "removed_counts": dict(removed_totals),
        "skipped_empty_chapters": skipped_empty,
        "skipped_ui_chapters": skipped_ui,
        "errors": errors,
        "series": [
            {
                "series_folder": sm["series_folder"],
                "series_name": sm["series_name"],
                "source": sm["source"],
                "lang": sm["lang"],
                "category": sm["category"],
                "total_chapters": sm["total_chapters"],
                "total_bubbles": sm["total_bubbles"],
            }
            for sm in sorted(series_meta.values(), key=lambda x: x["series_folder"])
        ],
    }
    _save_json(out_dir / "_manifest.json", manifest)

    print("\n=== DONE: data/training_data_2 ===")
    print(f"Series folders : {manifest['total_series']} (auto_dataset={manifest['auto_dataset_series']}, v1={manifest['v1_series']})")
    print(f"Chapters       : {manifest['total_chapters']} (skipped_empty={len(skipped_empty)}, skipped_ui={len(skipped_ui)}, errors={len(errors)})")
    print(f"Bubbles        : {manifest['total_kept_bubbles']:,} kept / {manifest['total_raw_bubbles']:,} raw")
    print(f"By lang (ch)   : {manifest['by_lang_chapters']}")
    print(f"By lang (bub)  : {manifest['by_lang_bubbles']}")
    print(f"Origins        : {manifest['origins']}")


if __name__ == "__main__":
    main()
