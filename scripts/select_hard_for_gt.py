#!/usr/bin/env python3
"""Select hard, high-value manhwa dialogue sentences for Google Translate DPO/error-correction."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import random
import re
import sys

KR_HARD_RE = re.compile(
    r"(님|씨|선배|후배|오빠|언니|형|누나|아저씨|아줌마|그녀|당신|너희|자네|이놈|저놈|녀석|새끼|"
    r"거든요|잖아요|라구요|던데|텐데|겠지|말야|말이야|버렸다|버렸어|마교|무림|내공|기운|전하|폐하|공자|소저|아가씨|사부|제자)"
)
ZH_HARD_RE = re.compile(
    r"(她|妳|您|閣下|阁下|前輩|前辈|師兄|师兄|師姐|师姐|師尊|师尊|弟子|長老|长老|宗主|掌門|掌门|"
    r"小姐|公子|丫頭|丫头|小子|傢伙|家伙|混蛋|廢物|废物|難道|难道|竟然|居然|明明|何況|何况|原來|原来|恐怕|未必|既然|不如|"
    r"內力|内力|真氣|真气|靈力|灵力|丹藥|丹药|修煉|修炼|魔教|江湖|武林|陛下|殿下)"
)
EN_HARD_RE = re.compile(
    r"\b(she|her|hers|lady|miss|madam|lord|master|elder|disciple|sect|qi|aura|mana|guild|dungeon|"
    r"bastard|idiot|fool|dare|actually|though|however|unless|supposed|figured|reckon|might as well|"
    r"didn't|wouldn't|couldn't|shouldn't|can't|won't|ain't|gonna|wanna|gotta|hell|damn|seriously|no way)\b",
    re.IGNORECASE,
)
AR_FEM_RE = re.compile(r"(أنتِ|لكِ|منكِ|معكِ|عليكِ|بكِ|فيكِ|إليكِ|عنكِ|هي |إنها|أنها|تريدين|تعلمين|تستطيعين|كوني|اذهبي|توقفي)")
PUNCT_RE = re.compile(r"[?!？！…~—–\"'“”‘’()]")


def score_row(r: dict) -> float:
    txt = (r.get("text") or "").strip()
    ar = (r.get("ar") or "").strip()
    lang = r.get("lang", "")
    if r.get("is_sfx"):
        return -1.0
    tlen = len(txt)
    if lang in ("kr", "zh"):
        if tlen < 12 or tlen > 180:
            return -1.0
        score = 0.0
        if 20 <= tlen <= 90:
            score += 3.0
        elif 12 <= tlen < 20:
            score += 1.5
        else:
            score += 1.0
        hits = len(KR_HARD_RE.findall(txt)) if lang == "kr" else len(ZH_HARD_RE.findall(txt))
        score += min(hits, 4) * 1.8
    elif lang == "en":
        if tlen < 30 or tlen > 260:
            return -1.0
        score = 0.0
        if 50 <= tlen <= 170:
            score += 3.0
        elif 30 <= tlen < 50:
            score += 1.5
        else:
            score += 1.0
        hits = len(EN_HARD_RE.findall(txt))
        score += min(hits, 4) * 1.5
    else:
        return -1.0

    # Expressive punctuation
    if "?" in txt or "？" in txt:
        score += 1.0
    if "!" in txt or "！" in txt:
        score += 0.8
    if "..." in txt or "…" in txt:
        score += 0.6
    if len(PUNCT_RE.findall(txt)) >= 2:
        score += 0.5

    # Female/gendered Arabic target (classic MT weak spot)
    if AR_FEM_RE.search(ar):
        score += 2.0

    # Slight boost for domain-specific genres
    cat = r.get("category", "")
    if cat in ("murim_cultivation", "action_fantasy", "romance_rofan", "comedy_parody"):
        score += 0.8
    elif cat in ("modern_drama", "thriller_scifi"):
        score += 0.4

    return score


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--input", default="data/training_data_2_final/train_sft.jsonl")
    p.add_argument("--output", default="data/training_data_2_final/hard_8k_for_gt.jsonl")
    p.add_argument("--total", type=int, default=8000)
    p.add_argument("--max-per-series", type=int, default=60)
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args()

    rng = random.Random(args.seed)
    rows = [
        json.loads(line)
        for line in pathlib.Path(args.input).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    # Score by language
    by_lang = collections.defaultdict(list)
    for r in rows:
        sc = score_row(r)
        if sc > 0:
            # Tiny jitter for tie-breaking diversity
            by_lang[r["lang"]].append((sc + rng.random() * 0.4, r))

    # Target balanced share: ~40% KR, ~30% ZH, ~30% EN
    targets = {
        "kr": int(round(args.total * 0.40)),
        "zh": int(round(args.total * 0.30)),
        "en": args.total - int(round(args.total * 0.40)) - int(round(args.total * 0.30)),
    }

    selected = []
    seen_texts = set()
    for lang, quota in targets.items():
        pool = sorted(by_lang[lang], key=lambda x: -x[0])
        ser_cnt = collections.Counter()
        picked = 0
        for _sc, r in pool:
            if picked >= quota:
                break
            ser = r["series"]
            if ser_cnt[ser] >= args.max_per_series:
                continue
            tkey = r["text"].strip().lower()
            if tkey in seen_texts:
                continue
            seen_texts.add(tkey)
            ser_cnt[ser] += 1
            picked += 1
            selected.append({
                "id": r["id"],
                "series": r["series"],
                "chapter": r["chapter"],
                "lang": r["lang"],
                "category": r["category"],
                "text": r["text"],
                "ar": r["ar"],
                "gt_ar": "",
            })

    rng.shuffle(selected)
    out_p = pathlib.Path(args.output)
    with out_p.open("w", encoding="utf-8") as f:
        for item in selected:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

    print(f"Wrote {len(selected):,} hard rows -> {out_p}")
    print("  By lang:", collections.Counter(x["lang"] for x in selected).most_common())
    print("  By category:", collections.Counter(x["category"] for x in selected).most_common())
    print(f"  Unique series: {len({x['series'] for x in selected})}")
    for sample in selected[:3]:
        print(f"  Sample [{sample['lang']}|{sample['category']}]: {sample['text'][:70]!r} -> {sample['ar'][:70]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
