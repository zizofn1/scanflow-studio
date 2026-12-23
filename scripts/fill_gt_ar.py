#!/usr/bin/env python3
"""Fill gt_ar field in hard_8k_for_gt.jsonl using Google Translate (gtx) with batching & resume."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import sys
import time
from typing import List

import requests

URL = "https://translate.googleapis.com/translate_a/single"
LANG_MAP = {"kr": "ko", "zh": "zh-CN", "en": "en"}
SEP = "\n"


def gt_request(session: requests.Session, text: str, sl: str, tl: str = "ar", retries: int = 4) -> str:
    delay = 1.5
    for attempt in range(retries):
        try:
            r = session.post(
                URL,
                params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t"},
                data={"q": text},
                timeout=25,
            )
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(delay)
                delay *= 2
                continue
            r.raise_for_status()
            data = r.json()
            return "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(delay)
            delay *= 2
    return ""


def translate_batch(session: requests.Session, texts: List[str], sl: str) -> List[str]:
    cleaned = [t.replace("\r", " ").replace("\n", " ").strip() for t in texts]
    if len(cleaned) == 1:
        return [gt_request(session, cleaned[0], sl).strip()]
    joined = SEP.join(cleaned)
    out = gt_request(session, joined, sl)
    parts = out.split("\n")
    if len(parts) == len(cleaned):
        return [p.strip() for p in parts]
    # Fallback: single-line requests on mismatch
    res = []
    for c in cleaned:
        res.append(gt_request(session, c, sl).strip())
        time.sleep(0.08)
    return res


def save_rows(path: pathlib.Path, rows: List[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--file", default="data/training_data_2_final/hard_8k_for_gt.jsonl")
    p.add_argument("--batch-size", type=int, default=25)
    p.add_argument("--delay", type=float, default=0.25)
    p.add_argument("--save-every", type=int, default=250)
    args = p.parse_args()

    path = pathlib.Path(args.file)
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]

    todo_by_lang = collections.defaultdict(list)
    already = 0
    for idx, r in enumerate(rows):
        if (r.get("gt_ar") or "").strip():
            already += 1
        else:
            todo_by_lang[r["lang"]].append(idx)

    total_todo = sum(len(v) for v in todo_by_lang.values())
    print(f"Loaded {len(rows):,} rows | already filled: {already:,} | todo: {total_todo:,}", flush=True)
    if total_todo == 0:
        return 0

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0"})
    done = 0
    errors = 0
    last_saved = 0
    t0 = time.time()

    for lang, idxs in todo_by_lang.items():
        sl = LANG_MAP.get(lang, "auto")
        for i in range(0, len(idxs), args.batch_size):
            chunk_idxs = idxs[i : i + args.batch_size]
            chunk_texts = [rows[j]["text"] for j in chunk_idxs]
            try:
                translated = translate_batch(session, chunk_texts, sl)
                for j, tr in zip(chunk_idxs, translated):
                    rows[j]["gt_ar"] = tr
                done += len(chunk_idxs)
            except Exception as exc:
                errors += len(chunk_idxs)
                print(f"  ERROR batch {lang}@{i}: {exc}", flush=True)

            if done - last_saved >= args.save_every:
                save_rows(path, rows)
                last_saved = done
                elapsed = time.time() - t0
                rate = done / max(elapsed, 0.1)
                print(f"  Progress: {done:,}/{total_todo:,} ({done/total_todo*100:.1f}%) | {rate:.1f} rows/s | errors={errors}", flush=True)

            time.sleep(args.delay)

    save_rows(path, rows)
    elapsed = time.time() - t0
    filled = sum(1 for r in rows if (r.get("gt_ar") or "").strip())
    print(f"DONE in {elapsed:.1f}s | filled={filled:,}/{len(rows):,} | errors={errors}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
