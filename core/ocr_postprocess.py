"""Deterministic OCR post-processing for English/KR/ZH webtoon bubbles.

Fixes common RapidOCR/PP-OCR errors without invoking any LLM:
- Drops obvious artwork/punctuation noise bubbles.
- Strips stray CJK noise inside English lines, leading-zero hallucinations, diacritic accents,
  intra-word dot artifacts, and classic bracket/exclamation substitutions ((RAWL -> CRAWL, SUBQUESTI -> SUBQUEST!).
- Splits conservatively glued English uppercase/lowercase words using wordfreq when available.
- Flags suspicious bubbles for optional Qwen3-VL-2B fallback.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, List, Tuple

try:
    from wordfreq import zipf_frequency as _zipf_frequency  # type: ignore[import-untyped]
except Exception:
    _zipf_frequency = None

_CJK_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\u3000-\u303F\uFF00-\uFFEF]")
_HANGUL_RE = re.compile(r"[\u1100-\u11FF\u3130-\u318F\uAC00-\uD7AF]")
_ALNUM_RE = re.compile(r"[A-Za-z0-9\uAC00-\uD7AF\u4E00-\u9FFF]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{5,}")
_INTRA_WORD_DOT_RE = re.compile(r"(?<=[A-Za-z])\.(?=[A-Za-z])")
_LEADING_ZERO_WORD_RE = re.compile(r"(?<!\d)0+([A-Za-z]{2,})")
_SUBQUEST_I_RE = re.compile(r"\b(SUBQUEST|QUEST|ALERT|WARNING|ERROR|NOTICE|SYSTEM|FAIL|CLEAR|WIN|NO|YES|STOP|WAIT|RUN|DIE|HEY|WAIT|WHAT|WHO|WHY|HOW)I\b", re.IGNORECASE)
_PAREN_C_START_RE = re.compile(r"(?<!\w)\(([A-Z]{3,})\b")

_SAFE_EN_GLUED_SKIP = {
    "WHATEVER", "ANYTHING", "EVERYTHING", "SOMETHING", "NOTHING", "EVERYONE", "SOMEONE",
    "ANYONE", "NOBODY", "SOMEBODY", "ANYBODY", "EVERYBODY", "BECAUSE", "HOWEVER", "ANOTHER",
    "TOGETHER", "WITHOUT", "THROUGH", "ALREADY", "ACTUALLY", "BETWEEN", "AGAINST", "DURING",
    "BEFORE", "AFTER", "INSIDE", "OUTSIDE", "AROUND", "BEHIND", "BEYOND", "BESIDE",
    "WHENEVER", "WHEREVER", "WHOEVER", "FOREVER", "TONIGHT", "TODAY", "TOMORROW",
    "YESTERDAY", "MIDNIGHT", "MEANWHILE", "SUDDENLY", "FINALLY", "REALLY", "MAYBE",
    "ALWAYS", "NEVER", "UNDERSTAND", "REMEMBER", "FORGET", "BELIEVE", "HAPPENED",
    "SOMETIME", "SOMETIMES", "ANYWAY", "ANYWHERE", "SOMEWHERE", "EVERYWHERE", "NOWHERE",
    "YOURSELF", "MYSELF", "HIMSELF", "HERSELF", "ITSELF", "OURSELVES", "THEMSELVES",
    "INTO", "ONTO", "UPON", "UPTO", "OVER", "UNDER", "ABOUT", "ABOVE", "BELOW",
    "SUBQUEST", "SIDEQUEST", "MAINQUEST", "POWERUP", "LEVELUP", "COOLDOWN",
    "KNOCKBACK", "BACKSTEP", "OVERKILL", "UPGRADE", "DOWNGRADE", "OUTSMART",
}

_COMMON_SHORT_WORDS = {
    "I", "A", "TO", "IN", "OF", "ON", "AT", "IS", "IT", "BE", "AS", "BY", "OR", "AN",
    "SO", "NO", "UP", "IF", "MY", "ME", "WE", "HE", "DO", "GO", "AM", "US", "OH", "HI",
}


def is_ocr_artwork_noise(text: str, avg_score: float = 1.0) -> bool:
    """Return True for standalone punctuation, tiny symbols, or ultra-low-confidence garbage."""
    s = (text or "").strip()
    if not s:
        return True
    alnum = _ALNUM_RE.findall(s)
    if not alnum:
        return True
    # Single stray Latin letter (other than I/A) with mediocre confidence
    if len(alnum) == 1 and alnum[0].isascii() and alnum[0].isalpha():
        if alnum[0].upper() not in ("I", "A") and avg_score < 0.90:
            return True
    # Mostly repeated symbols or single-char spam like "l l l l"
    if len(s) >= 4 and len(set(s.replace(" ", ""))) == 1 and not _HANGUL_RE.search(s) and not _CJK_RE.search(s):
        if s.replace(" ", "")[0] not in ("?", "!", ".", "…", "—", "-"):
            return True
    if avg_score < 0.40 and len(alnum) <= 3:
        return True
    return False


def _strip_accents_ascii(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def _try_split_glued_word(word: str) -> str:
    """Conservatively split a single glued English word into two known words via wordfreq."""
    if _zipf_frequency is None or len(word) < 6 or not word.isalpha():
        return word
    upper = word.upper()
    if upper in _SAFE_EN_GLUED_SKIP:
        return word
    # Preserve likely proper names in Title Case (e.g. "Sungwoo", "Seongho")
    if word[0].isupper() and word[1:].islower():
        return word
    whole_z = _zipf_frequency(word.lower(), "en")
    if whole_z >= 2.2:
        return word

    best_split: Tuple[str, str] | None = None
    best_score = 0.0
    n = len(word)
    for i in range(1, n):
        left = word[:i]
        right = word[i:]
        if len(left) == 1 and left.upper() not in ("I", "A"):
            continue
        if len(right) == 1:
            continue
        zl = _zipf_frequency(left.lower(), "en")
        zr = _zipf_frequency(right.lower(), "en")
        min_l = 4.6 if len(left) <= 2 else 3.8
        min_r = 4.6 if len(right) <= 2 else 3.8
        if left.upper() in _COMMON_SHORT_WORDS:
            min_l = 4.0
        if right.upper() in _COMMON_SHORT_WORDS:
            min_r = 4.0
        if zl >= min_l and zr >= min_r:
            score = min(zl, zr) + 0.1 * (zl + zr)
            if score > best_score:
                best_score = score
                best_split = (left, right)
    if best_split is not None:
        return f"{best_split[0]} {best_split[1]}"
    return word


def clean_english_ocr_text(text: str) -> str:
    """Clean common English PP-OCR artifacts without altering proper names or valid punctuation."""
    if not text:
        return ""
    s = text
    # Strip stray CJK glyphs leaking into English bubbles
    if _LATIN_WORD_RE.search(s) or sum(1 for c in s if c.isascii() and c.isalpha()) >= 3:
        s = _CJK_RE.sub("", s)
    # Normalize diacritic hallucinations (e.g. "SÉEN" -> "SEEN", "THÉ" -> "THE")
    if any(ord(c) > 127 and unicodedata.category(c) != "Mn" for c in s):
        s = _strip_accents_ascii(s)
    # Remove leading zeros mistakenly prepended to English words (e.g. "0HEY" -> "HEY")
    s = _LEADING_ZERO_WORD_RE.sub(r"\1", s)
    # Fix leading '(' misread for 'C' in ALL-CAPS words like "(RAWL" -> "CRAWL"
    def _fix_paren_c(m: re.Match) -> str:
        tail = m.group(1)
        cand = "C" + tail
        if _zipf_frequency is None or _zipf_frequency(cand.lower(), "en") >= 2.5:
            return cand
        return m.group(0)

    s = _PAREN_C_START_RE.sub(_fix_paren_c, s)
    # Fix trailing 'I' misread for '!' in common uppercase comic/system words
    s = _SUBQUEST_I_RE.sub(r"\1!", s)
    # Collapse stray intra-word dot artifacts (e.g. "YO.U" -> "YOU")
    s = _INTRA_WORD_DOT_RE.sub("", s)
    # Collapse whitespace before attempting glued-word split
    s = re.sub(r"\s+", " ", s).strip()
    if _zipf_frequency is not None and s:
        s = _LATIN_WORD_RE.sub(lambda m: _try_split_glued_word(m.group(0)), s)
    return s


def is_suspicious_ocr_bubble(bubble: Dict) -> bool:
    """Return True if a bubble looks malformed or low-confidence enough for VLM OCR fallback."""
    if not isinstance(bubble, dict):
        return False
    text = str(bubble.get("text") or "").strip()
    if not text:
        return False
    score = float(bubble.get("avg_score", 1.0) or 0.0)
    script = str(bubble.get("script") or "").lower()
    if score < 0.78:
        return True
    if script == "en":
        # Unknown long Latin token (likely OCR garbling/glued words)
        if _zipf_frequency is not None:
            tokens = re.findall(r"[A-Za-z]{6,}", text)
            unknown = [t for t in tokens if _zipf_frequency(t.lower(), "en") < 1.2 and not (t[0].isupper() and t[1:].islower())]
            if unknown:
                return True
        if re.search(r"[0-9][A-Za-z]+[0-9]|[A-Za-z][@#$%^&*][A-Za-z]", text):
            return True
    return False


def postprocess_ocr_bubbles(bubbles: List[Dict]) -> List[Dict]:
    """Filter noise bubbles and clean OCR text in-place; renumber bubble IDs sequentially."""
    cleaned: List[Dict] = []
    for b in bubbles or []:
        if not isinstance(b, dict):
            continue
        raw_text = str(b.get("text") or "").strip()
        avg_score = float(b.get("avg_score", 1.0) or 0.0)
        if is_ocr_artwork_noise(raw_text, avg_score):
            continue
        script = str(b.get("script") or "").lower()
        if script == "en" or (
            not _HANGUL_RE.search(raw_text)
            and sum(1 for c in raw_text if c.isascii() and c.isalpha()) >= 3
        ):
            new_text = clean_english_ocr_text(raw_text)
            if not new_text or is_ocr_artwork_noise(new_text, avg_score):
                continue
            b["text"] = new_text
        cleaned.append(b)
    for idx, b in enumerate(cleaned, 1):
        b["id"] = idx
    return cleaned
