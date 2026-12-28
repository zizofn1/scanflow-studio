"""Production two-stage local glossary extractor (Qwen3-4B NER -> Hy-MT3 chained Arabic).

Upgrades ported from `scripts/test_glossary_qwen3_v3_1.py`:
  - Stage 0: Expanded SFX_SET + ultra-short dialogue filler stripping + low-conf OCR filter.
  - Stage 1: Compact pipe-delimited Qwen3-4B NER output (`N|Term|type|gender|alias1,alias2`,
             `M|Existing Term|alias1,alias2`, `NONE`) with resilient JSON fallback.
  - Stage 2: Leading `"The "` dedupe key, hard character surname separation guard,
             `X of Y` merge guard, alias sanitizer, generic-noun blocklist, possessive/stem
             occurrence counter, and persistent per-series quarantine sidecar.
  - Stage 3: Shortest-first Hy-MT3 Arabic translation with compound glossary chaining
             and foreign-leak guard.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

import translator as tr
from core.config import GLOSSARIES_DIR, LLAMA_SERVER_URL
from core.llama_manager import ensure_llm_running, run_with_ner_model
from core.storage import atomic_write_json, safe_segment

logger = logging.getLogger(__name__)

QUARANTINE_DIR = GLOSSARIES_DIR / ".quarantine"

ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
REPEAT_CHAR_5_RE = re.compile(r"(.)\1{4,}")
CREDIT_OR_TITLE_RE = re.compile(
    r"(?:Original\s+Story\s*\|"
    r"|Adaptation\s*\|"
    r"|STUDIO\s+LICO"
    r"|Translated\s+by\b"
    r"|Typeset(?:ting)?\s+by\b"
    r"|Proofread(?:ing)?\s+by\b"
    r"|^\s*Episode\s+\d+\b"
    r"|^\s*Chapter\s+\d+\b"
    r"|^\s*The\s*Patron\s+of\s+Villains\s*$)",
    re.IGNORECASE,
)
SFX_WORD_SPLIT_RE = re.compile(r"[^A-Za-z]+")
FILLER_STRIP_RE = re.compile(r"[^A-Za-z0-9\s']+")

SFX_SET = {
    "stare", "nod", "bow", "clunk", "gasp", "sigh", "whoosh", "creak",
    "fwoom", "fwip", "fwish", "tsk", "hmph", "ugh", "hmm", "wow", "oh",
    "aha", "huh", "ah", "eh", "ouch", "bump", "turn", "press", "cackle",
    "tap", "rummage", "mble", "snsh", "thud", "boom", "crash", "slam",
    "clang", "click", "gulp", "woah", "whoa", "step", "grr", "argh",
    "shh", "heh", "hah", "ha", "tch", "pfft", "whew", "phew", "flinch",
    "rustle", "swish", "slash", "crack", "snap", "bam", "thwack", "rumble",
    "roar", "growl", "hiss", "shing", "clink", "clank", "rattle", "squeak",
    "thump", "grit", "slice", "jolt", "clack", "clatter", "wham", "pow",
    "zing", "zap", "smack", "thwip", "shoom", "vwoom", "grumble", "cough",
    "chuckle", "snicker", "scoff", "groan", "pant", "huff", "puff", "blink",
    "twitch", "shiver", "tremble", "glare", "smirk", "grin", "frown", "wince",
    "sniff", "sob", "shriek", "scream", "swoosh", "bustle", "flump", "whir",
    "arf", "glug", "fidget", "clamor", "whine",
}

GENERIC_FILLERS = {
    "oh", "yes", "no", "yeah", "yep", "nope", "nah", "ok", "okay", "i see",
    "what", "why", "who", "how", "huh", "wait", "stop", "hey", "hi", "hello",
    "well", "sure", "right", "fine", "good", "really", "indeed", "sorry",
    "thanks", "please", "i know", "is that so", "hmm", "hm", "uh", "um",
    "ah", "eh", "ha", "heh", "tch", "tsk", "hmph", "woah", "whoa", "wow",
}

POSSESSIVE_SUFFIX_RE = re.compile(
    r"'s\s+(?:manor|estate|study|family|house|room|office|weather|remains|mark|criminal empire|will|labyrinth)$",
    re.I,
)

# Deterministic generic-noun blocklist (normalized without leading "the ")
GENERIC_STOPWORDS = {
    "revenge", "faction", "orphanage", "riddle", "boost", "tail", "magic",
    "sword", "king", "queen", "knight", "mage", "monster", "dungeon", "guild",
    "empire", "kingdom", "manor", "estate", "family", "house", "master",
    "young master", "head of the family", "game", "ring", "will",
    "eye contact", "self-development", "stare", "sigh", "boom", "fwoom",
    "gasp", "thud", "crash", "slam", "grand mansion", "mercenaries",
    "conference room", "patron of villains", "constraint", "constraints",
    "hand seals", "hand seal", "utterances", "utterance", "savagery",
    "expedition", "golem soldiers of the labyrinth", "golem soldiers",
    "archbishop", "outer god", "outer gods", "elite guild",
    "intelligence guild", "time rift", "mister", "boss",
    "item", "items", "artifact", "weapon", "guildmaster", "outer deity",
    "puppet", "puppets", "grit",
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
    r"|nation|capital|home|robe)$",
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

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:[a-zA-Z0-9_-]+)?\s*(.*?)\s*```", re.DOTALL)
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_LEADING_THE_RE = re.compile(r"^the\s+", re.IGNORECASE)
_CJK_HANGUL_RE = re.compile(r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]")
_BLOCKED_TIER_LINE_RE = re.compile(
    r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th))\s+tier\b",
    re.IGNORECASE,
)

SYSTEM_PROMPT_PIPE = """You are a strict Named Entity Recognition (NER) extractor for manhwa glossaries.
Extract ALL genuinely NEW PROPER NOUNS from this episode.

PRIORITY ORDER:
1. CHARACTERS FIRST: Extract EVERY named person (including ALL CAPS English names like "RENEE", "LAVARD GREYSTONE", "EVAN"), noble, guildmaster, or named deity. Keep each person SEPARATE even if they share a surname. Set gender=M or F whenever clear from context/titles/pronouns; else N/A.
2. TITLES / HONORIFICS: Unique titles or recurring forms of address (e.g. "Godfather", "Shadow Monarch", "Five Prime Sins") with type=title.
3. PLACES, ORGS/GUILDS, SKILLS, ITEMS: Named kingdoms, cities, labyrinths, guilds, noble houses, crime syndicates, named abilities/skills, and named artifacts.

OUTPUT FORMAT (compact pipe-delimited lines, NO prose, NO JSON, NO markdown):
- For each new entity: N|Term|type|gender|alias1,alias2
  where type is one of: character, place, org, skill, item, title
  where gender is one of: M, F, N/A
  leave aliases empty after the last pipe if none (e.g. N|Renee|character|F|)
- For an alias belonging to an ALREADY KNOWN entity: M|Existing Term|alias1,alias2
- If nothing new, output only: NONE

RULES:
- OUTPUT ENGLISH ONLY (0 Arabic).
- Use clean Title Case in Term.
- Put only real OCR typos or short name variants in aliases. NEVER put descriptions or phrases like "the land" or "lord of X".
- NEVER merge different family members sharing a surname.
- Exclude series title, episode numbers, credits, generic common nouns (Constraint, Hand Seals, Utterances, Savagery, Grand Mansion, Mercenaries, Revenge, Puppet, Grit, Expedition), SFX, and OCR gibberish.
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


def normalize_dedupe_key(term: str) -> str:
    """Normalize a lookup key by lowercasing, collapsing whitespace, and stripping leading 'the '."""
    t = re.sub(r"\s+", " ", str(term or "").strip().lower())
    t = _LEADING_THE_RE.sub("", t).strip()
    return t


