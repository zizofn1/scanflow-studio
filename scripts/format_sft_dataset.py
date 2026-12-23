#!/usr/bin/env python3
"""Non-destructive SFT dataset formatter aligned byte-for-byte with translator.py.

Converts cleaned flat JSONL datasets (train_sft.jsonl / val_sft.jsonl) into
training-ready ChatML/messages JSONL files matching ScanFlow Studio's live
Hy-MT3 prompt format, with chapter-level 50/50 zh-Hans <-> zh-Hant balancing,
glossary injection, and rolling dialogue context windows.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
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

from translator import (  # noqa: E402
    DEFAULT_CTX_WINDOW,
    DEFAULT_MAX_CTX_CHARS,
    PUNCT_STRIP_RE,
    build_hy_mt_prompt,
    is_dialogue_context_worthy,
    normalize_glossary_dict,
)

DEFAULT_INPUT_DIR = "data/training_data_2_final"
DEFAULT_OUTPUT_DIR = "data/training_data_2_sft_ready"
DEFAULT_GLOSSARY_ROOT = "data/training_data_2_ar/training_data_2"
MANHWA_DATA_LOCATION_FILE = Path("data/manhwa_data_location.txt")
MAX_NOVEL_TOTAL_TOKENS = 2048
NOVEL_CTX_CHAR_STEPS = (600, 400, 250, 150, 0)

ARABIC_PRESENT_RE = re.compile(r"[\u0600-\u06FF]")
CJK_HANGUL_KANA_RE = re.compile(
    r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F]"
)
_TANWIN_FATH_ALIF_RE = re.compile(r"(?<=[\u0621-\u064A\u0651])\u0627\u064B")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_ELLIPSIS_4_PLUS_RE = re.compile(r"\.{4,}")
_ELLIPSIS_2_RE = re.compile(r"(?<!\.)\.\.(?!\.)")

_CJK_HANGUL_TOK_RE = CJK_HANGUL_KANA_RE
_ARABIC_TOK_RE = ARABIC_PRESENT_RE


def check_pre_sft_drop_reason(row: Dict[str, Any]) -> Optional[str]:
    """Return a drop reason tag if the row fails pre-SFT sanity checks, else None."""
    text = str(row.get("text") or "").strip()
    ar = str(row.get("ar") or "").strip()
    if not text or not ar:
        return "empty_text_or_ar"
    if not ARABIC_PRESENT_RE.search(ar):
        return "no_arabic_in_ar"
    if CJK_HANGUL_KANA_RE.search(ar):
        return "cjk_hangul_leak_ar"
    return None


def normalize_arabic_ortho(ar: str) -> str:
    """Apply light, safe Arabic orthographic normalization while preserving all diacritics."""
    s = _MULTI_SPACE_RE.sub(" ", str(ar)).strip()
    s = _ELLIPSIS_4_PLUS_RE.sub("...", s)
    s = _ELLIPSIS_2_RE.sub("...", s)
    s = _TANWIN_FATH_ALIF_RE.sub("\u064B\u0627", s)
    return s


def _normalize_gender(raw_gender: Any) -> str:
    g = str(raw_gender or "").strip().lower()
    if g in ("m", "male"):
        return "male"
    if g in ("f", "female"):
        return "female"
    return ""


def _parse_single_glossary(data: Any) -> Dict[str, Any]:
    """Convert either structured-list or dict glossary JSON to translator.py flat format."""
    if not isinstance(data, dict):
        return {}

    has_list_schema = any(
        isinstance(data.get(k), list) for k in ("characters", "places_orgs", "terms_skills")
    )
    if not has_list_schema:
        return normalize_glossary_dict(data)

    flat: Dict[str, Any] = {}
    for section in ("characters", "places_orgs", "terms_skills"):
        items = data.get(section)
        if not isinstance(items, list):
            continue
        for entry in items:
            if not isinstance(entry, dict):
                continue
            src = str(entry.get("src") or "").strip()
            ar = str(entry.get("ar") or "").strip()
            if not src or not ar:
                continue
            gender = _normalize_gender(entry.get("gender")) if section == "characters" else ""
            if gender:
                flat[src] = {"ar": ar, "gender": gender}
            else:
                # Don't overwrite an existing gendered entry with an ungendered one
                if src not in flat or not isinstance(flat[src], dict):
                    flat[src] = ar
    return flat


def resolve_glossary_root(glossary_root_arg: str) -> Optional[Path]:
    """Resolve glossary root, falling back to data/manhwa_data_location.txt for the default path."""
    explicit = Path(glossary_root_arg)
    if explicit.exists():
        return explicit

    is_default = (
        glossary_root_arg.replace("\\", "/").rstrip("/") == DEFAULT_GLOSSARY_ROOT
    )
    if is_default and MANHWA_DATA_LOCATION_FILE.exists():
        lines = [
            ln.strip()
            for ln in MANHWA_DATA_LOCATION_FILE.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        if lines:
            fallback = Path(lines[0]) / "training_data_2_ar" / "training_data_2"
            if fallback.exists():
                print(
                    f"[info] Default glossary root not found; auto-discovered: {fallback}",
                    file=sys.stderr,
                )
                return fallback

    print(
        f"[warn] Glossary root not found: {glossary_root_arg} (proceeding without glossaries)",
        file=sys.stderr,
    )
    return None


def load_series_glossaries(glossary_root: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """Auto-discover glossary.json files under glossary_root keyed by series name."""
    glossaries: Dict[str, Dict[str, Any]] = {}
    if glossary_root is None or not glossary_root.exists():
        return glossaries

    for path in sorted(glossary_root.rglob("glossary.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[warn] Skipping unreadable glossary {path}: {exc}", file=sys.stderr)
            continue
        series_key = ""
        if isinstance(data, dict):
            series_key = str(data.get("series") or "").strip()
        if not series_key:
            series_key = path.parent.name
        parsed = _parse_single_glossary(data)
        if parsed:
            glossaries[series_key] = parsed
    return glossaries


def convert_glossary_keys(glossary: Dict[str, Any], converter: opencc.OpenCC) -> Dict[str, Any]:
    """Convert Chinese glossary source keys using the same OpenCC converter as the chapter."""
    if not glossary:
        return {}
    converted: Dict[str, Any] = {}
    for key, val in glossary.items():
        new_key = converter.convert(str(key))
        if new_key in converted:
            existing = converted[new_key]
            existing_has_gender = isinstance(existing, dict) and existing.get("gender") in ("male", "female")
            new_has_gender = isinstance(val, dict) and val.get("gender") in ("male", "female")
            if existing_has_gender and not new_has_gender:
                continue
        converted[new_key] = val
    return converted


def _char_diffs(a: str, b: str) -> int:
    return sum(1 for x, y in zip(a, b) if x != y) + abs(len(a) - len(b))


def detect_zh_chapter_script(
    texts: Sequence[str],
    t2s: opencc.OpenCC,
    s2t: opencc.OpenCC,
) -> str:
    """Detect whether a Chinese chapter is predominantly 'hant' or 'hans'."""
    joined = "\n".join(texts)
    if not joined:
        return "hans"
    d_t2s = _char_diffs(joined, t2s.convert(joined))
    d_s2t = _char_diffs(joined, s2t.convert(joined))
    return "hant" if d_t2s > d_s2t else "hans"


def plan_zh_chapter_scripts(
    chapters_meta: Sequence[Tuple[Tuple[str, str], str, str, int]],
    target_hans_ratio: float,
    seed: int,
) -> Dict[Tuple[str, str], Tuple[str, str, bool]]:
    """Deterministically assign zh chapters to 'hans'/'hant', stratified by category.

    Args:
        chapters_meta: Sequence of (chap_key, category, orig_script, row_count).
        target_hans_ratio: Target fraction of zh rows in Simplified Chinese (0.0..1.0).
        seed: RNG seed for deterministic shuffling.

    Returns:
        Mapping chap_key -> (orig_script, target_script, converted_bool).
    """
    if not chapters_meta:
        return {}

    rng = random.Random(seed)
    target_ratio = max(0.0, min(1.0, float(target_hans_ratio)))

    by_cat: Dict[str, List[Tuple[Tuple[str, str], str, int]]] = defaultdict(list)
    for chap_key, cat, orig_script, row_count in chapters_meta:
        by_cat[str(cat or "unknown")].append((chap_key, orig_script, row_count))

    assignments: Dict[Tuple[str, str], Tuple[str, str, bool]] = {}
    for cat in sorted(by_cat.keys()):
        items = sorted(by_cat[cat], key=lambda x: x[0])
        cat_total = sum(rc for _, _, rc in items)
        cat_target = round(cat_total * target_ratio)
        cat_hans = sum(rc for _, s, rc in items if s == "hans")

        # Determine whether we need more hans or more hant in this category
        need_flip_from = "hant" if cat_hans < cat_target else "hans"
        candidates = [it for it in items if it[1] == need_flip_from]
        rng.shuffle(candidates)

        flipped_keys: Set[Tuple[str, str]] = set()
        for chap_key, orig_script, rc in candidates:
            delta = rc if orig_script == "hant" else -rc
            cur_err = abs(cat_hans - cat_target)
            new_err = abs((cat_hans + delta) - cat_target)
            if new_err < cur_err:
                cat_hans += delta
                flipped_keys.add(chap_key)

        for chap_key, orig_script, _rc in items:
            if chap_key in flipped_keys:
                target_script = "hans" if orig_script == "hant" else "hant"
                assignments[chap_key] = (orig_script, target_script, True)
            else:
                assignments[chap_key] = (orig_script, orig_script, False)

    # Global refinement pass across unflipped chapters to get even closer to exact target
    row_counts = {ck: rc for ck, _cat, _s, rc in chapters_meta}
    total_rows = sum(row_counts.values())
    global_target = round(total_rows * target_ratio)
    global_hans = sum(
        row_counts[ck] for ck, (_orig, tgt, _conv) in assignments.items() if tgt == "hans"
    )

    if global_hans != global_target:
        need_flip_from = "hant" if global_hans < global_target else "hans"
        unflipped = sorted(
            ck
            for ck, (_orig, tgt, conv) in assignments.items()
            if not conv and tgt == need_flip_from
        )
        rng.shuffle(unflipped)
        for ck in unflipped:
            orig_script, cur_script, _conv = assignments[ck]
            rc = row_counts[ck]
            delta = rc if cur_script == "hant" else -rc
            if abs((global_hans + delta) - global_target) < abs(global_hans - global_target):
                new_script = "hans" if cur_script == "hant" else "hant"
                assignments[ck] = (orig_script, new_script, new_script != orig_script)
                global_hans += delta

    return assignments


def is_novel_row(row: Dict[str, Any]) -> bool:
    """Return True if the row belongs to a novel / long-prose source."""
    if bool(row.get("is_novel")):
        return True
    series = str(row.get("series") or "").lower()
    canonical = str(row.get("canonical_series") or "").lower()
    return "novel" in series or "novel" in canonical


def is_ctx_worthy_bubble(text: str, is_sfx: bool) -> bool:
    """Return True if a manhwa bubble should be appended to rolling prev_ctx."""
    if is_sfx:
        return False
    stripped = str(text or "").strip()
    if not stripped:
        return False
    if not is_dialogue_context_worthy(stripped):
        return False
    core = PUNCT_STRIP_RE.sub("", stripped)
    return len(core) > 1


def estimate_tokens(text: str) -> int:
    """Script-aware approximate token count for reporting and budget caps."""
    if not text:
        return 0
    cjk = len(_CJK_HANGUL_TOK_RE.findall(text))
    ar = len(_ARABIC_TOK_RE.findall(text))
    other = max(0, len(text) - cjk - ar)
    return math.ceil(cjk * 1.0 + ar * 0.55 + other * 0.30)


def _format_novel_prompt(
    text: str,
    prev_paragraph: Optional[str],
    ar_text: str,
    chap_glossary: Optional[Dict[str, Any]],
) -> Tuple[str, bool]:
    """Build a unified-header novel prompt with optional 1-paragraph prev_ctx capped at 2048 tokens."""
    ar_toks = estimate_tokens(ar_text)
    if prev_paragraph:
        for cap in NOVEL_CTX_CHAR_STEPS:
            if cap == 0:
                break
            prompt = build_hy_mt_prompt(
                text,
                [prev_paragraph],
                max_ctx_chars=cap,
                glossary=chap_glossary,
                force_unified_prefix=True,
            )
            if estimate_tokens(prompt) + ar_toks <= MAX_NOVEL_TOTAL_TOKENS:
                return prompt, False
    prompt = build_hy_mt_prompt(
        text,
        [],
        max_ctx_chars=0,
        glossary=chap_glossary,
        force_unified_prefix=True,
    )
    overflow = (estimate_tokens(prompt) + ar_toks) > MAX_NOVEL_TOTAL_TOKENS
    return prompt, overflow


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


def _percentile(sorted_vals: Sequence[int], pct: float) -> int:
    if not sorted_vals:
        return 0
    idx = min(len(sorted_vals) - 1, max(0, int(math.ceil(pct * len(sorted_vals))) - 1))
    return sorted_vals[idx]


def _token_stats(vals: Sequence[int]) -> Dict[str, Any]:
    if not vals:
        return {"count": 0, "avg": 0.0, "p95": 0, "max": 0}
    sv = sorted(vals)
    return {
        "count": len(sv),
        "avg": round(sum(sv) / len(sv), 1),
        "p95": _percentile(sv, 0.95),
        "max": sv[-1],
    }


def _pct(num: int, den: int) -> str:
    return f"{(100.0 * num / den):.2f}%" if den > 0 else "0.00%"


def format_split(
    split_name: str,
    raw_rows: Sequence[Dict[str, Any]],
    glossaries: Dict[str, Dict[str, Any]],
    *,
    ctx_window: int,
    max_ctx_chars: int,
    standalone_ratio: float,
    zh_script_balance: float,
    seed: int,
    t2s: opencc.OpenCC,
    s2t: opencc.OpenCC,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Filter, balance zh scripts, build prompts, and compute stats for one split."""
    kept_rows: List[Dict[str, Any]] = []
    dropped_rows: List[Dict[str, Any]] = []
    drop_counts: Counter[str] = Counter()

    for row in raw_rows:
        reason = check_pre_sft_drop_reason(row)
        if reason is not None:
            drop_counts[reason] += 1
            dropped_rows.append({"split": split_name, "drop_reason": reason, **row})
            continue
        kept_rows.append(row)

    # Group by (series, chapter) preserving original reading order
    chapters: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    chapter_order: List[Tuple[str, str]] = []
    for row in kept_rows:
        key = (str(row.get("series") or ""), str(row.get("chapter") or ""))
        if key not in chapters:
            chapter_order.append(key)
        chapters[key].append(row)

    # Detect and plan chapter-level zh script balancing
    zh_chapters_meta: List[Tuple[Tuple[str, str], str, str, int]] = []
    zh_before_rows = Counter()
    zh_before_chaps = Counter()
    for chap_key in chapter_order:
        chap_rows = chapters[chap_key]
        if any(str(r.get("lang") or "").lower() == "zh" for r in chap_rows):
            zh_texts = [
                str(r.get("text") or "")
                for r in chap_rows
                if str(r.get("lang") or "").lower() == "zh"
            ]
            orig_script = detect_zh_chapter_script(zh_texts, t2s, s2t)
            cat_counts = Counter(str(r.get("category") or "unknown") for r in chap_rows)
            dom_cat = cat_counts.most_common(1)[0][0]
            zh_chapters_meta.append((chap_key, dom_cat, orig_script, len(zh_texts)))
            zh_before_rows[orig_script] += len(zh_texts)
            zh_before_chaps[orig_script] += 1

    split_seed = seed if split_name == "train" else seed + 1009
    zh_plan = plan_zh_chapter_scripts(zh_chapters_meta, zh_script_balance, split_seed)

    zh_after_rows = Counter()
    zh_after_chaps = Counter()
    zh_converted_chaps = 0
    for ck, (_orig, tgt, conv) in zh_plan.items():
        zh_after_chaps[tgt] += 1
        if conv:
            zh_converted_chaps += 1

    rng = random.Random(split_seed + 7919)
    formatted: List[Dict[str, Any]] = []
    canonical_series: Set[str] = set()
    has_ctx_count = 0
    has_glossary_count = 0
    manhwa_tokens: List[int] = []
    novel_tokens: List[int] = []
    novel_overflow_count = 0
    series_with_glossary: Set[str] = set()

    for chap_key in chapter_order:
        series_name, chapter_name = chap_key
        chap_rows = chapters[chap_key]
        base_glossary = glossaries.get(series_name)
        if base_glossary:
            series_with_glossary.add(series_name)

        zh_info = zh_plan.get(chap_key)
        converter: Optional[opencc.OpenCC] = None
        if zh_info is not None:
            _orig_s, target_s, converted = zh_info
            if converted:
                converter = t2s if target_s == "hans" else s2t
        else:
            target_s, converted = None, False

        chap_glossary = (
            convert_glossary_keys(base_glossary, converter)
            if (base_glossary and converter is not None)
            else base_glossary
        )

        dialogue_history: List[str] = []
        for row in chap_rows:
            raw_text = str(row.get("text") or "").strip()
            lang = str(row.get("lang") or "").lower()
            is_zh = lang == "zh"
            row_zh_script: Optional[str] = None
            row_zh_converted = False

            if is_zh and zh_info is not None:
                row_zh_script = target_s
                row_zh_converted = converted
                zh_after_rows[row_zh_script] += 1
                text = converter.convert(raw_text) if converter is not None else raw_text
            else:
                text = raw_text

            ar_norm = normalize_arabic_ortho(str(row.get("ar") or ""))
            is_novel = is_novel_row(row)
            is_sfx = bool(row.get("is_sfx", False))
            canon = str(row.get("canonical_series") or series_name)
            canonical_series.add(canon)

            if is_novel:
                use_ctx = bool(dialogue_history) and (rng.random() >= standalone_ratio)
                prev_para = dialogue_history[-1] if use_ctx else None
                user_prompt, overflow = _format_novel_prompt(
                    text, prev_para, ar_norm, chap_glossary
                )
                if overflow:
                    novel_overflow_count += 1
                if text:
                    dialogue_history.append(text)
            else:
                use_ctx = (
                    ctx_window > 0
                    and bool(dialogue_history)
                    and (rng.random() >= standalone_ratio)
                )
                cur_ctx = dialogue_history[-ctx_window:] if use_ctx else []
                user_prompt = build_hy_mt_prompt(
                    text,
                    cur_ctx,
                    max_ctx_chars=max_ctx_chars,
                    glossary=chap_glossary,
                    force_unified_prefix=True,
                )
                if is_ctx_worthy_bubble(text, is_sfx):
                    dialogue_history.append(text)

            has_ctx = "上文：\n" in user_prompt
            has_glossary = "术语参考：\n" in user_prompt
            if has_ctx:
                has_ctx_count += 1
            if has_glossary:
                has_glossary_count += 1

            total_toks = estimate_tokens(user_prompt) + estimate_tokens(ar_norm)
            if is_novel:
                novel_tokens.append(total_toks)
            else:
                manhwa_tokens.append(total_toks)

            formatted.append(
                {
                    "messages": [
                        {"role": "user", "content": user_prompt},
                        {"role": "assistant", "content": ar_norm},
                    ],
                    "meta": {
                        "id": str(row.get("id") or ""),
                        "series": series_name,
                        "canonical_series": canon,
                        "chapter": chapter_name,
                        "lang": lang,
                        "zh_script": row_zh_script,
                        "zh_converted": row_zh_converted,
                        "category": str(row.get("category") or "unknown"),
                        "has_ctx": has_ctx,
                        "has_glossary": has_glossary,
                        "is_novel": is_novel,
                        "is_sfx": is_sfx,
                    },
                }
            )

    stats = {
        "split": split_name,
        "input_rows": len(raw_rows),
        "output_rows": len(formatted),
        "dropped_rows": len(dropped_rows),
        "drop_counts": dict(drop_counts),
        "canonical_series": sorted(canonical_series),
        "chapters": len(chapter_order),
        "series_with_glossary": len(series_with_glossary),
        "has_ctx": has_ctx_count,
        "standalone": len(formatted) - has_ctx_count,
        "has_glossary": has_glossary_count,
        "zh_before_rows": dict(zh_before_rows),
        "zh_before_chaps": dict(zh_before_chaps),
        "zh_after_rows": dict(zh_after_rows),
        "zh_after_chaps": dict(zh_after_chaps),
        "zh_converted_chaps": zh_converted_chaps,
        "manhwa_tokens": _token_stats(manhwa_tokens),
        "novel_tokens": _token_stats(novel_tokens),
        "novel_overflow_count": novel_overflow_count,
    }
    return formatted, dropped_rows, stats


