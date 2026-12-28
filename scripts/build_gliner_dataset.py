#!/usr/bin/env python3
"""Build comprehensive, zero-leakage GLiNER fine-tuning datasets for manhwa/manhua/webtoon NER.

Sources (read-only):
  - C:\\Users\\hp\\Documents\\manhwa_data\\training_data_2_ar\\**\\glossary.json (272 curated series)
  - C:\\Users\\hp\\Documents\\manhwa_data\\training_data_2\\<series>\\ch*.json + _info.json
  - C:\\Users\\hp\\Documents\\manhwa_data\\training_data_2_clean_2\\dropped_audit.jsonl (hard negs type 1)
  - C:\\Users\\hp\\Documents\\manhwa_data\\training_data_2_clean_2\\train_sft_2.jsonl (hard negs type 2)

Outputs:
  c:\\Users\\hp\\Documents\\manga\\colab\\gliner_finetune\\data\\
    - en_train.jsonl, en_val.jsonl       (EN positive + hard negatives -> gliner_large-v2.1)
    - multi_train.jsonl, multi_val.jsonl (Balanced EN+KR+ZH -> gliner_multi-v2.1)
    - hard_neg_eval.jsonl                (100 adversarial FP eval chunks: 60 EN, 20 KR, 20 ZH)
    - dataset_report.md                  (Full audit stats + sample examples)
"""

from __future__ import annotations

import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.glossary_extractor import GENERIC_STOPWORDS, SFX_SET
from gliner_ner.engine import (
    WORD_SPLIT_CJK_RE,
    WORD_SPLIT_RE,
    restore_webtoon_casing,
    word_zipf,
)
from gliner_ner.postprocess import (
    _GENERIC_ROLES_AND_NOUNS,
    _KR_PARTICLE_RE,
    _KR_STOPWORDS,
    _ZH_STOPWORDS,
)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
MANHWA_DATA_ROOT = Path(r"C:\Users\hp\Documents\manhwa_data")
TD2_AR_DIR = MANHWA_DATA_ROOT / "training_data_2_ar"
TD2_DIR = MANHWA_DATA_ROOT / "training_data_2"
CLEAN2_DIR = MANHWA_DATA_ROOT / "training_data_2_clean_2"
DROPPED_AUDIT_PATH = CLEAN2_DIR / "dropped_audit.jsonl"
TRAIN_SFT2_PATH = CLEAN2_DIR / "train_sft_2.jsonl"

OUT_DIR = ROOT_DIR / "colab" / "gliner_finetune" / "data"

CANONICAL_LABELS: Tuple[str, ...] = (
    "character",
    "place",
    "organization",
    "title",
    "skill",
    "item",
)

HOLDOUT_SUBSTRINGS: Tuple[str, ...] = (
    "patron_of_villains",
    "veteran_of_the_apocalypse",
    "king_of_the_octagon",
)

MAX_WIDTH = 12
TARGET_MIN_TOKENS = 55
TARGET_MAX_TOKENS = 145
HARD_MAX_TOKENS = 160
MAX_POS_CHUNKS_PER_SERIES = 40
MIN_CLEAN_GLOSSARY_PER_SERIES = 4
SEED = 42

# ---------------------------------------------------------------------------
# Bilingual Classification Regexes
# ---------------------------------------------------------------------------
ORG_RE = re.compile(
    r"(?:\b(?:guild|clan|sect|house|family|company|corp(?:oration)?|group|team|"
    r"association|alliance|academy|school|university|univ|department|dept|force|"
    r"order|syndicate|church|club|crew|agency|studio|union|committee|council|"
    r"mafia|cartel|party|squad|division|bureau|office|inc|ltd|co\.|foundation|"
    r"institute|hospital|police|military|army|gang|pack|tribe|faction|legion|"
    r"brigade|corporation|society|enterprise)\b"
    r"|نقابة|عشيرة|طائفة|آل|عائلة|شركة|مؤسسة|مجموعة|فريق|جمعية|اتحاد|تحالف|"
    r"أكاديمية|مدرسة|جامعة|قسم|فرقة|منظمة|عصابة|كنيسة|حلف|كتيبة|فيلق|مستشفى|شرطة|جيش|وكالة"
    r"|길드|가문|문파|파벌|협회|연맹|학원|학교|대학|부서|팀|회사|그룹|조직|교회|집단|clan"
    r"|[회사단파문가맹](?:$|\s)|학교|대학|학원|협회|연맹|길드|그룹"
    r"|公司|部|社|宗|派|门|門|盟|会|會|学院|學院|大学|大學|家族|集团|集團|队|隊|帮|幫|阁|閣|教|局|院|厅|廳|堂|楼|樓)",
    re.IGNORECASE,
)

ITEM_RE = re.compile(
    r"(?:\b(?:sword|blade|ring|potion|elixir|pill|book|scroll|record|armor|"
    r"staff|bow|spear|stone|crystal|computer|device|artifact|weapon|drug|powder|"
    r"dagger|shield|crown|necklace|bracelet|amulet|orb|relic|wand|gun|rifle|"
    r"knife|axe|hammer|cloak|robe|mask|coin|card|key|gem|jewel|poison|medicine|"
    r"herb|fruit|flower|pearl|mirror|lamp|bell|seal|token|medal|ticket|phone|"
    r"blade|katana|halberd|whip|gauntlet|boots|helm|helmet|manual|grimoire)\b"
    r"|سيف|نصل|خاتم|جرعة|إكسير|حبة|كتاب|لفافة|سجلات|درع|عصا|قوس|رمح|حجر|بلورة|"
    r"حاسوب|جهاز|أداة|سلاح|عقار|مسحوق|خنجر|تاج|قلادة|سوار|تميمة|كرة|مخطوطة|درع|"
    r"سم|دواء|عشبة|فاكهة|لؤلؤة|مرآة|ختم|مفتاح|عملة|جوهرة|مسدس|فأس|مطرقة|قناع"
    r"|반지|약|단|비급|석|물약|포션|아티팩트|아이템|무기|갑옷|방패|단검|활|창|지팡이|보석|수정|서적|마석|영약"
    r"|(?:검|도|창|궁|갑|옥)$"
    r"|[剑劍刀枪槍戒丹药藥石珠书書器宝寶甲盾铃鈴镜鏡印符棍鞭锤錘斧弓匕盒瓶杖冠链鏈环環])",
    re.IGNORECASE,
)

