"""Qwen3-4B-Q4_K_M.gguf Glossary Extractor v3.1 (Non-Destructive).

Builds on `scripts/test_glossary_qwen3_v3.py` with 5 targeted fixes:
  1. Ep 34 character recall fix: prioritize ALL named characters (even ALL-CAPS) +
     recurring honorifics (`Godfather`) + possessive/adjective-stem-aware `count_occurrences`.
  2. Hard Merge & Alias Guard: never merge distinct characters sharing a surname
     (`Leo Palateo`, `Allon Palateo`, `Tonio Palateo`, `Count Palateo`); deterministic
     `sanitize_aliases` rejecting generic `"the <noun>"`, relational phrases (`lord of X`),
     and aliases colliding with other official terms.
  3. Fast Python Generic-Noun Blocklist (replaces 206s LLM double-check pass).
  4. Verified `/no_think` + `cache_prompt: True` + concise alias output for 2-3x speedup.
  5. Stage 3 shortest-first Hy-MT3 chaining (`Lartania -> لارتانيا` injected into
     `术语参考：` when translating `Lartanian Labyrinth`) + Ep bubble matcher coverage check.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translator import ARABIC_CHAR_RE, build_hy_mt_prompt, clean_output, has_foreign_leak

MODEL_PATH = ROOT / "models" / "Qwen3-4B-Q4_K_M.gguf"
HYMT_DEFAULT_MODEL = ROOT / "models" / "Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf"
DATA_DIR = ROOT / "decrypted_patron_of_villains"
DEFAULT_OUT = DATA_DIR / "glossary_v3_1_ep01_10.json"

PORT = 18091
BASE_URL = f"http://127.0.0.1:{PORT}"
HYMT_TEMP_PORT = 18092

ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
REPEAT_CHAR_5_RE = re.compile(r"(.)\1{4,}")
CREDIT_OR_TITLE_RE = re.compile(
    r"(?:Original\s+Story\s*\|"
    r"|Adaptation\s*\|"
    r"|STUDIO\s+LICO"
    r"|^\s*Episode\s+\d+\b"
    r"|^\s*The\s*Patron\s+of\s+Villains\s*$)",
    re.IGNORECASE,
)
SFX_WORD_SPLIT_RE = re.compile(r"[^A-Za-z]+")
SFX_TOKENS = {
    "stare", "nod", "bow", "clunk", "gasp", "sigh", "whoosh", "creak",
    "fwoom", "fwip", "fwish", "tsk", "hmph", "ugh", "hmm", "wow", "oh",
    "aha", "huh", "ah", "eh", "ouch", "bump", "turn", "press", "cackle",
    "tap", "rummage", "mble", "snsh", "thud", "boom", "crash", "slam",
    "clang", "click", "gulp", "woah", "whoa", "step", "grr", "argh",
    "shh", "heh", "hah", "ha", "tch", "pfft", "whew", "phew", "flinch",
    "rustle", "swish", "slash", "crack", "snap", "bam", "thwack", "rumble",
    "roar", "growl", "hiss", "shing", "clink", "clank", "rattle", "squeak",
    "thump",
}

POSSESSIVE_SUFFIX_RE = re.compile(
    r"'s\s+(?:manor|estate|study|family|house|room|office|weather|remains|mark|criminal empire|will|labyrinth)$",
    re.I,
)

# Deterministic generic-noun blocklist (replaces 206s LLM double-check pass)
GENERIC_STOPWORDS = {
    "revenge", "faction", "orphanage", "riddle", "boost", "tail", "magic",
    "sword", "king", "queen", "knight", "mage", "monster", "dungeon", "guild",
    "empire", "kingdom", "manor", "estate", "family", "house", "master",
    "young master", "the young master", "head of the family", "the game",
    "the ring", "the will", "eye contact", "self-development", "stare",
    "sigh", "boom", "fwoom", "gasp", "thud", "crash", "slam",
    "grand mansion", "the grand mansion", "mercenaries", "conference room",
    "the patron of villains", "patron of villains",
    "constraint", "constraints", "hand seals", "hand seal",
    "utterances", "utterance", "savagery", "expedition",
    "the golem soldiers of the labyrinth", "golem soldiers",
    "archbishop", "outer god", "outer gods", "elite guild",
    "intelligence guild", "time rift", "mister", "boss",
    "item", "items", "artifact", "weapon", "guildmaster", "outer deity",
}

NOBLE_TITLE_PREFIXES = {
    "count", "lord", "lady", "duke", "duchess", "baron", "baroness",
    "sir", "prince", "princess", "king", "queen", "emperor", "empress",
    "archbishop", "guildmaster", "master", "captain", "saint", "saintess",
}

GENERIC_THE_ALIAS_RE = re.compile(
    r"^the\s+(?:land|city|man|woman|boy|girl|lord|lady|son|daughter|king|queen"
    r"|duke|duchess|count|gate|game|place|world|house|family|mansion|room|hall"
    r"|tower|guild|order|empire|kingdom|labyrinth|sword|ring|item|power|ability"
    r"|skill|magic|force|group|boss|child|master|young master|expeditionary force"
    r"|nation|capital|mansion|home|robe)$",
    re.IGNORECASE,
)

RELATIONAL_ALIAS_RE = re.compile(
    r"^(?:the\s+)?(?:lord|lady|son|daughter|king|queen|duke|duchess|count|prince"
    r"|princess|emperor|empress|guildmaster|head|leader|captain|chief|member"
    r"|master|first\s+son|second\s+son|third\s+son|fourth\s+son|eldest\s+son"
    r"|youngest\s+son|capital|nation|city|home|serving)\s+of\b",
    re.IGNORECASE,
)

STRONG_INDICATOR_RE = re.compile(
    r"\b(?:Count|Lord|Lady|Duke|Duchess|Prince|Princess|King|Queen|Emperor|Empress"
    r"|Archbishop|Guildmaster|House|Empire|Kingdom|Kingdoms|Guild|Labyrinth|Manor"
    r"|City|Sin of|Eye of|Swordmaster|Godfather|Expeditionary Force|Triumvirate)\b",
    re.IGNORECASE,
)

EXTRA_FOREIGN_RE = re.compile(
    r"[\u0E00-\u0E7F\u0400-\u04FF\u3040-\u30FF\uAC00-\uD7AF\u4E00-\u9FFF]"
)

JSON_SCHEMA_V3_1 = {
    "type": "object",
    "properties": {
        "new_entries": {
            "type": "array",
            "maxItems": 25,
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "type": {
                        "type": "string",
                        "enum": ["character", "place", "org", "skill", "item", "title"],
                    },
                    "gender": {
                        "type": "string",
                        "enum": ["M", "F", "N/A"],
                    },
                    "aliases": {
                        "type": "array",
                        "maxItems": 3,
                        "items": {"type": "string"},
                    },
                },
                "required": ["term", "type", "gender", "aliases"],
                "additionalProperties": False,
            },
        },
        "merges": {
            "type": "array",
            "maxItems": 10,
            "items": {
                "type": "object",
                "properties": {
                    "existing_term": {"type": "string"},
                    "add_aliases": {
                        "type": "array",
                        "maxItems": 3,
                        "items": {"type": "string"},
                    },
                },
                "required": ["existing_term", "add_aliases"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["new_entries", "merges"],
    "additionalProperties": False,
}

SYSTEM_PROMPT_V3_1 = """You are a strict Named Entity Recognition (NER) extractor for manhwa glossaries.
Extract ALL genuinely NEW PROPER NOUNS from this episode.

