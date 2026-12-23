#!/usr/bin/env python3
"""Positional edge cleaner for chapter heads & tails (titles, credits, links, outros).

Only inspects the first --head-k and last --tail-k bubbles of each (series, chapter)
sorted by (page, id), avoiding false positives in mid-chapter story dialogue.
"""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import shutil
import sys
from typing import Dict, List, Optional, Sequence, Set, Tuple

URL_SOCIAL_RE = re.compile(
    r"(https?://\S+|www\.\S+|\b[a-z0-9\-]+\.(?:com|gg|net|org|io|tv|co)\b|"
    r"@[A-Za-z0-9_]{2,}|"
    r"\b(?:discord|patreon|ko-fi|kofi|tumblr|twitter|instagram|tiktok|facebook|kickstarter|etsy)\b)",
    re.IGNORECASE,
)

EN_HEAD_TITLE_RE = re.compile(
    r"^\s*(?:#?\s*(?:episode|ep\.?|chapter|ch\.?)\s*\d+\b.*|"
    r"prologue|epilogue|season\s+\d+\s+(?:finale|premiere|start|end)\b.*)\s*$",
    re.IGNORECASE,
)

EN_EDGE_CREDIT_RE = re.compile(
    r"("
    r"\bto\s+be\s+continued\b|"
    r"^\s*the\s+end\s*[.!]*\s*$|"
    r"^\s*(?:by|story|art|script|colors?|colours?|edits?|editor|lettering|typeset|proofread|scanlat(?:ion|ed)|tl|pr|ts|cl|rd)\s*[:|/\-–]\s*\S|"
    r"\b(?:story|art|written|drawn|colored|coloured|edited|translated|typeset|adapted)\s+by\b|"
    r"\b(?:colors?|colours?|edits?|editor|lineart|assistant|background|original\s+story|special\s+thanks)\b\s+[A-Z]|"
    r"\bthanks?\s+for\s+reading\b|"
    r"\b(?:read|only)\s+on\s+(?:webtoon|tapas|lezhin|kakaopage|naver|bilibili|kuaikan)\b|"
    r"\b(?:all\s+rights\s+reserved|copyright)\b|"
    r"[©®™]|"
    r"\b(?:like|comment|subscribe|follow)\s*(?:[+\-–/&]|and)\s*(?:comment|subscribe|rate|follow|like)\b"
    r")",
    re.IGNORECASE,
)

KR_EDGE_CREDIT_RE = re.compile(
    r"("
    r"(?:원작|각색|작화|그림|글|채색|선화|배경|어시|매니지먼트|발행|제공|기획|연재|편집)\s*[:|·/／]?\s*(?=[가-힣A-Za-z(])|"
    r"\(주\)|"
    r"다음\s*화에\s*계속|계속됩니다|완결|"
    r"작가의\s*말|후원|구독과\s*좋아요"
    r")",
)

# Guard against false positives in KR dialogue where single words like 글/그림/배경 appear normally
KR_EDGE_STRONG_RE = re.compile(
    r"("
    r"원작|각색|작화|채색|선화|어시스트|매니지먼트|발행\s*[·:]|\(주\)|"
    r"(?:글|그림)\s*[·:|/／]|"
    r"그림.*원작|원작.*그림|원작.*각색|각색.*그림|원작.*작화|"
    r"다음\s*화에\s*계속|다음화\s*계속|to\s+be\s+continued|"
    r"작가의\s*말|구독과\s*좋아요"
    r")",
    re.IGNORECASE,
)

ZH_EDGE_CREDIT_RE = re.compile(
    r"("
    r"原著|編劇|编剧|主筆|主笔|責編|责编|上色|勾線|勾线|出品|"
    r"下一話待續|下一话待续|未完待續|未完待续|待續|待续|"
    r"禁止轉載|禁止转载|未经许可|未經許可|追究法律責任|追究法律责任|"
    r"快看|嗶哩|哔哩|漫畫|漫画|"
    r"(?:文|圖|图)\s*[_·:|/／]\s*\S"
    r")"
)

HANDLE_ONLY_RE = re.compile(r"^[a-z0-9._\-]{4,30}$")