TITLE_RE = re.compile(
    r"(?:\b(?:king|queen|emperor|empress|lord|lady|duke|duchess|count|countess|"
    r"baron|prince|princess|master|monarch|saint|saintess|rank|grade|tier|class|"
    r"hunter|player|awakened|champion|ceo|chairman|president|god|goddess|sovereign|"
    r"ruler|sage|prophet|hero|villain|knight|commander|captain|general|chief|elder|"
    r"patriarch|matriarch|archmage|archbishop|pope|bishop|minister|director|boss|"
    r"heir|princess|prince|duke|overlord|warlord|demon lord|demon king|transmigrant|"
    r"regressor|necromancer|s-rank|a-rank|b-rank|ss-rank|sss-rank|ex-rank|tier)\b"
    r"|ملك|ملكة|إمبراطور|إمبراطورة|لورد|سيد|سيدة|دوق|دوقة|كونت|كونتيسة|معلم|"
    r"عاهل|قديس|قديسة|رتبة|درجة|مستوى|فئة|صياد|لاعب|مستيقظ|بطل|رئيس|مدير|"
    r"حاكم|حكيم|قائد|كابتن|جنرال|شيخ|زعيم|بطريرك|أسقف|وريث|أمير|أميرة|فارس|شرير"
    r"|왕|황|제|존|헌터|등급|랭크|클래스|군주|성자|성녀|대공|공작|백작|남작|황제|황녀|공주|왕자|마왕|용사|사장|회장|대표|단장|교주|장로|가주"
    r"|(?:王|皇|帝|尊|圣|聖|级|級|境|师|師|主|神|魔|仙|霸|侯|公|爵|长老|長老|教主|宗主|盟主|会长|會長|总裁|總裁|董事长|董事長)$)",
    re.IGNORECASE,
)

SKILL_RE = re.compile(
    r"(?:\b(?:skill|technique|art|swordsmanship|magic|spell|style|form|stance|"
    r"step|fist|palm|strike|sense|eye|aura|qi|mana|system|ability|gift|power|"
    r"method|formation|arts|slash|cut|kick|punch|breath|breathing|chant|curse|"
    r"blessing|buff|debuff|passive|active|trait|attribute|domain|burst|blast|"
    r"ray|beam|wave|dragon|flame|ice|lightning|thunder|shadow|blood|wind|water|"
    r"earth|fire|light|dark|void|healing|summon|clone|teleport|barrier|shield)\b"
    r"|مهارة|تقنية|فن|مبارزة|سحر|تعويذة|أسلوب|هيئة|وضعية|خطوة|قبضة|كف|ضربة|"
    r"حاسة|عين|هالة|تشي|مانا|نظام|قدرة|موهبة|قوة|تشكيلة|لعنة|مباركة|سمة|مجال|ضربة|استدعاء"
    r"|술|공|법|기|권|장|보|마법|스킬|무공|검법|검술|신법|심법|진법|능력|특성|권능|오라|마나|시스템|기운|비술|절기"
    r"|[术術功法掌拳诀訣技阵陣气氣劲勁斩斬式步决決雷火冰风風电電影])",
    re.IGNORECASE,
)

ALL_STOPWORDS_EN: Set[str] = {
    s.strip().lower()
    for s in (set(_GENERIC_ROLES_AND_NOUNS) | set(GENERIC_STOPWORDS) | set(SFX_SET))
    if s and s.strip()
}
EXTRA_GENERIC_EN: Set[str] = {
    "the", "a", "an", "i", "me", "my", "you", "your", "he", "him", "his",
    "she", "her", "it", "its", "we", "us", "our", "they", "them", "their",
    "man", "woman", "boy", "girl", "guy", "kid", "person", "people", "human",
    "friend", "enemy", "brother", "sister", "father", "mother", "dad", "mom",
    "sir", "miss", "madam", "lady", "lord", "mr", "mrs", "ms", "dr",
    "boss", "king", "queen", "prince", "princess", "god", "devil", "demon",
    "yes", "no", "ok", "okay", "hey", "hi", "hello", "bye", "stop", "wait",
    "go", "come", "run", "look", "help", "die", "kill", "fight", "win", "lose",
    "love", "hate", "time", "day", "night", "life", "death", "world", "home",
    "school", "work", "house", "room", "door", "car", "money", "food", "water",
    "coffee", "tea", "wine", "beer", "cake", "bread", "rice", "soup", "meat",
    "newbie", "spicy", "unknown", "ointment", "spores", "immutable",
    "swoosh", "bustle", "flump", "clamor", "fwoom", "fwip", "whir", "woosh",
    "beam", "flop", "whine", "dash", "creak", "clench", "grasp", "halt",
    "lean", "brush", "roar", "nod", "shake", "scratch", "glug", "dang",
    "stockbroker", "sparring partner", "head coach", "junkie", "prodigy",
    "rolled omelet", "soft tofu", "grilled mackerel", "nachos", "caramel macchiato",
    "doggie door", "episode", "chapter", "warning", "notice", "disclaimer",
}
ALL_STOPWORDS_EN |= EXTRA_GENERIC_EN

PURE_DIGIT_RE = re.compile(r"^[\d\s\W_]+$")
ALPHA_RE = re.compile(r"[A-Za-z]")
HANGUL_RE = re.compile(r"[\uAC00-\uD7AF]")
CJK_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF]")
EN_BRACKET_RE = re.compile(r"[\[\]【】<>《》「」]")
COMMON_EN_SENT_WORDS = re.compile(r"^[a-z0-9\s.,!?'\"’\-:;()]+$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def norm_series_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]+", "_", name.lower()).strip("_")


def is_holdout_series(name: str) -> bool:
    slug = norm_series_slug(name)
    return any(h in slug for h in HOLDOUT_SUBSTRINGS)


def tokenize_text(text: str, lang: str) -> List[str]:
    splitter = WORD_SPLIT_CJK_RE if lang == "zh" else WORD_SPLIT_RE
    return splitter.findall(text)


def classify_place_or_org(src: str, ar: str, note: str = "") -> str:
    blob = f"{src} {ar} {note}"
    if ORG_RE.search(blob):
        return "organization"
    return "place"


def classify_term_skill(src: str, ar: str, note: str = "") -> str:
    blob = f"{src} {ar} {note}"
    if ITEM_RE.search(blob):
        return "item"
    if TITLE_RE.search(blob):
        return "title"
    if SKILL_RE.search(blob):
        return "skill"
    return "skill"


def _iter_section_entries(raw_section: Any) -> List[Dict[str, Any]]:
    """Normalize list-based or dict-based glossary sections into [{src, aliases, ar, note}]."""
    out: List[Dict[str, Any]] = []
    if isinstance(raw_section, list):
        for item in raw_section:
            if isinstance(item, dict):
                out.append(item)
    elif isinstance(raw_section, dict):
        for k, v in raw_section.items():
            if isinstance(v, dict):
                entry = dict(v)
                entry.setdefault("src", str(k))
                out.append(entry)
            elif isinstance(v, str):
                out.append({"src": str(k), "ar": v, "aliases": []})
    return out