def normalize_bubble(text: str) -> str:
    """Sentence-case ALL-CAPS bubbles to save BPE prompt tokens."""
    t = re.sub(r"\s+", " ", text).strip()
    alpha = [c for c in t if c.isalpha()]
    if alpha and sum(1 for c in alpha if c.isupper()) / len(alpha) > 0.85:
        t = t.lower()
        t = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), t)
        t = re.sub(r"\bi\b", "I", t)
    return t


def _is_series_title_card(text: str, series_name: str) -> bool:
    """Return True if a bubble is a standalone exact or OCR-corrupted match to the series title."""
    s_clean = re.sub(r"[^a-z0-9]", "", str(series_name or "").lower())
    if len(s_clean) < 6:
        return False
    t_clean = re.sub(r"[^a-z0-9]", "", str(text or "").lower())
    if not t_clean or len(t_clean) < len(s_clean) - 4 or len(t_clean) > len(s_clean) + 6:
        return False
    if t_clean == s_clean:
        return True
    max_dist = max(2, len(s_clean) // 5)
    return levenshtein(t_clean, s_clean) <= max_dist


def clean_bubbles_for_ner(
    bubbles: List[Dict[str, Any]],
    *,
    lang: str = "en",
    series_name: str = "",
) -> Tuple[List[str], Dict[str, int]]:
    """Stage 0: Drop OCR garbage, credits, title cards, SFX, and ultra-short fillers before Qwen3-4B."""
    kept: List[str] = []
    total = len(bubbles)
    is_en = (lang or "en").strip().lower() in ("en", "eng", "english")
    for b in bubbles:
        raw_text = b.get("text")
        if not isinstance(raw_text, str):
            continue
        t = re.sub(r"\s+", " ", raw_text).strip()
        if not t:
            continue

        score = b.get("score")
        if not isinstance(score, (int, float)):
            score = b.get("confidence")
        if isinstance(score, (int, float)) and float(score) < 0.65:
            continue

        if is_en:
            if len(ASCII_LETTER_RE.findall(t)) < 3:
                continue
            ascii_ratio = sum(1 for c in t if ord(c) < 128) / len(t)
            if ascii_ratio < 0.7:
                continue
        else:
            if tr.NON_TRANSLATABLE_RE.match(t) or len(tr.PUNCT_STRIP_RE.sub("", t)) < 2:
                continue

        if REPEAT_CHAR_5_RE.search(t):
            continue

        if CREDIT_OR_TITLE_RE.search(t):
            continue

        if series_name and _is_series_title_card(t, series_name):
            continue

        if is_en:
            tokens = [w.lower() for w in SFX_WORD_SPLIT_RE.split(t) if w]
            if tokens and all(tok in SFX_SET for tok in tokens):
                continue

            filler_norm = re.sub(r"\s+", " ", FILLER_STRIP_RE.sub(" ", t)).strip().lower()
            if filler_norm in GENERIC_FILLERS:
                continue

        kept.append(normalize_bubble(t))

    stats = {
        "bubbles_total": total,
        "bubbles_kept": len(kept),
        "bubbles_filtered": total - len(kept),
    }
    return kept, stats


def clean_term(term: str, *, normalize_title_case: bool = True) -> str:
    raw = str(term or "")
    if _CJK_HANGUL_RE.search(raw):
        t = unicodedata.normalize("NFKC", raw)
        t = re.sub(r"\s+", " ", t).strip(" .,:;\"'!?()[]{}«»“”‘’【】《》「」。，、；：！？·…")
        return t
    t = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"\s+", " ", t).strip(" .,:;\"'")
    if normalize_title_case and t:
        small = {"of", "the", "and", "in", "on", "at", "for", "to"}
        words = t.split()
        needs_tc = (t == t.lower()) or (t == t.upper()) or any(
            i > 0 and w.islower() and w not in small for i, w in enumerate(words)
        )
        if needs_tc:
            t = " ".join(
                w.lower() if (i > 0 and w.lower() in small) else w.capitalize()
                for i, w in enumerate(words)
            )
    return t


def _normalize_gender_tag(raw: Any) -> str:
    g = str(raw or "").strip().upper()
    if g in ("M", "MALE", "ذكر"):
        return "M"
    if g in ("F", "FEMALE", "أنثى"):
        return "F"
    return "N/A"


def enforce_type_rules(term: str, typ: str, gender: str) -> Tuple[str, str]:
    tl = normalize_dedupe_key(term)
    typ = str(typ or "title").strip().lower()
    if typ not in ("character", "place", "org", "skill", "item", "title"):
        typ = "title"
    gender = _normalize_gender_tag(gender)
    if gender in ("M", "F"):
        typ = "character"
    if re.match(r"^(?:lord|lady|count|duke|duchess|baron|sir|prince|princess|king|queen|archbishop)\s+[a-z]", tl):
        typ = "character"
        if gender == "N/A":
            gender = "F" if re.match(r"^(?:lady|duchess|princess|queen)\b", tl) else "M"
    elif re.match(r"^house\s+", tl) or re.search(
        r"\b(?:guild|faction|order|association|union|expeditionary force|triumvirate)\b", tl
    ):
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
    key = normalize_dedupe_key(tl)
    min_len = 2 if _CJK_HANGUL_RE.search(term) else 3
    if not key or len(key) < min_len:
        return True
    if len(term.split()) > 6:
        return True
    if tl in GENERIC_STOPWORDS or key in GENERIC_STOPWORDS:
        return True
    if key in SFX_SET:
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
    if not wa or not wb or wa == wb:
        return False
    if len(wa) >= 2 and len(wb) >= 2:
        a_is_title = wa[0] in NOBLE_TITLE_PREFIXES
        b_is_title = wb[0] in NOBLE_TITLE_PREFIXES
        if a_is_title != b_is_title:
            return True
        if wa[0] != wb[0] and levenshtein(wa[0], wb[0]) > 1:
            return True
    if len(wa) == 1 and len(wb) >= 2:
        if wa[0] not in wb and all(levenshtein(wa[0], tok) > 1 for tok in wb):
            return True
        if wb[0] in NOBLE_TITLE_PREFIXES and wa[0] == wb[-1]:
            return False
    if len(wb) == 1 and len(wa) >= 2:
        if wb[0] not in wa and all(levenshtein(wb[0], tok) > 1 for tok in wa):
            return True
    return False


def are_conflicting_of_terms(term_a: str, term_b: str) -> bool:
    """Return True when two 'X of Y' terms have differing distinguishing final words (e.g. Sin of Wrath vs Sin of Sloth)."""
    na = normalize_dedupe_key(term_a)
    nb = normalize_dedupe_key(term_b)
    if " of " not in na or " of " not in nb:
        return False
    tail_a = na.rsplit(" of ", 1)[-1].strip().split()
    tail_b = nb.rsplit(" of ", 1)[-1].strip().split()
    if not tail_a or not tail_b:
        return False
    last_a = tail_a[-1]
    last_b = tail_b[-1]
    if last_a != last_b and levenshtein(last_a, last_b) > 1:
        return True
    return False


def sanitize_aliases(
    term: str,
    typ: str,
    raw_aliases: List[str],
    official_entries: Dict[str, Dict[str, Any]],
) -> List[str]:
    """Deterministically reject generic, relational, SFX, or conflicting aliases."""
    tl_key = normalize_dedupe_key(term)
    other_keys = {
        normalize_dedupe_key(e["term"])
        for e in official_entries.values()
        if normalize_dedupe_key(e["term"]) != tl_key
    }
    clean_list: List[str] = []
    seen = {tl_key}
    for raw in raw_aliases:
        ac = clean_term(raw, normalize_title_case=False)
        min_ac_len = 2 if _CJK_HANGUL_RE.search(ac) else 3
        if not ac or len(ac) < min_ac_len:
            continue
        acl = ac.lower()
        ac_key = normalize_dedupe_key(ac)
        if not ac_key or ac_key in seen:
            continue
        if len(ac.split()) > 5:
            continue
        if acl in GENERIC_STOPWORDS or ac_key in GENERIC_STOPWORDS:
            continue
        if ac_key in SFX_SET:
            continue
        if GENERIC_THE_ALIAS_RE.match(acl):
            continue
        if RELATIONAL_ALIAS_RE.match(acl):
            continue
        if ac_key in other_keys:
            continue
        if typ == "character" and are_conflicting_characters(term, ac):
            continue
        if are_conflicting_of_terms(term, ac):
            continue
        seen.add(ac_key)
        clean_list.append(ac)
    return clean_list


