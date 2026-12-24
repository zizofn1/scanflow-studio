"""Qwen3-4B-Q4_K_M.gguf Glossary Extractor v3 (Pre-Filter + NER-only v3 + Quarantine + Optional Hy-MT3).

Non-destructive v3 pipeline building on `scripts/test_glossary_qwen3.py`:
  Stage 0: Python Pre-Filter (`clean_bubbles_for_ner`)
  Stage 1: Qwen3-4B `ner_only_v3` prompt (English-only, Title Case, OCR typos in aliases, merges)
  Stage 2: Python Quarantine Filter (`apply_quarantine`)
  Stage 3: Optional Hy-MT3 Arabic translation pass (`--translate-terms`) AFTER Qwen3-4B exits
"""

from __future__ import annotations

import argparse
import difflib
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
DEFAULT_OUT = DATA_DIR / "glossary_v3_ep01_10.json"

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
GENERIC_STOPWORDS = {
    "revenge", "faction", "orphanage", "riddle", "boost", "tail", "magic",
    "sword", "king", "queen", "knight", "mage", "monster", "dungeon", "guild",
    "empire", "kingdom", "manor", "estate", "family", "house", "master",
    "young master", "the young master", "head of the family", "the game",
    "the ring", "the will", "eye contact", "self-development", "stare",
    "sigh", "boom", "fwoom", "gasp", "thud", "crash", "slam",
    "grand mansion", "mercenaries", "conference room",
    "the patron of villains", "patron of villains",
}

STRONG_INDICATOR_RE = re.compile(
    r"\b(?:Count|Lord|Lady|Duke|Duchess|Prince|Princess|King|Queen|Emperor|Empress"
    r"|Archbishop|Guildmaster|House|Empire|Kingdom|Kingdoms|Guild|Labyrinth|Manor"
    r"|City|Sin of|Eye of|Swordmaster|Godfather)\b",
    re.IGNORECASE,
)

EXTRA_FOREIGN_RE = re.compile(
    r"[\u0E00-\u0E7F\u0400-\u04FF\u3040-\u30FF\uAC00-\uD7AF\u4E00-\u9FFF]"
)