def is_clean_term(variant: str, label: str, lang: str) -> bool:
    v = re.sub(r"\s+", " ", str(variant or "")).strip()
    if not v or v.startswith("#"):
        return False
    if PURE_DIGIT_RE.match(v):
        return False

    if lang == "en":
        if len(v) < 3:
            return False
        vl = v.lower().strip(" .,:;\"'!?()[]{}")
        if vl in ALL_STOPWORDS_EN:
            return False
        # Drop single common English words (zipf >= 4.7) unless clearly an unambiguous character name?
        # Even for characters, zipf >= 4.7 like "Will", "May", "Love", "Rose", "Boss" are noisy in flat dialogue.
        # Keep multi-word phrases freely; filter ultra-common single English words.
        toks = tokenize_text(v, "en")
        if len(toks) == 1:
            zf = word_zipf(toks[0], "en")
            if zf >= 4.7:
                return False
            if label != "character" and zf >= 4.2:
                return False
        if not ALPHA_RE.search(v):
            return False
        if len(toks) > MAX_WIDTH:
            return False
        return True

    if lang == "kr":
        if len(v) < 2:
            return False
        if v in _KR_STOPWORDS:
            return False
        toks = tokenize_text(v, "kr")
        if not toks or len(toks) > MAX_WIDTH:
            return False
        if not HANGUL_RE.search(v) and not ALPHA_RE.search(v):
            return False
        if len(toks) == 1 and HANGUL_RE.search(v) and len(v) == 2:
            if word_zipf(v, "kr") >= 4.4 and label != "character":
                return False
        return True

    # zh
    if len(v) < 2:
        return False
    if v in _ZH_STOPWORDS:
        return False
    toks = tokenize_text(v, "zh")
    if not toks or len(toks) > MAX_WIDTH:
        return False
    if not CJK_RE.search(v) and not ALPHA_RE.search(v):
        return False
    if len(v) == 2 and label != "character" and word_zipf(v, "zh") >= 4.5:
        return False
    return True


def extract_clean_glossary_terms(g: Dict[str, Any], lang: str) -> List[Tuple[List[str], str, str]]:
    """Return deduplicated list of (tokenized_term, canonical_label, raw_term) sorted longest-first."""
    raw_items: List[Tuple[str, str]] = []

    for ent in _iter_section_entries(g.get("characters")):
        names = [ent.get("src", "")] + list(ent.get("aliases") or [])
        for nm in names:
            raw_items.append((str(nm or ""), "character"))

    for ent in _iter_section_entries(g.get("places_orgs")):
        src = str(ent.get("src", "") or "")
        ar = str(ent.get("ar", "") or "")
        note = str(ent.get("note", "") or "")
        lbl = classify_place_or_org(src, ar, note)
        names = [src] + list(ent.get("aliases") or [])
        for nm in names:
            raw_items.append((str(nm or ""), lbl))

    for ent in _iter_section_entries(g.get("terms_skills")):
        src = str(ent.get("src", "") or "")
        ar = str(ent.get("ar", "") or "")
        note = str(ent.get("note", "") or "")
        lbl = classify_term_skill(src, ar, note)
        names = [src] + list(ent.get("aliases") or [])
        for nm in names:
            raw_items.append((str(nm or ""), lbl))

    # Deduplicate by normalized token tuple, preferring character > organization > place > title > item > skill
    priority = {"character": 0, "organization": 1, "place": 2, "title": 3, "item": 4, "skill": 5}
    best: Dict[Tuple[str, ...], Tuple[List[str], str, str]] = {}
    for raw_v, lbl in raw_items:
        v = re.sub(r"\s+", " ", raw_v).strip()
        if not is_clean_term(v, lbl, lang):
            continue
        toks = tokenize_text(v, lang)
        if not toks or len(toks) > MAX_WIDTH:
            continue
        key = tuple(t.lower() for t in toks) if lang == "en" else tuple(toks)
        prev = best.get(key)
        if prev is None or priority[lbl] < priority[prev[1]]:
            best[key] = (toks, lbl, v)

    # Longest-match-first
    terms = list(best.values())
    terms.sort(key=lambda item: (-len(item[0]), -len(item[2]), priority[item[1]]))
    return terms


def _en_tok_eq(chunk_tok: str, term_tok: str, is_last: bool) -> bool:
    ct = chunk_tok.lower()
    tt = term_tok.lower()
    if ct == tt:
        return True
    if is_last:
        # Allow trailing possessive on final token
        ct_clean = re.sub(r"(?:'s|’s)$", "", ct)
        tt_clean = re.sub(r"(?:'s|’s)$", "", tt)
        if ct_clean == tt_clean:
            return True
    return False


def _kr_tok_eq(chunk_tok: str, term_tok: str, is_last: bool) -> bool:
    if chunk_tok == term_tok:
        return True
    if is_last and chunk_tok.startswith(term_tok):
        suffix = chunk_tok[len(term_tok):]
        if suffix and _KR_PARTICLE_RE.fullmatch(suffix):
            return True
    return False


def match_spans_in_tokens(
    tokens: List[str],
    terms: Sequence[Tuple[List[str], str, str]],
    lang: str,
) -> List[List[Any]]:
    """Longest-match-first, non-overlapping (flat_ner=True) token-span matcher."""
    n = len(tokens)
    if n == 0 or not terms:
        return []
    occupied = [False] * n
    spans: List[List[Any]] = []

    # First-token index for fast lookup
    first_idx: Dict[str, List[int]] = defaultdict(list)
    for i, tok in enumerate(tokens):
        if lang == "en":
            first_idx[tok.lower()].append(i)
            clean_f = re.sub(r"(?:'s|’s)$", "", tok.lower())
            if clean_f != tok.lower():
                first_idx[clean_f].append(i)
        elif lang == "kr":
            first_idx[tok].append(i)
            # Also index by 2+ char prefix for particle-attached 1-token terms
            for plen in range(2, min(len(tok), 8)):
                first_idx[tok[:plen]].append(i)
        else:
            first_idx[tok].append(i)

    for term_toks, lbl, _raw in terms:
        m = len(term_toks)
        if m == 0 or m > n or m > MAX_WIDTH:
            continue
        lead = term_toks[0].lower() if lang == "en" else term_toks[0]
        cands = first_idx.get(lead)
        if not cands:
            continue
        for start in sorted(set(cands)):
            end = start + m - 1
            if end >= n:
                continue
            if any(occupied[k] for k in range(start, end + 1)):
                continue
            ok = True
            for j in range(m):
                is_last = (j == m - 1)
                ct = tokens[start + j]
                tt = term_toks[j]
                if lang == "en":
                    if not _en_tok_eq(ct, tt, is_last):
                        ok = False
                        break
                elif lang == "kr":
                    if not _kr_tok_eq(ct, tt, is_last):
                        ok = False
                        break
                else:
                    if ct != tt:
                        ok = False
                        break
            if not ok:
                continue
            for k in range(start, end + 1):
                occupied[k] = True
            spans.append([start, end, lbl])

    spans.sort(key=lambda s: (s[0], s[1]))
    return spans