def find_entry_key(
    term: str,
    typ: Optional[str],
    store: Dict[str, Dict[str, Any]],
) -> Optional[str]:
    """Strict lookup with leading-'the' dedupe, character separation, and 'X of Y' guards."""
    t_key = normalize_dedupe_key(term)
    if t_key in store:
        return t_key
    for key, entry in store.items():
        if normalize_dedupe_key(entry["term"]) == t_key:
            return key
        for a in entry.get("aliases", []):
            if normalize_dedupe_key(a) == t_key:
                return key

    w_new = t_key.split()
    for key, entry in store.items():
        existing = entry["term"]
        ex_key = normalize_dedupe_key(existing)
        w_ex = ex_key.split()

        if (typ == "character" or entry.get("type") == "character") and are_conflicting_characters(term, existing):
            continue
        if are_conflicting_of_terms(term, existing):
            continue

        if len(w_new) == len(w_ex) and len(t_key) >= 6 and len(ex_key) >= 6:
            ex_type = entry.get("type", "title")
            if typ is None or typ == ex_type or {typ, ex_type} <= {"org", "place"}:
                dist = levenshtein(t_key, ex_key)
                if dist <= 1 or (dist <= 2 and min(len(t_key), len(ex_key)) >= 10) or (
                    dist <= 3 and len(w_new) >= 2 and w_new[0] == w_ex[0] and min(len(t_key), len(ex_key)) >= 12
                ):
                    return key

        if typ == "character" and entry.get("type") == "character":
            if len(w_new) == 1 and len(w_ex) >= 2 and w_ex[0] not in NOBLE_TITLE_PREFIXES:
                if w_new[0] == w_ex[0]:
                    return key
            if len(w_ex) == 1 and len(w_new) >= 2 and w_new[0] not in NOBLE_TITLE_PREFIXES:
                if w_ex[0] == w_new[0]:
                    return key
    return None


def _variant_pattern(variant: str) -> str:
    v = variant.strip()
    esc = re.escape(v)
    if len(v) >= 4 and v.lower().endswith("a"):
        return rf"(?:{esc}ns?|{esc}(?:['’]s)?)"
    return rf"{esc}(?:['’]s)?"


def count_occurrences(variants: List[str], ep_lines: List[str]) -> Tuple[int, str]:
    """Count case-insensitive, possessive- and stem-aware occurrences across episode lines."""
    clean_vars = sorted({v.strip() for v in variants if v and v.strip()}, key=len, reverse=True)
    if not clean_vars or not ep_lines:
        return 0, ""
    cjk_vars = [v for v in clean_vars if _CJK_HANGUL_RE.search(v)]
    latin_vars = [v for v in clean_vars if not _CJK_HANGUL_RE.search(v)]
    parts: List[str] = []
    if latin_vars:
        parts.append(r"(?<!\w)(?:" + "|".join(_variant_pattern(v) for v in latin_vars) + r")(?!\w)")
    if cjk_vars:
        parts.append(r"(?:" + "|".join(re.escape(v) for v in cjk_vars) + r")")
    pattern = re.compile("|".join(parts), re.IGNORECASE)
    hits = 0
    first_ctx = ""
    for line in ep_lines:
        matches = pattern.findall(line)
        if matches:
            hits += len(matches)
            if not first_ctx:
                first_ctx = line
    return hits, first_ctx


def parse_json_ner_fallback(content: str) -> Dict[str, List[Dict[str, Any]]]:
    """Graceful JSON fallback if the model ignores pipe format and emits JSON."""
    text = _THINK_BLOCK_RE.sub("", content or "").strip()
    m_fence = _CODE_FENCE_RE.search(text)
    if m_fence:
        text = m_fence.group(1).strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {
                "new_entries": data.get("new_entries", []) if isinstance(data.get("new_entries"), list) else [],
                "merges": data.get("merges", []) if isinstance(data.get("merges"), list) else [],
            }
    except json.JSONDecodeError:
        pass
    entries: List[Dict[str, Any]] = []
    for m in re.finditer(r"\{[^{}]*\"term\"[^{}]*\}", text):
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and "term" in obj:
                obj.setdefault("aliases", [])
                entries.append(obj)
        except Exception:
            continue
    return {"new_entries": entries, "merges": []}


def parse_ner_response(content: str) -> Dict[str, List[Dict[str, Any]]]:
    """Parse compact pipe-delimited NER output with resilient JSON fallback."""
    text = _THINK_BLOCK_RE.sub("", content or "").strip()
    m_fence = _CODE_FENCE_RE.search(text)
    if m_fence:
        text = m_fence.group(1).strip()
    if not text:
        return {"new_entries": [], "merges": []}

    if text.startswith("{") or text.startswith("[") or '"new_entries"' in text:
        return parse_json_ner_fallback(text)

    new_entries: List[Dict[str, Any]] = []
    merges: List[Dict[str, Any]] = []

    for raw_line in text.splitlines():
        line = _BULLET_PREFIX_RE.sub("", raw_line).strip()
        if not line or line.upper() == "NONE":
            continue
        if "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        tag = parts[0].upper()
        if tag == "N" and len(parts) >= 2:
            term = parts[1]
            if not term:
                continue
            typ = parts[2].lower() if len(parts) >= 3 and parts[2] else "title"
            gender = _normalize_gender_tag(parts[3] if len(parts) >= 4 else "N/A")
            alias_str = parts[4] if len(parts) >= 5 else ""
            aliases = [a.strip() for a in alias_str.split(",") if a.strip()]
            new_entries.append({
                "term": term,
                "type": typ,
                "gender": gender,
                "aliases": aliases,
            })
        elif tag == "M" and len(parts) >= 3:
            ex_term = parts[1]
            aliases = [a.strip() for a in parts[2].split(",") if a.strip()]
            if ex_term and aliases:
                merges.append({
                    "existing_term": ex_term,
                    "add_aliases": aliases,
                })

    if not new_entries and not merges and "{" in text:
        return parse_json_ner_fallback(text)

    return {"new_entries": new_entries, "merges": merges}