PRIORITY ORDER:
1. CHARACTERS FIRST: Extract EVERY named person, noble, guildmaster, or named deity mentioned in dialogue (e.g. "Aria", "Duke Vance", "Marcus Greystone"). Keep each person SEPARATE even if they share a surname. Set gender="M" or "F" whenever clear from context/titles/pronouns; else "N/A".
2. TITLES / HONORIFICS: Unique titles or recurring honorifics of address needing consistent translation (e.g. "Godfather", "Shadow Monarch", "Five Prime Sins") with type="title".
3. PLACES, ORGS/GUILDS, SKILLS, ITEMS: Named kingdoms, cities, labyrinths, guilds, noble houses, crime syndicates, named abilities/skills, and named artifacts.

RULES:
- OUTPUT ENGLISH ONLY (0 Arabic).
- Allowed "type": "character" | "place" | "org" | "skill" | "item" | "title".
- Use clean Title Case in "term".
- Keep "aliases" EMPTY [] unless there is an actual OCR typo or short name variant in the text. NEVER put descriptions or phrases like "the land" or "lord of X" in "aliases".
- Use "merges" ONLY when a variant refers to the EXACT SAME person/entity already known. NEVER merge different family members.
- Exclude series title, episode numbers, credits, generic common nouns ("Item", "Constraint", "Hand Seals", "Utterances", "Savagery", "Grand Mansion", "Mercenaries", "Revenge", "Conference Room"), SFX, and OCR map gibberish.
- If nothing new, return {"new_entries": [], "merges": []}.
/no_think"""


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


def wait_for_server(base_url: str, timeout_s: float = 90.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"llama-server at {base_url} did not become healthy in time")


def is_server_healthy(base_url: str, timeout_s: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url}/health", timeout=timeout_s) as resp:
            return resp.status == 200
    except Exception:
        return False


def normalize_bubble(text: str) -> str:
    """Sentence-case ALL-CAPS bubbles to save ~30% BPE prompt tokens."""
    t = re.sub(r"\s+", " ", text).strip()
    alpha = [c for c in t if c.isalpha()]
    if alpha and sum(1 for c in alpha if c.isupper()) / len(alpha) > 0.85:
        t = t.lower()
        t = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), t)
        t = re.sub(r"\bi\b", "I", t)
    return t


def clean_bubbles_for_ner(bubbles: List[Dict[str, Any]]) -> Tuple[List[str], Dict[str, int]]:
    """Stage 0: Drop OCR garbage, credits, title cards, and standalone SFX before Qwen3-4B."""
    kept: List[str] = []
    total = len(bubbles)
    for b in bubbles:
        raw_text = b.get("text")
        if not isinstance(raw_text, str):
            continue
        t = re.sub(r"\s+", " ", raw_text).strip()
        if not t:
            continue

        score = b.get("score")
        if isinstance(score, (int, float)) and float(score) < 0.65:
            continue

        if len(ASCII_LETTER_RE.findall(t)) < 3:
            continue

        ascii_ratio = sum(1 for c in t if ord(c) < 128) / len(t)
        if ascii_ratio < 0.7:
            continue

        if REPEAT_CHAR_5_RE.search(t):
            continue

        if CREDIT_OR_TITLE_RE.search(t):
            continue

        tokens = [w.lower() for w in SFX_WORD_SPLIT_RE.split(t) if w]
        if tokens and all(tok in SFX_TOKENS for tok in tokens):
            continue

        kept.append(normalize_bubble(t))

    stats = {
        "bubbles_total": total,
        "bubbles_kept": len(kept),
        "bubbles_filtered": total - len(kept),
    }
    return kept, stats


def load_episode_bubbles(ep: int) -> List[Dict[str, Any]]:
    path = DATA_DIR / f"The_Patron_Of_Villains_Episode_{ep:02d}.json"
    if not path.exists():
        raise FileNotFoundError(f"Episode JSON not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def clean_term(term: str, *, normalize_title_case: bool = True) -> str:
    t = unicodedata.normalize("NFKD", str(term or "")).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"\s+", " ", t).strip(" .,:;\"'")
    if normalize_title_case and t:
        small = {"of", "the", "and", "in", "on", "at", "for", "to"}
        words = t.split()
        # Normalize if all-lowercase, all-uppercase, or has uncapitalized non-minor words
        needs_tc = (t == t.lower()) or (t == t.upper()) or any(
            i > 0 and w.islower() and w not in small for i, w in enumerate(words)
        )
        if needs_tc:
            t = " ".join(
                w.lower() if (i > 0 and w.lower() in small) else w.capitalize()
                for i, w in enumerate(words)
            )
    return t


def enforce_type_rules(term: str, typ: str, gender: str) -> Tuple[str, str]:
    tl = term.lower()
    if typ not in ("character", "place", "org", "skill", "item", "title"):
        typ = "title"
    if gender not in ("M", "F", "N/A"):
        gender = "N/A"
    if gender in ("M", "F"):
        typ = "character"
    if re.match(r"^(?:lord|lady|count|duke|duchess|baron|sir|prince|princess|king|queen|archbishop)\s+[a-z]", tl):
        typ = "character"
        if gender == "N/A":
            gender = "F" if re.match(r"^(?:lady|duchess|princess|queen)\b", tl) else "M"
    elif re.match(r"^house\s+", tl) or re.search(r"\b(?:guild|faction|order|association|union|expeditionary force|triumvirate)\b", tl):
        typ = "org"
        gender = "N/A"
    elif re.search(r"\b(?:kingdom|kingdoms|empire|labyrinth|archive|city|forest|mountain|valley)\b", tl):
        typ = "place"
        gender = "N/A"
    elif tl.startswith("sin of ") or tl.startswith("eye of "):
        typ = "skill"
        gender = "N/A"
    elif tl in ("five prime sins", "bloodborn", "godfather"):
        typ = "title"
        gender = "N/A"
    if typ != "character":
        gender = "N/A"
    return typ, gender


def is_junk_term(term: str) -> bool:
    tl = term.lower().strip()
    if not tl or len(tl) < 3:
        return True
    if len(term.split()) > 6:
        return True
    if tl in GENERIC_STOPWORDS:
        return True
    if POSSESSIVE_SUFFIX_RE.search(tl):
        return True
    if GENERIC_THE_ALIAS_RE.match(tl):
        return True
    return False


def are_conflicting_characters(name_a: str, name_b: str) -> bool:
    """Return True if two character names clearly refer to different people (e.g. Leo Palateo vs Allon Palateo)."""
    wa = name_a.lower().strip().split()
    wb = name_b.lower().strip().split()
    if not wa or not wb:
        return False
    if wa == wb:
        return False
    # Different first tokens on multi-word names sharing a surname (e.g. Leo Palateo vs Allon Palateo, Count Palateo vs Leo Palateo)
    if len(wa) >= 2 and len(wb) >= 2:
        a_is_title = wa[0] in NOBLE_TITLE_PREFIXES
        b_is_title = wb[0] in NOBLE_TITLE_PREFIXES
        # Title + Surname vs Given + Surname (e.g., Count Palateo vs Leo Palateo) -> conflict!
        if a_is_title != b_is_title:
            return True
        # Two different given names (e.g., Leo vs Allon, Leo vs Tonio) -> conflict unless tiny OCR typo (dist <= 1)
        if wa[0] != wb[0] and levenshtein(wa[0], wb[0]) > 1:
            return True
    # Single-word name vs Title + Surname (e.g., "Allon" vs "Count Palateo") -> conflict if word not in other
    if len(wa) == 1 and len(wb) >= 2:
        if wa[0] not in wb and all(levenshtein(wa[0], tok) > 1 for tok in wb):
            return True
        if wb[0] in NOBLE_TITLE_PREFIXES and wa[0] == wb[-1]:
            return False  # e.g., "Palateo" vs "Count Palateo"
    if len(wb) == 1 and len(wa) >= 2:
        if wb[0] not in wa and all(levenshtein(wb[0], tok) > 1 for tok in wa):
            return True
    return False


def sanitize_aliases(
    term: str,
    typ: str,
    raw_aliases: List[str],
    official_entries: Dict[str, Dict[str, Any]],
) -> List[str]:
    """Deterministically reject generic, relational, or conflicting aliases."""
    tl = term.lower().strip()
    other_terms = {
        e["term"].lower()
        for e in official_entries.values()
        if e["term"].lower() != tl
    }
    clean_list: List[str] = []
    seen = {tl}
    for raw in raw_aliases:
        ac = clean_term(raw, normalize_title_case=False)
        if not ac or len(ac) < 3:
            continue
        acl = ac.lower()
        if acl in seen:
            continue
        if len(ac.split()) > 5:
            continue
        if acl in GENERIC_STOPWORDS:
            continue
        if GENERIC_THE_ALIAS_RE.match(acl):
            continue
        if RELATIONAL_ALIAS_RE.match(acl):
            continue
        if acl in other_terms:
            continue
        if typ == "character" and are_conflicting_characters(term, ac):
            continue
        seen.add(acl)
        clean_list.append(ac)
    return clean_list


def find_entry_key(
    term: str,
    typ: Optional[str],
    store: Dict[str, Dict[str, Any]],
) -> Optional[str]:
    """Strict lookup: exact match, alias match, or small OCR typo (edit distance <= 2, same word count) with character separation guard."""
    tl = term.lower().strip()
    if tl in store:
        return tl
    for key, entry in store.items():
        if entry["term"].lower() == tl:
            return key
        for a in entry.get("aliases", []):
            if a.lower() == tl:
                return key

    w_new = tl.split()
    for key, entry in store.items():
        existing = entry["term"]
        ex_l = existing.lower()
        w_ex = ex_l.split()

        # Character separation guard: NEVER merge distinct characters sharing a surname
        if (typ == "character" or entry["type"] == "character") and are_conflicting_characters(term, existing):
            continue

        # Same word count & small OCR typo (edit distance <= 2, or <= 3 when multi-word prefix matches like House Palento <-> House Palateo)
        if len(w_new) == len(w_ex) and len(tl) >= 5 and len(ex_l) >= 5:
            if (typ is None or typ == entry["type"] or {typ, entry["type"]} <= {"org", "place"}):
                dist = levenshtein(tl, ex_l)
                if dist <= 2 or (dist <= 3 and len(w_new) >= 2 and w_new[0] == w_ex[0] and len(tl) >= 12):
                    return key

        # Single-word given name upgrade to full name ONLY if first word matches (e.g., Eutiah <-> Eutiah Bloodia)
        if typ == "character" and entry["type"] == "character":
            if len(w_new) == 1 and len(w_ex) >= 2 and w_ex[0] not in NOBLE_TITLE_PREFIXES:
                if w_new[0] == w_ex[0]:
                    return key
            if len(w_ex) == 1 and len(w_new) >= 2 and w_new[0] not in NOBLE_TITLE_PREFIXES:
                if w_ex[0] == w_new[0]:
                    return key
    return None


def _variant_pattern(variant: str) -> str:
    """Build possessive- and adjective-stem-aware regex pattern for a variant."""
    v = variant.strip()
    esc = re.escape(v)
    if len(v) >= 4 and v.lower().endswith("a"):
        # e.g. Lartania -> Lartania, Lartanian, Lartanians, Lartania's
        return rf"(?:{esc}ns?|{esc}(?:['’]s)?)"
    return rf"{esc}(?:['’]s)?"


def count_occurrences(variants: List[str], ep_lines: List[str]) -> Tuple[int, str]:
    """Count case-insensitive, possessive- and stem-aware occurrences across episode lines."""
    clean_vars = sorted({v.strip() for v in variants if v and v.strip()}, key=len, reverse=True)
    if not clean_vars or not ep_lines:
        return 0, ""
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(_variant_pattern(v) for v in clean_vars) + r")(?!\w)",
        re.IGNORECASE,
    )
    hits = 0
    first_ctx = ""
    for line in ep_lines:
        matches = pattern.findall(line)
        if matches:
            hits += len(matches)
            if not first_ctx:
                first_ctx = line
    return hits, first_ctx


def apply_quarantine(
    ep: int,
    ep_lines: List[str],
    llm_result: Dict[str, Any],
    official_entries: Dict[str, Dict[str, Any]],
    candidates: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Stage 2: Quarantine 1-hit fragments, drop 0-hit ghosts & generic nouns, enforce merge & alias guards."""
    added_terms: List[str] = []
    promoted_from_quarantine = 0
    quarantined_terms: List[str] = []
    merged_count = 0
    dropped_count = 0

    # 1. Process explicit LLM merges with character & alias guards
    for m in llm_result.get("merges", []) or []:
        ex_name = clean_term(m.get("existing_term") or "", normalize_title_case=False)
        add_aliases = m.get("add_aliases") or []
        if not ex_name or not add_aliases:
            continue
        target_key = find_entry_key(ex_name, None, official_entries)
        if target_key is None:
            continue
        existing = official_entries[target_key]
        safe_aliases = sanitize_aliases(existing["term"], existing["type"], add_aliases, official_entries)
        seen = {existing["term"].lower()} | {a.lower() for a in existing["aliases"]}
        for a in safe_aliases:
            if a.lower() not in seen:
                existing["aliases"].append(a)
                seen.add(a.lower())
                merged_count += 1

    # 2. Process new_entries
    for item in llm_result.get("new_entries", []) or []:
        term = clean_term(item.get("term") or "", normalize_title_case=True)
        if is_junk_term(term):
            dropped_count += 1
            continue

        typ, gender = enforce_type_rules(
            term,
            item.get("type", "title"),
            item.get("gender", "N/A"),
        )
        raw_aliases = sanitize_aliases(term, typ, item.get("aliases") or [], official_entries)

        dup_key = find_entry_key(term, typ, official_entries)
        if dup_key is not None:
            existing = official_entries[dup_key]
            if typ == "character" and len(term.split()) > len(existing["term"].split()):
                old_name = existing["term"]
                existing["term"] = term
                extra = sanitize_aliases(term, typ, [old_name, *raw_aliases], official_entries)
                seen = {term.lower()} | {a.lower() for a in existing["aliases"]}
                for a in extra:
                    if a.lower() not in seen:
                        existing["aliases"].append(a)
                        seen.add(a.lower())
                if existing["gender"] == "N/A" and gender in ("M", "F"):
                    existing["gender"] = gender
            else:
                extra_in = [term, *raw_aliases] if term.lower() != existing["term"].lower() else raw_aliases
                extra = sanitize_aliases(existing["term"], existing["type"], extra_in, official_entries)
                seen = {existing["term"].lower()} | {a.lower() for a in existing["aliases"]}
                for a in extra:
                    if a.lower() not in seen:
                        existing["aliases"].append(a)
                        seen.add(a.lower())
            merged_count += 1
            continue

        variants = [term, *raw_aliases]
        hits, ctx_sentence = count_occurrences(variants, ep_lines)
        if hits == 0:
            dropped_count += 1
            continue

        cand_key = find_entry_key(term, typ, candidates)
        was_candidate = cand_key is not None

        strong = bool(STRONG_INDICATOR_RE.search(term)) or (typ == "character" and gender in ("M", "F"))
        should_promote = (hits >= 2) or was_candidate or (hits >= 1 and strong)

        if should_promote:
            first_ep = ep
            prev_aliases: List[str] = []
            prev_ctx = ctx_sentence
            total_hits = hits
            if cand_key is not None:
                prev = candidates.pop(cand_key)
                first_ep = prev.get("first_ep", ep)
                prev_aliases = list(prev.get("aliases", []))
                if prev.get("context_sentence"):
                    prev_ctx = prev["context_sentence"]
                total_hits += prev.get("hits", 0)
                promoted_from_quarantine += 1

            aliases = sanitize_aliases(term, typ, [*prev_aliases, *raw_aliases], official_entries)
            official_entries[term.lower()] = {
                "term": term,
                "type": typ,
                "gender": gender,
                "aliases": aliases,
                "first_ep": first_ep,
                "hits": total_hits,
                "context_sentence": prev_ctx,
            }
            added_terms.append(f"{term} ({typ})")
        else:
            if cand_key is not None:
                cand = candidates[cand_key]
                cand["hits"] = cand.get("hits", 1) + hits
                cand["aliases"] = sanitize_aliases(cand["term"], cand["type"], [*cand["aliases"], *raw_aliases], official_entries)
            else:
                candidates[term.lower()] = {
                    "term": term,
                    "type": typ,
                    "gender": gender,
                    "aliases": raw_aliases,
                    "first_ep": ep,
                    "hits": hits,
                    "context_sentence": ctx_sentence,
                }
            quarantined_terms.append(term)

    return {
        "added": len(added_terms),
        "promoted_from_quarantine": promoted_from_quarantine,
        "quarantined": len(quarantined_terms),
        "merged": merged_count,
        "dropped": dropped_count,
        "added_terms": added_terms,
        "quarantined_terms": quarantined_terms,
    }


