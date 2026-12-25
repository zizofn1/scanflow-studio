"""Regenerate glossaries for ALL site manhwa in data/captures/ AND audit unseen data/auto_dataset/ series.

Safety:
  - Backs up existing site glossaries once into benchmarks/reports/glossary_backups/.
  - NEVER modifies non-site reference glossaries in glossaries/ (e.g. omniscient_reader.json, weak_hero.json, etc.).
  - Writes private 18+ series exclusively to glossaries/private/ via vault.write_json_locked().
  - Writes unseen auto_dataset/ audit results ONLY to benchmarks/reports/glossary_audit_report.json.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import vault
from core.glossary_extractor import extract_glossary_for_chapters, normalize_dedupe_key
from core.llama_manager import ensure_llm_running
from core.pipeline_runtime import parse_ch_num_simple
from core.storage import atomic_write_json, safe_segment
from gliner_ner.engine import detect_bubbles_lang, word_zipf
from gliner_ner.postprocess import _FINITE_CLAUSE_VERB_RE, _has_irregular_mixed_case
from routers.glossaries import _glossary_file_for, is_private_site

CAPTURES_DIR = REPO_ROOT / "data" / "captures"
AUTO_DATASET_DIR = REPO_ROOT / "data" / "auto_dataset"
BACKUP_DIR = REPO_ROOT / "benchmarks" / "reports" / "glossary_backups"
REPORT_PATH = REPO_ROOT / "benchmarks" / "reports" / "glossary_audit_report.json"

UNSEEN_DATASET_SERIES: List[str] = [
    "absolute_sword_sense",
    "academys_genius_swordmaster",
    "best_teacher_baek",
    "a_spell_for_a_smith",
    "age_matters",
    "a_certain_wizards_restaurant_kr",
    "black_haired_british_doctor_kr",
    "baek_clan_sickly_young_master_zh",
    "billionaires_heir_zh",
]

_LATIN_LEAK_RE = re.compile(r"[A-Za-z]")
_CJK_LEAK_RE = re.compile(r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]")
_AR_HYPHEN_RE = re.compile(r"[\u0600-\u06FF]-[\u0600-\u06FF]")
_FEM_TITLE_AR_RE = re.compile(r"^(?:الكونتيسة|الدوقة|البارونة|الأميرة|الملكة|الإمبراطورة|الفيكونتيسة|السيدة)\b")
_MASC_TITLE_AR_RE = re.compile(r"^(?:الكونت|الدوق|البارون|الأمير|الملك|الإمبراطور|الفيكونت|اللورد|السير)\b")


def _canonicalize_site_series(raw_series: str, folder_name: str) -> str:
    """Normalize duplicate naming variants across captures into a single canonical series name."""
    s = str(raw_series or "").strip()
    if "野蠻人的奇幻生存記" in s or "野蠻人的奇幻生存記" in folder_name:
        return "野蠻人的奇幻生存記"
    if "非官方校園戀人" in s or "非官方校園戀人" in folder_name:
        return "非官方校園戀人"
    if "Drunken_Maniac" in s or "Drunken Maniac" in s or "Drunken_Maniac" in folder_name:
        return "Drunken Maniac"
    if "The_Lazy_Lord_Masters_The_Sword" in s or "The Lazy Lord Masters The Sword" in s:
        return "The Lazy Lord Masters The Sword"
    if "I_Am_the_Strongest_Tran" in s or "I_Am_the_Strongest_Tran" in folder_name:
        return "I Am the Strongest Transcendent"
    if not s:
        s = folder_name.split("—")[0].strip("_ ").replace("_", " ")
    return s


def _load_bubbles_from_capture(ch_dir: Path) -> List[Dict[str, Any]]:
    pages = (
        vault.read_json_locked(ch_dir / "translated_bubbles.json")
        or vault.read_json_locked(ch_dir / "ocr_bubbles.json")
        or []
    )
    out: List[Dict[str, Any]] = []
    for pg in pages:
        if isinstance(pg, dict):
            for b in pg.get("bubbles") or []:
                if isinstance(b, dict) and b.get("text"):
                    out.append(b)
    return out


def collect_site_series() -> Dict[str, Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for d in sorted(CAPTURES_DIR.iterdir()):
        if not d.is_dir():
            continue
        info = vault.read_json_locked(d / "chapter_info.json", {}) or {}
        bubbles = _load_bubbles_from_capture(d)
        if not bubbles:
            continue
        canon = _canonicalize_site_series(info.get("series", ""), d.name)
        is_priv = is_private_site(info.get("url", ""), f"{info.get('title', '')} {d.name} {canon}")
        rec = grouped.setdefault(
            canon,
            {"series": canon, "private": is_priv, "chapters": [], "lang_hint": info.get("lang") or "en"},
        )
        rec["private"] = rec["private"] or is_priv
        ch_num = parse_ch_num_simple(str(info.get("chapter") or ""), str(info.get("title") or ""), d.name)
        rec["chapters"].append((ch_num, d.name, bubbles))
    for rec in grouped.values():
        rec["chapters"].sort(key=lambda t: (t[0], t[1].lower()))
    return grouped


def load_auto_dataset_series(slug: str, max_chapters: int = 6) -> Tuple[List[Tuple[str, List[Dict[str, Any]]]], str]:
    sdir = AUTO_DATASET_DIR / slug
    if not sdir.exists():
        return [], "en"
    batches: List[Tuple[str, List[Dict[str, Any]]]] = []
    lang_hint = "kr" if slug.endswith("_kr") else ("zh" if slug.endswith("_zh") else "en")

    # Case 1: Loose chXX/ocr_bubbles.json
    ch_dirs = sorted(
        [p for p in sdir.iterdir() if p.is_dir() and (p / "ocr_bubbles.json").exists()],
        key=lambda p: p.name,
    )
    for cd in ch_dirs[:max_chapters]:
        try:
            pages = json.loads((cd / "ocr_bubbles.json").read_text(encoding="utf-8"))
        except Exception:
            continue
        bubbles = [
            b
            for pg in pages
            if isinstance(pg, dict)
            for b in (pg.get("bubbles") or [])
            if isinstance(b, dict) and b.get("text")
        ]
        if bubbles:
            batches.append((f"{slug}/{cd.name}", bubbles))

    # Case 2: .zip archives containing ocr_bubbles.json
    if not batches:
        zips = sorted(sdir.glob("*.zip"))
        for zp in zips[:max_chapters]:
            try:
                with zipfile.ZipFile(zp) as zf:
                    if "ocr_bubbles.json" not in zf.namelist():
                        continue
                    pages = json.loads(zf.read("ocr_bubbles.json").decode("utf-8"))
                bubbles = [
                    b
                    for pg in pages
                    if isinstance(pg, dict)
                    for b in (pg.get("bubbles") or [])
                    if isinstance(b, dict) and b.get("text")
                ]
                if bubbles:
                    batches.append((f"{slug}/{zp.stem}", bubbles))
            except Exception:
                continue
    return batches, lang_hint


def audit_glossary_entries(entries: Dict[str, Dict[str, Any]], lang: str) -> List[Dict[str, str]]:
    """Flag potential extraction, typing, gender, or Arabic translation defects."""
    flags: List[Dict[str, str]] = []
    seen_norm: Dict[str, str] = {}
    for term, e in entries.items():
        if not isinstance(e, dict):
            continue
        ar = str(e.get("ar") or "").strip()
        typ = str(e.get("type") or "").lower()
        gender = str(e.get("gender") or "N/A").upper()
        words = term.split()

        if not ar:
            flags.append({"term": term, "kind": "missing_ar", "detail": "empty Arabic"})
        else:
            if _LATIN_LEAK_RE.search(ar):
                flags.append({"term": term, "kind": "latin_leak", "detail": ar})
            if _CJK_LEAK_RE.search(ar):
                flags.append({"term": term, "kind": "cjk_leak", "detail": ar})
            if _AR_HYPHEN_RE.search(ar):
                flags.append({"term": term, "kind": "ar_hyphen", "detail": ar})
            if gender == "M" and _FEM_TITLE_AR_RE.match(ar):
                flags.append({"term": term, "kind": "gender_ar_mismatch", "detail": f"M vs {ar}"})
            if gender == "F" and _MASC_TITLE_AR_RE.match(ar):
                flags.append({"term": term, "kind": "gender_ar_mismatch", "detail": f"F vs {ar}"})

        if lang == "en":
            if any(_has_irregular_mixed_case(w) for w in words):
                flags.append({"term": term, "kind": "mixed_case_sfx", "detail": term})
            for w in words:
                wl = re.sub(r"[^a-z]", "", w.lower())
                mt = re.match(r"^the([a-z]{3,})$", wl)
                if mt and word_zipf(wl, "en") == 0.0 and word_zipf(mt.group(1), "en") >= 3.5:
                    flags.append({"term": term, "kind": "glued_the", "detail": w})
            if len(words) >= 2 and _FINITE_CLAUSE_VERB_RE.search(term):
                flags.append({"term": term, "kind": "clause_verb", "detail": term})
            if len(words) == 1 and typ != "character" and word_zipf(term, "en") >= 3.6:
                flags.append({"term": term, "kind": "common_word_1w", "detail": f"zipf={word_zipf(term,'en'):.2f} ({typ})"})
            if len(words) == 1 and typ == "character" and word_zipf(term, "en") >= 4.5:
                flags.append({"term": term, "kind": "common_word_char", "detail": f"zipf={word_zipf(term,'en'):.2f}"})

        nk = normalize_dedupe_key(term)
        if nk in seen_norm:
            flags.append({"term": term, "kind": "duplicate_key", "detail": seen_norm[nk]})
        else:
            seen_norm[nk] = term
    return flags


def backup_existing_glossary(g_path: Path) -> None:
    if not g_path.exists():
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    rel_tag = "private_" if "private" in g_path.parts else "public_"
    dst = BACKUP_DIR / f"{rel_tag}{g_path.name}"
    if not dst.exists():
        shutil.copy2(g_path, dst)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-dataset", action="store_true")
    parser.add_argument("--only-site", type=str, default="")
    parser.add_argument("--max-site-ch", type=int, default=0, help="0 = all chapters")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()

    print("Ensuring Hy-MT3 llama-server is online on port 8080...", flush=True)
    llm_info = ensure_llm_running(timeout=90.0)
    print(f"  LLM ready: {llm_info}", flush=True)

    site_series = collect_site_series()
    print(f"\nFound {len(site_series)} site series with OCR/vault data.", flush=True)

    report: Dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "site_series": {},
        "unseen_dataset": {},
    }

    for s_name, rec in sorted(site_series.items()):
        if args.only_site and args.only_site.lower() not in s_name.lower():
            continue
        ch_list = rec["chapters"]
        if args.max_site_ch > 0:
            ch_list = ch_list[: args.max_site_ch]
        batches = [(name, bs) for _num, name, bs in ch_list]
        det_lang = detect_bubbles_lang([b for _, bs in batches for b in bs[:25]], fallback=rec["lang_hint"])
        g_path, is_priv = _glossary_file_for(s_name, force_private=rec["private"])

        t0 = time.perf_counter()
        print(f"\n[SITE] {s_name} | ch={len(batches)} | lang={det_lang} | priv={is_priv} -> {g_path.name}", flush=True)
        res = extract_glossary_for_chapters(
            s_name,
            batches,
            existing_glossary={},
            lang=det_lang,
            persist_quarantine=False,
            ensure_hymt=True,
        )
        dt = round(time.perf_counter() - t0, 1)
        draft = res.get("draft_entries") or {}
        clean_out: Dict[str, Dict[str, Any]] = {
            term: {
                "ar": str(e.get("ar") or ""),
                "type": str(e.get("type") or "title"),
                "gender": str(e.get("gender") or "N/A"),
                "aliases": list(e.get("aliases") or []),
            }
            for term, e in draft.items()
        }

        if not args.no_write:
            backup_existing_glossary(g_path)
            if is_priv:
                vault.write_json_locked(g_path, clean_out)
            else:
                atomic_write_json(g_path, clean_out)

        flags = audit_glossary_entries(clean_out, det_lang)
        print(
            f"  Done in {dt}s | engine={res.get('engine')} | entries={len(clean_out)} | flags={len(flags)}",
            flush=True,
        )
        if flags:
            for fl in flags[:8]:
                print(f"    FLAG [{fl['kind']}] {fl['term']}: {fl['detail']}", flush=True)
        report["site_series"][s_name] = {
            "path": str(g_path.resolve().relative_to(REPO_ROOT.resolve())),
            "private": is_priv,
            "chapters": len(batches),
            "lang": det_lang,
            "elapsed_s": dt,
            "entry_count": len(clean_out),
            "flag_count": len(flags),
            "flags": flags,
            "entries": clean_out,
        }

    if not args.skip_dataset and not args.only_site:
        print("\n=== AUDITING UNSEEN data/auto_dataset/ SERIES ===", flush=True)
        for slug in UNSEEN_DATASET_SERIES:
            batches, l_hint = load_auto_dataset_series(slug, max_chapters=6)
            if not batches:
                print(f"  [SKIP] {slug} (no readable bubbles)", flush=True)
                continue
            det_lang = detect_bubbles_lang([b for _, bs in batches for b in bs[:25]], fallback=l_hint)
            t0 = time.perf_counter()
            print(f"\n[DATASET] {slug} | ch={len(batches)} | lang={det_lang}", flush=True)
            res = extract_glossary_for_chapters(
                slug,
                batches,
                existing_glossary={},
                lang=det_lang,
                persist_quarantine=False,
                ensure_hymt=True,
            )
            dt = round(time.perf_counter() - t0, 1)
            draft = res.get("draft_entries") or {}
            clean_out = {
                term: {
                    "ar": str(e.get("ar") or ""),
                    "type": str(e.get("type") or "title"),
                    "gender": str(e.get("gender") or "N/A"),
                    "aliases": list(e.get("aliases") or []),
                }
                for term, e in draft.items()
            }
            flags = audit_glossary_entries(clean_out, det_lang)
            print(f"  Done in {dt}s | entries={len(clean_out)} | flags={len(flags)}", flush=True)
            if flags:
                for fl in flags[:8]:
                    print(f"    FLAG [{fl['kind']}] {fl['term']}: {fl['detail']}", flush=True)
            report["unseen_dataset"][slug] = {
                "chapters": len(batches),
                "lang": det_lang,
                "elapsed_s": dt,
                "entry_count": len(clean_out),
                "flag_count": len(flags),
                "flags": flags,
                "entries": clean_out,
            }

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nFull audit report saved -> {REPORT_PATH}", flush=True)


if __name__ == "__main__":
    main()