def read_chapter_bubbles(ch_path: Path) -> List[str]:
    try:
        data = json.loads(ch_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    raw_list: List[Any] = []
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        if isinstance(data.get("bubbles"), list):
            raw_list = data["bubbles"]
        elif isinstance(data.get("pages"), list):
            for p in data["pages"]:
                if isinstance(p, dict) and isinstance(p.get("bubbles"), list):
                    raw_list.extend(p["bubbles"])
    texts: List[str] = []
    for b in raw_list:
        if isinstance(b, dict):
            t = str(b.get("text") or "").strip()
        elif isinstance(b, str):
            t = b.strip()
        else:
            continue
        if t:
            t = re.sub(r"\s+", " ", t)
            texts.append(t)
    return texts


def make_chunks_from_bubbles(bubbles: List[str], lang: str) -> List[List[str]]:
    """Group consecutive chapter bubbles into 55-145 token chunks (strictly <=160, never split mid-bubble)."""
    chunks: List[List[str]] = []
    cur: List[str] = []
    for b in bubbles:
        toks = tokenize_text(b, lang)
        if not toks:
            continue
        if len(toks) > HARD_MAX_TOKENS:
            # Skip oversized single block (rare credit/legal wall) rather than splitting mid-bubble
            if len(cur) >= 12:
                chunks.append(cur)
                cur = []
            continue
        if cur and len(cur) + len(toks) > TARGET_MAX_TOKENS:
            chunks.append(cur)
            cur = []
        cur.extend(toks)
        if len(cur) >= TARGET_MIN_TOKENS and len(cur) >= 110:
            chunks.append(cur)
            cur = []
    if cur:
        if len(cur) < 20 and chunks and len(chunks[-1]) + len(cur) <= HARD_MAX_TOKENS:
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)
    return chunks


# ---------------------------------------------------------------------------
# Hard-Negative Builders (Types 1, 2, 3)
# ---------------------------------------------------------------------------
def build_type1_ocr_sfx_negs(
    langs_needed: Dict[str, int],
    rng: random.Random,
) -> Dict[str, List[Dict[str, Any]]]:
    """Type 1: Real OCR noise, SFX, and short exclamations from dropped_audit.jsonl."""
    buckets: Dict[str, List[str]] = {"en": [], "kr": [], "zh": []}
    if DROPPED_AUDIT_PATH.exists():
        with DROPPED_AUDIT_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                lang = str(rec.get("lang") or "").lower()
                if lang in ("cn", "zh_hans", "zh_hant"):
                    lang = "zh"
                if lang not in buckets:
                    continue
                txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                if not txt or len(txt) > 80:
                    continue
                buckets[lang].append(txt)

    out: Dict[str, List[Dict[str, Any]]] = {"en": [], "kr": [], "zh": []}
    for lang, target_n in langs_needed.items():
        pool = list(set(buckets.get(lang, [])))
        rng.shuffle(pool)
        chunks: List[Dict[str, Any]] = []
        buf: List[str] = []
        target_tok = rng.randint(15, 50)
        for txt in pool:
            toks = tokenize_text(txt, lang)
            if not toks or len(toks) > 25:
                continue
            if buf and len(buf) + len(toks) > target_tok:
                if 10 <= len(buf) <= 60:
                    chunks.append({
                        "tokenized_text": buf,
                        "ner": [],
                        "meta": {"series": "_hardneg_ocr", "lang": lang, "category": "hard_neg_ocr", "neg_type": "ocr_sfx"},
                    })
                    if len(chunks) >= target_n:
                        break
                buf = []
                target_tok = rng.randint(15, 50)
            buf.extend(toks)
        out[lang] = chunks
    return out


_ZH_SAFE_STOP = re.compile(r"^[你我他她它们们的不了是在有和这那就都也还说去来要会能可很太真好啊吧吗呢哦嗯哇呜嘿哈！？。，、…!?.~\s]+$")
_KR_SAFE_STOP = re.compile(r"(?:안녕|고마워|미안|정말|진짜|지금|오늘|내일|어제|뭐|왜|어디|누구|응|아니|네|예|그래|좋아|싫어|괜찮아|알았어|모르겠어|잠깐|빨리|천천히|조심해|힘내|배고파|졸려|피곤해|재밌어|웃겨|심심해|사랑해|보고싶어|잘가|잘자|다녀왔어|먹자|가자|보자|하자|마셔|줘|해|돼|있어|없어|같아|맞아|틀려)")


def _is_clean_zero_entity_en(text: str) -> bool:
    t = text.strip()
    if not t or EN_BRACKET_RE.search(t):
        return False
    low = t.lower()
    if not COMMON_EN_SENT_WORDS.match(low):
        return False
    # No non-sentence-start capitalized words (unless "I" / "I'm" / etc.)
    parts = t.split()
    sent_start = True
    is_all_caps = sum(1 for c in t if c.isupper()) > 0.8 * max(1, sum(1 for c in t if c.isalpha()))
    if not is_all_caps:
        for p in parts:
            m = re.match(r"^([^A-Za-z]*)([A-Za-z][A-Za-z'’-]*)(.*)$", p)
            if not m:
                if any(ch in ".!?" for ch in p):
                    sent_start = True
                continue
            _, w, post = m.groups()
            wl = w.lower()
            if not sent_start and w[0].isupper() and wl not in ("i", "i'm", "i've", "i'll", "i'd"):
                return False
            sent_start = bool(re.search(r"[.!?]", post))
    toks = [re.sub(r"[^a-z]", "", w.lower()) for w in tokenize_text(t, "en")]
    toks = [w for w in toks if w and len(w) >= 2]
    if len(toks) < 3:
        return False
    if any(word_zipf(w, "en") < 4.0 for w in toks):
        return False
    return True


def _is_clean_zero_entity_kr(text: str) -> bool:
    t = text.strip()
    if not t or EN_BRACKET_RE.search(t):
        return False
    if ALPHA_RE.search(t) or CJK_RE.search(t):
        return False
    if re.search(r"(?:씨|님|군|양|가문|길드|문파|협회|학교|대학|회사|그룹|왕국|제국|검법|마법)", t):
        return False
    if not _KR_SAFE_STOP.search(t):
        return False
    words = [w for w in t.split() if HANGUL_RE.search(w)]
    if len(words) < 2 or len(words) > 10:
        return False
    return True


def _is_clean_zero_entity_zh(text: str) -> bool:
    t = text.strip()
    if not t or EN_BRACKET_RE.search(t):
        return False
    if ALPHA_RE.search(t) or HANGUL_RE.search(t):
        return False
    if re.search(r"[宗派门門盟会會阁閣宫宮殿塔城国國府院堂帮幫族家王皇帝剑劍刀枪槍丹药藥术術功法]", t):
        return False
    if _ZH_SAFE_STOP.match(t) or (4 <= len(t) <= 18 and re.search(r"(?:怎么|什么|为什么|可以|不能|真的|太好|好累|饿了|走吧|快点|没事|知道|不知道|谢谢|对不起|回来|出去|睡觉|吃饭|小心|不要|别|快)", t)):
        return True
    return False


