"""
prepare_corpus.py — Prepare clean train/val JSONL corpus from data/auto_dataset/.

Features:
  1. Reads all series folders in data/auto_dataset/ (skipping _tmp* and cn_duzhe duplicate).
  2. Filters out Webtoons/Naver/Dongman banners, UI noise, and low-score OCR (< min_score).
  3. Applies OpenCC t2s on 50% of Traditional CN chapters (if not already converted).
  4. Holds out 2 series for validation (val.jsonl) and writes the rest to train.jsonl.
  5. Writes summary statistics to data/corpus/stats.json.
"""

import json
import re
import zipfile
from pathlib import Path
from opencc import OpenCC

DATASET_DIR = Path("data") / "auto_dataset"
OUT_DIR = Path("data") / "corpus"

# Duplicate series to exclude
EXCLUDE_SERIES = {"cn_duzhe"}

# Hold out 2 complete series (across their available languages) for validation
VAL_BASE_SERIES = {"phantom_whispers", "surviving_the_game_as_a_barbarian"}

MIN_OCR_SCORE = 0.55

BANNER_PATTERNS = [
    re.compile(r"^(?:line\s*)?webtoon[s]?$", re.I),
    re.compile(r"^(?:naver|dongman|manhua|tapas|tappytoon)$", re.I),
    re.compile(r"^(?:subscribe|subscribed|like|comment|share|next|prev|previous|episode\s*\d*)$", re.I),
    re.compile(r"^(?:daily\s*pass|fast\s*pass|free\s*episode|read\s*on\s*app)$", re.I),
    re.compile(r"(?:www\.webtoons\.com|comic\.naver\.com|dongmanmanhua\.cn)", re.I),
    re.compile(r"^(?:구독|좋아요|댓글|공유|다음화|이전화|네이버\s*웹툰|웹툰)$"),
    re.compile(r"^(?:咚漫|关注|点赞|评论|分享|下一话|上一话)$"),
]

PUNCT_ONLY_RE = re.compile(r"^[\s\.\,\!\?\-\_\~\…\。\，\！\？\、\；\：\“\”\‘\’\(\)\[\]\{\}\/\\\|]+$")


def canonical_base(folder_name: str) -> tuple[str, str]:
    if folder_name.startswith("kr_"):
        return "kr", folder_name[3:]
    if folder_name.startswith("cn_"):
        base = folder_name[3:]
        if base == "return_of_the_hell_king":
            base = "return_of_the_king_of_hell"
        return "cn", base
    if folder_name.startswith("en_"):
        return "en", folder_name[3:]
    return "en", folder_name


def is_noise_bubble(text: str, score: float) -> bool:
    if score < MIN_OCR_SCORE:
        return True
    t = text.strip()
    if not t or len(t) <= 1 and PUNCT_ONLY_RE.match(t):
        return True
    if PUNCT_ONLY_RE.match(t):
        return True
    for pat in BANNER_PATTERNS:
        if pat.search(t):
            return True
    return False


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cc = OpenCC("t2s")

    series_dirs = sorted(
        p for p in DATASET_DIR.iterdir()
        if p.is_dir() and not p.name.startswith("_") and p.name not in EXCLUDE_SERIES
    )

    train_records = []
    val_records = []
    stats = {
        "series_processed": 0,
        "excluded_series": sorted(EXCLUDE_SERIES),
        "val_base_series": sorted(VAL_BASE_SERIES),
        "chapters_total": 0,
        "chapters_t2s_applied": 0,
        "bubbles_kept": 0,
        "bubbles_filtered": 0,
        "by_lang": {"en": 0, "cn": 0, "kr": 0},
    }

    for s_dir in series_dirs:
        lang, base = canonical_base(s_dir.name)
        is_val = base in VAL_BASE_SERIES
        zips = sorted(s_dir.glob("*.zip"))
        stats["series_processed"] += 1

        for idx, z_path in enumerate(zips):
            stats["chapters_total"] += 1
            try:
                with zipfile.ZipFile(z_path, "r") as zf:
                    meta = json.loads(zf.read("chapter_info.json").decode("utf-8"))
                    pages = json.loads(zf.read("ocr_bubbles.json").decode("utf-8"))
            except Exception as e:
                print(f"[WARN] Skipping {s_dir.name}/{z_path.name}: {e}")
                continue

            # Apply OpenCC t2s on 50% of Traditional CN chapters if not already converted
            apply_t2s = (
                lang == "cn"
                and s_dir.name != "cn_lookism"
                and meta.get("script_variant") != "simplified_t2s"
                and (idx % 2 == 0)
            )
            if apply_t2s:
                stats["chapters_t2s_applied"] += 1

            for p_idx, page in enumerate(pages, 1):
                for b_idx, b in enumerate(page.get("bubbles", []), 1):
                    text = (b.get("text") or "").strip()
                    score = float(b.get("score", 1.0))
                    if is_noise_bubble(text, score):
                        stats["bubbles_filtered"] += 1
                        continue

                    if apply_t2s:
                        text = cc.convert(text)

                    rec = {
                        "series": base,
                        "folder": s_dir.name,
                        "lang": lang,
                        "chapter": z_path.stem,
                        "page": p_idx,
                        "bubble_id": b_idx,
                        "score": round(score, 4),
                        "text": text,
                    }
                    if is_val:
                        val_records.append(rec)
                    else:
                        train_records.append(rec)

                    stats["bubbles_kept"] += 1
                    stats["by_lang"][lang] += 1

    train_path = OUT_DIR / "train.jsonl"
    val_path = OUT_DIR / "val.jsonl"
    stats_path = OUT_DIR / "stats.json"

    with train_path.open("w", encoding="utf-8") as f:
        for r in train_records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    with val_path.open("w", encoding="utf-8") as f:
        for r in val_records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    stats["train_bubbles"] = len(train_records)
    stats["val_bubbles"] = len(val_records)
    stats_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