JSON_SCHEMA_V3 = {
    "type": "object",
    "properties": {
        "new_entries": {
            "type": "array",
            "maxItems": 20,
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
                        "items": {"type": "string"},
                    },
                },
                "required": ["term", "type", "gender", "aliases"],
                "additionalProperties": False,
            },
        },
        "merges": {
            "type": "array",
            "maxItems": 15,
            "items": {
                "type": "object",
                "properties": {
                    "existing_term": {"type": "string"},
                    "add_aliases": {
                        "type": "array",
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

SYSTEM_PROMPT_V3 = """You are a strict Named Entity Recognition (NER) extractor for manhwa glossaries.
Extract ONLY genuinely NEW PROPER NOUNS from this episode.

STRICT RULES:
1. OUTPUT ENGLISH ONLY (0 Arabic, no other scripts).
2. Allowed "type" ONLY: "character" | "place" | "org" | "skill" | "item" | "title".
   - character: Named people, nobles, named monsters, or named gods (e.g. "Renee", "Count Palateo", "Lavard Greystone").
   - place: Named kingdoms, empires, cities, regions, labyrinths, manors, or landmarks (e.g. "Lartanian Labyrinth", "Asteria").
   - org: Named noble houses, guilds, factions, unions, or organizations (e.g. "House Palento", "Ancient Hunters").
   - skill: Named spells, abilities, techniques, or powers (e.g. "Eye of Insight", "Sin of Wrath").
   - item: Named artifacts, relics, legendary weapons, or named books/games (e.g. "Avalon").
   - title: Unique epithets, legendary groups, or named ranks WITHOUT a person's name (e.g. "Godfather", "Five Prime Sins").
3. "gender": "M" or "F" ONLY for "character" when clear from context, titles, or pronouns; otherwise "N/A".
4. NORMALIZATION & OCR TYPOS: Always put clean, properly spaced Title Case in "term" (e.g. "Blue Moon", "The Union of Eastern Kingdoms"), and put OCR misspellings, merged words, or short variants from the text in "aliases" (e.g. ["blue oro"], ["Theunion ofeastern kingdoms"]).
5. MERGES: If a mention is an alias, title, or spelling variant of an already-known official entry (e.g. "Duchess Altia" for "Lauria Altia"), emit it under "merges": [{"existing_term": "Lauria Altia", "add_aliases": ["Duchess Altia"]}] instead of creating a duplicate.
6. STRICT EXCLUSIONS: Do NOT extract the series title, episode numbers, credits, generic nouns ("Grand Mansion", "Mercenaries", "Conference Room", "Revenge"), SFX, or isolated OCR gibberish fragments from maps/signs (like "rsipe", "lwe", "yuy", "choldaic").
7. If nothing new appears in this episode, return {"new_entries": [], "merges": []}.
/no_think"""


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


def clean_term(term: str, *, title_case_if_lower: bool = True) -> str:
    t = unicodedata.normalize("NFKD", str(term or "")).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"\s+", " ", t).strip(" .,:;\"'")
    if title_case_if_lower and t and t == t.lower():
        small = {"of", "the", "and", "in", "on", "at", "for", "to"}
        words = t.split()
        t = " ".join(
            w if (i > 0 and w in small) else w.capitalize()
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
    elif re.match(r"^house\s+", tl) or re.search(r"\b(?:guild|faction|order|association|union)\b", tl):
        typ = "org"
        gender = "N/A"
    elif re.search(r"\b(?:kingdom|kingdoms|empire|labyrinth|archive|city|forest|mountain|valley)\b", tl):
        typ = "place"
        gender = "N/A"
    elif tl.startswith("sin of ") or tl.startswith("eye of "):
        typ = "skill"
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
    return False


def base_root(term: str) -> str:
    tl = term.lower()
    tl = re.sub(r"^the\s+", "", tl)
    tl = re.sub(r"^(?:house|count|duke|duchess|lord|lady|baron)\s+", "", tl)
    tl = re.sub(r"'s\b.*$", "", tl)
    tl = re.sub(r"\s+(?:family|manor|estate|study|house|remains|mark)$", "", tl)
    return tl.strip()


def find_entry_key(
    term: str,
    typ: Optional[str],
    store: Dict[str, Dict[str, Any]],
) -> Optional[str]:
    tl = term.lower()
    if tl in store:
        return tl
    for key, entry in store.items():
        if entry["term"].lower() == tl:
            return key
        for a in entry.get("aliases", []):
            if a.lower() == tl:
                return key

    new_root = base_root(term)
    for key, entry in store.items():
        existing = entry["term"]
        ex_l = existing.lower()
        ex_root = base_root(existing)

        if new_root and ex_root and len(new_root) >= 5 and len(ex_root) >= 5:
            ratio = difflib.SequenceMatcher(None, new_root, ex_root).ratio()
            if (
                ratio >= 0.80
                and typ in ("org", "place")
                and entry["type"] in ("org", "place")
            ):
                return key
            if (
                ratio >= 0.80
                and (typ is None or typ == entry["type"])
                and len(term.split()) == len(existing.split())
            ):
                return key

        if typ == "character" and entry["type"] == "character":
            w_new = tl.split()
            w_ex = ex_l.split()
            if (len(w_new) == 1 and w_new[0] in w_ex) or (len(w_ex) == 1 and w_ex[0] in w_new):
                return key
    return None


def _merge_aliases(target_aliases: List[str], term: str, new_aliases: List[str]) -> List[str]:
    seen = {term.lower()} | {a.lower() for a in target_aliases}
    added: List[str] = []
    for a in new_aliases:
        ac = clean_term(a, title_case_if_lower=False)
        if not ac:
            continue
        acl = ac.lower()
        if acl not in seen:
            target_aliases.append(ac)
            seen.add(acl)
            added.append(ac)
    return added


def count_hits_and_context(variants: List[str], ep_lines: List[str]) -> Tuple[int, str]:
    clean_vars = sorted({v.strip() for v in variants if v and v.strip()}, key=len, reverse=True)
    if not clean_vars or not ep_lines:
        return 0, ""
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(v) for v in clean_vars) + r")(?!\w)",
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
    """Stage 2: Filter 0-hit ghosts, quarantine 1-hit fragments, promote valid entities, apply merges."""
    added_terms: List[str] = []
    promoted_from_quarantine = 0
    quarantined_terms: List[str] = []
    merged_count = 0
    dropped_count = 0

    # 1. Process merges first
    for m in llm_result.get("merges", []) or []:
        ex_name = clean_term(m.get("existing_term") or "", title_case_if_lower=False)
        add_aliases = m.get("add_aliases") or []
        if not ex_name or not add_aliases:
            continue
        target_key = find_entry_key(ex_name, None, official_entries)
        if target_key is None:
            continue
        existing = official_entries[target_key]
        newly_added = _merge_aliases(existing["aliases"], existing["term"], add_aliases)
        if newly_added:
            merged_count += len(newly_added)

    # 2. Process new_entries
    for item in llm_result.get("new_entries", []) or []:
        term = clean_term(item.get("term") or "", title_case_if_lower=True)
        raw_aliases = [clean_term(a, title_case_if_lower=False) for a in (item.get("aliases") or [])]
        raw_aliases = [a for a in raw_aliases if a and a.lower() != term.lower()]

        if is_junk_term(term):
            dropped_count += 1
            continue

        typ, gender = enforce_type_rules(
            term,
            item.get("type", "title"),
            item.get("gender", "N/A"),
        )

        # Duplicate of an already-official entry?
        dup_key = find_entry_key(term, typ, official_entries)
        if dup_key is not None:
            existing = official_entries[dup_key]
            if typ == "character" and len(term.split()) > len(existing["term"].split()):
                old_name = existing["term"]
                existing["term"] = term
                _merge_aliases(existing["aliases"], term, [old_name, *raw_aliases])
                if existing["gender"] == "N/A" and gender in ("M", "F"):
                    existing["gender"] = gender
            else:
                extras = [term, *raw_aliases] if term.lower() != existing["term"].lower() else raw_aliases
                _merge_aliases(existing["aliases"], existing["term"], extras)
            merged_count += 1
            continue

        variants = [term, *raw_aliases]
        hits, ctx_sentence = count_hits_and_context(variants, ep_lines)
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
                if not prev_ctx:
                    prev_ctx = prev.get("context_sentence", "")
                elif prev.get("context_sentence"):
                    prev_ctx = prev["context_sentence"]
                total_hits += prev.get("hits", 0)
                promoted_from_quarantine += 1

            aliases: List[str] = []
            _merge_aliases(aliases, term, [*prev_aliases, *raw_aliases])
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
                _merge_aliases(cand["aliases"], cand["term"], raw_aliases)
            else:
                aliases = []
                _merge_aliases(aliases, term, raw_aliases)
                candidates[term.lower()] = {
                    "term": term,
                    "type": typ,
                    "gender": gender,
                    "aliases": aliases,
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


def call_llm_v3(ep: int, ep_text: str, known_terms: List[str]) -> Dict[str, Any]:
    known_block = ", ".join(known_terms) if known_terms else "(none)"
    user_prompt = (
        f"Manhwa: The Patron Of Villains — Episode {ep}\n"
        f"Already known official terms (do NOT duplicate; emit aliases/titles under merges): {known_block}\n\n"
        f"Dialogue:\n{ep_text}\n\n"
        f"Extract ONLY genuinely NEW proper nouns and merges from Episode {ep}."
    )
    payload = {
        "model": "qwen3-4b",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT_V3},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "top_p": 0.9,
        "max_tokens": 600,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "glossary_entries_v3",
                "strict": True,
                "schema": JSON_SCHEMA_V3,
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
    content = body["choices"][0]["message"]["content"]
    usage = body.get("usage", {})
    parsed = parse_v3_response_safe(content)
    return {"result": parsed, "elapsed_s": dt, "usage": usage}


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


def translate_promoted_terms(
    official_entries: Dict[str, Dict[str, Any]],
    *,
    hy_mt_url: str = "http://127.0.0.1:8080",
    auto_start_hymt: bool = False,
    hymt_model: Path = HYMT_DEFAULT_MODEL,
) -> Dict[str, Any]:
    """Stage 3: Translate ONLY promoted official entries into Arabic via Hy-MT3."""
    target_url = hy_mt_url.rstrip("/")
    proc: Optional[subprocess.Popen] = None
    log_f = None
    t0 = time.perf_counter()

    try:
        if not is_server_healthy(target_url):
            if auto_start_hymt and hymt_model.exists():
                target_url = f"http://127.0.0.1:{HYMT_TEMP_PORT}"
                log_path = DATA_DIR / "hymt3_glossary_v3_server.log"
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
                return {"status": "skipped", "reason": msg, "translated": 0, "rejected": 0, "elapsed_s": 0.0}

        translated = 0
        rejected = 0
        for entry in official_entries.values():
            term = entry["term"]
            ctx = entry.get("context_sentence") or ""
            prev_ctx = [ctx] if ctx else []
            prompt = build_hy_mt_prompt(term, prev_ctx, max_ctx_chars=180)
            try:
                ar = _post_hymt_chat(target_url, prompt, temp=0.2, max_tokens=64)
                if not _is_valid_arabic_term(ar, term):
                    prompt_no_ctx = build_hy_mt_prompt(term, [], max_ctx_chars=180)
                    ar = _post_hymt_chat(target_url, prompt_no_ctx, temp=0.0, max_tokens=64)
                if _is_valid_arabic_term(ar, term):
                    entry["ar"] = ar.strip()
                    translated += 1
                else:
                    entry["ar"] = ""
                    rejected += 1
            except Exception as exc:
                print(f"  [WARN] Failed to translate '{term}': {exc}", flush=True)
                entry["ar"] = ""
                rejected += 1

        dt = round(time.perf_counter() - t0, 2)
        print(f"Stage 3 DONE: {translated} translated, {rejected} rejected in {dt:.1f}s.", flush=True)
        return {
            "status": "completed",
            "model": hymt_model.name if proc is not None else "external",
            "url": target_url,
            "translated": translated,
            "rejected": rejected,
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
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "model": MODEL_PATH.name,
                "mode": "ner_only_v3",
                "episodes": episodes_label,
                "total_official": len(official_entries),
                "total_quarantined": len(candidates),
                "total_elapsed_s": round(total_dt, 2),
                "stage3_translation": stage3_meta,
                "per_episode": per_ep_stats,
                "entries": list(official_entries.values()),
                "quarantined": list(candidates.values()),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="v3 Glossary Extractor & Hy-MT3 Translator")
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
    print(f"Starting llama-server with {MODEL_PATH.name} (NER-only v3) on port {PORT}...", flush=True)
    log_path = DATA_DIR / "qwen3_glossary_v3_server.log"
    with open(log_path, "w", encoding="utf-8") as log_f:
        proc = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT)
        try:
            wait_for_server(BASE_URL, timeout_s=90.0)
            print("Qwen3-4B server ready!\n", flush=True)

            for ep in episodes:
                raw_bubbles = load_episode_bubbles(ep)
                ep_lines, pre_stats = clean_bubbles_for_ner(raw_bubbles)
                ep_text = "\n".join(ep_lines)
                known_terms = [v["term"] for v in official_entries.values()]
                res = call_llm_v3(ep, ep_text, known_terms)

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
                    f"pt={pt:4d} | {dt:5.1f}s | {q_stats['added_terms']}",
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

    total_dt = time.perf_counter() - total_t0
    save_outputs(out_path, episodes_label, official_entries, candidates, per_ep_stats, total_dt, stage3_meta)
    print(
        f"\nDONE! {len(official_entries)} official, {len(candidates)} quarantined "
        f"across episodes {episodes_label} in {total_dt:.1f}s -> {out_path}"
    )


if __name__ == "__main__":
    main()