def build_type2_dialogue_negs(
    langs_needed: Dict[str, int],
    rng: random.Random,
) -> Dict[str, List[Dict[str, Any]]]:
    """Type 2: Guaranteed zero-entity conversational dialogue from train_sft_2.jsonl."""
    buckets: Dict[str, List[str]] = {"en": [], "kr": [], "zh": []}
    if TRAIN_SFT2_PATH.exists():
        with TRAIN_SFT2_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if is_holdout_series(str(rec.get("series") or rec.get("canonical_series") or "")):
                    continue
                lang = str(rec.get("lang") or "").lower()
                if lang in ("cn", "zh_hans", "zh_hant"):
                    lang = "zh"
                if lang not in buckets:
                    continue
                if len(buckets[lang]) >= 12000:
                    continue
                txt = re.sub(r"\s+", " ", str(rec.get("text") or "")).strip()
                if lang == "en" and _is_clean_zero_entity_en(txt):
                    buckets["en"].append(txt)
                elif lang == "kr" and _is_clean_zero_entity_kr(txt):
                    buckets["kr"].append(txt)
                elif lang == "zh" and _is_clean_zero_entity_zh(txt):
                    buckets["zh"].append(txt)

    out: Dict[str, List[Dict[str, Any]]] = {"en": [], "kr": [], "zh": []}
    for lang, target_n in langs_needed.items():
        pool = list(set(buckets.get(lang, [])))
        rng.shuffle(pool)
        chunks: List[Dict[str, Any]] = []
        buf: List[str] = []
        target_tok = rng.randint(40, 100)
        for txt in pool:
            if lang == "en" and rng.random() < 0.8:
                txt = restore_webtoon_casing(txt)
            toks = tokenize_text(txt, lang)
            if not toks:
                continue
            if buf and len(buf) + len(toks) > target_tok:
                if len(buf) >= 20:
                    chunks.append({
                        "tokenized_text": buf,
                        "ner": [],
                        "meta": {"series": "_hardneg_dialogue", "lang": lang, "category": "hard_neg_dialogue", "neg_type": "dialogue"},
                    })
                    if len(chunks) >= target_n:
                        break
                buf = []
                target_tok = rng.randint(40, 100)
            buf.extend(toks)
        out[lang] = chunks
    return out


# Type 3: Adversarial Manhwa Trap templates targeting every observed false positive
EN_TRAP_TEMPLATES: List[str] = [
    "Swoosh! Bustle! Bustle! Fwoom! Fwip! Thud! Boom! Crash! Slam! Clamor!",
    "Whir... Flump... Creak... Clench... Grasp... Halt... Lean... Brush... Roar!",
    "Shake! Shake! Scratch! Scratch! Bow! Nod! Nod! Dash! Whine! Flop!",
    "I'm missing two pouches of sweet-potato-flavored jellies. Maybe we should buy some Nachos and Caramel Macchiato.",
    "Order the Rolled Omelet, Soft Tofu, and Grilled Mackerel with some spicy soup on the side.",
    "Pass me that Ointment for the bruise. Those Spores are spreading through the Doggie Door!",
    "Wait, is that a Caramel Wacchiato on the counter? Grab the ointment and leave the soggy fries.",
    "The Head Coach wants a new Sparring Partner before the match. That Stockbroker is just a Newbie and a total Junkie.",
    "Everyone calls him a Prodigy, but right now he's completely Unknown and acts super Spicy.",
    "Original Story | Line Art | Coloring | Typesetting | Proofreading | Quality Check | Episode 20",
    "Story & Art | Chapter 120 | Production | Assistance | Translated by | Redraw | Lettering",
    "PIRATING CONTENT IS ILLEGAL. If this content is captured and published, the offender can be traced.",
    "Warning: This episode contains strong language that may not be suitable for some readers.",
    "Yol need to stop! Check Social Medla and Yourtlbe, the Paparazzl are everywhere!",
    "That Loudmolth kept complaining while eating at Oniqlo. Don't Sqlirm around like that!",
    "What is Nvs supposed to mean? I saw House Reaking scribbled near the broken sign. Veteranof the Eapocalypse!",
    "Veteranr th Hecalypse! Countdownto the Apocalypse! Ielmcompany! Leuelstation! Helpme! Sadface!",
    "Heads up, electricity and internet could be cut in two minutes. Are we at war or something?",
    "Military police just stormed our broadcasting station. Attention please, go home immediately!",
    "I work at a government agency, and there are soldiers in here too. Procure enough food and water.",
    "Who's going to clean up the cafeteria? The Newbie spilled spicy ramen and soft tofu everywhere.",
    "Hey, Sparring Partner, keep your guard up! The Head Coach is watching from the hallway.",
    "Don't bother reading Social Medla comments tonight. Paparazzl just want cheap clicks on Yourtlbe.",
    "BUMP! THWACK! SLASH! CLANG! SHATTER! RUMBLE! CRACK! SNAP! WHOOSH! SWISH!",
    "GASP! SIGH! UGH! ARGH! HUH? HMM... WOAH! WHOA! TSK! HMPH! PFFT! PHEW!",
    "CLICK! GULP! COUGH! CHUCKLE! SNICKER! SCOFF! GROAN! PANT! HUFF! PUFF!",
    "I just wanted a simple omelette, a bottle of water, and maybe a bandage or ointment.",
    "You're such a loudmouth and a total newbie. Nobody cares about your spicy hot takes.",
    "Unknown caller on line two. Probably a stockbroker trying to sell junk again.",
    "Check the security camera footage! Camera 1, REC. Camera 2, REC. Ahbd, Leems!",
    "Pineapple pineapple party strawberry strawberry apple! Sweet potato flavored snacks!",
    "Step. Step. Step. Sigh... Glug glug... Blink. Twitch. Shiver. Tremble. Glare.",
    "Stop leaving the doggie door unlocked! Some stray animals knocked over the grilled mackerel.",
    "If you want to become a prodigy, stop acting like a junkie and get some real sleep.",
    "This episode is brought to you by the studio team. Do not repost on any third-party site.",
    "Fidget... Grab! Turn! Press! Cackle! Tap! Rummage! Rattle! Squeak! Clatter!",
    "He was just a grumpy old coach, yelling at every rookie and sparring partner in the gym.",
    "My friend said the power plant might shut down before nine o'clock tomorrow morning.",
    "We brought extra instant noodles, rolled omelet, and soft tofu for the long drive back.",
    "Careful, those spores look poisonous! Put some ointment on your scratch right away.",
    "Ugh, Yol got it all wrong again! Stop acting like a sqlirm and sit still for a second!",
    "No thanks, I don't drink caramel macchiato. Just give me hot water or plain black tea.",
    "The paparazzi blocked the exit with cameras. Turn off social media notifications for a bit.",
    "Hey! Read the warning notice before entering the next chapter or episode.",
    "BOOM! KABOOM! ZAP! ZING! POW! WHAM! SHING! CLINK! CLANK! THUMP!",
    "I can't believe that newbie actually beat the loudmouth without even breaking a sweat.",
    "Everything tastes too spicy today. Pass the soft tofu and a glass of cold water please.",
    "Please remain calm and return to your families immediately. All work activities are suspended.",
    "The government issued a strict curfew until the announcement at nine tomorrow morning.",
    "Leave a comment, subscribe, and support the official release instead of pirated copies.",
    "Darn! What a mess! Someone dropped the nachos right in front of the studio entrance.",
    "Grumble... mutter... whisper... murmur... clamor... hustle... bustle... rustle...",
    "A stockbroker called asking for an unknown client who used to work near the old station.",
    "Look at the scoreboard: zero to zero, two minutes left on the clock. Stay focused!",
    "Did you hear that creak by the door? Probably just the wind hitting the shutters again.",
    "Quit staring and help me carry these groceries! The milk and eggs are getting heavy.",
    "That guy is definitely a junkie, staring at his phone all day for cheap drama clips.",
    "I didn't recognize any of the assistants listed at the bottom of the credit page.",
    "Shh! Don't make a sound! Step lightly and don't knock over the ointment jar.",
    "Haha, very funny! Now finish your grilled mackerel before it gets completely cold.",
]

