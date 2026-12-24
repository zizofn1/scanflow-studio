#!/usr/bin/env python3
"""Non-destructive DPO dataset formatter aligned 100% with translator.py.

Converts dpo_8000.jsonl into TRL/Unsloth conversational DPO JSONL files
(dpo_train.jsonl / dpo_val.jsonl) with zero canonical_series overlap between
splits, recovering exact SFT prompts from train_chat.jsonl when available and
falling back to translator.build_hy_mt_prompt(..., force_unified_prefix=True).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import opencc  # noqa: E402

from scripts.format_sft_dataset import (  # noqa: E402
    ARABIC_PRESENT_RE,
    CJK_HANGUL_KANA_RE,
    DEFAULT_GLOSSARY_ROOT,
    _pct,
    _token_stats,
    convert_glossary_keys,
    detect_zh_chapter_script,
    estimate_tokens,
    load_series_glossaries,
    normalize_arabic_ortho,
    resolve_glossary_root,
)
from translator import DEFAULT_MAX_CTX_CHARS, build_hy_mt_prompt  # noqa: E402

DEFAULT_INPUT_PATH = "data/training_data_2_sft_ready/dpo_8000.jsonl"
DEFAULT_OUTPUT_DIR = "data/training_data_2_sft_ready"
DEFAULT_SFT_CHAT_PATH = "data/training_data_2_sft_ready/train_chat.jsonl"


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def _write_jsonl(path: Path, records: Sequence[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _row_key(row: Dict[str, Any]) -> Tuple[str, str, str]:
    return (
        str(row.get("series") or ""),
        str(row.get("chapter") or ""),
        str(row.get("id") or ""),
    )


def build_sft_prompt_lookup(
    sft_chat_path: Path,
    target_keys: Set[Tuple[str, str, str]],
) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    """Stream-read train_chat.jsonl and retain prompts ONLY for target_keys."""
    lookup: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    if not target_keys or not sft_chat_path.exists():
        return lookup

    remaining = len(target_keys)
    with sft_chat_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            meta = rec.get("meta") or {}
            key = (
                str(meta.get("series") or ""),
                str(meta.get("chapter") or ""),
                str(meta.get("id") or ""),
            )
            if key not in target_keys or key in lookup:
                continue
            msgs = rec.get("messages") or []
            user_content = ""
            if msgs and isinstance(msgs[0], dict):
                user_content = str(msgs[0].get("content") or "")
            if not user_content:
                continue
            lookup[key] = {
                "prompt": user_content,
                "zh_script": meta.get("zh_script"),
                "has_ctx": "上文：\n" in user_content,
                "has_glossary": "术语参考：\n" in user_content,
            }
            remaining -= 1
            if remaining <= 0:
                break
    return lookup


def check_pre_dpo_drop_reason(row: Dict[str, Any]) -> Tuple[Optional[str], str, str]:
    """Validate one raw DPO row and return (drop_reason, chosen_norm, rejected_clean)."""
    text = str(row.get("text") or "").strip()
    chosen_raw = str(row.get("chosen") or "").strip()
    rejected_clean = str(row.get("rejected") or "").strip()
    if not text or not chosen_raw or not rejected_clean:
        return "empty_fields", chosen_raw, rejected_clean

    chosen_norm = normalize_arabic_ortho(chosen_raw)
    if not chosen_norm:
        return "empty_fields", chosen_norm, rejected_clean
    if chosen_raw == rejected_clean or chosen_norm == rejected_clean:
        return "identical_pair", chosen_norm, rejected_clean
    if CJK_HANGUL_KANA_RE.search(chosen_norm):
        return "cjk_hangul_leak_chosen", chosen_norm, rejected_clean
    return None, chosen_norm, rejected_clean


def split_canonical_series(
    records: Sequence[Dict[str, Any]],
    val_ratio: float,
    seed: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str], List[str]]:
    """Deterministically split records by canonical_series with zero overlap.

    Tries to hit round(len(records) * val_ratio) while covering all present
    languages ('kr', 'en', 'zh') in val when possible.
    """
    if not records:
        return [], [], [], []

    by_canon: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for rec in records:
        meta = rec["meta"]
        canon = str(meta.get("canonical_series") or meta.get("series") or "")
        by_canon[canon].append(rec)

    all_canons = sorted(by_canon.keys())
    if len(all_canons) <= 1 or val_ratio <= 0.0:
        return list(records), [], all_canons, []

    total_rows = len(records)
    target_val = max(1, round(total_rows * min(0.5, max(0.0, float(val_ratio)))))
    rng = random.Random(seed)

    present_langs = sorted(
        {str(r["meta"].get("lang") or "").lower() for r in records if r["meta"].get("lang")}
    )
    canon_langs: Dict[str, Set[str]] = {
        c: {str(r["meta"].get("lang") or "").lower() for r in rows if r["meta"].get("lang")}
        for c, rows in by_canon.items()
    }
    canon_counts = {c: len(rows) for c, rows in by_canon.items()}

    # First pass: ensure each language gets at least one canonical_series in val
    selected: Set[str] = set()
    val_count = 0
    for lang in present_langs:
        if any(lang in canon_langs[c] for c in selected):
            continue
        candidates = [c for c in all_canons if c not in selected and lang in canon_langs[c]]
        if not candidates:
            continue
        # Prefer series whose size fits nicely inside target_val / len(present_langs)
        per_lang_goal = max(1, target_val // max(1, len(present_langs)))
        rng.shuffle(candidates)
        candidates.sort(key=lambda c: abs(canon_counts[c] - per_lang_goal))
        pick = candidates[0]
        selected.add(pick)
        val_count += canon_counts[pick]

    # Second pass: greedily add/improve remaining series to approach target_val
    remaining = [c for c in all_canons if c not in selected]
    rng.shuffle(remaining)
    for c in remaining:
        new_count = val_count + canon_counts[c]
        if abs(new_count - target_val) < abs(val_count - target_val):
            selected.add(c)
            val_count = new_count

    train_recs: List[Dict[str, Any]] = []
    val_recs: List[Dict[str, Any]] = []
    for rec in records:
        canon = str(rec["meta"].get("canonical_series") or rec["meta"].get("series") or "")
        if canon in selected:
            val_recs.append(rec)
        else:
            train_recs.append(rec)

    train_canons = sorted(set(all_canons) - selected)
    val_canons = sorted(selected)
    overlap = set(train_canons) & set(val_canons)
    if overlap:
        raise AssertionError(f"canonical_series overlap in DPO split: {sorted(overlap)[:10]}")
    return train_recs, val_recs, train_canons, val_canons


def format_dpo_records(
    raw_rows: Sequence[Dict[str, Any]],
    sft_lookup: Dict[Tuple[str, str, str], Dict[str, Any]],
    glossaries: Dict[str, Dict[str, Any]],
    *,
    t2s: opencc.OpenCC,
    s2t: opencc.OpenCC,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Filter, build exact translator.py prompts, and return conversational DPO records."""
    formatted: List[Dict[str, Any]] = []
    drop_counts: Counter[str] = Counter()
    sft_matched = 0
    fallback_built = 0
    non_arabic_chosen_kept = 0
    total_tokens: List[int] = []
    prompt_tokens: List[int] = []

    for row in raw_rows:
        drop_reason, chosen_norm, rejected_clean = check_pre_dpo_drop_reason(row)
        if drop_reason is not None:
            drop_counts[drop_reason] += 1
            continue

        if not ARABIC_PRESENT_RE.search(chosen_norm):
            non_arabic_chosen_kept += 1

        series_name = str(row.get("series") or "")
        canon = str(row.get("canonical_series") or series_name)
        chapter_name = str(row.get("chapter") or "")
        row_id = str(row.get("id") or "")
        lang = str(row.get("lang") or "").lower()
        category = str(row.get("category") or "unknown")
        raw_err = row.get("error_type")
        error_type = list(raw_err) if isinstance(raw_err, list) else ([str(raw_err)] if raw_err else [])

        key = (series_name, chapter_name, row_id)
        hit = sft_lookup.get(key)
        if hit is not None:
            user_prompt = hit["prompt"]
            zh_script = hit.get("zh_script")
            has_ctx = bool(hit.get("has_ctx"))
            has_glossary = bool(hit.get("has_glossary"))
            sft_matched += 1
        else:
            text = str(row.get("text") or "").strip()
            base_glossary = glossaries.get(series_name)
            zh_script = None
            chap_glossary = base_glossary
            if lang == "zh":
                zh_script = detect_zh_chapter_script([text], t2s, s2t)
                if base_glossary:
                    conv = t2s if zh_script == "hans" else s2t
                    chap_glossary = convert_glossary_keys(base_glossary, conv)
            user_prompt = build_hy_mt_prompt(
                text,
                [],
                max_ctx_chars=DEFAULT_MAX_CTX_CHARS,
                glossary=chap_glossary,
                force_unified_prefix=True,
            )
            has_ctx = "上文：\n" in user_prompt
            has_glossary = "术语参考：\n" in user_prompt
            fallback_built += 1

        p_tok = estimate_tokens(user_prompt)
        c_tok = estimate_tokens(chosen_norm)
        r_tok = estimate_tokens(rejected_clean)
        prompt_tokens.append(p_tok)
        total_tokens.append(p_tok + max(c_tok, r_tok))

        formatted.append(
            {
                "prompt": [{"role": "user", "content": user_prompt}],
                "chosen": [{"role": "assistant", "content": chosen_norm}],
                "rejected": [{"role": "assistant", "content": rejected_clean}],
                "meta": {
                    "id": row_id,
                    "series": series_name,
                    "canonical_series": canon,
                    "chapter": chapter_name,
                    "lang": lang,
                    "zh_script": zh_script,
                    "category": category,
                    "error_type": error_type,
                    "has_ctx": has_ctx,
                    "has_glossary": has_glossary,
                },
            }
        )

    stats = {
        "input_rows": len(raw_rows),
        "output_rows": len(formatted),
        "dropped_rows": sum(drop_counts.values()),
        "drop_counts": dict(drop_counts),
        "sft_matched": sft_matched,
        "fallback_built": fallback_built,
        "non_arabic_chosen_kept": non_arabic_chosen_kept,
        "prompt_tokens": _token_stats(prompt_tokens),
        "total_tokens": _token_stats(total_tokens),
    }
    return formatted, stats


