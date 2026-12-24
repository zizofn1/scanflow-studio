"""Qwen3-4B-Q4_K_M.gguf Glossary Extractor (English-only NER + Classification + Dedup).
Arabic translation is intentionally omitted (handled separately by Hy-MT).
"""

from __future__ import annotations

import difflib
import json
import re
import subprocess
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT / "models" / "Qwen3-4B-Q4_K_M.gguf"
DATA_DIR = ROOT / "decrypted_patron_of_villains"
OUT_DETAILED = DATA_DIR / "glossary_v2_ep01_10.json"

PORT = 18091
BASE_URL = f"http://127.0.0.1:{PORT}"

PURE_NOISE_RE = re.compile(r"^[\d\s\W_]+$")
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
}

JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "entries": {
            "type": "array",
            "maxItems": 15,
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "type": {
                        "type": "string",
                        "enum": ["character", "place", "org", "skill", "title", "item"],
                    },
                    "gender": {
                        "type": "string",
                        "enum": ["M", "F", "unknown", "N/A"],
                    },
                },
                "required": ["term", "type", "gender"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["entries"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are a strict Named Entity Recognition (NER) extractor for manhwa glossaries.
Extract ONLY genuinely NEW PROPER NOUNS from this episode. Do NOT translate to Arabic.

Allowed types (STRICT):
- character: Named people, nobles, named monsters, or named gods (e.g. "Jin-Woo", "Lady Aria", "Duke Vance", "Count Leon"). Set gender to M, F, or unknown. NEVER classify a person as item or org.
- place: Named kingdoms, empires, cities, regions, dungeons, or specific named landmarks (e.g. "Valoria Kingdom", "Red Gate", "Tower of Dawn"). Set gender="N/A".
- org: Named noble houses, guilds, factions, or secret organizations (e.g. "House Vance", "Hunters Guild", "Crimson Order"). Set gender="N/A".
- skill: Named spells, named abilities, named techniques, or named powers (e.g. "Shadow Extraction", "Dragon's Breath"). Set gender="N/A".
- title: Specific unique epithets, legendary groups, or named ranks WITHOUT a person's name (e.g. "Shadow Monarch", "Seven Deadly Sins", "Swordmaster"). Set gender="N/A".
- item: Named artifacts, relics, legendary weapons, or named games/books (e.g. "Excalibur", "Chronicles of Chaos"). NEVER put people or generic objects here. Set gender="N/A".

STRICT EXCLUSION RULES:
1. NEVER extract generic English words, common nouns, or SFX (NO "Revenge", "Faction", "Orphanage", "Riddle", "Boost", "Tail", "Eye Contact", "The Game", "The Ring", "Human Trafficking", "Golem", "Fwoom").
2. NEVER extract possessive/derivative variants of an already known name (if "House Vance" is known, DO NOT extract "Vance's Manor", "Vance Estate", "Vance's Study", "Vance Family").
3. NEVER extract full sentences or phrases longer than 4 words.
4. NEVER repeat any term already in "Already known".
5. Fix obvious OCR spacing glitches (e.g. "Thekingdom ofnorth" -> "Kingdom of North") and use clean ASCII English Title Case (no invented accents).
6. Quality over quantity: if an episode only has 0 to 5 genuinely NEW proper nouns, return only those (an empty list [] is completely fine!).
/no_think"""


def wait_for_server(timeout_s: float = 90.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{BASE_URL}/health", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("llama-server did not become healthy in time")


def normalize_bubble(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    alpha = [c for c in t if c.isalpha()]
    if alpha and sum(1 for c in alpha if c.isupper()) / len(alpha) > 0.85:
        t = t.lower()
        t = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), t)
        t = re.sub(r"\bi\b", "I", t)
    return t


def load_episode_text(ep: int) -> str:
    path = DATA_DIR / f"The_Patron_Of_Villains_Episode_{ep:02d}.json"
    bubbles = json.loads(path.read_text(encoding="utf-8"))
    lines: List[str] = []
    for b in bubbles:
        t = (b.get("text") or "").strip()
        if not t or len(t) <= 2 or PURE_NOISE_RE.match(t):
            continue
        lines.append(normalize_bubble(t))
    return "\n".join(lines)


def clean_term(term: str) -> str:
    # Strip accents (e.g., Patrón -> Patron) & normalize whitespace
    t = unicodedata.normalize("NFKD", term).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"\s+", " ", t).strip(" .,:;\"'")
    # Strip leading "The " on non-titles if redundant? Keep "The " only if multi-word title
    return t


def enforce_type_rules(term: str, typ: str, gender: str) -> tuple[str, str]:
    tl = term.lower()
    # Rule 1: If gender is M or F, it's a character!
    if gender in ("M", "F"):
        typ = "character"
    # Rule 2: Noble title + Name -> character
    if re.match(r"^(?:lord|lady|count|duke|duchess|baron|sir|prince|princess|king|queen|archbishop)\s+[a-z]", tl):
        typ = "character"
        if gender == "N/A":
            gender = "F" if re.match(r"^(?:lady|duchess|princess|queen)\b", tl) else "M"
    # Rule 3: House / Guild / Order -> org
    elif re.match(r"^house\s+", tl) or re.search(r"\b(?:guild|faction|order|association|union)\b", tl):
        typ = "org"
        gender = "N/A"
    # Rule 4: Kingdom / Empire / Labyrinth / Archive -> place
    elif re.search(r"\b(?:kingdom|kingdoms|empire|labyrinth|archive|city|forest|mountain|valley)\b", tl):
        typ = "place"
        gender = "N/A"
    # Rule 5: Sin of ... -> skill
    elif tl.startswith("sin of "):
        typ = "skill"
        gender = "N/A"
    if typ != "character":
        gender = "N/A"
    return typ, gender


def is_junk_term(term: str) -> bool:
    tl = term.lower()
    if not tl or len(tl) < 3:
        return True
    if len(term.split()) > 4:
        return True
    if tl in GENERIC_STOPWORDS:
        return True
    if POSSESSIVE_SUFFIX_RE.search(tl):
        return True
    return False


def base_root(term: str) -> str:
    """Extract canonical root for derivative/duplicate detection."""
    tl = term.lower()
    tl = re.sub(r"^the\s+", "", tl)
    tl = re.sub(r"^(?:house|count|duke|lord|lady|baron)\s+", "", tl)
    tl = re.sub(r"'s\b.*$", "", tl)
    tl = re.sub(r"\s+(?:family|manor|estate|study|house|remains|mark)$", "", tl)
    return tl.strip()


def find_duplicate_key(term: str, typ: str, glossary: Dict[str, Dict[str, Any]]) -> Optional[str]:
    tl = term.lower()
    if tl in glossary:
        return tl
    new_root = base_root(term)
    for key, entry in glossary.items():
        existing = entry["term"]
        ex_l = existing.lower()
        ex_root = base_root(existing)

        # 1. Derivative of same family/house/place (e.g. Palento Family vs House Palento, Palateo vs Palento)
        if new_root and ex_root and len(new_root) >= 5 and len(ex_root) >= 5:
            ratio = difflib.SequenceMatcher(None, new_root, ex_root).ratio()
            # Same root for org/place derivatives (e.g., Palateo Manor vs House Palento)
            if ratio >= 0.80 and typ in ("org", "place") and entry["type"] in ("org", "place"):
                return key
            # Direct typo match for same type (e.g., Rodmill vs Rodenmill)
            if ratio >= 0.80 and typ == entry["type"] and len(term.split()) == len(existing.split()):
                return key

        # 2. Full name vs first name for characters (e.g. Eutiah vs Eutiah Bloodia)
        if typ == "character" and entry["type"] == "character":
            w_new = tl.split()
            w_ex = ex_l.split()
            if (len(w_new) == 1 and w_new[0] in w_ex) or (len(w_ex) == 1 and w_ex[0] in w_new):
                return key
    return None


def parse_entries_safe(content: str) -> List[Dict[str, Any]]:
    try:
        return json.loads(content).get("entries", [])
    except json.JSONDecodeError:
        entries = []
        for m in re.finditer(r"\{[^{}]*\"term\"[^{}]*\}", content):
            try:
                obj = json.loads(m.group(0))
                if "term" in obj:
                    entries.append(obj)
            except Exception:
                continue
        return entries


def call_llm(ep: int, ep_text: str, known_terms: List[str]) -> Dict[str, Any]:
    known_block = ", ".join(known_terms) if known_terms else "(none)"
    user_prompt = (
        f"Manhwa: The Patron Of Villains — Episode {ep}\n"
        f"Already known (do NOT repeat or add possessive variants): {known_block}\n\n"
        f"Dialogue:\n{ep_text}\n\n"
        f"Extract ONLY genuinely NEW proper nouns from Episode {ep}."
    )
    payload = {
        "model": "qwen3-4b",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "top_p": 0.9,
        "max_tokens": 450,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "glossary_entries",
                "strict": True,
                "schema": JSON_SCHEMA,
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
    entries = parse_entries_safe(content)
    return {"entries": entries, "elapsed_s": dt, "usage": usage}


def save_outputs(glossary: Dict[str, Dict[str, Any]], per_ep_stats: List[Dict[str, Any]], total_dt: float) -> None:
    entries_list = list(glossary.values())
    OUT_DETAILED.write_text(
        json.dumps(
            {
                "model": MODEL_PATH.name,
                "mode": "ner_only_v2",
                "episodes": f"1-{len(per_ep_stats)}",
                "total_terms": len(entries_list),
                "total_elapsed_s": round(total_dt, 2),
                "per_episode": per_ep_stats,
                "entries": entries_list,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> None:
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
    print(f"Starting llama-server with {MODEL_PATH.name} (NER-only v2) on port {PORT}...", flush=True)
    log_path = DATA_DIR / "qwen3_glossary_v2_server.log"
    with open(log_path, "w", encoding="utf-8") as log_f:
        proc = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT)
        try:
            wait_for_server()
            print("Server ready!\n", flush=True)

            glossary: Dict[str, Dict[str, Any]] = {}
            per_ep_stats: List[Dict[str, Any]] = []
            total_t0 = time.perf_counter()

            for ep in range(1, 11):
                ep_text = load_episode_text(ep)
                known_terms = [v["term"] for v in glossary.values()]
                res = call_llm(ep, ep_text, known_terms)

                added = []
                merged = []
                dropped = []

                for item in res["entries"]:
                    term = clean_term(item.get("term") or "")
                    if is_junk_term(term):
                        dropped.append(term)
                        continue
                    typ, gender = enforce_type_rules(
                        term,
                        item.get("type", "title"),
                        item.get("gender", "N/A"),
                    )
                    dup_key = find_duplicate_key(term, typ, glossary)
                    if dup_key is not None:
                        existing = glossary[dup_key]
                        # Upgrade short character name to full name (e.g. Eutiah -> Eutiah Bloodia)
                        if typ == "character" and len(term.split()) > len(existing["term"].split()):
                            old_name = existing["term"]
                            if old_name not in existing["aliases"]:
                                existing["aliases"].append(old_name)
                            existing["term"] = term
                            if existing["gender"] == "unknown" and gender in ("M", "F"):
                                existing["gender"] = gender
                        elif term.lower() != existing["term"].lower() and term not in existing["aliases"]:
                            existing["aliases"].append(term)
                        merged.append(f"{term}->{existing['term']}")
                        continue

                    glossary[term.lower()] = {
                        "term": term,
                        "type": typ,
                        "gender": gender,
                        "aliases": [],
                        "first_ep": ep,
                    }
                    added.append(f"{term} ({typ})")

                usage = res["usage"]
                pt = usage.get("prompt_tokens", 0)
                ct = usage.get("completion_tokens", 0)
                dt = res["elapsed_s"]
                per_ep_stats.append({
                    "ep": ep,
                    "added": len(added),
                    "merged": len(merged),
                    "dropped": len(dropped),
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "elapsed_s": round(dt, 2),
                })
                save_outputs(glossary, per_ep_stats, time.perf_counter() - total_t0)
                print(
                    f"Ep {ep:02d}: +{len(added):2d} new, {len(merged)} merged, {len(dropped)} dropped "
                    f"(total={len(glossary):2d}) | {dt:5.1f}s | {added}",
                    flush=True,
                )

            total_dt = time.perf_counter() - total_t0
            print(f"\nDONE! {len(glossary)} clean unique entities across Ep 1-10 in {total_dt:.1f}s.")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