def _pick_examples(
    train_records: Sequence[Dict[str, Any]],
    val_records: Sequence[Dict[str, Any]],
) -> List[Tuple[str, Dict[str, Any]]]:
    """Select the 5 canonical showcase examples."""
    pool = list(train_records) + list(val_records)
    specs = [
        ("1. KR w/ ctx", lambda m: m["lang"] == "kr" and not m["is_novel"] and m["has_ctx"]),
        (
            "2. ZH-Hans w/ ctx",
            lambda m: m["lang"] == "zh" and m["zh_script"] == "hans" and not m["is_novel"] and m["has_ctx"],
        ),
        (
            "3. ZH-Hant w/ glossary",
            lambda m: m["lang"] == "zh" and m["zh_script"] == "hant" and not m["is_novel"] and m["has_glossary"],
        ),
        (
            "4. EN standalone",
            lambda m: m["lang"] == "en" and not m["is_novel"] and not m["has_ctx"],
        ),
        ("5. Novel", lambda m: m["is_novel"]),
    ]
    picked: List[Tuple[str, Dict[str, Any]]] = []
    for label, pred in specs:
        match = next((r for r in pool if pred(r["meta"])), None)
        if match is not None:
            picked.append((label, match))
    return picked


def build_report(
    train_stats: Dict[str, Any],
    val_stats: Dict[str, Any],
    overlap_series: Sequence[str],
    glossary_root: Optional[Path],
    num_glossaries: int,
    examples: Sequence[Tuple[str, Dict[str, Any]]],
    args: argparse.Namespace,
) -> str:
    """Render the Markdown summary report."""
    lines: List[str] = [
        "# SFT Dataset Formatting Report",
        "",
        "## Configuration",
        f"- Input dir: `{args.input_dir}`",
        f"- Output dir: `{args.output_dir}`" + (" *(dry-run)*" if args.dry_run else ""),
        f"- Glossary root: `{glossary_root}` ({num_glossaries} glossaries loaded)",
        f"- Context window: `{args.ctx_window}` | Max ctx chars: `{args.max_ctx_chars}`",
        f"- Standalone ratio: `{args.standalone_ratio:.2f}` | ZH target hans ratio: `{args.zh_script_balance:.2f}` | Seed: `{args.seed}`",
        "",
        "## Split Summary & Integrity",
        "| Metric | Train | Val |",
        "|---|---:|---:|",
        f"| Input rows | {train_stats['input_rows']:,} | {val_stats['input_rows']:,} |",
        f"| Dropped (pre-SFT leaks) | {train_stats['dropped_rows']:,} | {val_stats['dropped_rows']:,} |",
        f"| Output rows | {train_stats['output_rows']:,} | {val_stats['output_rows']:,} |",
        f"| Chapters | {train_stats['chapters']:,} | {val_stats['chapters']:,} |",
        f"| Unique `canonical_series` | {len(train_stats['canonical_series']):,} | {len(val_stats['canonical_series']):,} |",
        f"| Series w/ glossary | {train_stats['series_with_glossary']:,} | {val_stats['series_with_glossary']:,} |",
        "",
        f"- **Canonical series Train/Val overlap:** `{len(overlap_series)}` (assertion PASSED: `0` overlap)",
        f"- **Dropped breakdown (Train):** `{json.dumps(train_stats['drop_counts'], ensure_ascii=False)}`",
        f"- **Dropped breakdown (Val):** `{json.dumps(val_stats['drop_counts'], ensure_ascii=False)}`",
        "",
        "## Chinese Script Balancing (`zh-Hans` vs `zh-Hant`)",
    ]

    for st in (train_stats, val_stats):
        b_hans = st["zh_before_rows"].get("hans", 0)
        b_hant = st["zh_before_rows"].get("hant", 0)
        b_tot = b_hans + b_hant
        a_hans = st["zh_after_rows"].get("hans", 0)
        a_hant = st["zh_after_rows"].get("hant", 0)
        a_tot = a_hans + a_hant
        b_ch_hans = st["zh_before_chaps"].get("hans", 0)
        b_ch_hant = st["zh_before_chaps"].get("hant", 0)
        a_ch_hans = st["zh_after_chaps"].get("hans", 0)
        a_ch_hant = st["zh_after_chaps"].get("hant", 0)
        lines.extend(
            [
                f"### {st['split'].capitalize()} (chapters converted: `{st['zh_converted_chaps']}`)",
                "| Stage | `zh-Hans` rows (ch) | `zh-Hant` rows (ch) | `zh-Hans` % | `zh-Hant` % | Total ZH rows |",
                "|---|---:|---:|---:|---:|---:|",
                f"| Before | {b_hans:,} ({b_ch_hans}) | {b_hant:,} ({b_ch_hant}) | {_pct(b_hans, b_tot)} | {_pct(b_hant, b_tot)} | {b_tot:,} |",
                f"| After  | {a_hans:,} ({a_ch_hans}) | {a_hant:,} ({a_ch_hant}) | {_pct(a_hans, a_tot)} | {_pct(a_hant, a_tot)} | {a_tot:,} |",
                "",
            ]
        )

    lines.extend(
        [
            "## Context & Glossary Injection",
            "| Split | With `prev_ctx` | Standalone | With `术语参考：` |",
            "|---|---:|---:|---:|",
        ]
    )
    for st in (train_stats, val_stats):
        tot = st["output_rows"]
        lines.append(
            f"| {st['split'].capitalize()} | {st['has_ctx']:,} ({_pct(st['has_ctx'], tot)}) "
            f"| {st['standalone']:,} ({_pct(st['standalone'], tot)}) "
            f"| {st['has_glossary']:,} ({_pct(st['has_glossary'], tot)}) |"
        )

    lines.extend(
        [
            "",
            "## Estimated Token Length Distribution (`user + assistant`)",
            "| Split | Domain | Rows | Avg | P95 | Max | Over 2048 |",
            "|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    for st in (train_stats, val_stats):
        mt = st["manhwa_tokens"]
        nt = st["novel_tokens"]
        lines.append(
            f"| {st['split'].capitalize()} | Manhwa | {mt['count']:,} | {mt['avg']} | {mt['p95']} | {mt['max']} | - |"
        )
        lines.append(
            f"| {st['split'].capitalize()} | Novels | {nt['count']:,} | {nt['avg']} | {nt['p95']} | {nt['max']} | {st['novel_overflow_count']} |"
        )

    lines.extend(["", "## Sample Formatted Prompts", ""])
    for label, rec in examples:
        meta = rec["meta"]
        user_msg = rec["messages"][0]["content"]
        asst_msg = rec["messages"][1]["content"]
        lines.extend(
            [
                f"### {label}",
                f"Meta: `series={meta['series']}` `chapter={meta['chapter']}` `id={meta['id']}` "
                f"`lang={meta['lang']}` `zh_script={meta['zh_script']}` `zh_converted={meta['zh_converted']}` "
                f"`has_ctx={meta['has_ctx']}` `has_glossary={meta['has_glossary']}` `is_novel={meta['is_novel']}`",
                "",
                "**user:**",
                "```text",
                user_msg,
                "```",
                "",
                "**assistant:**",
                "```text",
                asst_msg,
                "```",
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Format cleaned flat SFT dataset into ScanFlow Studio Hy-MT3 ChatML JSONL."
    )
    parser.add_argument("--input-dir", default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--glossary-root", default=DEFAULT_GLOSSARY_ROOT)
    parser.add_argument("--ctx-window", type=int, default=DEFAULT_CTX_WINDOW)
    parser.add_argument("--max-ctx-chars", type=int, default=DEFAULT_MAX_CTX_CHARS)
    parser.add_argument("--standalone-ratio", type=float, default=0.30)
    parser.add_argument("--zh-script-balance", type=float, default=0.50)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)

    train_path = input_dir / "train_sft.jsonl"
    val_path = input_dir / "val_sft.jsonl"
    if not train_path.exists() or not val_path.exists():
        print(f"[error] Missing train_sft.jsonl or val_sft.jsonl in {input_dir}", file=sys.stderr)
        return 1

    glossary_root = resolve_glossary_root(args.glossary_root)
    glossaries = load_series_glossaries(glossary_root)
    print(f"[info] Loaded {len(glossaries)} series glossaries from {glossary_root}")

    t2s = opencc.OpenCC("t2s")
    s2t = opencc.OpenCC("s2t")

    train_raw = _read_jsonl(train_path)
    val_raw = _read_jsonl(val_path)

    train_records, train_dropped, train_stats = format_split(
        "train",
        train_raw,
        glossaries,
        ctx_window=args.ctx_window,
        max_ctx_chars=args.max_ctx_chars,
        standalone_ratio=args.standalone_ratio,
        zh_script_balance=args.zh_script_balance,
        seed=args.seed,
        t2s=t2s,
        s2t=s2t,
    )
    val_records, val_dropped, val_stats = format_split(
        "val",
        val_raw,
        glossaries,
        ctx_window=args.ctx_window,
        max_ctx_chars=args.max_ctx_chars,
        standalone_ratio=args.standalone_ratio,
        zh_script_balance=args.zh_script_balance,
        seed=args.seed,
        t2s=t2s,
        s2t=s2t,
    )

    overlap = sorted(set(train_stats["canonical_series"]) & set(val_stats["canonical_series"]))
    if overlap:
        raise AssertionError(
            f"canonical_series overlap detected between train and val ({len(overlap)}): {overlap[:10]}"
        )

    all_dropped = train_dropped + val_dropped
    examples = _pick_examples(train_records, val_records)
    report = build_report(
        train_stats,
        val_stats,
        overlap,
        glossary_root,
        len(glossaries),
        examples,
        args,
    )

    if args.dry_run:
        print(report)
        print("[info] Dry-run complete; no files written.")
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)
    _write_jsonl(output_dir / "train_chat.jsonl", train_records)
    _write_jsonl(output_dir / "val_chat.jsonl", val_records)
    _write_jsonl(output_dir / "dropped_pre_sft.jsonl", all_dropped)
    (output_dir / "sft_format_report.md").write_text(report, encoding="utf-8")

    print(
        f"[ok] Wrote {len(train_records):,} train, {len(val_records):,} val, "
        f"{len(all_dropped):,} dropped, and sft_format_report.md to {output_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