def norm_series_tokens(series: str) -> str:
    s = (series or "").lower()
    for pfx in ("en_", "kr_", "cn_", "zh_"):
        if s.startswith(pfx):
            s = s[len(pfx):]
            break
    for sfx in ("_en", "_kr", "_zh", "_cn"):
        if s.endswith(sfx):
            s = s[: -len(sfx)]
            break
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def norm_text_for_match(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def edge_match_reason(text: str, lang: str, series: str, pos: str) -> Optional[str]:
    t = (text or "").strip()
    if not t:
        return None
    if URL_SOCIAL_RE.search(t):
        return f"edge_{pos}_url_social"
    if pos == "head" and EN_HEAD_TITLE_RE.match(t):
        return "edge_head_chapter_title"
    if pos == "head" and len(t) <= 60:
        sn = norm_series_tokens(series)
        tn = norm_text_for_match(t)
        if sn and tn and tn == sn:
            return "edge_head_series_title"
    if EN_EDGE_CREDIT_RE.search(t):
        return f"edge_{pos}_credit_en"
    if KR_EDGE_STRONG_RE.search(t):
        return f"edge_{pos}_credit_kr"
    if ZH_EDGE_CREDIT_RE.search(t):
        return f"edge_{pos}_credit_zh"
    # Bare lowercase handle/domain token at the very end (e.g., 'artisticsasquatch', 'dle.dumb')
    if pos == "tail" and HANDLE_ONLY_RE.match(t) and ("." in t or len(t) >= 12):
        return "edge_tail_handle"
    return None


def load_jsonl(path: pathlib.Path) -> List[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def write_jsonl(path: pathlib.Path, rows: Sequence[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def clean_split_rows(
    rows: List[dict], split_name: str, head_k: int, tail_k: int
) -> Tuple[List[dict], List[dict]]:
    by_ch: Dict[Tuple[str, str], List[int]] = collections.defaultdict(list)
    for idx, r in enumerate(rows):
        by_ch[(r["series"], r["chapter"])].append(idx)

    for key in by_ch:
        by_ch[key].sort(key=lambda i: (rows[i].get("page", 0), str(rows[i].get("id", ""))))

    # Collect repeated edge lines across >= 2 chapters of the same series (strict: length >= 5, non-SFX)
    ser_edge_chs: Dict[str, Dict[str, Set[str]]] = collections.defaultdict(lambda: collections.defaultdict(set))
    for (ser, ch), idxs in by_ch.items():
        edge_idxs = set(idxs[:head_k]) | set(idxs[-tail_k:])
        for i in edge_idxs:
            r = rows[i]
            if r.get("is_sfx"):
                continue
            t = (r.get("text") or "").strip()
            if len(t) >= 5:
                ser_edge_chs[ser][t].add(ch)

    drop_reason_by_idx: Dict[int, str] = {}
    for (ser, ch), idxs in by_ch.items():
        head_set = set(idxs[:head_k])
        tail_set = set(idxs[-tail_k:])
        for i in sorted(head_set | tail_set):
            r = rows[i]
            t = (r.get("text") or "").strip()
            lang = r.get("lang", "")
            pos = "head" if i in head_set else "tail"
            reason = edge_match_reason(t, lang, ser, pos)
            if reason is None and not r.get("is_sfx") and len(t) >= 5 and len(ser_edge_chs[ser][t]) >= 2:
                # Only auto-drop repeated edge lines if they look non-dialogue (credit-like symbols/URL/short tag)
                if any(ch_sym in t for ch_sym in ("|", "·", "〈", "〉", "(주)", "@", ".")) or len(t) <= 18:
                    reason = f"edge_{pos}_repeated_across_chapters"
            if reason is not None:
                drop_reason_by_idx[i] = reason

    kept: List[dict] = []
    dropped: List[dict] = []
    for idx, r in enumerate(rows):
        if idx in drop_reason_by_idx:
            rec = dict(r)
            rec["split"] = split_name
            rec["reason"] = drop_reason_by_idx[idx]
            dropped.append(rec)
        else:
            kept.append(r)
    return kept, dropped


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Clean chapter head/tail titles, credits, links, and outros.")
    p.add_argument("--input-dir", default="data/training_data_2_final")
    p.add_argument("--output-dir", default="data/training_data_2_final")
    p.add_argument("--head-k", type=int, default=4)
    p.add_argument("--tail-k", type=int, default=4)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)

    in_dir = pathlib.Path(args.input_dir)
    out_dir = pathlib.Path(args.output_dir)

    all_dropped: List[dict] = []
    summary = {}
    cleaned_data: Dict[str, List[dict]] = {}

    for split in ("train", "val"):
        src = in_dir / f"{split}_sft.jsonl"
        rows = load_jsonl(src)
        kept, dropped = clean_split_rows(rows, split, args.head_k, args.tail_k)
        cleaned_data[split] = kept
        all_dropped.extend(dropped)
        summary[split] = (len(rows), len(kept), len(dropped))

    reason_counts = collections.Counter(d["reason"] for d in all_dropped)
    print(f"=== {'DRY RUN' if args.dry_run else 'APPLIED'} (head_k={args.head_k}, tail_k={args.tail_k}) ===")
    for split, (before, after, ndrop) in summary.items():
        print(f"  {split:5s}: {before:,} -> {after:,} (dropped {ndrop:,})")
    print(f"  TOTAL dropped: {len(all_dropped):,}")
    print("  By reason:")
    for rsn, cnt in reason_counts.most_common():
        print(f"    {rsn:36s}: {cnt:,}")

    print("\n  Sample dropped (up to 15):")
    for rec in all_dropped[:15]:
        print(f"    [{rec['split']}|{rec['reason']}] {rec['series']}/{rec['chapter']} p{rec['page']}: {rec['text'][:75]!r}")

    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        for split in ("train", "val"):
            target = out_dir / f"{split}_sft.jsonl"
            bak = out_dir / f"{split}_sft.before_edge.jsonl"
            if target.exists() and in_dir.resolve() == out_dir.resolve() and not bak.exists():
                shutil.copy2(target, bak)
            write_jsonl(target, cleaned_data[split])
        audit_path = out_dir / "edge_dropped_audit.jsonl"
        write_jsonl(audit_path, all_dropped)
        print(f"\n  Wrote cleaned files + {audit_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