def _split_counts(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    langs = Counter(str(r["meta"].get("lang") or "unknown") for r in records)
    zh_scripts = Counter(
        str(r["meta"].get("zh_script") or "none")
        for r in records
        if str(r["meta"].get("lang") or "").lower() == "zh"
    )
    cats = Counter(str(r["meta"].get("category") or "unknown") for r in records)
    errs = Counter(e for r in records for e in (r["meta"].get("error_type") or []))
    has_ctx = sum(1 for r in records if r["meta"].get("has_ctx"))
    has_gloss = sum(1 for r in records if r["meta"].get("has_glossary"))
    return {
        "rows": len(records),
        "langs": dict(langs),
        "zh_scripts": dict(zh_scripts),
        "categories": dict(cats),
        "error_types": dict(errs),
        "has_ctx": has_ctx,
        "has_glossary": has_gloss,
    }


def build_report(
    fmt_stats: Dict[str, Any],
    train_recs: Sequence[Dict[str, Any]],
    val_recs: Sequence[Dict[str, Any]],
    train_canons: Sequence[str],
    val_canons: Sequence[str],
    args: argparse.Namespace,
    glossary_root: Optional[Path],
    num_glossaries: int,
) -> str:
    """Render the Markdown summary report for DPO formatting."""
    tr = _split_counts(train_recs)
    va = _split_counts(val_recs)
    overlap_n = len(set(train_canons) & set(val_canons))
    lines = [
        "# DPO Dataset Formatting Report",
        "",
        "## Configuration",
        f"- Input file: `{args.input}`",
        f"- Output dir: `{args.output_dir}`" + (" *(dry-run)*" if args.dry_run else ""),
        f"- SFT lookup path: `{args.sft_chat_path}`" + (" *(disabled)*" if args.no_sft_lookup else ""),
        f"- Glossary root: `{glossary_root}` ({num_glossaries} glossaries loaded)",
        f"- Target val ratio: `{args.val_ratio:.2f}` | Seed: `{args.seed}`",
        "",
        "## Split Summary & Integrity",
        "| Metric | Train | Val | Total |",
        "|---|---:|---:|---:|",
        f"| Rows | {tr['rows']:,} | {va['rows']:,} | {tr['rows'] + va['rows']:,} |",
        f"| Unique `canonical_series` | {len(train_canons):,} | {len(val_canons):,} | {len(train_canons) + len(val_canons):,} |",
        f"| With `prev_ctx` | {tr['has_ctx']:,} ({_pct(tr['has_ctx'], tr['rows'])}) | {va['has_ctx']:,} ({_pct(va['has_ctx'], va['rows'])}) | {tr['has_ctx'] + va['has_ctx']:,} |",
        f"| With `术语参考：` | {tr['has_glossary']:,} ({_pct(tr['has_glossary'], tr['rows'])}) | {va['has_glossary']:,} ({_pct(va['has_glossary'], va['rows'])}) | {tr['has_glossary'] + va['has_glossary']:,} |",
        "",
        f"- **Canonical series Train/Val overlap:** `{overlap_n}` (assertion PASSED: `0` overlap)",
        f"- **Input rows:** `{fmt_stats['input_rows']:,}` | **Dropped:** `{fmt_stats['dropped_rows']:,}` | **Breakdown:** `{json.dumps(fmt_stats['drop_counts'], ensure_ascii=False)}`",
        f"- **Exact SFT prompt lookup matches:** `{fmt_stats['sft_matched']:,}` | **Fallback standalone prompts:** `{fmt_stats['fallback_built']:,}`",
        f"- **Non-Arabic pass-through `chosen` kept:** `{fmt_stats['non_arabic_chosen_kept']:,}`",
        "",
        "## Language & Script Distribution",
        "| Split | KR | EN | ZH | ZH-Hans | ZH-Hant |",
        "|---|---:|---:|---:|---:|---:|",
        f"| Train | {tr['langs'].get('kr', 0):,} | {tr['langs'].get('en', 0):,} | {tr['langs'].get('zh', 0):,} | {tr['zh_scripts'].get('hans', 0):,} | {tr['zh_scripts'].get('hant', 0):,} |",
        f"| Val | {va['langs'].get('kr', 0):,} | {va['langs'].get('en', 0):,} | {va['langs'].get('zh', 0):,} | {va['zh_scripts'].get('hans', 0):,} | {va['zh_scripts'].get('hant', 0):,} |",
        "",
        "## Error Type Distribution",
        f"- **Train:** `{json.dumps(tr['error_types'], ensure_ascii=False, sort_keys=True)}`",
        f"- **Val:** `{json.dumps(va['error_types'], ensure_ascii=False, sort_keys=True)}`",
        "",
        "## Estimated Token Length Distribution",
        "| Subset | Rows | Avg | P95 | Max |",
        "|---|---:|---:|---:|---:|",
        f"| Prompt only | {fmt_stats['prompt_tokens']['count']:,} | {fmt_stats['prompt_tokens']['avg']} | {fmt_stats['prompt_tokens']['p95']} | {fmt_stats['prompt_tokens']['max']} |",
        f"| Prompt + max(chosen, rejected) | {fmt_stats['total_tokens']['count']:,} | {fmt_stats['total_tokens']['avg']} | {fmt_stats['total_tokens']['p95']} | {fmt_stats['total_tokens']['max']} |",
    ]
    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Format dpo_8000.jsonl into ScanFlow Studio TRL/Unsloth conversational DPO JSONL."
    )
    parser.add_argument("--input", default=DEFAULT_INPUT_PATH)
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--sft-chat-path", default=DEFAULT_SFT_CHAT_PATH)
    parser.add_argument("--no-sft-lookup", action="store_true")
    parser.add_argument("--glossary-root", default=DEFAULT_GLOSSARY_ROOT)
    parser.add_argument("--val-ratio", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    input_path = Path(args.input)
    output_dir = Path(args.output_dir)
    if not input_path.exists():
        print(f"[error] Missing DPO input file: {input_path}", file=sys.stderr)
        return 1

    raw_rows = _read_jsonl(input_path)
    target_keys = {_row_key(r) for r in raw_rows}

    sft_lookup: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    if not args.no_sft_lookup:
        sft_chat_path = Path(args.sft_chat_path)
        if sft_chat_path.exists():
            sft_lookup = build_sft_prompt_lookup(sft_chat_path, target_keys)
            print(f"[info] Recovered {len(sft_lookup):,}/{len(target_keys):,} exact prompts from {sft_chat_path}")
        else:
            print(f"[warn] SFT chat path not found: {sft_chat_path}; using standalone fallback", file=sys.stderr)

    glossary_root = resolve_glossary_root(args.glossary_root)
    glossaries = load_series_glossaries(glossary_root)
    print(f"[info] Loaded {len(glossaries)} series glossaries from {glossary_root}")

    t2s = opencc.OpenCC("t2s")
    s2t = opencc.OpenCC("s2t")

    formatted, fmt_stats = format_dpo_records(
        raw_rows, sft_lookup, glossaries, t2s=t2s, s2t=s2t
    )
    train_recs, val_recs, train_canons, val_canons = split_canonical_series(
        formatted, args.val_ratio, args.seed
    )
    report = build_report(
        fmt_stats, train_recs, val_recs, train_canons, val_canons, args, glossary_root, len(glossaries)
    )

    if args.dry_run:
        print(report)
        print("[info] Dry-run complete; no files written.")
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)
    _write_jsonl(output_dir / "dpo_train.jsonl", train_recs)
    _write_jsonl(output_dir / "dpo_val.jsonl", val_recs)
    (output_dir / "dpo_format_report.md").write_text(report, encoding="utf-8")

    print(
        f"[ok] Wrote {len(train_recs):,} dpo_train, {len(val_recs):,} dpo_val, "
        f"and dpo_format_report.md to {output_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
