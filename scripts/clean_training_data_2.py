#!/usr/bin/env python3
"""Non-destructive cleaning and SFT-export pipeline for QA-reviewed Arabic manhwa datasets.

Strictly read-only on input directories. All outputs are written under --output-dir.
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import pathlib
import random
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

# ---------------------------------------------------------------------------
# Constants & Regexes
# ---------------------------------------------------------------------------

ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
HANGUL_RE = re.compile(r"[\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F]")
HAN_RE = re.compile(r"[\u4E00-\u9FFF\u3400-\u4DBF]")
KANA_RE = re.compile(r"[\u3040-\u30FF]")
LATIN_LETTER_RE = re.compile(r"[A-Za-z]")
CONSEC_LATIN_WORDS_RE = re.compile(
    r"(?<![A-Za-z])[A-Za-z]{2,}(?:[\s\-/]+[A-Za-z]{2,}){2,}(?![A-Za-z])"
)
MULTI_SPACE_RE = re.compile(r"\s+")
DOTS_RUN_RE = re.compile(r"\.{2,}|…{2,}")
OUTER_QUOTES_RE = re.compile(r'^[\s"\'“”‘’「」『』《》〈〉()\[\]{}….\-–—~!*]+|[\s"\'“”‘’「」『』《》〈〉()\[\]{}….\-–—~!*]+$')
EDGE_ELLIPSIS_SPACE_RE = re.compile(r"\s+\.{3}")

# Whitelists for smart per-language minimum length
ZH_1CHAR_WHITELIST: Set[str] = {
    "誰", "快", "走", "滾", "好", "不", "嗯", "是", "對", "啥", "喂", "停",
    # Simplified equivalents
    "谁", "滚", "对",
}
KR_1CHAR_WHITELIST: Set[str] = {
    "끝", "네", "예", "응", "야", "뭐", "왜",
}
EN_2CHAR_WHITELIST: Set[str] = {
    "NO", "GO", "OH", "HI", "OK", "UP", "ME", "YO", "EH", "HA",
    "AH", "OW", "EW", "UM", "UH", "DO", "SO", "TO", "IT", "IS",
    "HE", "WE", "MY", "IN", "ON", "AT", "OF", "OR", "IF", "BY",
    "AN", "AM", "BE", "AS", "US",
}

# Refusal / meta placeholder patterns in Arabic output
REFUSAL_AR_RE = re.compile(
    r"("
    r"i\s+cannot\s+translate|i\s+can'?t\s+translate|as\s+an\s+ai|"
    r"language\s+model|cannot\s+fulfill|unable\s+to\s+translate|"
    r"لا\s+أستطيع\s+ترجمة|لا\s+يمكنني\s+ترجمة|كذكاء\s+اصطناعي|"
    r"نموذج\s+لغوي|لا\s+يمكنني\s+المساعدة\s+في\s+ترجمة|"
    r"عذرًا.*لا\s+أستطيع|آسف.*لا\s+يمكنني"
    r")",
    re.IGNORECASE,
)

# Credits / promo / social noise (line-level)
URL_SOCIAL_RE = re.compile(
    r"(https?://\S+|www\.\S+|\b[a-z0-9\-]+\.(?:com|gg|net|org|io|tv|co)\b|"
    r"@[A-Za-z0-9_]{2,}|"
    r"\b(?:discord|patreon|ko-fi|kofi|tumblr|twitter|instagram|kickstarter|etsy)\b)",
    re.IGNORECASE,
)
EN_CREDITS_RE = re.compile(
    r"("
    r"story\s*/\s*art|art\s*\+\s*story|story\s*&\s*art|art\s*/\s*story|"
    r"story\s+and\s+art\s+by|original\s+story\s+by|original\s+story\b|"
    r"\bstory\s+by\b|\bart\s+by\b|\bwriter\s*[_:]|\bartist\s*[_:]|"
    r"\badaptation\s+[a-z0-9]|"
    r"special\s+thanks|lineart|\bediting\b|\beditor\b|\bassistant\b|\bbackground\b|"
    r"like\s+this\s+episode|for\s+every\s+like|next\s+episode|"
    r"thanks\s+for\s+reading|like\s*\+\s*subscribe|like\s*[-–]\s*comment|"
    r"scanlation|typeset|proofread|read\s+right\s+to\s+left|"
    r"my\s+next\s+project|rate\s*10\s*★?|only\s+on\s+webtoon|"
    r"^\s*the\s+end\s*[.!]*\s*$|^\s*to\s+be\s+continued\s*[.!]*\s*$|"
    r"^\s*end\s*[.!]*\s*$"
    r")",
    re.IGNORECASE,
)
KR_CREDITS_RE = re.compile(
    r"(원작\s*:|각색\s*:|글\s*:|그림\s*:|글\s*/\s*그림|웹소설|웹문기획|매니지먼트|management|작가|채색\s*:|선화\s*:|배경\s*:|어시스트\s*:|콘티\s*:)",
    re.IGNORECASE,
)
ZH_CREDITS_RE = re.compile(
    r"(圖\s*[/／_:]\s*文|图\s*[/／_:]\s*文|文\s*[/／_:]\s*\S+\s*圖\s*[/／_:]|文\s*[/／_:]\s*\S+\s*图\s*[/／_:]|"
    r"原著|編劇|编剧|主筆|主笔|責編|责编|勾線|勾线|上色\s*[:：]|出品|"
    r"未经许可.{0,6}不能转载|未經許可.{0,6}不能轉載|追究法律责任|追究法律責任|"
    r"未完待續|未完待续|快看|漫畫|漫画|^\s*待續\s*[.。!！]*\s*$|^\s*待续\s*[.。!！]*\s*$)",
)
UNDERSCORE_HANDLE_RE = re.compile(r"^[A-Z0-9]{2,}(?:_[A-Z0-9]{2,})+$")

# Author's note / Q&A / promo chapter detection (strict meta/promo terms only — no story words like "shop" or "follow me")
AUTHORS_NOTE_KW_RE = re.compile(
    r"\b(tumblr|discord|neopets|plush|kickstarter|patreon|ko-fi|kofi|"
    r"my next project|this comic|like this episode|author'?s? note|q\s*&\s*a|"
    r"bonus episode|fanart|subscribe\s+if\s+you\s+enjoyed|rate\s*10|"
    r"thanks\s+for\s+reading|for\s+every\s+like)\b",
    re.IGNORECASE,
)

# Known hardware / UI button tokens
UI_EXACT_TOKENS: Set[str] = {
    "SOL", "LED", "VOL", "DCS", "STP", "CLR", "MR", "SC", "CT",
    "CID", "R2", "THSM", "ALDL", "LOW1", "CMD", "ERR", "SYS", "AUX",
    "PWR", "RST", "GND", "VCC", "PWM", "TX", "RX", "BTN", "LED1", "LED2",
}
UI_CANDIDATE_RE = re.compile(r"^[A-Z0-9]{2,5}$")

# OCR hallucination / mixed-script junk
OCR_KNOWN_JUNK: Set[str] = {"ootot", "wwws", "e데다", "wws", "wvw"}
MIXED_LATIN_HANGUL_SHORT_RE = re.compile(r"^[A-Za-z]{1,2}[\uAC00-\uD7AF]{1,3}$|^[\uAC00-\uD7AF]+[A-Za-z]+[\uAC00-\uD7AF]+$")
CONSONANT_ONLY_GIBBERISH_RE = re.compile(r"^[bcdfghjklmnpqrstvwxzBCDFGHJKLMNPQRSTVWXZ]{4,}$")

# SFX lexicons & patterns
EN_SFX_WORDS: Set[str] = {
    "HUFF", "PUFF", "GRRR", "GRR", "GRRRH", "THUD", "BAM", "WHAM", "WHOOSH",
    "SHING", "SPLASH", "COUGH", "BARK", "WOOF", "ARF", "SNARL", "GULP", "OMP",
    "SIGH", "YAWN", "SLRP", "SLURP", "SHUNK", "CLAP", "CRACK", "BOOM", "POW",
    "ZAP", "TAP", "SLAP", "SLAM", "CRASH", "BANG", "RING", "BEEP", "BUZZ",
    "DRIP", "PLOP", "CREAK", "SCREECH", "RUSTLE", "SWISH", "SWOOSH", "PANT",
    "GASP", "SNIFF", "CHOMP", "MUNCH", "CRUNCH", "KNOCK", "DING", "DONG",
    "SNAP", "POP", "FIZZ", "HISS", "GROWL", "ROAR", "HOWL", "MEOW", "CHIRP",
    "TICK", "TOCK", "CLICK", "CLACK", "THUMP", "SMACK", "THWACK", "SPLAT",
    "SQUELCH", "FWIP", "VWOO", "BRRR", "BRR", "KRR", "PSS", "PSSS", "SHHH",
    "SHH", "MMPH", "MMH", "UGH", "GHH", "NRGH", "ARGH", "AGH", "NGH", "URGH",
    "BLEH", "FLOP", "BOING", "BONK", "CLINK", "CLANK", "CLANG", "CRUMP",
    "WHUMP", "THOOM", "FWOOSH", "WHOOMP", "KRAKOOM", "KRAK", "SKRRT", "ZOOM",
    "VROOM", "BZZT", "ZZZ", "ZZZZ", "HONK", "SQUEAK", "SQUISH", "SIZZLE",
    "RUMBLE", "GRUMBLE", "MUMBLE", "RATTLE", "CLATTER", "SCATTER", "SHATTER",
    "FLUTTER", "SHIVER", "TREMBLE", "STOMP", "TRAMP", "CREEP", "WHISTLE",
    "TWITCH", "BLINK", "GIGGLE", "CHUCKLE", "SNICKER", "SOB", "WAIL", "WHINE",
    "YELP", "SHRIEK", "SCREAM", "AHEM", "PSST", "PHEW", "HA", "HAHA", "HEH",
    "HEHE", "HOHO", "HAHAHA", "WHEW", "OOF", "OOMPH", "ACK", "EKK", "EEK",
    "HMPH", "TCH", "TSK", "TCHT", "PFFT", "PFF", "BWAH", "GAH", "UH", "UM",
}
EN_STAR_SFX_RE = re.compile(r"^\*+\s*[A-Za-z][A-Za-z\s\-']{0,18}\s*\*+$")
EN_ELONGATED_SFX_RE = re.compile(r"^[A-Z]{2,}([A-Z])\1{2,}[A-Z]*[!?.,~]*$")
EN_SFX_ALLOWED_CHARS_RE = re.compile(r"^[A-Za-z\s\-!?.,*~…'\"]+$")

KR_SFX_EXACT: Set[str] = {
    "후우", "후욱", "크으", "크윽", "커헉", "쿨럭", "끄덕", "소곤", "구시렁",
    "두근", "쿵", "탁", "팍", "퍽", "콰앙", "쾅", "쓱", "슥", "쭈뼛", "부들",
    "덜덜", "히익", "흐윽", "흑흑", "푸흡", "피식", "씨익", "꿀꺽", "쩝", "쪽",
    "짝짝", "웅성", "딸깍", "딩동", "삐빅", "삐이", "치익", "화륵", "번쩍", "덜컹",
    "쨍그랑", "사각", "바스락", "꼬르륵", "드르륵", "탕", "빵", "붕", "휙", "슉",
    "하아", "허억", "으악", "끄응", "크흑", "흐응", "음", "흠", "칫", "쳇",
    "짝", "철컥", "찰칵", "찰랑", "철퍽", "첨벙", "콰직", "우르릉", "지잉", "삐",
    "똑똑", "쿵쿵", "터벅", "뚜벅", "사뿐", "스륵", "휘익", "쉭", "팍팍", "탁탁",
    "드르럭", "부스럭", "소근소근", "두근두근", "덜덜덜", "부들부들", "웅성웅성",
    "꿀꺽꿀꺽", "쿨럭쿨럭", "끄덕끄덕", "씩씩", "헉헉", "헥헥",
}
KR_SFX_REPEAT_RE = re.compile(r"^(?:후우+|크으+|하아+|으아+|흐으+|크흑+|커헉+|쿨럭+|ㅋ{2,}|ㅎ{2,}|ㅠ{2,}|ㅜ{2,}|ㄷ{2,}|ㅅ{2,}|ㅇ{2,}|ㅈ{2,})$")

ZH_SFX_EXACT: Set[str] = {
    "咚", "轟", "轰", "喀", "喔", "嗯", "啊", "唔", "嘿", "嘖", "啧", "嘖嘖", "啧啧",
    "噗", "嘩", "哗", "啪", "砰", "嘭", "刷", "呼", "嘎", "嗡", "叮", "噹", "当",
    "咔", "擦", "吼", "嘶", "嗚", "呜", "哇", "哼", "咳", "哦", "呃", "唉", "哎",
    "呼呼", "哈哈", "嘿嘿", "呵呵", "嘻嘻", "咚咚", "啪啪", "咔嚓", "嘩啦", "哗啦",
    "轟隆", "轰隆", "嗡嗡", "滴滴", "嗷", "喵", "汪", "咕嚕", "咕噜", "撲通", "扑通",
    "刷刷", "叮咚", "砰砰", "噹噹", "当当", "咳咳", "嗚嗚", "呜呜", "啊啊", "嗯嗯",
    "嘶嘶", "吼吼", "咔咔", "喀嚓", "吱嘎", "滋滋", "唰", "唰唰", "簌簌", "沙沙",
}


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class Row:
    batch: str
    series: str
    canonical_series: str
    chapter: str
    id: str
    page: int
    lang: str
    category: str
    text: str
    ar: str
    is_sfx: bool = False
    _norm_text: str = ""
    _norm_ar: str = ""
    _eff_len: int = 0


@dataclass
class DroppedRecord:
    reason: str
    batch: str
    series: str
    chapter: str
    id: str
    page: int
    lang: str
    text: str
    ar: str

    def to_dict(self) -> dict:
        return {
            "reason": self.reason,
            "batch": self.batch,
            "series": self.series,
            "chapter": self.chapter,
            "id": self.id,
            "page": self.page,
            "lang": self.lang,
            "text": self.text,
            "ar": self.ar,
        }


@dataclass
class PipelineStats:
    raw_series: Set[str] = field(default_factory=set)
    raw_chapters: Set[Tuple[str, str]] = field(default_factory=set)
    raw_bubbles: int = 0
    raw_by_lang: collections.Counter = field(default_factory=collections.Counter)
    raw_by_cat: collections.Counter = field(default_factory=collections.Counter)

    clean_series: Set[str] = field(default_factory=set)
    clean_chapters: Set[Tuple[str, str]] = field(default_factory=set)
    clean_bubbles: int = 0
    clean_by_lang: collections.Counter = field(default_factory=collections.Counter)
    clean_by_cat: collections.Counter = field(default_factory=collections.Counter)

    dropped_by_reason: collections.Counter = field(default_factory=collections.Counter)
    malformed_issues: List[str] = field(default_factory=list)
    dropped_chapters: List[Tuple[str, str, str, int]] = field(default_factory=list)  # (series, chapter, reason, orig_len)
    prefix_dedupes: List[Tuple[str, str, str, int]] = field(default_factory=list)  # (series, src_ch, dup_ch, prefix_len)

    # Sensitivity stats for <4, <6, <8 on otherwise valid bubbles
    sensitivity_counts: Dict[int, collections.Counter] = field(
        default_factory=lambda: {4: collections.Counter(), 6: collections.Counter(), 8: collections.Counter()}
    )
    sensitivity_examples_8: Dict[str, List[Tuple[str, str, str, str]]] = field(
        default_factory=lambda: {"kr": [], "zh": [], "en": []}
    )

    sfx_kept_count: int = 0
    sfx_top_kept: List[Tuple[str, int]] = field(default_factory=list)
    sfx_top_capped: List[Tuple[str, int]] = field(default_factory=list)
    conflicting_translations: List[Tuple[str, int, List[str]]] = field(default_factory=list)

    split_summary: Dict[str, int] = field(default_factory=dict)
    twin_groups: List[Tuple[str, List[str], str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Normalization & Helper Functions
# ---------------------------------------------------------------------------

def normalize_lang(raw: str) -> str:
    val = (raw or "").strip().lower()
    if val in ("cn", "zh", "zh-cn", "zh-tw", "chinese"):
        return "zh"
    if val in ("kr", "ko", "korean"):
        return "kr"
    if val in ("en", "eng", "english"):
        return "en"
    return val or "unknown"


def canonical_series_key(series: str) -> str:
    s = (series or "").strip().lower()
    for prefix in ("en_", "kr_", "cn_", "zh_"):
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    for suffix in ("_en", "_kr", "_zh", "_cn"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    return s


def strip_invisible(s: str) -> str:
    return ZERO_WIDTH_RE.sub("", s)


def eff_len(text: str) -> int:
    """Count meaningful letter characters after stripping whitespace, punctuation, digits, and zero-width chars."""
    if not text:
        return 0
    cleaned = strip_invisible(text)
    count = 0
    for ch in cleaned:
        if ch.isspace() or ch.isdigit():
            continue
        cat = unicodedata.category(ch)
        if cat[0] in ("P", "S", "C", "Z", "N"):
            continue
        count += 1
    return count


def extract_eff_chars(text: str) -> str:
    cleaned = strip_invisible(text)
    out = []
    for ch in cleaned:
        if ch.isspace() or ch.isdigit():
            continue
        cat = unicodedata.category(ch)
        if cat[0] in ("P", "S", "C", "Z", "N"):
            continue
        out.append(ch)
    return "".join(out)


def normalize_text_key(text: str, lang: str = "") -> str:
    s = strip_invisible(text or "")
    s = MULTI_SPACE_RE.sub(" ", s).strip()
    s = OUTER_QUOTES_RE.sub("", s).strip()
    if lang == "en" or (not lang and not HANGUL_RE.search(s) and not HAN_RE.search(s)):
        s = s.lower()
    return s


def normalize_ar_key(ar: str) -> str:
    s = strip_invisible(ar or "")
    s = MULTI_SPACE_RE.sub(" ", s).strip()
    s = DOTS_RUN_RE.sub("...", s)
    s = OUTER_QUOTES_RE.sub("", s).strip()
    return s


def clean_ar_export(ar: str) -> str:
    """Light normalization applied ONLY to exported 'ar' copy."""
    s = strip_invisible(ar or "")
    s = MULTI_SPACE_RE.sub(" ", s).strip()
    s = DOTS_RUN_RE.sub("...", s)
    s = EDGE_ELLIPSIS_SPACE_RE.sub("...", s)
    return s


def chapter_sort_key(chapter_name: str) -> Tuple[int, str]:
    m = re.search(r"(\d+)", chapter_name)
    return (int(m.group(1)) if m else 10**9, chapter_name)


def parse_batches_arg(spec: str, input_root: pathlib.Path) -> List[str]:
    spec = (spec or "1-10").strip().lower()
    if spec == "all":
        return sorted(p.name for p in input_root.iterdir() if p.is_dir() and p.name.startswith("batch_"))
    nums: List[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a_s, b_s = part.split("-", 1)
            a, b = int(a_s.strip()), int(b_s.strip())
            nums.extend(range(a, b + 1))
        else:
            nums.append(int(part))
    result = []
    for n in sorted(set(nums)):
        name = f"batch_{n:02d}"
        if (input_root / name).is_dir():
            result.append(name)
    return result


# ---------------------------------------------------------------------------
# Classification & Detection Rules
# ---------------------------------------------------------------------------

def is_sfx_bubble(text: str, lang: str) -> bool:
    raw = strip_invisible(text or "").strip()
    if not raw:
        return False
    el = eff_len(raw)
    if el == 0:
        return False
    eff = extract_eff_chars(raw)

    if lang == "en":
        if EN_STAR_SFX_RE.match(raw):
            return True
        if not EN_SFX_ALLOWED_CHARS_RE.match(raw):
            return False
        words = [re.sub(r"[^A-Za-z]", "", w).upper() for w in raw.split()]
        words = [w for w in words if w]
        if not words or len(words) > 3 or len(raw) > 24:
            return False
        # Every token is a known SFX word (or elongated single-letter sound)
        all_sfx = True
        for w in words:
            collapsed = re.sub(r"(.)\1{2,}", r"\1\1", w)
            collapsed1 = re.sub(r"(.)\1+", r"\1", w)
            if w in EN_SFX_WORDS or collapsed in EN_SFX_WORDS or collapsed1 in EN_SFX_WORDS:
                continue
            if len(words) == 1 and EN_ELONGATED_SFX_RE.match(raw.upper().strip("!?.,~ ")):
                continue
            all_sfx = False
            break
        if all_sfx and (raw.isupper() or len(words) == 1 or raw.startswith("*")):
            return True
        return False

    if lang == "kr":
        if el > 8:
            return False
        if eff in KR_SFX_EXACT:
            return True
        if KR_SFX_REPEAT_RE.match(eff):
            return True
        # Repeated 2-char syllable block like 두근두근 / 콩콩
        if len(eff) == 4 and eff[:2] == eff[2:] and eff[:2] in KR_SFX_EXACT:
            return True
        return False

    if lang == "zh":
        if el > 5:
            return False
        if eff in ZH_SFX_EXACT:
            return True
        if len(eff) >= 2 and len(set(eff)) == 1 and eff[0] in ZH_SFX_EXACT:
            return True
        return False

    return False


def is_credits_promo_social(text: str, lang: str) -> bool:
    t = strip_invisible(text or "").strip()
    if not t:
        return False
    if URL_SOCIAL_RE.search(t):
        return True
    if UNDERSCORE_HANDLE_RE.match(t):
        return True
    if EN_CREDITS_RE.search(t):
        return True
    if lang == "kr" and KR_CREDITS_RE.search(t):
        return True
    if lang == "zh" and ZH_CREDITS_RE.search(t):
        return True
    # Also catch cross-language credits (e.g., KR credits appearing in an EN-labeled chapter)
    if KR_CREDITS_RE.search(t) or ZH_CREDITS_RE.search(t):
        return True
    return False


def is_ocr_hallucination(text: str, ar: str, lang: str, el: int) -> bool:
    t = strip_invisible(text or "").strip()
    ar_s = (ar or "").strip()
    if t.lower() in OCR_KNOWN_JUNK:
        return True
    if MIXED_LATIN_HANGUL_SHORT_RE.match(t):
        return True
    if lang in ("kr", "zh") and el <= 2 and len(ar_s) >= 12:
        return True
    if lang == "en" and CONSONANT_ONLY_GIBBERISH_RE.match(t) and not is_sfx_bubble(t, lang):
        return True
    return False


def is_authors_note_chapter(raw_texts: Sequence[str], lang: str) -> bool:
    if not raw_texts:
        return False
    kw_hits = 0
    long_en_meta = 0
    long_en_total = 0
    for txt in raw_texts:
        if AUTHORS_NOTE_KW_RE.search(txt):
            kw_hits += 1
        if len(txt) >= 35 and LATIN_LETTER_RE.search(txt) and not HANGUL_RE.search(txt) and not HAN_RE.search(txt):
            long_en_total += 1
            if AUTHORS_NOTE_KW_RE.search(txt):
                long_en_meta += 1
    meta_share = kw_hits / max(len(raw_texts), 1)
    if kw_hits >= 5 and meta_share >= 0.04:
        return True
    if kw_hits >= 3 and meta_share >= 0.06:
        return True
    if kw_hits >= 2 and meta_share >= 0.15:
        return True
    if lang == "en" and long_en_total >= 5 and (long_en_meta / long_en_total) >= 0.25:
        return True
    return False


def passes_min_length(text: str, lang: str, el: int, min_zh: int, min_kr: int, min_en: int) -> Tuple[bool, str]:
    eff = extract_eff_chars(text)
    if lang == "zh":
        if el < min_zh:
            if el == 1 and eff in ZH_1CHAR_WHITELIST:
                return True, ""
            return False, "too_short_zh"
        return True, ""
    if lang == "kr":
        if el < min_kr:
            if el == 1 and eff in KR_1CHAR_WHITELIST:
                return True, ""
            return False, "too_short_kr"
        return True, ""
    if lang == "en":
        if el < min_en:
            return False, "too_short_en"
        if el == 2:
            up = eff.upper()
            if up not in EN_2CHAR_WHITELIST and not is_sfx_bubble(text, "en"):
                return False, "short_en_nonword"
        return True, ""
    if el < 2:
        return False, "too_short_other"
    return True, ""


def compute_shared_prefix_len(seq_a: Sequence[str], seq_b: Sequence[str]) -> int:
    limit = min(len(seq_a), len(seq_b))
    i = 0
    while i < limit and seq_a[i] == seq_b[i]:
        i += 1
    return i


# ---------------------------------------------------------------------------
# Core Pipeline
# ---------------------------------------------------------------------------

def run_pipeline(args: argparse.Namespace) -> Tuple[List[Row], List[Row], List[DroppedRecord], PipelineStats]:
    rng = random.Random(args.seed)
    input_root = pathlib.Path(args.input_root)
    if not input_root.exists():
        raise FileNotFoundError(f"Input root not found: {input_root}")

    batches = parse_batches_arg(args.batches, input_root)
    if not batches:
        raise ValueError(f"No matching batches found for --batches {args.batches} under {input_root}")

    stats = PipelineStats()
    dropped: List[DroppedRecord] = []

    def drop(row_or_dict: Row | dict, reason: str, batch: str = "", series: str = "", chapter: str = "") -> None:
        stats.dropped_by_reason[reason] += 1
        if isinstance(row_or_dict, Row):
            dropped.append(DroppedRecord(
                reason=reason,
                batch=row_or_dict.batch,
                series=row_or_dict.series,
                chapter=row_or_dict.chapter,
                id=row_or_dict.id,
                page=row_or_dict.page,
                lang=row_or_dict.lang,
                text=row_or_dict.text,
                ar=row_or_dict.ar,
            ))
        else:
            dropped.append(DroppedRecord(
                reason=reason,
                batch=batch,
                series=series,
                chapter=chapter,
                id=str(row_or_dict.get("id", "")),
                page=int(row_or_dict.get("page", 0) or 0) if isinstance(row_or_dict.get("page", 0), (int, float)) else 0,
                lang=normalize_lang(str(row_or_dict.get("lang", ""))),
                text=str(row_or_dict.get("text", "")),
                ar=str(row_or_dict.get("ar", "")),
            ))

    # Load all chapters organized by (batch, series)
    # Structure: list of (batch, series, canonical, category, ch_lang, ch_name, raw_items)
    series_chapters: Dict[Tuple[str, str], List[Tuple[str, str, str, List[dict]]]] = collections.defaultdict(list)
    series_categories: Dict[Tuple[str, str], str] = {}

    for batch_name in batches:
        batch_dir = input_root / batch_name
        for sdir in sorted(p for p in batch_dir.iterdir() if p.is_dir()):
            series = sdir.name
            info_path = sdir / "_info.json"
            cat = "unknown"
            series_lang = ""
            if info_path.exists():
                try:
                    info = json.loads(info_path.read_text(encoding="utf-8"))
                    if isinstance(info, dict):
                        cat = str(info.get("category") or "unknown").strip() or "unknown"
                        series_lang = normalize_lang(str(info.get("lang") or ""))
                except Exception as exc:
                    stats.malformed_issues.append(f"Malformed _info.json: {info_path}: {exc}")
            series_categories[(batch_name, series)] = cat
            ch_files = sorted(sdir.glob("ch*.json"), key=lambda p: chapter_sort_key(p.stem))
            for chf in ch_files:
                ch_name = chf.stem
                try:
                    data = json.loads(chf.read_text(encoding="utf-8"))
                except Exception as exc:
                    stats.malformed_issues.append(f"Malformed JSON: {chf}: {exc}")
                    continue
                if not isinstance(data, list):
                    stats.malformed_issues.append(f"Expected JSON list: {chf} (got {type(data).__name__})")
                    continue
                stats.raw_series.add(series)
                stats.raw_chapters.add((series, ch_name))
                series_chapters[(batch_name, series)].append((ch_name, cat, series_lang, data))

    # Stage 1: Chapter-prefix dedupe + Author's note detection + Row-level filtering
    surviving_by_chapter: Dict[Tuple[str, str, str], List[Row]] = {}

    for (batch_name, series), chapters in series_chapters.items():
        canon = canonical_series_key(series)
        seen_prefixes: List[Tuple[str, List[str]]] = []

        for ch_name, cat, series_lang, raw_items in chapters:
            # Build raw text sequence for prefix dedupe & raw stats
            raw_norm_texts: List[str] = []
            raw_texts_for_an: List[str] = []
            for item in raw_items:
                stats.raw_bubbles += 1
                if isinstance(item, dict):
                    item_lang = normalize_lang(str(item.get("lang") or series_lang))
                    stats.raw_by_lang[item_lang] += 1
                    stats.raw_by_cat[cat] += 1
                    txt_val = item.get("text")
                    txt_str = txt_val if isinstance(txt_val, str) else ""
                    raw_norm_texts.append(normalize_text_key(txt_str, item_lang))
                    raw_texts_for_an.append(txt_str)
                else:
                    stats.raw_by_lang["unknown"] += 1
                    stats.raw_by_cat[cat] += 1
                    raw_norm_texts.append("")

            # 1a. Chapter-prefix dedupe (>= 20 consecutive normalized text bubbles)
            skip_prefix_len = 0
            for prev_ch, prev_seq in seen_prefixes:
                plen = compute_shared_prefix_len(prev_seq, raw_norm_texts)
                if plen >= 20 and plen > skip_prefix_len:
                    skip_prefix_len = plen
                    matched_prev_ch = prev_ch
            if skip_prefix_len >= 20:
                stats.prefix_dedupes.append((series, matched_prev_ch, ch_name, skip_prefix_len))
            seen_prefixes.append((ch_name, raw_norm_texts))

            # 1b. Author's note / Q&A / promo chapter check
            ch_lang_guess = series_lang
            if not ch_lang_guess:
                for it in raw_items:
                    if isinstance(it, dict) and it.get("lang"):
                        ch_lang_guess = normalize_lang(str(it["lang"]))
                        break
            if is_authors_note_chapter(raw_texts_for_an, ch_lang_guess):
                stats.dropped_chapters.append((series, ch_name, "authors_note_chapter", len(raw_items)))
                for idx, item in enumerate(raw_items):
                    if isinstance(item, dict):
                        drop(item, "authors_note_chapter", batch_name, series, ch_name)
                    else:
                        drop({"id": f"idx_{idx}", "text": str(item), "ar": ""}, "authors_note_chapter", batch_name, series, ch_name)
                continue

            # Precompute page-level UI candidate counts for burst detection
            page_ui_counts: collections.Counter = collections.Counter()
            for idx, item in enumerate(raw_items):
                if idx < skip_prefix_len or not isinstance(item, dict):
                    continue
                txt = item.get("text")
                if not isinstance(txt, str):
                    continue
                t_s = strip_invisible(txt).strip()
                pg = item.get("page", 0)
                if UI_CANDIDATE_RE.match(t_s) and t_s not in EN_2CHAR_WHITELIST and not is_sfx_bubble(t_s, "en"):
                    page_ui_counts[pg] += 1

            ch_rows: List[Row] = []
            for idx, item in enumerate(raw_items):
                if not isinstance(item, dict):
                    stats.malformed_issues.append(f"Non-dict item in {series}/{ch_name} idx={idx}")
                    drop({"id": f"idx_{idx}", "text": str(item), "ar": ""}, "malformed_row", batch_name, series, ch_name)
                    continue
                if idx < skip_prefix_len:
                    drop(item, "chapter_prefix_duplicate", batch_name, series, ch_name)
                    continue
                if "text" not in item or "ar" not in item or not isinstance(item.get("text"), str) or not isinstance(item.get("ar"), str):
                    stats.malformed_issues.append(f"Missing/invalid text or ar in {series}/{ch_name} id={item.get('id')}")
                    drop(item, "missing_required_keys", batch_name, series, ch_name)
                    continue

                item_id = str(item.get("id", f"idx_{idx}"))
                page = int(item.get("page", 0) or 0) if isinstance(item.get("page", 0), (int, float)) else 0
                lang = normalize_lang(str(item.get("lang") or series_lang))
                text_orig = item["text"]
                ar_orig = item["ar"]
                ar_clean = clean_ar_export(ar_orig)

                row = Row(
                    batch=batch_name,
                    series=series,
                    canonical_series=canon,
                    chapter=ch_name,
                    id=item_id,
                    page=page,
                    lang=lang,
                    category=cat,
                    text=text_orig,
                    ar=ar_clean,
                )

                # Empty check
                if not strip_invisible(text_orig).strip() or not strip_invisible(ar_orig).strip():
                    drop(row, "empty_text_or_ar")
                    continue

                el_text = eff_len(text_orig)
                el_ar = eff_len(ar_orig)
                row._eff_len = el_text

                if el_text == 0:
                    drop(row, "punctuation_or_digits_only_text")
                    continue
                if el_ar == 0:
                    drop(row, "punctuation_or_digits_only_ar")
                    continue

                # Refusal / meta placeholders
                if REFUSAL_AR_RE.search(ar_orig):
                    drop(row, "refusal_or_meta_ar")
                    continue

                norm_t = normalize_text_key(text_orig, lang)
                norm_a = normalize_ar_key(ar_clean)
                row._norm_text = norm_t
                row._norm_ar = norm_a

                # Untranslated lines
                if norm_t and norm_t == norm_a and not ARABIC_CHAR_RE.search(ar_orig):
                    drop(row, "untranslated_line")
                    continue
                if not ARABIC_CHAR_RE.search(ar_orig):
                    drop(row, "no_arabic_in_ar")
                    continue

                # Foreign-script leaks in AR
                if HANGUL_RE.search(ar_orig) or HAN_RE.search(ar_orig) or KANA_RE.search(ar_orig):
                    drop(row, "foreign_script_leak_ar")
                    continue
                if CONSEC_LATIN_WORDS_RE.search(ar_orig):
                    drop(row, "latin_leak_ar")
                    continue

                # Credits / promo / social noise
                if is_credits_promo_social(text_orig, lang):
                    drop(row, "credits_promo_social")
                    continue

                # UI / hardware button tokens
                t_stripped = strip_invisible(text_orig).strip()
                if t_stripped in UI_EXACT_TOKENS:
                    drop(row, "ui_button_token")
                    continue
                if (
                    UI_CANDIDATE_RE.match(t_stripped)
                    and page_ui_counts[page] >= 3
                    and t_stripped not in EN_2CHAR_WHITELIST
                    and not is_sfx_bubble(t_stripped, "en")
                ):
                    drop(row, "ui_button_token")
                    continue

                # OCR hallucination guard
                if is_ocr_hallucination(text_orig, ar_orig, lang, el_text):
                    drop(row, "ocr_hallucination")
                    continue

                # Sensitivity diagnostic (measured on otherwise valid rows BEFORE min-length drop)
                for thresh in (4, 6, 8):
                    if el_text < thresh and lang in ("kr", "zh", "en"):
                        stats.sensitivity_counts[thresh][lang] += 1
                if el_text < 8 and lang in ("kr", "zh", "en"):
                    ex_list = stats.sensitivity_examples_8[lang]
                    if len(ex_list) < 5:
                        # Only add if it would actually pass smart min-length (valid short dialogue)
                        ok_smart, _ = passes_min_length(text_orig, lang, el_text, args.min_zh, args.min_kr, args.min_en)
                        if ok_smart:
                            ex_list.append((series, ch_name, text_orig, ar_clean))

                # Smart per-language minimum length
                ok_len, len_reason = passes_min_length(text_orig, lang, el_text, args.min_zh, args.min_kr, args.min_en)
                if not ok_len:
                    drop(row, len_reason)
                    continue

                ch_rows.append(row)

            # In-chapter consecutive burst collapse
            collapsed: List[Row] = []
            prev_pair: Optional[Tuple[str, str]] = None
            for row in ch_rows:
                pair = (row._norm_text, row._norm_ar)
                if pair == prev_pair:
                    drop(row, "consecutive_burst_duplicate")
                    continue
                collapsed.append(row)
                prev_pair = pair

            # Tiny chapter check
            if len(collapsed) < args.tiny_chapter_min_valid:
                stats.dropped_chapters.append((series, ch_name, "tiny_chapter", len(collapsed)))
                for row in collapsed:
                    drop(row, "tiny_chapter")
                continue

            surviving_by_chapter[(batch_name, series, ch_name)] = collapsed

    # Flatten surviving rows & classify SFX
    all_rows: List[Row] = []
    for rows in surviving_by_chapter.values():
        for row in rows:
            row.is_sfx = is_sfx_bubble(row.text, row.lang)
            all_rows.append(row)

    # Record conflicting translations BEFORE global exact dedupe (for norm_text eff_len >= 6, non-SFX)
    ar_variants_by_src: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for row in all_rows:
        if not row.is_sfx and row._eff_len >= 6:
            ar_variants_by_src[row._norm_text][row._norm_ar] += 1
    conflicts = []
    for src_key, counter in ar_variants_by_src.items():
        if len(counter) >= 2:
            total = sum(counter.values())
            conflicts.append((src_key, total, [f"{k} (×{v})" for k, v in counter.most_common(4)]))
    conflicts.sort(key=lambda x: (-x[1], x[0]))
    stats.conflicting_translations = conflicts[:30]

    # Global exact deduplication on (norm_text, norm_ar)
    seen_pairs: Set[Tuple[str, str]] = set()
    after_exact: List[Row] = []
    for row in all_rows:
        key = (row._norm_text, row._norm_ar)
        if key in seen_pairs:
            drop(row, "global_exact_duplicate")
            continue
        seen_pairs.add(key)
        after_exact.append(row)

    # Split SFX vs non-SFX
    non_sfx_all: List[Row] = [r for r in after_exact if not r.is_sfx]
    sfx_all: List[Row] = [r for r in after_exact if r.is_sfx]

    # Short-phrase cap (non-SFX with eff_len <= 3, across distinct AR variants)
    short_groups: Dict[str, List[Row]] = collections.defaultdict(list)
    normal_non_sfx: List[Row] = []
    for row in non_sfx_all:
        if row._eff_len <= 3:
            short_groups[row._norm_text].append(row)
        else:
            normal_non_sfx.append(row)

    kept_short: List[Row] = []
    for _key, group in sorted(short_groups.items()):
        if len(group) <= args.short_cap_per_item:
            kept_short.extend(group)
        else:
            selected = _diverse_sample(group, args.short_cap_per_item, rng)
            selected_ids = {id(r) for r in selected}
            kept_short.extend(selected)
            for r in group:
                if id(r) not in selected_ids:
                    drop(r, "short_phrase_cap")

    final_non_sfx = normal_non_sfx + kept_short

    # SFX Smart Capping (1: per-item cap, 2: global max share cap)
    sfx_groups: Dict[str, List[Row]] = collections.defaultdict(list)
    for row in sfx_all:
        sfx_groups[row._norm_text].append(row)

    sfx_capped_counts: collections.Counter = collections.Counter()
    sfx_after_item_cap: Dict[str, List[Row]] = {}
    for key, group in sorted(sfx_groups.items()):
        if len(group) <= args.sfx_cap_per_item:
            sfx_after_item_cap[key] = list(group)
        else:
            selected = _diverse_sample(group, args.sfx_cap_per_item, rng)
            selected_ids = {id(r) for r in selected}
            sfx_after_item_cap[key] = selected
            for r in group:
                if id(r) not in selected_ids:
                    drop(r, "sfx_per_item_cap")
                    sfx_capped_counts[key] += 1

    # Step 2: global share cap
    total_sfx_candidates = sum(len(v) for v in sfx_after_item_cap.values())
    if args.sfx_max_share <= 0:
        max_sfx = 0
    elif args.sfx_max_share >= 1.0:
        max_sfx = total_sfx_candidates
    else:
        max_sfx = int(math.floor(len(final_non_sfx) * args.sfx_max_share / (1.0 - args.sfx_max_share)))

    kept_sfx: List[Row] = []
    if total_sfx_candidates <= max_sfx:
        for grp in sfx_after_item_cap.values():
            kept_sfx.extend(grp)
    else:
        # Round-robin even sampling across SFX keys for maximum diversity
        keys = list(sfx_after_item_cap.keys())
        rng.shuffle(keys)
        buckets = {k: list(sfx_after_item_cap[k]) for k in keys}
        for k in keys:
            rng.shuffle(buckets[k])
        pos = {k: 0 for k in keys}
        chosen_ids: Set[int] = set()
        while len(kept_sfx) < max_sfx:
            progressed = False
            for k in keys:
                if len(kept_sfx) >= max_sfx:
                    break
                i = pos[k]
                if i < len(buckets[k]):
                    row = buckets[k][i]
                    pos[k] = i + 1
                    kept_sfx.append(row)
                    chosen_ids.add(id(row))
                    progressed = True
            if not progressed:
                break
        for k in keys:
            for row in buckets[k]:
                if id(row) not in chosen_ids:
                    drop(row, "sfx_max_share_cap")
                    sfx_capped_counts[k] += 1

    # SFX summary stats
    sfx_kept_counter = collections.Counter(r._norm_text for r in kept_sfx)
    stats.sfx_kept_count = len(kept_sfx)
    stats.sfx_top_kept = sfx_kept_counter.most_common(20)
    stats.sfx_top_capped = sfx_capped_counts.most_common(20)

    final_rows = final_non_sfx + kept_sfx
    # Stable order by batch, series, chapter, page, id
    final_rows.sort(key=lambda r: (r.batch, r.series, chapter_sort_key(r.chapter), r.page, r.id))

    for r in final_rows:
        stats.clean_series.add(r.series)
        stats.clean_chapters.add((r.series, r.chapter))
        stats.clean_bubbles += 1
        stats.clean_by_lang[r.lang] += 1
        stats.clean_by_cat[r.category] += 1

    # Leakage-safe series-level Train/Val split (~92% / 8%)
    train_rows, val_rows = split_series_level(final_rows, rng, stats)

    return train_rows, val_rows, dropped, stats


def _diverse_sample(group: List[Row], cap: int, rng: random.Random) -> List[Row]:
    """Sample up to `cap` items prioritizing diverse (series, chapter)."""
    by_series: Dict[str, List[Row]] = collections.defaultdict(list)
    for r in group:
        by_series[r.series].append(r)
    series_keys = list(by_series.keys())
    rng.shuffle(series_keys)
    for k in series_keys:
        rng.shuffle(by_series[k])

    selected: List[Row] = []
    pos = {k: 0 for k in series_keys}
    while len(selected) < cap:
        progressed = False
        for k in series_keys:
            if len(selected) >= cap:
                break
            i = pos[k]
            if i < len(by_series[k]):
                selected.append(by_series[k][i])
                pos[k] = i + 1
                progressed = True
        if not progressed:
            break
    return selected


def split_series_level(
    rows: List[Row], rng: random.Random, stats: PipelineStats, val_ratio: float = 0.08
) -> Tuple[List[Row], List[Row]]:
    canon_to_rows: Dict[str, List[Row]] = collections.defaultdict(list)
    canon_to_folders: Dict[str, Set[str]] = collections.defaultdict(set)
    for r in rows:
        canon_to_rows[r.canonical_series].append(r)
        canon_to_folders[r.canonical_series].add(r.series)

    # Stratify canonical series by (primary_category, primary_lang)
    strata: Dict[Tuple[str, str], List[str]] = collections.defaultdict(list)
    for ck, rlist in sorted(canon_to_rows.items()):
        cat = collections.Counter(r.category for r in rlist).most_common(1)[0][0]
        lang = collections.Counter(r.lang for r in rlist).most_common(1)[0][0]
        strata[(cat, lang)].append(ck)

    val_canons: Set[str] = set()
    all_canons = sorted(canon_to_rows.keys())
    target_val = int(round(len(all_canons) * val_ratio)) if len(all_canons) >= 2 else 0
    if len(all_canons) >= 2 and target_val == 0:
        target_val = 1

    # Allocate proportionally from strata
    for _key, ck_list in sorted(strata.items()):
        rng.shuffle(ck_list)
        if len(ck_list) >= 2:
            take = int(round(len(ck_list) * val_ratio))
            for ck in ck_list[:take]:
                val_canons.add(ck)

    # Adjust to hit target_val closely
    if len(val_canons) < target_val:
        remaining = [ck for ck in all_canons if ck not in val_canons]
        rng.shuffle(remaining)
        for ck in remaining[: target_val - len(val_canons)]:
            val_canons.add(ck)
    elif len(val_canons) > target_val and target_val > 0:
        chosen = list(val_canons)
        rng.shuffle(chosen)
        val_canons = set(chosen[:target_val])

    train_rows: List[Row] = []
    val_rows: List[Row] = []
    for ck, rlist in canon_to_rows.items():
        if ck in val_canons:
            val_rows.extend(rlist)
        else:
            train_rows.extend(rlist)

    # Hard assertion: 0 leakage between train and val canonical series
    train_canons = {r.canonical_series for r in train_rows}
    actual_val_canons = {r.canonical_series for r in val_rows}
    overlap = train_canons & actual_val_canons
    assert not overlap, f"Canonical series leakage detected: {overlap}"

    stats.split_summary = {
        "train_rows": len(train_rows),
        "val_rows": len(val_rows),
        "train_series": len(train_canons),
        "val_series": len(actual_val_canons),
        "overlap": len(overlap),
    }

    for ck, folders in sorted(canon_to_folders.items()):
        if len(folders) > 1:
            split_label = "val" if ck in actual_val_canons else "train"
            stats.twin_groups.append((ck, sorted(folders), split_label))

    return train_rows, val_rows


# ---------------------------------------------------------------------------
# Report & Export Writers
# ---------------------------------------------------------------------------

def render_report(stats: PipelineStats, args: argparse.Namespace) -> str:
    lines: List[str] = []
    lines.append("# Cleaning Report — `training_data_2` Arabic Manhwa SFT Dataset")
    lines.append("")
    lines.append(f"- **Input root:** `{args.input_root}`")
    lines.append(f"- **Batches:** `{args.batches}`")
    lines.append(f"- **Thresholds:** `min_zh={args.min_zh}`, `min_kr={args.min_kr}`, `min_en={args.min_en}`, "
                 f"`sfx_cap_per_item={args.sfx_cap_per_item}`, `sfx_max_share={args.sfx_max_share}`, "
                 f"`short_cap_per_item={args.short_cap_per_item}`, `tiny_chapter_min_valid={args.tiny_chapter_min_valid}`, "
                 f"`seed={args.seed}`")
    lines.append("")

    # Before vs After
    lines.append("## 1. Before vs After Totals")
    lines.append("")
    lines.append("| Metric | Before | After | Kept % |")
    lines.append("| --- | ---: | ---: | ---: |")
    lines.append(f"| Series | {len(stats.raw_series):,} | {len(stats.clean_series):,} | {_pct(len(stats.clean_series), len(stats.raw_series))} |")
    lines.append(f"| Chapters | {len(stats.raw_chapters):,} | {len(stats.clean_chapters):,} | {_pct(len(stats.clean_chapters), len(stats.raw_chapters))} |")
    lines.append(f"| Bubbles | {stats.raw_bubbles:,} | {stats.clean_bubbles:,} | {_pct(stats.clean_bubbles, stats.raw_bubbles)} |")
    lines.append("")

    lines.append("### By Language")
    lines.append("")
    lines.append("| Lang | Before | After | Kept % |")
    lines.append("| --- | ---: | ---: | ---: |")
    for lang in sorted(set(stats.raw_by_lang) | set(stats.clean_by_lang)):
        b = stats.raw_by_lang[lang]
        a = stats.clean_by_lang[lang]
        lines.append(f"| `{lang}` | {b:,} | {a:,} | {_pct(a, b)} |")
    lines.append("")

    lines.append("### By Category")
    lines.append("")
    lines.append("| Category | Before | After | Kept % |")
    lines.append("| --- | ---: | ---: | ---: |")
    for cat in sorted(set(stats.raw_by_cat) | set(stats.clean_by_cat)):
        b = stats.raw_by_cat[cat]
        a = stats.clean_by_cat[cat]
        lines.append(f"| `{cat}` | {b:,} | {a:,} | {_pct(a, b)} |")
    lines.append("")

    # Dropped breakdown
    lines.append("## 2. Dropped / Capped Breakdown by Reason")
    lines.append("")
    lines.append("| Reason | Count | % of Raw |")
    lines.append("| --- | ---: | ---: |")
    total_dropped = 0
    for reason, cnt in stats.dropped_by_reason.most_common():
        total_dropped += cnt
        lines.append(f"| `{reason}` | {cnt:,} | {_pct(cnt, stats.raw_bubbles)} |")
    lines.append(f"| **Total dropped/capped** | **{total_dropped:,}** | **{_pct(total_dropped, stats.raw_bubbles)}** |")
    lines.append("")

    # Malformed issues
    lines.append("## 3. Malformed JSON / Schema Issues")
    lines.append("")
    if stats.malformed_issues:
        for msg in stats.malformed_issues[:50]:
            lines.append(f"- {msg}")
        if len(stats.malformed_issues) > 50:
            lines.append(f"- ... and {len(stats.malformed_issues) - 50} more")
    else:
        lines.append("None detected (0 malformed files or missing keys).")
    lines.append("")

    # Sensitivity table
    lines.append("## 4. Minimum Length Sensitivity (`< 4`, `< 6`, `< 8` chars)")
    lines.append("")
    lines.append("Valid bubbles (after empty/credits/UI/leak/hallucination filtering) that WOULD have been dropped under blind `< 4`, `< 6`, or `< 8` thresholds:")
    lines.append("")
    lines.append("| Lang | Would lose `< 4` | Would lose `< 6` | Would lose `< 8` |")
    lines.append("| --- | ---: | ---: | ---: |")
    for lang in ("kr", "zh", "en"):
        c4 = stats.sensitivity_counts[4][lang]
        c6 = stats.sensitivity_counts[6][lang]
        c8 = stats.sensitivity_counts[8][lang]
        lines.append(f"| `{lang}` | {c4:,} | {c6:,} | {c8:,} |")
    lines.append("")

    lines.append("### Sample Valid Bubbles Saved from Blind `< 8` Filter")
    lines.append("")
    for lang in ("kr", "zh", "en"):
        lines.append(f"**{lang.upper()}:**")
        exs = stats.sensitivity_examples_8.get(lang, [])
        if not exs:
            lines.append("- _(none)_")
        for ser, ch, txt, ar in exs:
            lines.append(f"- `{ser}/{ch}`: `{_esc(txt)}` -> `{_esc(ar)}`")
        lines.append("")

    # SFX summary
    sfx_share = _pct(stats.sfx_kept_count, stats.clean_bubbles)
    lines.append("## 5. SFX / Onomatopoeia Capping")
    lines.append("")
    lines.append(f"- **SFX kept:** {stats.sfx_kept_count:,} ({sfx_share} of clean dataset)")
    lines.append("")
    lines.append("### Top 20 SFX Kept")
    lines.append("")
    lines.append("| SFX Key | Kept Count |")
    lines.append("| --- | ---: |")
    for k, v in stats.sfx_top_kept:
        lines.append(f"| `{_esc(k)}` | {v:,} |")
    lines.append("")
    lines.append("### Top 20 SFX Capped")
    lines.append("")
    lines.append("| SFX Key | Capped/Dropped Count |")
    lines.append("| --- | ---: |")
    for k, v in stats.sfx_top_capped:
        lines.append(f"| `{_esc(k)}` | {v:,} |")
    lines.append("")

    # Dropped chapters & prefix dedupes
    lines.append("## 6. Dropped Chapters (Tiny / Author's Notes)")
    lines.append("")
    if stats.dropped_chapters:
        lines.append("| Series | Chapter | Reason | Count |")
        lines.append("| --- | --- | --- | ---: |")
        for ser, ch, rsn, cnt in stats.dropped_chapters:
            lines.append(f"| `{ser}` | `{ch}` | `{rsn}` | {cnt} |")
    else:
        lines.append("None.")
    lines.append("")

    lines.append("## 7. Deduplicated Chapter Prefixes")
    lines.append("")
    if stats.prefix_dedupes:
        lines.append("| Series | Source Chapter | Duplicate Chapter | Prefix Length |")
        lines.append("| --- | --- | --- | ---: |")
        for ser, src_ch, dup_ch, plen in stats.prefix_dedupes:
            lines.append(f"| `{ser}` | `{src_ch}` | `{dup_ch}` | {plen} |")
    else:
        lines.append("None.")
    lines.append("")

    # Conflicting translations
    lines.append("## 8. Top 30 Conflicting Translations (`eff_len >= 6`, non-SFX)")
    lines.append("")
    if stats.conflicting_translations:
        lines.append("| Source (`norm_text`) | Total | Sample Arabic Variants |")
        lines.append("| --- | ---: | --- |")
        for src_k, total, samples in stats.conflicting_translations:
            lines.append(f"| `{_esc(src_k[:60])}` | {total} | {_esc(' / '.join(samples[:3])[:120])} |")
    else:
        lines.append("None.")
    lines.append("")

    # Train/Val Split & Twin Series
    sp = stats.split_summary
    lines.append("## 9. Train / Val Split & Twin-Series Leakage Check")
    lines.append("")
    lines.append(f"- **Train:** {sp.get('train_rows', 0):,} rows across {sp.get('train_series', 0)} canonical series ({_pct(sp.get('train_rows', 0), stats.clean_bubbles)})")
    lines.append(f"- **Val:** {sp.get('val_rows', 0):,} rows across {sp.get('val_series', 0)} canonical series ({_pct(sp.get('val_rows', 0), stats.clean_bubbles)})")
    lines.append(f"- **Canonical series overlap (leakage):** `{sp.get('overlap', 0)}` (asserted 0)")
    lines.append("")
    if stats.twin_groups:
        lines.append("### Dual-Language Twin Series Groups")
        lines.append("")
        lines.append("| Canonical Key | Folders | Split |")
        lines.append("| --- | --- | --- |")
        for ck, folders, split_lbl in stats.twin_groups:
            lines.append(f"| `{ck}` | {', '.join(f'`{f}`' for f in folders)} | `{split_lbl}` |")
    else:
        lines.append("No multi-folder twin series found in selected batches.")
    lines.append("")

    return "\n".join(lines)


def _pct(num: int, den: int) -> str:
    if den <= 0:
        return "0.00%"
    return f"{(num / den) * 100.0:.2f}%"


def _esc(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ").replace("\r", " ").replace("`", "'")


def write_outputs(
    output_dir: pathlib.Path,
    train_rows: List[Row],
    val_rows: List[Row],
    dropped: List[DroppedRecord],
    report_md: str,
    write_clean_chapters: bool,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    def _sft_obj(r: Row) -> dict:
        return {
            "id": r.id,
            "series": r.series,
            "canonical_series": r.canonical_series,
            "chapter": r.chapter,
            "page": r.page,
            "lang": r.lang,
            "category": r.category,
            "is_sfx": r.is_sfx,
            "text": r.text,
            "ar": r.ar,
        }

    def _pair_obj(r: Row) -> dict:
        return {
            "src": r.text.replace("\t", " ").replace("\r", " ").replace("\n", " ").strip(),
            "ar": r.ar,
            "lang": r.lang,
            "series": r.series,
            "category": r.category,
        }

    with (output_dir / "train_sft.jsonl").open("w", encoding="utf-8") as f:
        for r in train_rows:
            f.write(json.dumps(_sft_obj(r), ensure_ascii=False) + "\n")

    with (output_dir / "val_sft.jsonl").open("w", encoding="utf-8") as f:
        for r in val_rows:
            f.write(json.dumps(_sft_obj(r), ensure_ascii=False) + "\n")

    by_lang: Dict[str, List[Row]] = {"kr": [], "zh": [], "en": []}
    with (output_dir / "pairs_train.jsonl").open("w", encoding="utf-8") as f:
        for r in train_rows:
            f.write(json.dumps(_pair_obj(r), ensure_ascii=False) + "\n")
            if r.lang in by_lang:
                by_lang[r.lang].append(r)

    for lang_k, lang_rows in by_lang.items():
        with (output_dir / f"pairs_train_{lang_k}.jsonl").open("w", encoding="utf-8") as f:
            for r in lang_rows:
                f.write(json.dumps(_pair_obj(r), ensure_ascii=False) + "\n")

    with (output_dir / "dropped_audit.jsonl").open("w", encoding="utf-8") as f:
        for rec in dropped:
            f.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")

    (output_dir / "cleaning_report.md").write_text(report_md, encoding="utf-8")

    if write_clean_chapters:
        ch_root = output_dir / "chapters"
        grouped: Dict[Tuple[str, str, str], List[Row]] = collections.defaultdict(list)
        for r in train_rows + val_rows:
            grouped[(r.batch, r.series, r.chapter)].append(r)
        for (batch, series, ch_name), rlist in sorted(grouped.items()):
            rlist.sort(key=lambda r: (r.page, r.id))
            out_path = ch_root / batch / series / f"{ch_name}.json"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            payload = [
                {"id": r.id, "page": r.page, "lang": r.lang, "text": r.text, "ar": r.ar}
                for r in rlist
            ]
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Clean and export QA-reviewed Arabic manhwa translation dataset.")
    p.add_argument("--input-root", default="data/training_data_2_ar/training_data_2")
    p.add_argument("--batches", default="1-10")
    p.add_argument("--output-dir", default="data/training_data_2_clean")
    p.add_argument("--min-zh", type=int, default=2)
    p.add_argument("--min-kr", type=int, default=2)
    p.add_argument("--min-en", type=int, default=2)
    p.add_argument("--sfx-cap-per-item", type=int, default=8)
    p.add_argument("--sfx-max-share", type=float, default=0.05)
    p.add_argument("--short-cap-per-item", type=int, default=5)
    p.add_argument("--tiny-chapter-min-valid", type=int, default=10)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--write-clean-chapters", action="store_true")
    p.add_argument("--seed", type=int, default=42)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    train_rows, val_rows, dropped, stats = run_pipeline(args)
    report_md = render_report(stats, args)

    if args.dry_run:
        print("=== DRY RUN (no files written) ===")
        print(f"Raw:   {len(stats.raw_series)} series, {len(stats.raw_chapters)} chapters, {stats.raw_bubbles:,} bubbles")
        print(f"Clean: {len(stats.clean_series)} series, {len(stats.clean_chapters)} chapters, {stats.clean_bubbles:,} bubbles "
              f"({_pct(stats.clean_bubbles, stats.raw_bubbles)})")
        print(f"SFX kept: {stats.sfx_kept_count:,} ({_pct(stats.sfx_kept_count, stats.clean_bubbles)})")
        print(f"Dropped/capped: {len(dropped):,}")
        print(f"Split: train={stats.split_summary['train_rows']:,} ({stats.split_summary['train_series']} series), "
              f"val={stats.split_summary['val_rows']:,} ({stats.split_summary['val_series']} series), "
              f"overlap={stats.split_summary['overlap']}")
        print(f"Prefix dedupes: {len(stats.prefix_dedupes)}, Dropped chapters: {len(stats.dropped_chapters)}, "
              f"Malformed issues: {len(stats.malformed_issues)}")
    else:
        output_dir = pathlib.Path(args.output_dir)
        write_outputs(output_dir, train_rows, val_rows, dropped, report_md, args.write_clean_chapters)
        print(f"Wrote outputs to {output_dir}")
        print(f"Raw:   {len(stats.raw_series)} series, {len(stats.raw_chapters)} chapters, {stats.raw_bubbles:,} bubbles")
        print(f"Clean: {len(stats.clean_series)} series, {len(stats.clean_chapters)} chapters, {stats.clean_bubbles:,} bubbles "
              f"({_pct(stats.clean_bubbles, stats.raw_bubbles)})")
        print(f"SFX kept: {stats.sfx_kept_count:,} ({_pct(stats.sfx_kept_count, stats.clean_bubbles)})")
        print(f"Dropped/capped: {len(dropped):,}")
        print(f"Split: train={stats.split_summary['train_rows']:,} ({stats.split_summary['train_series']} series), "
              f"val={stats.split_summary['val_rows']:,} ({stats.split_summary['val_series']} series), "
              f"overlap={stats.split_summary['overlap']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