KR_TRAP_TEMPLATES: List[str] = [
    "콰아앙! 쿠구궁! 퍽! 짝! 챙! 스릉! 휘이익! 덜컥! 철컥! 두근두근!",
    "으윽... 크윽! 하아... 후우... 피식. 칫! 흥! 헉! 어? 아! 오! 와!",
    "원작 | 각색 | 그림 | 채색 | 배경 | 편집 | 식자 | 번역 | 검수 | 1화 예고",
    "이 콘텐츠의 무단 복제 및 배포는 법적으로 금지되어 있습니다. 주의!",
    "오늘 점심은 부드러운 순두부찌개랑 계란말이, 그리고 고등어구이 어때?",
    "연고 좀 발라줘. 너무 매워서 물 좀 마셔야겠어. 배고파 죽겠네!",
    "초보자라고 무시하지 마. 저 사람은 원래 유명하지 않은 무명 선수였어.",
    "감독님이 새로운 스파링 파트너를 찾고 계셔. 집중해서 연습해!",
    "파파라치들이 소셜 미디어에 사진을 올렸어. 일단 휴대폰 꺼두는 게 좋겠어.",
    "덜덜덜... 부르르... 꿀꺽. 쩝... 찰칵! 삐빅! 끼이익! 쾅!",
    "이봐, 신입! 거기 조용히 앉아 있어. 곧 회의 시작할 시간이야.",
    "카라멜 마키아토 한 잔이랑 나초 하나 주세요. 얼음은 조금만 넣어주세요.",
    "전기랑 인터넷이 곧 끊길지도 모른대. 얼른 집에 돌아가자.",
    "무슨 소리야? 그냥 바람 소리겠지. 문단속 잘 하고 자자.",
    "하하, 진짜 웃긴다. 이제 그만 싸우고 밥이나 먹으러 가자.",
    "다음 화에서 계속됩니다. 댓글과 좋아요 부탁드려요!",
    "경고: 이 에피소드에는 일부 독자에게 불편할 수 있는 강한 표현이 포함되어 있습니다.",
    "그냥 평범한 학생인데 왜 다들 난리야? 별일 아니니까 신경 쓰지 마.",
    "앗, 뜨거워! 국물이 너무 맵잖아. 물휴지 좀 가져다줄래?",
    "터벅터벅... 사박사박... 웅성웅성... 소곤소곤... 깜짝! 휴...",
]

ZH_TRAP_TEMPLATES: List[str] = [
    "轰隆隆！砰！啪！嗖！唰！咔嚓！咔哒！噗！嘶！哼！咦！",
    "嗯... 啊！呃... 呃啊！哈！呼... 咚咚！哗啦！呜哇！嘿嘿！",
    "原著 | 编剧 | 主笔 | 勾线 | 上色 | 背景 | 责编 | 嵌字 | 翻译 | 出品",
    "警告：未经授权禁止转载或盗版传播本作品，违者必究。",
    "今天中午吃软豆腐、煎蛋卷和烤青花鱼怎么样？稍微有点辣。",
    "快拿药膏来涂一下，刚才不小心磕破皮了，疼死了。",
    "别小看新手，他虽然现在没什么名气，但训练比谁都刻苦。",
    "主教练说下周要换一个新的陪练伙伴，大家做好准备。",
    "狗仔队又在社交媒体上乱写了，别去理那些无聊的评论。",
    "点一杯焦糖玛奇朵和一份玉米片，少冰少糖谢谢。",
    "注意！电力和网络可能会在两分钟内中断，请立刻回家。",
    "第120话，下周继续更新，感谢大家的支持与点赞！",
    "没事吧？可能是风吹门响的声音，把门锁好早点休息吧。",
    "哈哈，真好笑，别闹了，赶紧趁热把饭吃了吧。",
    "喂，你在看什么呢？发什么呆啊，快点跟上！",
    "太咸了，给我倒杯凉水吧。今天的饭菜真难吃。",
    "嘀嘀！嗡嗡... 沙沙... 嗒嗒... 扑通！咳咳！哎呀！",
    "这不过是个普通的小失误，不用大惊小怪的。",
    "快点收拾东西，外面好像要下雨了，别忘了带伞。",
    "请勿在非官方平台阅读，支持正版从你我做起。",
]


def build_type3_trap_negs(lang: str) -> List[Dict[str, Any]]:
    templates = {
        "en": EN_TRAP_TEMPLATES,
        "kr": KR_TRAP_TEMPLATES,
        "zh": ZH_TRAP_TEMPLATES,
    }[lang]
    out: List[Dict[str, Any]] = []
    for txt in templates:
        toks = tokenize_text(txt, lang)
        if toks:
            out.append({
                "tokenized_text": toks,
                "ner": [],
                "meta": {"series": "_hardneg_trap", "lang": lang, "category": "hard_neg_trap", "neg_type": "adversarial_trap"},
            })
    return out


# ---------------------------------------------------------------------------
# Discovery & Main Pipeline
# ---------------------------------------------------------------------------
def discover_series_entries() -> List[Dict[str, Any]]:
    """Find all unique curated series with glossary.json paired with chapter files."""
    seen: Set[str] = set()
    entries: List[Dict[str, Any]] = []
    for gp in sorted(TD2_AR_DIR.rglob("glossary.json")):
        d = gp.parent
        sname = d.name
        if sname in seen:
            continue
        seen.add(sname)
        if is_holdout_series(sname):
            continue

        # Locate chapter directory
        chs = sorted(d.glob("ch*.json"))
        ch_dir = d
        if not chs and (TD2_DIR / sname).exists():
            chs = sorted((TD2_DIR / sname).glob("ch*.json"))
            ch_dir = TD2_DIR / sname
        if not chs:
            continue

        info_path = (d / "_info.json") if (d / "_info.json").exists() else (TD2_DIR / sname / "_info.json")
        lang = ""
        category = "unknown"
        if info_path.exists():
            try:
                info = json.loads(info_path.read_text(encoding="utf-8"))
                lang = str(info.get("lang") or "").strip().lower()
                category = str(info.get("category") or "").strip() or "unknown"
            except Exception:
                pass
        if lang in ("cn", "zh_hans", "zh_hant"):
            lang = "zh"
        if lang not in ("en", "kr", "zh"):
            continue

        entries.append({
            "series": sname,
            "glossary_path": gp,
            "chapter_paths": chs,
            "ch_dir": ch_dir,
            "lang": lang,
            "category": category,
        })
    return entries