def parse_v3_response_safe(content: str) -> Dict[str, List[Dict[str, Any]]]:
    try:
        data = json.loads(content)
        return {
            "new_entries": data.get("new_entries", []) if isinstance(data.get("new_entries"), list) else [],
            "merges": data.get("merges", []) if isinstance(data.get("merges"), list) else [],
        }
    except json.JSONDecodeError:
        entries: List[Dict[str, Any]] = []
        for m in re.finditer(r"\{[^{}]*\"term\"[^{}]*\}", content):
            try:
                obj = json.loads(m.group(0))
                if "term" in obj:
                    obj.setdefault("aliases", [])
                    entries.append(obj)
            except Exception:
                continue
        return {"new_entries": entries, "merges": []}


def call_llm_v3_1(ep: int, ep_text: str, known_terms: List[str]) -> Dict[str, Any]:
    known_block = ", ".join(known_terms) if known_terms else "(none)"
    user_prompt = (
        f"Manhwa: The Patron Of Villains — Episode {ep}\n"
        f"Already known official terms (do NOT duplicate): {known_block}\n\n"
        f"Dialogue:\n{ep_text}\n\n"
        f"Extract ALL genuinely NEW proper nouns (especially named characters, honorifics/titles, places, guilds, skills) from Episode {ep}."
    )
    payload = {
        "model": "qwen3-4b",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT_V3_1},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "top_p": 0.9,
        "max_tokens": 750,
        "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "glossary_entries_v3_1",
                "strict": True,
                "schema": JSON_SCHEMA_V3_1,
            },
        },
    }
    req = urllib.request.Request(
        f"{BASE_URL}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=300) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    dt = time.perf_counter() - t0
    msg = body["choices"][0]["message"]
    content = msg.get("content") or ""
    has_think = ("<think>" in content) or bool(msg.get("reasoning_content"))
    usage = body.get("usage", {})
    parsed = parse_v3_response_safe(content)
    return {"result": parsed, "elapsed_s": dt, "usage": usage, "has_think": has_think}


def _is_valid_arabic_term(ar: str, src_term: str) -> bool:
    if not ar or not ar.strip():
        return False
    if not ARABIC_CHAR_RE.search(ar):
        return False
    if EXTRA_FOREIGN_RE.search(ar):
        return False
    if has_foreign_leak(ar, src_term):
        return False
    return True


def _post_hymt_chat(base_url: str, prompt: str, *, temp: float = 0.2, max_tokens: int = 64) -> str:
    payload = {
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temp,
        "top_p": 0.6,
        "top_k": 20,
        "repeat_penalty": 1.12,
        "max_tokens": max_tokens,
        "cache_prompt": True,
        "stop": ["｜", ">#", "<|extra_0|>", "<|eos|>"],
    }
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return clean_output(body["choices"][0]["message"]["content"])


def build_chained_glossary_for_term(
    term: str,
    translated_terms: Dict[str, str],
) -> Dict[str, str]:
    """Find already-translated shorter base terms whose root/stem appears inside `term`."""
    chained: Dict[str, str] = {}
    tl = term.lower()
    for base_term, ar_val in translated_terms.items():
        if not ar_val:
            continue
        bl = base_term.lower()
        if bl == tl or len(bl) < 3:
            continue
        # 1. Exact whole-word match inside compound
        if re.search(rf"(?<!\w){re.escape(base_term)}(?!\w)", term, re.IGNORECASE):
            chained[base_term] = ar_val
            continue
        # 2. Adjective stem match (e.g. Lartania -> Lartanian inside Lartanian Labyrinth)
        if bl.endswith("a") and len(bl) >= 4:
            m = re.search(
                rf"(?<!\w)({re.escape(base_term)}ns?|{re.escape(base_term[:-1])}ian)(?!\w)",
                term,
                re.IGNORECASE,
            )
            if m:
                chained[m.group(1)] = ar_val
                continue
    return chained


def translate_promoted_terms(
    official_entries: Dict[str, Dict[str, Any]],
    *,
    hy_mt_url: str = "http://127.0.0.1:8080",
    auto_start_hymt: bool = False,
    hymt_model: Path = HYMT_DEFAULT_MODEL,
) -> Dict[str, Any]:
    """Stage 3: Shortest-first Hy-MT3 Arabic translation with compound glossary chaining."""
    target_url = hy_mt_url.rstrip("/")
    proc: Optional[subprocess.Popen] = None
    log_f = None
    t0 = time.perf_counter()

    try:
        if not is_server_healthy(target_url):
            if auto_start_hymt and hymt_model.exists():
                target_url = f"http://127.0.0.1:{HYMT_TEMP_PORT}"
                log_path = DATA_DIR / "hymt3_glossary_v3_1_server.log"
                cmd = [
                    "llama-server",
                    "-m", str(hymt_model),
                    "--host", "127.0.0.1",
                    "--port", str(HYMT_TEMP_PORT),
                    "-ngl", "99",
                    "-t", "4",
                    "-fa", "on",
                    "-c", "2048",
                    "-np", "1",
                ]
                print(f"\nStage 3: Starting temporary Hy-MT3 ({hymt_model.name}) on port {HYMT_TEMP_PORT}...", flush=True)
                log_f = open(log_path, "w", encoding="utf-8")
                proc = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT)
                wait_for_server(target_url, timeout_s=90.0)
                print("Stage 3: Hy-MT3 server ready!", flush=True)
            else:
                msg = f"Hy-MT3 server not reachable at {target_url}; skipping Stage 3 translation."
                print(f"\nStage 3 SKIPPED: {msg}", flush=True)
                return {"status": "skipped", "reason": msg, "translated": 0, "rejected": 0, "chained_hits": 0, "elapsed_s": 0.0}

        # Sort shortest-first: word count, then character length
        ordered = sorted(
            official_entries.values(),
            key=lambda e: (len(e["term"].split()), len(e["term"]), e["term"].lower()),
        )

        translated_map: Dict[str, str] = {}
        translated = 0
        rejected = 0
        chained_hits = 0

        for entry in ordered:
            term = entry["term"]
            ctx = entry.get("context_sentence") or ""
            prev_ctx = [ctx] if ctx else []
            chain_gloss = build_chained_glossary_for_term(term, translated_map)
            if chain_gloss:
                chained_hits += 1
            prompt = build_hy_mt_prompt(
                term,
                prev_ctx,
                max_ctx_chars=180,
                glossary=chain_gloss or None,
            )
            try:
                ar = _post_hymt_chat(target_url, prompt, temp=0.2, max_tokens=64)
                if not _is_valid_arabic_term(ar, term):
                    prompt_no_ctx = build_hy_mt_prompt(
                        term,
                        [],
                        max_ctx_chars=180,
                        glossary=chain_gloss or None,
                    )
                    ar = _post_hymt_chat(target_url, prompt_no_ctx, temp=0.0, max_tokens=64)
                if _is_valid_arabic_term(ar, term):
                    ar_clean = ar.strip()
                    entry["ar"] = ar_clean
                    translated_map[term] = ar_clean
                    translated += 1
                else:
                    entry["ar"] = ""
                    rejected += 1
            except Exception as exc:
                print(f"  [WARN] Failed to translate '{term}': {exc}", flush=True)
                entry["ar"] = ""
                rejected += 1

        dt = round(time.perf_counter() - t0, 2)
        print(
            f"Stage 3 DONE: {translated} translated, {rejected} rejected, "
            f"{chained_hits} compound-chained in {dt:.1f}s.",
            flush=True,
        )
        return {
            "status": "completed",
            "model": hymt_model.name if proc is not None else "external",
            "url": target_url,
            "translated": translated,
            "rejected": rejected,
            "chained_hits": chained_hits,
            "elapsed_s": dt,
        }
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if log_f is not None:
            log_f.close()