def call_qwen3_ner(
    base_url: str,
    ep_label: str,
    ep_text: str,
    known_terms: List[str],
    *,
    series_name: str = "",
    timeout_s: float = 300.0,
) -> Dict[str, Any]:
    """Call local Qwen3-4B llama-server with streaming repetition circuit-breaker."""
    known_block = ", ".join(known_terms) if known_terms else "(none)"
    series_hdr = f"Manhwa: {series_name} — " if series_name else ""
    user_prompt = (
        f"{series_hdr}{ep_label}\n"
        f"Already known official terms (do NOT duplicate): {known_block}\n\n"
        f"Dialogue:\n{ep_text}\n\n"
        "Output ONLY pipe lines (N|Term|type|gender|alias1,alias2 or M|Existing Term|alias1,alias2 or NONE)."
    )
    payload = {
        "model": "qwen3-4b",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT_PIPE},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "top_p": 0.9,
        "repeat_penalty": 1.15,
        "repeat_last_n": 128,
        "max_tokens": 420,
        "cache_prompt": True,
        "stream": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    t0 = time.perf_counter()
    aborted_loop = False
    has_think = False
    usage: Dict[str, Any] = {}
    predicted_n = 0
    content = ""

    with httpx.Client(timeout=timeout_s) as client:
        with client.stream(
            "POST",
            f"{base_url.rstrip('/')}/v1/chat/completions",
            json=payload,
        ) as resp:
            resp.raise_for_status()
            content_type = (resp.headers.get("content-type") or "").lower()
            if "application/json" in content_type and "text/event-stream" not in content_type:
                resp.read()
                body = resp.json()
                msg = body["choices"][0]["message"]
                content = msg.get("content") or ""
                has_think = ("<think>" in content) or bool(msg.get("reasoning_content"))
                usage = body.get("usage", {}) if isinstance(body.get("usage"), dict) else {}
                predicted_n = int(usage.get("completion_tokens") or 0)
            else:
                kept_lines: List[str] = []
                line_buf = ""
                prev_norm_line = ""
                prev_norm_term = ""
                consec_repeat = 0
                seen_terms: set[str] = set()
                dup_term_count = 0
                bad_streak = 0

                def _process_line(raw_line: str) -> bool:
                    nonlocal prev_norm_line, prev_norm_term, consec_repeat
                    nonlocal dup_term_count, bad_streak, has_think
                    line = _BULLET_PREFIX_RE.sub("", raw_line).strip()
                    if not line:
                        return False
                    line_low = line.lower()
                    if "<think>" in line_low or "</think>" in line_low:
                        has_think = True
                        return False
                    if line.upper() == "NONE":
                        bad_streak = 0
                        kept_lines.append(raw_line)
                        return False
                    if _BLOCKED_TIER_LINE_RE.search(line):
                        bad_streak += 1
                        return bad_streak >= 8

                    parts = [p.strip() for p in line.split("|")] if "|" in line else []
                    tag = parts[0].upper() if parts else ""
                    raw_term = parts[1] if len(parts) >= 2 else ""

                    if tag in ("N", "M") and raw_term:
                        if _BLOCKED_TIER_LINE_RE.search(raw_term):
                            bad_streak += 1
                            return bad_streak >= 8
                        bad_streak = 0
                        norm_line = re.sub(r"\s+", " ", line).lower()
                        norm_term = normalize_dedupe_key(raw_term)
                        if norm_line == prev_norm_line or (norm_term and norm_term == prev_norm_term):
                            consec_repeat += 1
                            if consec_repeat >= 2:
                                return True
                        else:
                            consec_repeat = 1
                        if norm_term:
                            if norm_term in seen_terms:
                                dup_term_count += 1
                                if dup_term_count >= 3:
                                    return True
                            else:
                                seen_terms.add(norm_term)
                        prev_norm_line = norm_line
                        prev_norm_term = norm_term
                        kept_lines.append(raw_line)
                        return False

                    bad_streak += 1
                    if bad_streak >= 8:
                        return True
                    kept_lines.append(raw_line)
                    return False

                for sse_line in resp.iter_lines():
                    if not sse_line or not sse_line.startswith("data:"):
                        continue
                    data_str = sse_line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk.get("usage"), dict):
                        usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or choices[0].get("message") or {}
                    if delta.get("reasoning_content"):
                        has_think = True
                    tok = delta.get("content") or ""
                    if tok:
                        predicted_n += 1
                        line_buf += tok
                        while "\n" in line_buf:
                            complete_line, line_buf = line_buf.split("\n", 1)
                            if _process_line(complete_line):
                                aborted_loop = True
                                break
                        if aborted_loop:
                            break

                if not aborted_loop and line_buf.strip():
                    if _process_line(line_buf):
                        aborted_loop = True
                if usage.get("completion_tokens"):
                    predicted_n = int(usage["completion_tokens"])
                content = "\n".join(kept_lines)

    dt = time.perf_counter() - t0
    logger.info(
        "Qwen3 NER [%s]: elapsed=%.2fs predicted_n=%d aborted_loop=%s",
        ep_label,
        dt,
        predicted_n,
        aborted_loop,
    )
    parsed = parse_ner_response(content)
    return {
        "result": parsed,
        "elapsed_s": dt,
        "usage": usage,
        "has_think": has_think,
        "raw": content,
        "aborted_loop": aborted_loop,
        "predicted_n": predicted_n,
    }