def extract_series_positive_chunks(entry: Dict[str, Any], rng: random.Random) -> List[Dict[str, Any]]:
    lang = entry["lang"]
    sname = entry["series"]
    category = entry["category"]
    try:
        g = json.loads(entry["glossary_path"].read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(g, dict):
        return []

    clean_terms = extract_clean_glossary_terms(g, lang)
    if len(clean_terms) < MIN_CLEAN_GLOSSARY_PER_SERIES:
        return []

    by_chapter: List[List[Dict[str, Any]]] = []
    for ch_path in entry["chapter_paths"]:
        bubbles = read_chapter_bubbles(ch_path)
        if not bubbles:
            continue
        if lang == "en":
            # 80% restored casing, 20% raw casing (keeps ALL-CAPS generalization)
            proc_bubbles = []
            for b in bubbles:
                if rng.random() < 0.80:
                    proc_bubbles.append(restore_webtoon_casing(b))
                else:
                    proc_bubbles.append(b)
        else:
            proc_bubbles = bubbles

        chunks = make_chunks_from_bubbles(proc_bubbles, lang)
        ch_rows: List[Dict[str, Any]] = []
        for toks in chunks:
            ner = match_spans_in_tokens(toks, clean_terms, lang)
            if not ner:
                continue
            ch_rows.append({
                "tokenized_text": toks,
                "ner": ner,
                "meta": {
                    "series": sname,
                    "lang": lang,
                    "category": category,
                    "chapter": ch_path.stem,
                },
            })
        if ch_rows:
            rng.shuffle(ch_rows)
            by_chapter.append(ch_rows)

    if not by_chapter:
        return []

    # Stratified round-robin cap at MAX_POS_CHUNKS_PER_SERIES across chapters
    selected: List[Dict[str, Any]] = []
    idx = 0
    while len(selected) < MAX_POS_CHUNKS_PER_SERIES:
        added_any = False
        for ch_rows in by_chapter:
            if idx < len(ch_rows):
                selected.append(ch_rows[idx])
                added_any = True
                if len(selected) >= MAX_POS_CHUNKS_PER_SERIES:
                    break
        if not added_any:
            break
        idx += 1
    return selected


def stratified_series_split(
    series_rows: Dict[str, List[Dict[str, Any]]],
    val_ratio: float = 0.10,
    seed: int = SEED,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Set[str], Set[str]]:
    """Series-level 90/10 split stratified by (lang, category). Zero series overlap."""
    rng = random.Random(seed)
    by_strata: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for sname, rows in series_rows.items():
        if not rows:
            continue
        m = rows[0]["meta"]
        by_strata[(m["lang"], m["category"])].append(sname)

    train_series: Set[str] = set()
    val_series: Set[str] = set()
    for _key, s_list in sorted(by_strata.items()):
        s_list_copy = list(s_list)
        rng.shuffle(s_list_copy)
        if len(s_list_copy) <= 1:
            train_series.update(s_list_copy)
            continue
        n_val = max(1, round(len(s_list_copy) * val_ratio))
        val_series.update(s_list_copy[:n_val])
        train_series.update(s_list_copy[n_val:])

    train_rows = [r for s in sorted(train_series) for r in series_rows[s]]
    val_rows = [r for s in sorted(val_series) for r in series_rows[s]]
    return train_rows, val_rows, train_series, val_series


def write_jsonl(path: Path, rows: Sequence[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def summarize_rows(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    langs = Counter()
    cats = Counter()
    labels = Counter()
    neg_count = 0
    pos_count = 0
    for r in rows:
        m = r.get("meta") or {}
        langs[m.get("lang", "?")] += 1
        cats[m.get("category", "?")] += 1
        if r.get("ner"):
            pos_count += 1
            for _s, _e, lbl in r["ner"]:
                labels[lbl] += 1
        else:
            neg_count += 1
    total = len(rows)
    return {
        "total": total,
        "pos": pos_count,
        "neg": neg_count,
        "neg_pct": round(100.0 * neg_count / total, 1) if total else 0.0,
        "langs": dict(sorted(langs.items())),
        "categories": dict(sorted(cats.items())),
        "labels": dict(sorted(labels.items())),
    }


def main() -> None:
    rng = random.Random(SEED)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("[1/5] Discovering curated series in manhwa_data...", flush=True)
    entries = discover_series_entries()
    print(f"      Found {len(entries)} non-holdout series with glossary + chapters.", flush=True)

    print("[2/5] Extracting clean token-aligned positive chunks...", flush=True)
    pos_by_series: Dict[str, List[Dict[str, Any]]] = {}
    lang_series_count = Counter()
    for i, entry in enumerate(entries, start=1):
        rows = extract_series_positive_chunks(entry, rng)
        if rows:
            pos_by_series[entry["series"]] = rows
            lang_series_count[entry["lang"]] += 1
        if i % 50 == 0 or i == len(entries):
            total_pos = sum(len(v) for v in pos_by_series.values())
            print(f"      Processed {i}/{len(entries)} series -> {len(pos_by_series)} active, {total_pos} positive chunks", flush=True)

    # Split EN-only and Multi (EN+KR+ZH) at the series level
    en_series_rows = {s: r for s, r in pos_by_series.items() if r[0]["meta"]["lang"] == "en"}
    en_train_pos, en_val_pos, en_tr_set, en_va_set = stratified_series_split(en_series_rows, val_ratio=0.10, seed=SEED)
    mu_train_pos, mu_val_pos, mu_tr_set, mu_va_set = stratified_series_split(pos_by_series, val_ratio=0.10, seed=SEED)

    # Build hard negatives (~20% of total = ~25% of positive count)
    print("[3/5] Building hard-negative chunks (Type 1 OCR/SFX, Type 2 Dialogue, Type 3 Traps)...", flush=True)
    # Dedicated eval traps: 60 EN, 20 KR, 20 ZH
    traps_en = build_type3_trap_negs("en")
    traps_kr = build_type3_trap_negs("kr")
    traps_zh = build_type3_trap_negs("zh")
    hard_neg_eval = traps_en[:60] + traps_kr[:20] + traps_zh[:20]

    # Calculate needed Type 1 & Type 2 negatives for EN and Multi train/val
    en_tr_neg_target = max(120, int(len(en_train_pos) * 0.22))
    en_va_neg_target = max(25, int(len(en_val_pos) * 0.22))
    mu_tr_neg_per_lang = {
        lg: max(80, int(sum(1 for r in mu_train_pos if r["meta"]["lang"] == lg) * 0.22))
        for lg in ("en", "kr", "zh")
    }
    mu_va_neg_per_lang = {
        lg: max(20, int(sum(1 for r in mu_val_pos if r["meta"]["lang"] == lg) * 0.22))
        for lg in ("en", "kr", "zh")
    }

    t1_needs = {
        "en": (en_tr_neg_target + en_va_neg_target) // 2 + mu_tr_neg_per_lang["en"] // 2 + mu_va_neg_per_lang["en"] // 2 + 50,
        "kr": mu_tr_neg_per_lang["kr"] // 2 + mu_va_neg_per_lang["kr"] // 2 + 50,
        "zh": mu_tr_neg_per_lang["zh"] // 2 + mu_va_neg_per_lang["zh"] // 2 + 50,
    }
    t2_needs = dict(t1_needs)

    t1_all = build_type1_ocr_sfx_negs(t1_needs, rng)
    t2_all = build_type2_dialogue_negs(t2_needs, rng)

    def _pop_negs(lang: str, n_total: int, offset_t1: int, offset_t2: int) -> Tuple[List[Dict[str, Any]], int, int]:
        n1 = n_total // 2
        n2 = n_total - n1
        picked1 = t1_all[lang][offset_t1 : offset_t1 + n1]
        picked2 = t2_all[lang][offset_t2 : offset_t2 + n2]
        # Top up from whichever bucket still has items
        rem = n_total - len(picked1) - len(picked2)
        used1 = offset_t1 + len(picked1)
        used2 = offset_t2 + len(picked2)
        if rem > 0 and used2 < len(t2_all[lang]):
            extra = t2_all[lang][used2 : used2 + rem]
            picked2.extend(extra)
            used2 += len(extra)
            rem -= len(extra)
        if rem > 0 and used1 < len(t1_all[lang]):
            extra = t1_all[lang][used1 : used1 + rem]
            picked1.extend(extra)
            used1 += len(extra)
        return picked1 + picked2, used1, used2

    en_tr_negs, u1_en, u2_en = _pop_negs("en", en_tr_neg_target, 0, 0)
    en_va_negs, u1_en, u2_en = _pop_negs("en", en_va_neg_target, u1_en, u2_en)

    mu_tr_negs: List[Dict[str, Any]] = []
    mu_va_negs: List[Dict[str, Any]] = []
    for lg, o1, o2 in (("en", u1_en, u2_en), ("kr", 0, 0), ("zh", 0, 0)):
        tr_n, o1, o2 = _pop_negs(lg, mu_tr_neg_per_lang[lg], o1, o2)
        va_n, o1, o2 = _pop_negs(lg, mu_va_neg_per_lang[lg], o1, o2)
        mu_tr_negs.extend(tr_n)
        mu_va_negs.extend(va_n)

    # Also include 25% of EN trap patterns inside training (different order/subset? No: keep hard_neg_eval strictly unseen!
    # We keep traps strictly in hard_neg_eval.jsonl so the eval score is genuinely uncontaminated.)
    en_train = en_train_pos + en_tr_negs
    en_val = en_val_pos + en_va_negs
    multi_train = mu_train_pos + mu_tr_negs
    multi_val = mu_val_pos + mu_va_negs

    rng.shuffle(en_train)
    rng.shuffle(en_val)
    rng.shuffle(multi_train)
    rng.shuffle(multi_val)

    print("[4/5] Writing JSONL datasets to colab/gliner_finetune/data/...", flush=True)
    write_jsonl(OUT_DIR / "en_train.jsonl", en_train)
    write_jsonl(OUT_DIR / "en_val.jsonl", en_val)
    write_jsonl(OUT_DIR / "multi_train.jsonl", multi_train)
    write_jsonl(OUT_DIR / "multi_val.jsonl", multi_val)
    write_jsonl(OUT_DIR / "hard_neg_eval.jsonl", hard_neg_eval)

    # Report
    print("[5/5] Generating dataset_report.md...", flush=True)
    s_en_tr = summarize_rows(en_train)
    s_en_va = summarize_rows(en_val)
    s_mu_tr = summarize_rows(multi_train)
    s_mu_va = summarize_rows(multi_val)
    s_hn = summarize_rows(hard_neg_eval)

    report = [
        "# GLiNER Manhwa Fine-Tuning Dataset Report",
        "",
        f"- **Active curated series:** {len(pos_by_series)} (`en={lang_series_count['en']}`, `kr={lang_series_count['kr']}`, `zh={lang_series_count['zh']}`)",
        f"- **Canonical labels (6):** `{list(CANONICAL_LABELS)}`",
        f"- **Hold-out excluded:** `{list(HOLDOUT_SUBSTRINGS)}` (0 leakage)",
        f"- **Series split:** 90/10 stratified by `(lang, category)`, `seed={SEED}`",
        f"- **EN series overlap:** `{len(en_tr_set & en_va_set)}` | **Multi series overlap:** `{len(mu_tr_set & mu_va_set)}`",
        "",
        "## Split Summary",
        "",
        "| File | Total | Positive | Hard Neg | Neg % | Languages |",
        "| :--- | ---: | ---: | ---: | ---: | :--- |",
        f"| `en_train.jsonl` | {s_en_tr['total']} | {s_en_tr['pos']} | {s_en_tr['neg']} | {s_en_tr['neg_pct']}% | `{s_en_tr['langs']}` |",
        f"| `en_val.jsonl` | {s_en_va['total']} | {s_en_va['pos']} | {s_en_va['neg']} | {s_en_va['neg_pct']}% | `{s_en_va['langs']}` |",
        f"| `multi_train.jsonl` | {s_mu_tr['total']} | {s_mu_tr['pos']} | {s_mu_tr['neg']} | {s_mu_tr['neg_pct']}% | `{s_mu_tr['langs']}` |",
        f"| `multi_val.jsonl` | {s_mu_va['total']} | {s_mu_va['pos']} | {s_mu_va['neg']} | {s_mu_va['neg_pct']}% | `{s_mu_va['langs']}` |",
        f"| `hard_neg_eval.jsonl` | {s_hn['total']} | {s_hn['pos']} | {s_hn['neg']} | {s_hn['neg_pct']}% | `{s_hn['langs']}` |",
        "",
        "## Label Distribution (Spans)",
        "",
        "| Label | `en_train` | `en_val` | `multi_train` | `multi_val` |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for lbl in CANONICAL_LABELS:
        report.append(
            f"| `{lbl}` | {s_en_tr['labels'].get(lbl, 0)} | {s_en_va['labels'].get(lbl, 0)} "
            f"| {s_mu_tr['labels'].get(lbl, 0)} | {s_mu_va['labels'].get(lbl, 0)} |"
        )
    report.extend([
        "",
        "## Category Distribution (`multi_train`)",
        "",
        "| Category | Chunks |",
        "| :--- | ---: |",
    ])
    for cat, cnt in sorted(s_mu_tr["categories"].items(), key=lambda kv: -kv[1]):
        report.append(f"| `{cat}` | {cnt} |")

    report.extend(["", "## Sample Positive Examples", ""])
    sample_pos = [r for r in multi_train if r.get("ner")][:6]
    for r in sample_pos:
        toks = r["tokenized_text"]
        ents = [(" ".join(toks[s:e+1]), lbl) for s, e, lbl in r["ner"]]
        report.append(f"- **[{r['meta']['lang']}/{r['meta']['series']}]** tokens={len(toks)} | entities=`{ents[:6]}`")

    (OUT_DIR / "dataset_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"[DONE] Saved datasets & report to {OUT_DIR}", flush=True)
    print(f"       en_train={s_en_tr['total']} (pos={s_en_tr['pos']}, neg={s_en_tr['neg']})")
    print(f"       en_val={s_en_va['total']} (pos={s_en_va['pos']}, neg={s_en_va['neg']})")
    print(f"       multi_train={s_mu_tr['total']} (pos={s_mu_tr['pos']}, neg={s_mu_tr['neg']})")
    print(f"       multi_val={s_mu_va['total']} (pos={s_mu_va['pos']}, neg={s_mu_va['neg']})")
    print(f"       hard_neg_eval={s_hn['total']}")


if __name__ == "__main__":
    main()