def compute_bubble_match_coverage(
    bubbles: List[Dict[str, Any]],
    official_entries: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Count how many bubbles match at least one v3.1 official entry (case-insensitive + aliases + stems)."""
    variants: List[str] = []
    for e in official_entries.values():
        variants.append(e["term"])
        variants.extend(e.get("aliases", []))
    clean_vars = sorted({v.strip() for v in variants if v and v.strip()}, key=len, reverse=True)
    if not clean_vars:
        return {"total_bubbles": len(bubbles), "matched_bubbles": 0, "coverage_pct": 0.0}
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(_variant_pattern(v) for v in clean_vars) + r")(?!\w)",
        re.IGNORECASE,
    )
    matched = 0
    for b in bubbles:
        txt = b.get("text") or ""
        if txt and pattern.search(txt):
            matched += 1
    pct = round(100.0 * matched / max(1, len(bubbles)), 1)
    return {"total_bubbles": len(bubbles), "matched_bubbles": matched, "coverage_pct": pct}


def parse_episodes_arg(raw: str) -> List[int]:
    eps: List[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            eps.extend(range(int(a.strip()), int(b.strip()) + 1))
        else:
            eps.append(int(part))
    return eps


def save_outputs(
    out_path: Path,
    episodes_label: str,
    official_entries: Dict[str, Dict[str, Any]],
    candidates: Dict[str, Dict[str, Any]],
    per_ep_stats: List[Dict[str, Any]],
    total_dt: float,
    stage3_meta: Dict[str, Any],
    bubble_coverage: Optional[Dict[str, Any]] = None,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, Any] = {
        "model": MODEL_PATH.name,
        "mode": "ner_only_v3_1",
        "episodes": episodes_label,
        "total_official": len(official_entries),
        "total_quarantined": len(candidates),
        "total_elapsed_s": round(total_dt, 2),
        "stage3_translation": stage3_meta,
        "per_episode": per_ep_stats,
        "entries": list(official_entries.values()),
        "quarantined": list(candidates.values()),
    }
    if bubble_coverage is not None:
        payload["bubble_coverage"] = bubble_coverage
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="v3.1 Glossary Extractor & Chained Hy-MT3 Translator")
    parser.add_argument("--episodes", default="1-9", help="Episode range/list, e.g. '1-9' or '34'")
    parser.add_argument("--output", default=str(DEFAULT_OUT), help="Output JSON path")
    parser.add_argument("--translate-terms", action="store_true", help="Run Stage 3 Hy-MT3 Arabic translation")
    parser.add_argument("--hy-mt-url", default="http://127.0.0.1:8080", help="External Hy-MT3 server URL")
    parser.add_argument("--auto-start-hymt", action="store_true", help="Temporarily launch Hy-MT3 after Qwen3 exits")
    parser.add_argument("--hymt-model", default=str(HYMT_DEFAULT_MODEL), help="Path to Hy-MT3 GGUF model")
    args = parser.parse_args()

    episodes = parse_episodes_arg(args.episodes)
    out_path = Path(args.output)
    episodes_label = args.episodes

    official_entries: Dict[str, Dict[str, Any]] = {}
    candidates: Dict[str, Dict[str, Any]] = {}
    per_ep_stats: List[Dict[str, Any]] = []
    stage3_meta: Dict[str, Any] = {"status": "not_requested"}
    last_raw_bubbles: List[Dict[str, Any]] = []
    total_t0 = time.perf_counter()

    cmd = [
        "llama-server",
        "-m", str(MODEL_PATH),
        "--host", "127.0.0.1",
        "--port", str(PORT),
        "-ngl", "99",
        "-t", "4",
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "-c", "4096",
        "-np", "1",
        "-b", "512",
        "-ub", "256",
        "--reasoning-budget", "0",
    ]
    print(f"Starting llama-server with {MODEL_PATH.name} (NER-only v3.1) on port {PORT}...", flush=True)
    log_path = DATA_DIR / "qwen3_glossary_v3_1_server.log"
    with open(log_path, "w", encoding="utf-8") as log_f:
        proc = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT)
        try:
            wait_for_server(BASE_URL, timeout_s=90.0)
            print("Qwen3-4B server ready!\n", flush=True)

            for ep in episodes:
                raw_bubbles = load_episode_bubbles(ep)
                last_raw_bubbles = raw_bubbles
                ep_lines, pre_stats = clean_bubbles_for_ner(raw_bubbles)
                ep_text = "\n".join(ep_lines)
                known_terms = [v["term"] for v in official_entries.values()]
                res = call_llm_v3_1(ep, ep_text, known_terms)

                q_stats = apply_quarantine(ep, ep_lines, res["result"], official_entries, candidates)
                usage = res["usage"]
                pt = usage.get("prompt_tokens", 0)
                ct = usage.get("completion_tokens", 0)
                dt = res["elapsed_s"]

                per_ep_stats.append({
                    "ep": ep,
                    **pre_stats,
                    "added": q_stats["added"],
                    "promoted_from_quarantine": q_stats["promoted_from_quarantine"],
                    "quarantined": q_stats["quarantined"],
                    "merged": q_stats["merged"],
                    "dropped": q_stats["dropped"],
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "has_think": res["has_think"],
                    "elapsed_s": round(dt, 2),
                })
                save_outputs(
                    out_path,
                    episodes_label,
                    official_entries,
                    candidates,
                    per_ep_stats,
                    time.perf_counter() - total_t0,
                    stage3_meta,
                )
                print(
                    f"Ep {ep:02d}: kept {pre_stats['bubbles_kept']}/{pre_stats['bubbles_total']} | "
                    f"+{q_stats['added']:2d} official, {q_stats['quarantined']:2d} q, "
                    f"{q_stats['merged']} merged, {q_stats['dropped']} dropped | "
                    f"pt={pt:4d} ct={ct:3d} think={res['has_think']} | {dt:5.1f}s | {q_stats['added_terms']}",
                    flush=True,
                )
        finally:
            print("\nStopping Qwen3-4B server to free RAM...", flush=True)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            print("Qwen3-4B server stopped.", flush=True)

    # Stage 3 runs strictly AFTER Qwen3-4B has exited
    if args.translate_terms and official_entries:
        stage3_meta = translate_promoted_terms(
            official_entries,
            hy_mt_url=args.hy_mt_url,
            auto_start_hymt=args.auto_start_hymt,
            hymt_model=Path(args.hymt_model),
        )

    bubble_cov = None
    if len(episodes) == 1 and last_raw_bubbles:
        bubble_cov = compute_bubble_match_coverage(last_raw_bubbles, official_entries)
        print(
            f"Episode {episodes[0]} bubble coverage: "
            f"{bubble_cov['matched_bubbles']}/{bubble_cov['total_bubbles']} "
            f"({bubble_cov['coverage_pct']}%)",
            flush=True,
        )

    total_dt = time.perf_counter() - total_t0
    save_outputs(
        out_path,
        episodes_label,
        official_entries,
        candidates,
        per_ep_stats,
        total_dt,
        stage3_meta,
        bubble_coverage=bubble_cov,
    )
    print(
        f"\nDONE! {len(official_entries)} official, {len(candidates)} quarantined "
        f"across episodes {episodes_label} in {total_dt:.1f}s -> {out_path}"
    )


if __name__ == "__main__":
    main()