def apply_quarantine(
    ep_label: Any,
    ep_lines: List[str],
    llm_result: Dict[str, Any],
    official_entries: Dict[str, Dict[str, Any]],
    candidates: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Stage 2: Dedupe, quarantine 1-hit fragments, drop 0-hit ghosts & enforce merge/alias guards."""
    added_terms: List[str] = []
    added_keys: List[str] = []
    promoted_from_quarantine = 0
    quarantined_terms: List[str] = []
    merged_count = 0
    dropped_count = 0

    for m in llm_result.get("merges", []) or []:
        ex_name = clean_term(m.get("existing_term") or "", normalize_title_case=False)
        add_aliases = m.get("add_aliases") or []
        if not ex_name or not add_aliases:
            continue
        target_key = find_entry_key(ex_name, None, official_entries)
        if target_key is None:
            continue
        existing = official_entries[target_key]
        if are_conflicting_of_terms(ex_name, existing["term"]):
            continue
        safe_aliases = sanitize_aliases(existing["term"], existing["type"], add_aliases, official_entries)
        seen = {normalize_dedupe_key(existing["term"])} | {
            normalize_dedupe_key(a) for a in existing.get("aliases", [])
        }
        for a in safe_aliases:
            ak = normalize_dedupe_key(a)
            if ak not in seen:
                existing.setdefault("aliases", []).append(a)
                seen.add(ak)
                merged_count += 1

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
        t_key = normalize_dedupe_key(term)

        dup_key = find_entry_key(term, typ, official_entries)
        if dup_key is not None:
            existing = official_entries[dup_key]
            if typ == "character" and len(term.split()) > len(existing["term"].split()):
                old_name = existing["term"]
                existing["term"] = term
                extra = sanitize_aliases(term, typ, [old_name, *raw_aliases], official_entries)
                seen = {normalize_dedupe_key(term)} | {
                    normalize_dedupe_key(a) for a in existing.get("aliases", [])
                }
                for a in extra:
                    ak = normalize_dedupe_key(a)
                    if ak not in seen:
                        existing.setdefault("aliases", []).append(a)
                        seen.add(ak)
                if existing.get("gender", "N/A") == "N/A" and gender in ("M", "F"):
                    existing["gender"] = gender
            else:
                extra_in = (
                    [term, *raw_aliases]
                    if t_key != normalize_dedupe_key(existing["term"])
                    else raw_aliases
                )
                extra = sanitize_aliases(existing["term"], existing["type"], extra_in, official_entries)
                seen = {normalize_dedupe_key(existing["term"])} | {
                    normalize_dedupe_key(a) for a in existing.get("aliases", [])
                }
                for a in extra:
                    ak = normalize_dedupe_key(a)
                    if ak not in seen:
                        existing.setdefault("aliases", []).append(a)
                        seen.add(ak)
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
            first_ep = ep_label
            prev_aliases: List[str] = []
            prev_ctx = ctx_sentence
            total_hits = hits
            if cand_key is not None:
                prev = candidates.pop(cand_key)
                first_ep = prev.get("first_ep", ep_label)
                prev_aliases = list(prev.get("aliases", []))
                if prev.get("context_sentence"):
                    prev_ctx = prev["context_sentence"]
                total_hits += int(prev.get("hits", 0))
                promoted_from_quarantine += 1

            aliases = sanitize_aliases(term, typ, [*prev_aliases, *raw_aliases], official_entries)
            official_entries[t_key] = {
                "term": term,
                "type": typ,
                "gender": gender,
                "aliases": aliases,
                "first_ep": first_ep,
                "hits": total_hits,
                "context_sentence": prev_ctx,
            }
            added_terms.append(f"{term} ({typ})")
            added_keys.append(t_key)
        else:
            if cand_key is not None:
                cand = candidates[cand_key]
                cand["hits"] = int(cand.get("hits", 1)) + hits
                cand["aliases"] = sanitize_aliases(
                    cand["term"], cand["type"], [*cand.get("aliases", []), *raw_aliases], official_entries
                )
            else:
                candidates[t_key] = {
                    "term": term,
                    "type": typ,
                    "gender": gender,
                    "aliases": raw_aliases,
                    "first_ep": ep_label,
                    "hits": hits,
                    "context_sentence": ctx_sentence,
                }
            quarantined_terms.append(term)

    return {
        "added": len(added_terms),
        "added_keys": added_keys,
        "promoted_from_quarantine": promoted_from_quarantine,
        "quarantined": len(quarantined_terms),
        "merged": merged_count,
        "dropped": dropped_count,
        "added_terms": added_terms,
        "quarantined_terms": quarantined_terms,
    }


def get_quarantine_path(series_slug: str, quarantine_dir: Optional[Path] = None) -> Path:
    base = Path(quarantine_dir) if quarantine_dir is not None else QUARANTINE_DIR
    clean = safe_segment(series_slug.removeprefix("private:"), "default")
    return base / f"{clean}.json"


def load_series_quarantine(
    series_slug: str,
    quarantine_dir: Optional[Path] = None,
) -> Dict[str, Dict[str, Any]]:
    path = get_quarantine_path(series_slug, quarantine_dir=quarantine_dir)
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                normalize_dedupe_key(k): v
                for k, v in raw.items()
                if isinstance(v, dict) and v.get("term")
            }
    except Exception as exc:
        logger.debug("Failed to load quarantine %s: %s", path, exc)
    return {}


def save_series_quarantine(
    series_slug: str,
    candidates: Dict[str, Dict[str, Any]],
    quarantine_dir: Optional[Path] = None,
) -> Path:
    path = get_quarantine_path(series_slug, quarantine_dir=quarantine_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, candidates)
    return path


_AR_STUTTER_RE = re.compile(r"\b([\u0600-\u06FF]{3,})\s+(?:ال)?\1(?:ات)?\b")


def _is_valid_arabic_term(ar: str, src_term: str) -> bool:
    if not ar or not ar.strip():
        return False
    if not tr.ARABIC_CHAR_RE.search(ar):
        return False
    if EXTRA_FOREIGN_RE.search(ar):
        return False
    if tr.has_foreign_leak(ar, src_term):
        return False
    # Reject transliteration hyphens inside Arabic words (e.g. "أو-جين") and word stutters
    if re.search(r"[\u0600-\u06FF]-[\u0600-\u06FF]", ar):
        return False
    if _AR_STUTTER_RE.search(ar):
        return False
    return True


_LITERARY_FANTASY_AR: Dict[str, str] = {
    "godfather": "العراب",
    "triumvirate": "الحكم الثلاثي",
    "origin": "الأصل",
    "master knight": "الفارس الأعظم",
    "tower master": "سيد البرج",
    "pirate king": "ملك القراصنة",
    "sea king": "ملك البحر",
    "divine king": "الملك الإلهي",
    "bloodborn": "سليل الدم",
    "seaborn": "أبناء البحر",
    "dragonborn": "سليل التنين",
    "primordial grail": "الكأس البدائية",
    "dark ones": "الكائنات المظلمة",
    "welterweight": "وزن الوسط",
    "welterweight division": "فئة وزن الوسط",
    "featherweight division": "فئة وزن الريشة",
    "nak muay thai": "مقاتل مواي تاي",
    "head matchmaker": "منسق النزالات الرئيسي",
    "title shot": "نزال على اللقب",
    "southpaw stance": "وضعية اليد اليسرى",
    "ebony club": "هراوة الأبنوس",
}

_NOBLE_PREFIX_AR: List[Tuple[str, str]] = [
    ("countess", "الكونتيسة"),
    ("count", "الكونت"),
    ("viscountess", "الفيكونتيسة"),
    ("viscount", "الفيكونت"),
    ("duchess", "الدوقة"),
    ("duke", "الدوق"),
    ("baroness", "البارونة"),
    ("baron", "البارون"),
    ("marchioness", "الماركيزة"),
    ("marquess", "الماركيز"),
    ("marquis", "الماركيز"),
    ("princess", "الأميرة"),
    ("prince", "الأمير"),
    ("empress", "الإمبراطورة"),
    ("emperor", "الإمبراطور"),
    ("queen", "الملكة"),
    ("king", "الملك"),
    ("archbishop", "رئيس الأساقفة"),
    ("cardinal", "الكاردينال"),
    ("saintess", "القديسة"),
    ("saint", "القديس"),
    ("lady", "السيدة"),
    ("lord", "اللورد"),
    ("sir", "السير"),
]

_COLOR_AR: Dict[str, str] = {
    "blue": "الأزرق",
    "crimson": "القرمزي",
    "red": "الأحمر",
    "black": "الأسود",
    "white": "الأبيض",
    "silver": "الفضي",
    "golden": "الذهبي",
    "gold": "الذهبي",
    "dark": "المظلم",
    "great": "العظيم",
    "violet": "البنفسجي",
    "azure": "اللازوردي",
    "emerald": "الزمردي",
}
_FANTASY_NOUN_AR: Dict[str, str] = {
    "tower": "البرج",
    "moon": "القمر",
    "sun": "الشمس",
    "flame": "اللهب",
    "sea": "البحر",
    "star": "النجم",
    "dragon": "التنين",
}

_OF_PREFIX_AR: List[Tuple[str, str]] = [
    ("holy kingdom of", "مملكة {x} المقدسة"),
    ("royal palace of", "قصر {x} الملكي"),
    ("kingdom of", "مملكة {x}"),
    ("empire of", "إمبراطورية {x}"),
    ("capital of", "عاصمة {x}"),
    ("labyrinth of", "متاهة {x}"),
    ("archive of", "أرشيف {x}"),
    ("king of", "ملك {x}"),
    ("queen of", "ملكة {x}"),
    ("lord of", "سيد {x}"),
    ("head of", "زعيم {x}"),
    ("marquess of", "ماركيز {x}"),
    ("sin of", "خطيئة {x}"),
    ("order of", "منظمة {x}"),
    ("union of", "اتحاد {x}"),
]

_SUFFIX_TEMPLATE_AR: List[Tuple[str, str]] = [
    ("family", "آل {x}"),
    ("kingdom", "مملكة {x}"),
    ("empire", "إمبراطورية {x}"),
    ("estate", "إقطاعية {x}"),
    ("manor", "قصر {x}"),
    ("palace", "قصر {x}"),
    ("village", "قرية {x}"),
    ("labyrinth", "متاهة {x}"),
    ("guildmaster", "رئيس نقابة {x}"),
]


def _lookup_wave_root_ar(root: str, wave_map: Dict[str, str]) -> Tuple[str, bool]:
    """Find an already-translated base term (or demonym base like Lartanian -> Lartania) in `wave_map`."""
    rl = root.strip().lower()
    if not rl:
        return "", False
    for k, v in wave_map.items():
        if not v:
            continue
        kl = k.strip().lower()
        if kl == rl:
            return v.strip(), True
    if rl.endswith("ian") and len(rl) >= 5:
        base_a = rl[:-3] + "a"
        base_plain = rl[:-3]
        for k, v in wave_map.items():
            if not v:
                continue
            kl = k.strip().lower()
            if kl == base_a or kl == base_plain:
                return v.strip(), True
    if rl.endswith("an") and len(rl) >= 5:
        base_a = rl[:-2] + "a"
        for k, v in wave_map.items():
            if not v:
                continue
            if k.strip().lower() == base_a:
                return v.strip(), True
    return "", False


def _resolve_root_ar(
    root: str,
    wave_map: Dict[str, str],
    hy_mt_url: str,
    client: Optional[httpx.Client],
) -> Tuple[str, bool]:
    """Return (arabic_root, had_chain). Translates ONLY the base root via Hy-MT3 if absent."""
    cached, hit = _lookup_wave_root_ar(root, wave_map)
    if cached:
        return cached, hit
    prompt = tr.build_hy_mt_prompt(root, [], max_ctx_chars=120, glossary=None)
    ar = _post_hymt_chat(hy_mt_url, prompt, temp=0.0, max_tokens=48, client=client)
    if _is_valid_arabic_term(ar, root):
        return ar.strip(), False
    return "", False


def _try_template_arabic_translation(
    term: str,
    gender: str,
    wave_map: Dict[str, str],
    hy_mt_url: str,
    client: Optional[httpx.Client],
) -> Tuple[Optional[str], bool]:
    """Deterministic Arabic fantasy templates (0 errors, consistent House/Noble/Place/Color naming)."""
    t_clean = re.sub(r"\s+", " ", str(term or "")).strip()
    if not t_clean or not ASCII_LETTER_RE.search(t_clean):
        return None, False
    tl = normalize_dedupe_key(t_clean)

    # 1. Fixed literary-fantasy terms often mangled by 1.8B models
    if tl in _LITERARY_FANTASY_AR:
        return _LITERARY_FANTASY_AR[tl], False

    words = t_clean.split()
    if len(words) < 2:
        return None, False

    # 2. Color + Fantasy noun ("Azure Tower" -> "البرج اللازوردي", "Blue Moon" -> "القمر الأزرق")
    if len(words) == 2:
        c_ar = _COLOR_AR.get(words[0].lower())
        n_ar = _FANTASY_NOUN_AR.get(words[1].lower())
        if c_ar and n_ar:
            return f"{n_ar} {c_ar}", False

    # 3. "House <X>" -> "آل <X>"
    if words[0].lower() == "house" and len(words) <= 3:
        root = " ".join(words[1:])
        ar_r, chained = _resolve_root_ar(root, wave_map, hy_mt_url, client)
        if ar_r:
            return f"آل {ar_r}", chained

    # 4. Noble titles ("Count Palateo" -> "الكونت بالاتيو", respects feminine titles)
    low0 = words[0].lower()
    for eng_t, ar_t in _NOBLE_PREFIX_AR:
        if low0 == eng_t and len(words) <= 3:
            root = " ".join(words[1:])
            if root.lower().startswith("of "):
                break
            eff_ar_t = ar_t
            if gender == "F" and eng_t == "count":
                eff_ar_t = "الكونتيسة"
            elif gender == "F" and eng_t == "duke":
                eff_ar_t = "الدوقة"
            elif gender == "F" and eng_t == "baron":
                eff_ar_t = "البارونة"
            elif gender == "F" and eng_t == "viscount":
                eff_ar_t = "الفيكونتيسة"
            ar_r, chained = _resolve_root_ar(root, wave_map, hy_mt_url, client)
            if ar_r:
                return f"{eff_ar_t} {ar_r}", chained

    # 5. "<Prefix> of <X>" templates
    for pref, fmt in _OF_PREFIX_AR:
        if tl.startswith(pref + " "):
            root = t_clean[len(t_clean) - len(tl) + len(pref) + 1:].strip()
            root = _LEADING_THE_RE.sub("", root).strip()
            if root and len(root.split()) <= 3:
                ar_r, chained = _resolve_root_ar(root, wave_map, hy_mt_url, client)
                if ar_r:
                    return fmt.format(x=ar_r), chained

    # 6. "<X> <Suffix>" templates ("Lartanian Labyrinth" -> "متاهة لارتانيا")
    last_l = words[-1].lower()
    for suf, fmt in _SUFFIX_TEMPLATE_AR:
        if last_l == suf and len(words) <= 3:
            root = _LEADING_THE_RE.sub("", " ".join(words[:-1])).strip()
            if root:
                ar_r, chained = _resolve_root_ar(root, wave_map, hy_mt_url, client)
                if ar_r:
                    return fmt.format(x=ar_r), chained

    return None, False


def _post_hymt_chat(
    base_url: str,
    prompt: str,
    *,
    temp: float = 0.2,
    max_tokens: int = 64,
    client: Optional[httpx.Client] = None,
) -> str:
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
    url = f"{base_url.rstrip('/')}/v1/chat/completions"
    if client is not None:
        resp = client.post(url, json=payload)
        resp.raise_for_status()
        body = resp.json()
    else:
        with httpx.Client(timeout=60.0) as local_client:
            resp = local_client.post(url, json=payload)
            resp.raise_for_status()
            body = resp.json()
    return tr.clean_output(body["choices"][0]["message"]["content"])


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
        if re.search(rf"(?<!\w){re.escape(base_term)}(?!\w)", term, re.IGNORECASE):
            chained[base_term] = ar_val
            continue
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
    new_entries: Dict[str, Dict[str, Any]],
    *,
    existing_translated: Optional[Dict[str, str]] = None,
    hy_mt_url: str = LLAMA_SERVER_URL,
    ensure_running: bool = True,
    prefer_quality_7b: bool = True,
    max_workers: Optional[int] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Stage 3: Dependency-safe parallel wave Hy-MT3 Arabic translation with glossary chaining."""
    t0 = time.perf_counter()

    if max_workers is None:
        try:
            from core.settings import load_settings
            eff_workers = int(load_settings().get("llm_slots", 4) or 4)
        except Exception:
            eff_workers = 4
    else:
        eff_workers = int(max_workers)
    eff_workers = max(1, min(6, eff_workers))

    swapped_to_7b = False
    prev_was_online = False
    prev_profile: Optional[str] = None
    prev_slots = 0
    used_profile = "default"

    if ensure_running:
        if prefer_quality_7b:
            from core.llama_manager import probe_llama_sync, start_llm, stop_llm
            from core.settings import load_settings, resolve_model_path

            quality_model = resolve_model_path("quality")
            if quality_model is not None:
                used_profile = "quality"
                prev = probe_llama_sync()
                prev_was_online = bool(prev.get("online"))
                prev_profile = prev.get("detected_profile") or None
                prev_slots = int(prev.get("total_slots") or 0)
                if not (prev_was_online and prev_profile == "quality"):
                    if progress_cb is not None:
                        progress_cb(
                            "glossary_translate",
                            0,
                            len(new_entries),
                            "Chargement Hy-MT3-7B pour traduction du glossaire...",
                        )
                    stop_llm()
                    start_llm(
                        profile="quality",
                        slots=2,
                        wait_ready=True,
                        timeout=120.0,
                        skip_initial_probe=True,
                    )
                    swapped_to_7b = True
                eff_workers = min(eff_workers, 2)
            else:
                ensure_llm_running()
        else:
            ensure_llm_running()

    translated_map: Dict[str, str] = dict(existing_translated or {})
    wave_buckets: Dict[int, List[Dict[str, Any]]] = {1: [], 2: [], 3: [], 4: []}
    for entry in new_entries.values():
        wc = min(4, max(1, len(entry["term"].split())))
        wave_buckets[wc].append(entry)
    waves = [
        sorted(wave_buckets[k], key=lambda e: (len(e["term"]), e["term"].lower()))
        for k in (1, 2, 3, 4)
        if wave_buckets[k]
    ]

    translated = 0
    rejected = 0
    chained_hits = 0
    total_terms = sum(len(w) for w in waves)
    done_terms = 0

    def _translate_one(
        entry: Dict[str, Any],
        wave_map: Dict[str, str],
        client: httpx.Client,
    ) -> Tuple[Dict[str, Any], str, bool]:
        term = entry["term"]
        gender = str(entry.get("gender") or "N/A")
        ctx = entry.get("context_sentence") or ""
        prev_ctx = [ctx] if ctx else []
        chain_gloss = build_chained_glossary_for_term(term, wave_map)
        had_chain = bool(chain_gloss)
        try:
            # Deterministic fantasy templates first (consistent House/Noble/Place/Color Arabic)
            tpl_ar, tpl_chained = _try_template_arabic_translation(
                term, gender, wave_map, hy_mt_url, client
            )
            if tpl_ar and _is_valid_arabic_term(tpl_ar, term):
                return entry, tpl_ar.strip(), (had_chain or tpl_chained)

            # Weapon/item template for "<X> Club" so "Club" is never mistranslated as "نادي"
            t_words = term.split()
            if (
                str(entry.get("type") or "").lower() == "item"
                and 2 <= len(t_words) <= 3
                and t_words[-1].lower() == "club"
            ):
                root = " ".join(t_words[:-1])
                ar_r, r_chained = _resolve_root_ar(root, wave_map, hy_mt_url, client)
                if ar_r and _is_valid_arabic_term(f"هراوة {ar_r}", term):
                    return entry, f"هراوة {ar_r}", (had_chain or r_chained)

            prompt = tr.build_hy_mt_prompt(
                term,
                prev_ctx,
                max_ctx_chars=180,
                glossary=chain_gloss or None,
            )
            ar = _post_hymt_chat(hy_mt_url, prompt, temp=0.05, max_tokens=64, client=client)
            if not _is_valid_arabic_term(ar, term):
                prompt_no_ctx = tr.build_hy_mt_prompt(
                    term,
                    [],
                    max_ctx_chars=180,
                    glossary=chain_gloss or None,
                )
                ar = _post_hymt_chat(hy_mt_url, prompt_no_ctx, temp=0.0, max_tokens=64, client=client)
            # Full-name surname consistency guard ("Tonio Palateo" must preserve wave_map["Palateo"])
            ws = term.split()
            if (
                str(entry.get("type") or "").lower() == "character"
                and len(ws) == 2
                and _is_valid_arabic_term(ar, term)
            ):
                last_ar, last_hit = _lookup_wave_root_ar(ws[1], wave_map)
                if last_hit and last_ar and last_ar not in ar:
                    first_ar, _ = _resolve_root_ar(ws[0], wave_map, hy_mt_url, client)
                    if first_ar and _is_valid_arabic_term(f"{first_ar} {last_ar}", term):
                        return entry, f"{first_ar} {last_ar}", True
            if _is_valid_arabic_term(ar, term):
                return entry, ar.strip(), had_chain
            return entry, "", had_chain
        except Exception as exc:
            logger.warning("Stage 3 failed to translate '%s': %s", term, exc)
            return entry, "", had_chain

    limits = httpx.Limits(
        max_connections=eff_workers + 2,
        max_keepalive_connections=eff_workers + 2,
    )
    try:
        with httpx.Client(timeout=60.0, limits=limits) as client:
            # Wave 0: Pre-translate recurring proper-noun roots shared across >= 2 multi-word entries
            # (Guarantees 100% consistent Arabic surnames like Farreira across Kiril/Airen/Baron/Estate/Family!)
            standalone_lows = {k.strip().lower() for k in translated_map} | {
                e["term"].strip().lower() for e in wave_buckets.get(1, [])
            }
            root_counts: Dict[str, int] = {}
            root_canon: Dict[str, str] = {}
            _nob_set = {t for t, _ in _NOBLE_PREFIX_AR} | {"house"}
            _suf_set = {"family", "estate", "manor", "palace", "kingdom", "empire", "territory", "village", "labyrinth"}
            for entry in new_entries.values():
                ws = entry["term"].split()
                if len(ws) != 2 or not ASCII_LETTER_RE.search(entry["term"]):
                    continue
                w0l, w1l = ws[0].lower(), ws[1].lower()
                cand_root = ""
                if w0l in _nob_set:
                    cand_root = ws[1]
                elif w1l in _suf_set:
                    cand_root = ws[0]
                elif str(entry.get("type") or "").lower() == "character":
                    cand_root = ws[1]
                cl = cand_root.strip().lower()
                if cl and len(cl) >= 4 and cl not in standalone_lows:
                    root_counts[cl] = root_counts.get(cl, 0) + 1
                    root_canon.setdefault(cl, cand_root.strip())
            shared_roots = [root_canon[cl] for cl, cnt in root_counts.items() if cnt >= 2]
            if shared_roots and not (cancel_check and cancel_check()):
                def _tr_root(r: str) -> Tuple[str, str]:
                    try:
                        ar_r, _ = _resolve_root_ar(r, translated_map, hy_mt_url, client)
                        return r, ar_r
                    except Exception:
                        return r, ""

                if min(eff_workers, len(shared_roots)) <= 1:
                    root_results = [_tr_root(r) for r in shared_roots]
                else:
                    with ThreadPoolExecutor(max_workers=min(eff_workers, len(shared_roots))) as pool:
                        root_results = list(pool.map(_tr_root, shared_roots))
                for r_name, r_ar in root_results:
                    if r_ar:
                        translated_map[r_name] = r_ar

            for wave in waves:
                if cancel_check and cancel_check():
                    break
                wave_translated_map = dict(translated_map)
                workers = min(eff_workers, len(wave))
                if workers <= 1:
                    results = [_translate_one(entry, wave_translated_map, client) for entry in wave]
                else:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        results = list(
                            pool.map(lambda e: _translate_one(e, wave_translated_map, client), wave)
                        )
                for entry, ar_clean, had_chain in results:
                    if had_chain:
                        chained_hits += 1
                    if ar_clean:
                        entry["ar"] = ar_clean
                        translated_map[entry["term"]] = ar_clean
                        translated += 1
                    else:
                        entry["ar"] = ""
                        rejected += 1
                    done_terms += 1
                if progress_cb is not None:
                    progress_cb(
                        "glossary_translate",
                        done_terms,
                        total_terms,
                        f"Traduction glossaire {done_terms}/{total_terms}",
                    )
    finally:
        if swapped_to_7b:
            from core.llama_manager import start_llm, stop_llm
            from core.settings import load_settings

            stop_llm()
            if prev_was_online:
                cfg = load_settings()
                restore_profile = prev_profile or str(cfg.get("llm_profile") or "turbo")
                restore_slots = prev_slots if prev_slots > 0 else int(cfg.get("llm_slots", 4) or 4)
                start_llm(
                    profile=restore_profile,
                    slots=restore_slots,
                    wait_ready=True,
                    timeout=90.0,
                    skip_initial_probe=True,
                )

    dt = round(time.perf_counter() - t0, 2)
    return {
        "status": "completed",
        "translated": translated,
        "rejected": rejected,
        "chained_hits": chained_hits,
        "elapsed_s": dt,
        "model_profile": used_profile,
        "swapped_to_7b": swapped_to_7b,
    }


def _seed_official_entries(existing_glossary: Dict[str, Any]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """Convert an existing ScanFlow glossary dict into Stage-2 official_entries + translated_map."""
    flat = tr.normalize_glossary_dict(existing_glossary)
    official: Dict[str, Dict[str, Any]] = {}
    translated: Dict[str, str] = {}
    for k, v in flat.items():
        if not k:
            continue
        ar_val, norm_g = tr._extract_glossary_value(v)
        g_tag = "M" if norm_g == "male" else ("F" if norm_g == "female" else "N/A")
        typ = str(v.get("type", "title")).lower() if isinstance(v, dict) else "title"
        aliases = list(v.get("aliases", [])) if isinstance(v, dict) and isinstance(v.get("aliases"), list) else []
        key = normalize_dedupe_key(k)
        official[key] = {
            "term": str(k),
            "type": typ,
            "gender": g_tag,
            "aliases": [str(a) for a in aliases if a],
            "ar": ar_val,
        }
        if ar_val:
            translated[str(k)] = ar_val
    return official, translated


def extract_glossary_for_chapters(
    series_slug: str,
    chapter_batches: List[Tuple[str, List[Dict[str, Any]]]],
    existing_glossary: Optional[Dict[str, Any]] = None,
    *,
    lang: str = "en",
    persist_quarantine: bool = False,
    quarantine_dir: Optional[Path] = None,
    hy_mt_url: str = LLAMA_SERVER_URL,
    ensure_hymt: bool = True,
    ner_config: Optional[Dict[str, Any]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Run Stage 0 -> Stage 1 (GLiNER CPU 0s-swap OR Qwen3-4B) -> Stage 2 -> Stage 3 (Hy-MT3)."""
    from core.settings import load_settings, resolve_active_ner_config

    official_entries, existing_translated = _seed_official_entries(existing_glossary or {})
    candidates = load_series_quarantine(series_slug, quarantine_dir=quarantine_dir)
    initial_keys = set(official_entries.keys())
    per_chapter_stats: List[Dict[str, Any]] = []
    total_ch = len(chapter_batches)
    cancelled = False

    active_ner = ner_config if ner_config is not None else resolve_active_ner_config()
    use_gliner = bool(active_ner and active_ner.get("engine") == "gliner")
    used_engine = "gliner_hymt3" if use_gliner else "qwen3_hymt3"

    # Auto-detect dominant script from actual OCR bubbles (overrides stale chapter_info["lang"])
    sample_bubbles = [b for _lbl, bs in chapter_batches for b in bs[:30]]
    if sample_bubbles:
        try:
            from gliner_ner.engine import detect_bubbles_lang

            eff_lang = detect_bubbles_lang(sample_bubbles, fallback=lang)
        except Exception:
            eff_lang = lang
    else:
        eff_lang = lang

    if use_gliner and active_ner is not None:
        from core.llama_manager import stop_llm, trim_process_memory
        from gliner_ner import (
            GlinerConfig,
            GlinerGlossaryExtractor,
            consolidate_official_entries,
            infer_character_genders_cumulative,
            resolve_model_for_lang,
        )

        # RAM safety for 7B profile on 15.4 GB laptops; keep Hy-MT3 alive on 1.8B profiles (0s swap!)
        try:
            cur_settings = load_settings()
            if cur_settings.get("llm_profile") == "quality":
                import psutil

                avail_gb = float(psutil.virtual_memory().available) / float(1024 ** 3)
                if avail_gb < 2.5:
                    stop_llm()
        except Exception:
            pass

        models_dir_gl = Path(active_ner["models_dir"])
        eff_model_key = resolve_model_for_lang(str(active_ner["model_key"]), eff_lang, base_dir=models_dir_gl)
        extractor = GlinerGlossaryExtractor(
            GlinerConfig(
                model_key=eff_model_key,
                model_dir=models_dir_gl / eff_model_key,
            )
        )
        score_acc: Dict[str, float] = {}
        bw_acc: Dict[str, int] = {}
        all_lines: List[str] = []
        try:
            for idx, (ep_label, raw_bubbles) in enumerate(chapter_batches, start=1):
                if cancel_check and cancel_check():
                    cancelled = True
                    break
                if progress_cb is not None:
                    progress_cb("glossary_ner", idx - 1, total_ch, f"GLiNER NER {idx}/{total_ch}: {ep_label}")
                import inspect

                ex_kwargs: Dict[str, Any] = {
                    "lang": eff_lang,
                    "score_accumulator": score_acc,
                    "bw_accumulator": bw_acc,
                    "line_accumulator": all_lines,
                }
                try:
                    sig = inspect.signature(extractor.extract_chapter)
                    if "series_name" in sig.parameters or any(
                        p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                    ):
                        ex_kwargs["series_name"] = series_slug
                except (TypeError, ValueError):
                    pass
                st = extractor.extract_chapter(
                    ep_label,
                    raw_bubbles,
                    official_entries,
                    candidates,
                    **ex_kwargs,
                )
                st["elapsed_s"] = round(float(st.get("elapsed_ms", 0.0)) / 1000.0, 2)
                st["engine"] = eff_model_key
                per_chapter_stats.append(st)
                if progress_cb is not None:
                    progress_cb("glossary_ner", idx, total_ch, f"GLiNER NER {idx}/{total_ch}: {ep_label}")
            if not cancelled:
                consolidate_official_entries(
                    official_entries,
                    lang=eff_lang,
                    protected_keys=initial_keys,
                    bubble_width_map=bw_acc,
                )
                infer_character_genders_cumulative(
                    official_entries,
                    all_lines,
                    lang=eff_lang,
                    protected_keys=initial_keys,
                )
        finally:
            extractor.unload()
            try:
                trim_process_memory()
            except Exception:
                pass
    else:
        def _run_ner_pass(ner_base_url: str) -> None:
            nonlocal cancelled
            for idx, (ep_label, raw_bubbles) in enumerate(chapter_batches, start=1):
                if cancel_check and cancel_check():
                    cancelled = True
                    break
                if progress_cb is not None:
                    progress_cb("glossary_ner", idx - 1, total_ch, f"NER {idx}/{total_ch}: {ep_label}")
                ep_lines, pre_stats = clean_bubbles_for_ner(raw_bubbles, lang=lang, series_name=series_slug)
                if not ep_lines:
                    per_chapter_stats.append({"chapter": ep_label, **pre_stats, "added": 0, "quarantined": 0})
                    continue
                ep_text = "\n".join(ep_lines)
                known_terms = [e["term"] for e in official_entries.values()]
                ner_res = call_qwen3_ner(
                    ner_base_url,
                    ep_label,
                    ep_text,
                    known_terms,
                    series_name=series_slug,
                )
                q_stats = apply_quarantine(ep_label, ep_lines, ner_res["result"], official_entries, candidates)
                per_chapter_stats.append({
                    "chapter": ep_label,
                    **pre_stats,
                    "added": q_stats["added"],
                    "promoted_from_quarantine": q_stats["promoted_from_quarantine"],
                    "quarantined": q_stats["quarantined"],
                    "merged": q_stats["merged"],
                    "dropped": q_stats["dropped"],
                    "elapsed_s": round(ner_res["elapsed_s"], 2),
                    "has_think": ner_res["has_think"],
                    "aborted_loop": bool(ner_res.get("aborted_loop", False)),
                    "predicted_n": int(ner_res.get("predicted_n", 0)),
                })
                if progress_cb is not None:
                    progress_cb("glossary_ner", idx, total_ch, f"NER {idx}/{total_ch}: {ep_label}")

        run_with_ner_model(_run_ner_pass)

    if persist_quarantine and not cancelled:
        save_series_quarantine(series_slug, candidates, quarantine_dir=quarantine_dir)

    if cancelled:
        return {
            "engine": used_engine,
            "draft_entries": {},
            "quarantined_count": len(candidates),
            "stage3": {"status": "cancelled", "translated": 0, "rejected": 0, "chained_hits": 0},
            "chapters": per_chapter_stats,
            "cancelled": True,
        }

    newly_promoted: Dict[str, Dict[str, Any]] = {
        k: v for k, v in official_entries.items() if k not in initial_keys
    }

    stage3_meta: Dict[str, Any] = {"status": "skipped", "translated": 0, "rejected": 0, "chained_hits": 0}
    if newly_promoted:
        stage3_meta = translate_promoted_terms(
            newly_promoted,
            existing_translated=existing_translated,
            hy_mt_url=hy_mt_url,
            ensure_running=ensure_hymt,
            cancel_check=cancel_check,
            progress_cb=progress_cb,
        )

    draft_entries: Dict[str, Dict[str, Any]] = {}
    for entry in newly_promoted.values():
        ar_val = str(entry.get("ar") or "").strip()
        if not ar_val:
            continue
        draft_entries[entry["term"]] = {
            "ar": ar_val,
            "type": entry.get("type", "title"),
            "gender": entry.get("gender", "N/A"),
            "aliases": list(entry.get("aliases", [])),
            "hits": int(entry.get("hits", 1)),
            "context_sentence": str(entry.get("context_sentence") or ""),
        }

    return {
        "engine": used_engine,
        "draft_entries": draft_entries,
        "quarantined_count": len(candidates),
        "stage3": stage3_meta,
        "chapters": per_chapter_stats,
    }


def merge_glossary_entries_preserving_existing(
    existing: Dict[str, Any],
    new_entries: Dict[str, Dict[str, Any]],
) -> Tuple[Dict[str, Any], int]:
    """Merge newly extracted entries into `existing` without ever overwriting existing user entries."""
    merged = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    existing_keys = {normalize_dedupe_key(k) for k in merged.keys() if k}
    added = 0
    for term, entry in new_entries.items():
        if not term or not isinstance(entry, dict):
            continue
        ar_val = str(entry.get("ar") or "").strip()
        if not ar_val:
            continue
        t_key = normalize_dedupe_key(term)
        if t_key in existing_keys:
            continue
        merged[term] = {
            "ar": ar_val,
            "type": entry.get("type", "title"),
            "gender": entry.get("gender", "N/A"),
            "aliases": list(entry.get("aliases", [])),
        }
        existing_keys.add(t_key)
        added += 1
    return merged, added
