"""
export_for_ai.py — Organize data/corpus/{train,val}.jsonl into chapter-level
JSON batches ready for AI batch translation (Claude / Gemini / GPT / DeepSeek).
"""

import json
import re
from collections import defaultdict
from pathlib import Path

from prepare_corpus import is_noise_bubble

CORPUS_DIR = Path("data") / "corpus"
SITE_SAMPLES_PATH = Path("data") / "training_dataset" / "samples.json"
OUT_DIR = Path("data") / "training_data"

PROMPT_TEMPLATE = """You are an expert manga/manhwa/webtoon translator translating from {LANG} (English/Chinese/Korean) into natural, expressive Arabic (الفصحى السلسة المناسبة للحوار).

Rules:
- Keep the exact JSON array structure and `id` values.
- Fill the `"ar"` field for every item.
- Translate naturally according to the surrounding dialogue context (do NOT translate word-for-word).
- Preserve sound effects/onomatopoeia appropriately or keep them concise.
- Return ONLY valid JSON.
"""


def export_split(jsonl_path: Path, out_subdir: Path) -> tuple[int, int]:
    out_subdir.mkdir(parents=True, exist_ok=True)
    chapters = defaultdict(list)
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            key = f"{rec['folder']}__{rec['chapter']}"
            chapters[key].append({
                "id": f"p{rec['page']:03d}_b{rec['bubble_id']:02d}",
                "page": rec["page"],
                "lang": rec["lang"],
                "text": rec["text"],
                "ar": "",
            })

    for key, items in sorted(chapters.items()):
        (out_subdir / f"{key}.json").write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return len(chapters), sum(len(v) for v in chapters.values())


def export_site_samples(samples_path: Path, out_subdir: Path) -> tuple[int, int]:
    if not samples_path.exists():
        return 0, 0
    data = json.loads(samples_path.read_text(encoding="utf-8"))
    samples = data.get("samples", []) if isinstance(data, dict) else data
    chapters = defaultdict(list)
    for s in samples:
        text = (s.get("text") or "").strip()
        score = float(s.get("score", 1.0))
        if is_noise_bubble(text, score):
            continue
        folder = re.sub(r"[^\w\-]+", "_", s.get("series") or s.get("folder") or "site")
        ch = s.get("chapter") or "ch01"
        key = f"site_{folder}__{ch}"
        page = int(s.get("page_idx", 0)) + 1
        b_id = int(s.get("bubble_id", len(chapters[key]) + 1))
        chapters[key].append({
            "id": f"p{page:03d}_b{b_id:02d}",
            "page": page,
            "lang": s.get("script", "ch"),
            "text": text,
            "ar": "",
        })
    for key, items in sorted(chapters.items()):
        (out_subdir / f"{key}.json").write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return len(chapters), sum(len(v) for v in chapters.values())


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tr_ch, tr_b = export_split(CORPUS_DIR / "train.jsonl", OUT_DIR / "batches_train")
    si_ch, si_b = export_site_samples(SITE_SAMPLES_PATH, OUT_DIR / "batches_train")
    va_ch, va_b = export_split(CORPUS_DIR / "val.jsonl", OUT_DIR / "batches_val")
    (OUT_DIR / "prompt_template.txt").write_text(PROMPT_TEMPLATE, encoding="utf-8")

    print(f"Train: {tr_ch + si_ch} chapter files ({tr_b + si_b} bubbles: {tr_b} auto + {si_b} site) -> {OUT_DIR / 'batches_train'}")
    print(f"Val:   {va_ch} chapter files ({va_b} bubbles) -> {OUT_DIR / 'batches_val'}")
    print(f"Prompt template -> {OUT_DIR / 'prompt_template.txt'}")


if __name__ == "__main__":
    main()
