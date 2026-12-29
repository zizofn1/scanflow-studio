import hashlib
import http.client
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

# Fix Unicode printing on Windows CMD/PowerShell
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_SERVER = "http://127.0.0.1:8080"
DEFAULT_TM_CACHE_PATH = os.path.join("data", "cache", "tm_cache.json")
LEGACY_TM_CACHE_PATH = "tm_cache.json"
DEFAULT_CTX_WINDOW = 2
DEFAULT_MAX_CTX_CHARS = 180
_TM_CACHE_LOCK = threading.Lock()
NON_TRANSLATABLE_RE = re.compile(r"^[\s\d\.\,\!\?\-\—\–\…\~\*\(\)\[\]\"\'\/\\:;+=#@%©]+$")
# Ghir l-7orof l-3arabiya (bla tachkil/tar9im) bach AR% ma t-foutch 100%
ARABIC_CHAR_RE = re.compile(r"[\u0621-\u064A]")
RUNAWAY_CHAR_RE = re.compile(r"(.)\1{5,}")
PUNCT_STRIP_RE = re.compile(r"[\s\.\,\!\?\-\—\–\…\~\*\(\)\[\]\"\'“”‘’«»:;！？。，、：；]+")
_HANGUL_CHAR_RE = re.compile(r"[\uAC00-\uD7AF]")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_SYSTEM_TAG_RE = re.compile(r"^\s*(?:\[[^\[\]]+\]|【[^【】]+】|<[^<>]+>)\s*$")
_SFX_TOKEN_SPLIT_RE = re.compile(r"[\s\.\,\!\?\-\—\–\…\~\*\(\)\[\]\"\'“”‘’«»:;！？。，、：；]+")
_ASCII_REPEAT_3_RE = re.compile(r"([A-Za-z])\1{2,}")
_HANGUL_CJK_REPEAT_2_RE = re.compile(r"([\uAC00-\uD7AF\u3400-\u4DBF\u4E00-\u9FFF])\1+")
_EN_CONTEXT_PRONOUN_RE = re.compile(
    r"\b(?:he|she|him|her|his|hers|you|your|yours|they|them|their|it|its|that|this|these|those)\b",
    re.IGNORECASE,
)
_KR_CONTEXT_TOKENS = ("그녀", "너", "네가", "니가", "당신", "저놈", "이놈", "그분", "그자", "그 애", "그 사람")
_KR_CONTEXT_BOUNDED_RE = re.compile(r"(?:^|[\s\"'“”‘’(\[])그(?:$|[\s,.!?\"'”’)\]]|[은는이가을를의에게도])")
_CN_CONTEXT_TOKENS = ("他", "她", "你", "您", "它", "那家伙", "这家伙", "那人", "这人")
_COMMON_EN_SFX_PROSE_WORDS = {"step", "sigh", "gasp", "slam", "crash", "crack", "slash", "clang", "boom", "thud", "click", "gulp"}
# Qamus sghir dial SFX / aswat (KR + CN + EN) li kay-loopiw wla kay-t-tarjmo f 0ms bla LLM
SFX_MAP: Dict[str, str] = {
    "으윽": "أوغ...",
    "윽": "أغ!",
    "크윽": "أوغ...!",
    "크악": "آااغ!",
    "으악": "آااه!",
    "스으윽": "سش...",
    "스으으윽": "سش...",
    "스윽": "سش...",
    "쿵": "بوم!",
    "쾅": "بوم!",
    "콰앙": "بوووم!",
    "쿠궁": "بوووم!",
    "쿠구궁": "بوووم!",
    "콰직": "تحطم!",
    "펑": "بووم!",
    "퍽": "بام!",
    "퍼억": "بام!",
    "짝": "طاخ!",
    "챙": "تشينغ!",
    "카앙": "كلانغ!",
    "스릉": "شينغ!",
    "휘이익": "فوووش!",
    "부르르": "ارتجاف...",
    "덜컥": "كليك!",
    "꿀꺽": "بلع...",
    "피식": "هيه...",
    "칫": "تسك...",
    "쯧": "تسك...",
    "흥": "همف!",
    "헉": "هاه!",
    "하아": "هاااه...",
    "후우": "هووو...",
    "휴": "فوو...",
    "탁": "طَق!",
    "철컥": "كليك!",
    "달칵": "كليك!",
    "두근": "بادوم!",
    "두근두근": "بادوم بادوم!",
    "흠": "همم...",
    "음": "ممم...",
    "어": "أه؟",
    "아": "آه!",
    "오": "أوه!",
    "와": "واو!",
    "뭐": "ماذا؟!",
    "轰": "بوووم!",
    "轰隆": "بوووم!",
    "砰": "بام!",
    "啪": "طاخ!",
    "嗖": "فووش!",
    "唰": "سلاش!",
    "咔嚓": "كليك!",
    "咔哒": "كليك!",
    "噗": "بفف!",
    "嘶": "سسس...",
    "嗯": "همم...",
    "啊": "آه!",
    "呃": "أوغ...",
    "呃啊": "آااغ!",
    "咦": "هاه؟",
    "哼": "همف!",
    "ugh": "أوغ...",
    "argh": "آااغ!",
    "gasp": "شهيق!",
    "sigh": "تنهيدة...",
    "thud": "بوم!",
    "boom": "بوووم!",
    "kaboom": "كابوووم!",
    "slam": "طاخ!",
    "crash": "تحطم!",
    "crack": "طاخ!",
    "thwack": "طاخ!",
    "slash": "سلاش!",
    "clang": "كلانغ!",
    "shatter": "تحطم!",
    "rumble": "هدير...",
    "kwashook": "كواشوووك!",
    "whoosh": "فووش!",
    "swish": "فووش!",
    "click": "كليك!",
    "gulp": "بلع...",
    "hmm": "همم...",
    "huh": "هاه؟",
    "woah": "واو!",
    "whoa": "واو!",
    "bustle": "ضجيج...",
    "beam": "إشراق!",
    "flop": "سقوط!",
    "whine": "أنين...",
    "dash": "انطلاق!",
    "creak": "صرير...",
    "crear": "صرير...",
    "bow": "انحناء",
    "clench": "شدّ!",
    "grasp": "إمساك!",
    "turn": "التفات",
    "halt": "توقّف!",
    "lean": "انحناء",
    "brush": "مسح...",
    "clamor": "ضجيج!",
    "roar": "زئير!",
    "nod": "إيماءة",
    "shake": "اهتزاز",
    "scratch": "حكّ...",
    "whir": "أزيز...",
    "woosh": "فووش!",
    "whsh": "فووش!",
    "fwip": "فويب!",
    "flump": "ارتماء!",
    "loom": "تخييم...",
    "dun": "دوم!",
    "arf": "هاو!",
    "glug": "بلع...",
    "dang": "تبًا!",
    "gah": "آغ!",
    "fidget": "تململ...",
    "grab": "إمساك!",
    "step": "خطوة",
    "swoosh": "فووش!",
    "bam": "بام!",
    "pow": "باو!",
    "wham": "وام!",
    "smack": "طاخ!",
    "slap": "صفعة!",
    "punch": "لكمة!",
    "kick": "ركلة!",
    "snap": "طقطقة!",
    "zap": "زاب!",
    "pop": "بوب!",
    "bang": "بانغ!",
    "clink": "كلينك!",
    "clank": "كلانك!",
    "clatter": "قعقعة...",
    "drip": "قطرة...",
    "splash": "رذاذ!",
    "pant": "لهاث...",
    "sniff": "شهيق...",
    "cough": "سعال...",
    "yawn": "تثاؤب...",
    "munch": "قضم...",
    "crunch": "قرمشة!",
    "rustle": "حفيف...",
    "rattle": "خشخشة...",
    "buzz": "طنين...",
    "beep": "بيب!",
    "ding": "دينغ!",
    "ring": "رنين!",
    "knock": "طرق!",
    "tap": "نقر",
    "pat": "ربت",
    "thump": "دوي!",
    "whir": "أزيز...",
    "whooshing": "فوووش!",
    "끄덕": "إيماءة",
    "휘익": "فووش!",
    "후욱": "فووش!",
    "타닥": "طقطقة!",
    "짜악": "طاخ!",
    "파삭": "قرمشة!",
    "쩌억": "تشقق!",
    "쿠웅": "بوووم!",
    "우르르": "هدير...",
    "웅성": "همهمة...",
    "사각": "حفيف...",
    "툭": "طَق!",
    "쓱": "مسح...",
    "咔": "كليك!",
    "嗡": "طنين...",
    "哗": "انهمار!",
    "嚓": "سلاش!",
    "哐当": "قعقعة!",
    "咯噔": "دقة...",
    "呼": "هووو...",
    "嘶嘶": "هسسس...",
}


class ThreadLocalHTTPPool:
    def __init__(self, base_url: str):
        parsed = urlparse(base_url)
        self.scheme = (parsed.scheme or "http").lower()
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 8080)
        self._local = threading.local()
        self._conns: set = set()
        self._conns_lock = threading.Lock()

    def _make_conn(self, timeout: int) -> http.client.HTTPConnection:
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def _get_conn(self) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._make_conn(timeout=180)
            self._local.conn = conn
            with self._conns_lock:
                self._conns.add(conn)
        return conn

    def close(self) -> None:
        """Close all tracked thread-local HTTP/HTTPS connections."""
        with self._conns_lock:
            conns = list(self._conns)
            self._conns.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        self._local.conn = None

    def get_json(self, path: str) -> Optional[dict]:
        conn = self._make_conn(timeout=10)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None
        finally:
            conn.close()
        return None

    def post_json(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
        for attempt in range(2):
            conn = self._get_conn()
            try:
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8")
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}: {raw[:200]}")
                return json.loads(raw)
            except (http.client.HTTPException, ConnectionError, OSError):
                try:
                    conn.close()
                except Exception:
                    pass
                with self._conns_lock:
                    self._conns.discard(conn)
                self._local.conn = None
                if attempt == 1:
                    raise


def fetch_server_info(pool: ThreadLocalHTTPPool) -> dict:
    """Kay-jib ma3loumat llama-server (model, n_ctx, total_slots)."""
    info = {"model": "unknown", "n_ctx_total": None, "total_slots": None, "slot_ctx": None}
    props = pool.get_json("/props")
    if props:
        info["model"] = os.path.basename(props.get("model_path", "unknown"))
        info["total_slots"] = props.get("total_slots")
        gen_cfg = props.get("default_generation_settings", {})
        slot_ctx = gen_cfg.get("n_ctx")
        info["slot_ctx"] = slot_ctx
        if slot_ctx and info["total_slots"]:
            info["n_ctx_total"] = slot_ctx * info["total_slots"]
    models = pool.get_json("/v1/models")
    if models and models.get("data"):
        info["model"] = models["data"][0].get("id", info["model"])
    return info


def segment_text(raw_text: str, lang: str, max_chars: int = 180) -> List[str]:
    text = raw_text.replace("\r\n", "\n").strip()
    segments: List[str] = []

    if lang == "cn":
        paragraphs = re.split(r"\n\s*\n|\u3000+", text)
        for p in paragraphs:
            clean_p = re.sub(r"\s*\n\s*", "", p).strip()
            if not clean_p:
                continue
            parts = re.split(r"(?<=[。．！？])", clean_p)
            buf = ""
            for part in parts:
                part = part.strip()
                if not part:
                    continue
                if buf and len(buf) + len(part) > max_chars:
                    segments.append(buf)
                    buf = part
                else:
                    buf += part
            if buf:
                segments.append(buf)

    elif lang == "en":
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        for p in paragraphs:
            clean_p = " ".join(p.split())
            if len(clean_p) <= max_chars:
                segments.append(clean_p)
                continue
            sents = re.split(r"(?<=[.!?\"”])\s+", clean_p)
            buf = ""
            for s in sents:
                if buf and len(buf) + len(s) + 1 > max_chars:
                    segments.append(buf)
                    buf = s
                else:
                    buf = f"{buf} {s}".strip() if buf else s
            if buf:
                segments.append(buf)

    else:  # kr
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        for ln in lines:
            if len(ln) <= max_chars:
                segments.append(ln)
            else:
                sents = re.split(r"(?<=[.!?])\s+", ln)
                for s in sents:
                    if s.strip():
                        segments.append(s.strip())

    return segments


def select_whole_context(prev_context: List[str], max_ctx_chars: int = 120) -> str:
    """Kay-khtar segments kamlin mn l-akhir bla ma y-9ette3 chi jomla f l-wast."""
    if not prev_context or max_ctx_chars <= 0:
        return ""
    chosen: List[str] = []
    total = 0
    for seg in reversed(prev_context):
        s = seg.strip()
        if not s:
            continue
        add_len = len(s) + (1 if chosen else 0)
        if chosen and total + add_len > max_ctx_chars:
            break
        if not chosen and len(s) > max_ctx_chars:
            # Ila kan s-segment l-akhir bo7do kbir, n-akhed akhir jomla kamla fih
            parts = [p.strip() for p in re.split(r"(?<=[.!?。．！？])\s*", s) if p.strip()]
            if parts and len(parts[-1]) <= max_ctx_chars:
                chosen.append(parts[-1])
            break
        chosen.append(s)
        total += add_len
    return " ".join(reversed(chosen)).strip()


def normalize_glossary_dict(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Unpack nested {'flat_map', 'terms', 'characters'} glossaries into a flat dict preserving gender hints."""
    if not raw or not isinstance(raw, dict):
        return {}
    has_nested = (
        not isinstance(raw.get("ar"), str)
        and any(isinstance(raw.get(k), dict) for k in ("flat_map", "terms", "characters"))
    )
    if not has_nested:
        return dict(raw)
    out: Dict[str, Any] = {}
    for section in ("flat_map", "terms"):
        sec_val = raw.get(section)
        if isinstance(sec_val, dict):
            for k, v in sec_val.items():
                if k:
                    out[str(k)] = v
    chars = raw.get("characters")
    if isinstance(chars, dict):
        for k, v in chars.items():
            if not k:
                continue
            if isinstance(v, dict) and v.get("ar"):
                out[str(k)] = {
                    "ar": str(v["ar"]).strip(),
                    "gender": str(v.get("gender", "")).strip().lower(),
                }
            elif isinstance(v, str) and v.strip():
                out[str(k)] = v.strip()
    # Preserve any non-metadata top-level flat entries when callers mix flat + nested keys
    _META_KEYS = {"flat_map", "terms", "characters", "series", "title", "genre", "description", "notes", "version"}
    for k, v in raw.items():
        if k and k not in _META_KEYS:
            out[str(k)] = v
    return out


def _normalize_gender(raw: Any) -> str:
    g = str(raw or "").strip().lower()
    if g in ("m", "male", "ذكر"):
        return "male"
    if g in ("f", "female", "أنثى"):
        return "female"
    return ""


def _extract_glossary_value(val: Any) -> Tuple[str, str]:
    if isinstance(val, dict):
        ar_val = str(val.get("ar", "")).strip()
        gender = _normalize_gender(val.get("gender", ""))
        return ar_val, gender
    return str(val or "").strip(), ""


def _extract_glossary_aliases(val: Any) -> List[str]:
    if isinstance(val, dict) and isinstance(val.get("aliases"), list):
        return [str(a).strip() for a in val["aliases"] if str(a).strip()]
    return []


def _format_glossary_line(key: str, ar_val: str, gender: str) -> str:
    norm_g = _normalize_gender(gender)
    if norm_g == "female":
        return f"{key} -> {ar_val} (أنثى)"
    if norm_g == "male":
        return f"{key} -> {ar_val} (ذكر)"
    return f"{key} -> {ar_val}"


def _find_glossary_spans(
    src_text: str,
    src_lower: str,
    key: str,
    ar_val: str,
    gender: str,
) -> List[Tuple[int, int]]:
    """Return non-false-positive (start, end) match spans for a glossary key inside src_text."""
    if not key or not ar_val:
        return []
    k_strip = key.strip()
    if not k_strip:
        return []
    k_lower = k_strip.lower()
    has_cjk = bool(_CJK_CHAR_RE.search(k_strip))
    has_hangul = bool(_HANGUL_CHAR_RE.search(k_strip))
    has_ascii = bool(_ASCII_LETTER_RE.search(k_strip))

    # Pure ASCII/Latin key: enforce word boundaries (+ possessive / plural / adjective stem)
    if has_ascii and not has_cjk and not has_hangul:
        if (
            k_lower in _COMMON_EN_SFX_PROSE_WORDS
            and not gender
            and (ar_val.endswith("!") or ar_val.endswith("...") or ar_val.endswith("…"))
            and len(src_text.strip()) > 20
        ):
            letters = [c for c in src_text if c.isascii() and c.isalpha()]
            upper_ratio = (sum(1 for c in letters if c.isupper()) / len(letters)) if letters else 0.0
            if upper_ratio < 0.80:
                return []
        if len(k_strip) >= 4 and k_lower.endswith("a"):
            # e.g. Lartania -> Lartania, Lartanian, Lartanians, Lartania's
            suffix = r"(?:ns?|s|'s|’s)?"
        elif len(k_strip) >= 4:
            suffix = r"(?:s|'s|’s)?"
        elif len(k_strip) == 3:
            suffix = r"(?:'s|’s)?"
        else:
            suffix = ""
        pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(k_strip)}{suffix}(?![A-Za-z0-9_])", re.IGNORECASE)
        return [(m.start(), m.end()) for m in pat.finditer(src_text)]

    # Single-char CJK or Hangul key: avoid matching embedded inside compound words/idioms
    if len(k_strip) == 1 and (has_cjk or has_hangul):
        spans: List[Tuple[int, int]] = []
        src_stripped_len = len(src_text.strip())
        pos = 0
        while True:
            idx = src_text.find(k_strip, pos)
            if idx == -1:
                break
            pos = idx + 1
            if src_stripped_len <= 2:
                spans.append((idx, idx + 1))
                continue
            prev_ch = src_text[idx - 1] if idx > 0 else ""
            next_ch = src_text[idx + 1] if idx + 1 < len(src_text) else ""
            if has_hangul:
                left_ok = not prev_ch or not bool(_HANGUL_CHAR_RE.match(prev_ch))
                right_ok = not next_ch or not bool(_HANGUL_CHAR_RE.match(next_ch))
                if left_ok and right_ok:
                    spans.append((idx, idx + 1))
            else:
                left_cjk = bool(prev_ch and _CJK_CHAR_RE.match(prev_ch))
                right_cjk = bool(next_ch and _CJK_CHAR_RE.match(next_ch))
                if not (left_cjk and right_cjk):
                    spans.append((idx, idx + 1))
        return spans

    # General CJK/Hangul/mixed multi-character phrase match
    spans = []
    pos = 0
    k_len = len(k_lower)
    while True:
        idx = src_lower.find(k_lower, pos)
        if idx == -1:
            break
        spans.append((idx, idx + k_len))
        pos = idx + k_len
    return spans


def _is_span_covered(span: Tuple[int, int], covered: List[Tuple[int, int]]) -> bool:
    s, e = span
    return any(cs <= s and e <= ce for cs, ce in covered)


def _resolve_alias_ar(form: str, canon_k: str, ar_val: str) -> str:
    """Resolve single-token alias of a 2-word character name to its matching Arabic token."""
    if form.lower() != canon_k.lower():
        form_parts = form.split()
        canon_parts = canon_k.split()
        if len(form_parts) == 1 and len(canon_parts) == 2:
            ar_parts = ar_val.split()
            if len(ar_parts) == 2:
                f_low = form_parts[0].lower()
                if f_low == canon_parts[0].lower():
                    return ar_parts[0]
                if f_low == canon_parts[1].lower():
                    return ar_parts[1]
    return ar_val


def match_glossary(
    src_text: str,
    glossary: Optional[Dict[str, object]],
    max_matches: Optional[int] = None,
) -> List[tuple]:
    """Case-insensitive, alias-aware, stem-aware, longest-match-first glossary matcher."""
    if not glossary or not src_text:
        return []
    flat_glossary = normalize_glossary_dict(glossary)
    if not flat_glossary:
        return []
    src_lower = src_text.lower()

    candidates: List[Tuple[int, int, int, str, str, str, str, List[Tuple[int, int]]]] = []
    for canon_k, v in flat_glossary.items():
        if not canon_k:
            continue
        ar_val, gender = _extract_glossary_value(v)
        if not ar_val:
            continue
        is_gendered = 1 if gender in ("male", "female") else 0
        aliases = _extract_glossary_aliases(v)
        search_forms = [canon_k, *aliases]
        for form in search_forms:
            spans = _find_glossary_spans(src_text, src_lower, form, ar_val, gender)
            if not spans:
                continue
            max_span_len = max(e - s for s, e in spans)
            candidates.append((max_span_len, is_gendered, len(form), form, canon_k, ar_val, gender, spans))

    # Longest match first (prevents partial shadowing e.g. Eye of Insight before Eye, Lartanian Labyrinth before Lartania)
    candidates.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3].lower()))

    covered: List[Tuple[int, int]] = []
    seen_canonical: set[Tuple[str, str]] = set()
    matched: List[tuple] = []
    for _span_len, _is_g, _flen, form, canon_k, ar_val, gender, spans in candidates:
        if all(_is_span_covered(sp, covered) for sp in spans):
            continue
        canon_id = (canon_k.lower(), ar_val)
        if canon_id in seen_canonical:
            covered.extend(spans)
            continue
        resolved_ar = _resolve_alias_ar(form, canon_k, ar_val)
        matched.append((form, resolved_ar, gender))
        seen_canonical.add(canon_id)
        covered.extend(spans)
        if max_matches is not None and len(matched) >= max_matches:
            break
    return matched


_AR_DIACRITICS_TATWEEL_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_AR_HAMZA_RE = re.compile(r"[أإآٱ]")
_AR_PROCLITIC_PREFIXES = (
    "ولل", "وال", "بال", "فال", "كال", "لل", "ول", "وب", "وف", "وك",
    "ال", "و", "ب", "ل", "ف", "ك",
)


def _normalize_arabic_for_compliance(text: str) -> str:
    """Normalize Arabic text for tolerant glossary compliance checks (diacritics, hamza, ta-marbuta, ya)."""
    t = _AR_DIACRITICS_TATWEEL_RE.sub("", str(text or ""))
    t = _AR_HAMZA_RE.sub("ا", t)
    t = t.replace("ة", "ه").replace("ى", "ي")
    t = PUNCT_STRIP_RE.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def _arabic_token_matches(expected_tok: str, actual_tok: str) -> bool:
    if expected_tok == actual_tok:
        return True
    # Strip standard Arabic proclitics from actual token
    for pref in _AR_PROCLITIC_PREFIXES:
        if actual_tok.startswith(pref):
            stem = actual_tok[len(pref):]
            if stem == expected_tok:
                return True
            if expected_tok.startswith("ال") and stem == expected_tok[2:]:
                return True
    if expected_tok.startswith("ال") and actual_tok == expected_tok[2:]:
        return True
    return False


def check_glossary_compliance(
    src_text: str,
    ar_text: str,
    glossary: Optional[Dict[str, Any]],
) -> List[Tuple[str, str]]:
    """Return [(term, expected_ar), ...] for official glossary terms missing from `ar_text`."""
    if not glossary or not src_text:
        return []
    matched = match_glossary(src_text, glossary, max_matches=12)
    if not matched:
        return []
    ar_norm = _normalize_arabic_for_compliance(ar_text)
    ar_tokens = ar_norm.split() if ar_norm else []
    mismatches: List[Tuple[str, str]] = []
    for term, expected_ar, _gender in matched:
        if not ARABIC_CHAR_RE.search(expected_ar):
            continue
        exp_norm = _normalize_arabic_for_compliance(expected_ar)
        if not exp_norm:
            continue
        if exp_norm in ar_norm:
            continue
        exp_tokens = exp_norm.split()
        if not ar_tokens or len(exp_tokens) > len(ar_tokens):
            mismatches.append((term, expected_ar))
            continue
        found = False
        for i in range(len(ar_tokens) - len(exp_tokens) + 1):
            if all(_arabic_token_matches(exp_tokens[j], ar_tokens[i + j]) for j in range(len(exp_tokens))):
                found = True
                break
        if not found:
            mismatches.append((term, expected_ar))
    return mismatches


def apply_glossary_compliance_guard(
    bubble: Dict[str, Any],
    glossary: Optional[Dict[str, Any]],
) -> bool:
    """Flag non-skipped, non-user-edited bubbles missing matched glossary terms. Returns True if flagged."""
    if not glossary or not isinstance(bubble, dict):
        return False
    if bubble.get("skip") or bubble.get("is_sfx") or bubble.get("edited_by") == "user":
        return False
    src_text = str(bubble.get("text") or "").strip()
    ar_text = str(bubble.get("translation") or "").strip()
    if not src_text:
        return False
    mismatches = check_glossary_compliance(src_text, ar_text, glossary)
    if mismatches:
        note = "glossary_mismatch: " + "; ".join(f"{t} -> {ar}" for t, ar in mismatches)
        bubble["needs_review"] = True
        existing_reason = str(bubble.get("review_reason") or "").strip()
        if existing_reason and not existing_reason.startswith("glossary_mismatch:"):
            bubble["review_reason"] = f"{existing_reason} | {note}"
        else:
            bubble["review_reason"] = note
        return True
    if str(bubble.get("review_reason") or "").startswith("glossary_mismatch:"):
        bubble.pop("review_reason", None)
    return False


def extract_glossary_ar_phrases(
    glossary: Optional[Dict[str, object]] = None,
    chapter_card: Optional["ChapterContextCard"] = None,
) -> set[str]:
    """Return normalized >=2-word Arabic target phrases from glossary/context card for bleed filtering."""
    phrases: set[str] = set()
    sources: List[Dict[str, Any]] = []
    if glossary:
        sources.append(normalize_glossary_dict(glossary))
    if chapter_card is not None and chapter_card.entity_map:
        sources.append(chapter_card.entity_map)
    for src in sources:
        for _k, v in src.items():
            ar_val, _g = _extract_glossary_value(v)
            if not ar_val:
                continue
            norm = normalize_for_overlap(ar_val)
            if len(norm.split()) >= 2:
                phrases.add(norm)
    return phrases


@dataclass
class ChapterContextCard:
    static_glossary_lines: Tuple[str, ...] = ()
    static_keys_lower: frozenset[str] = field(default_factory=frozenset)
    entity_map: Dict[str, Any] = field(default_factory=dict)
    gender_hints: Dict[str, str] = field(default_factory=dict)

    def to_metadata_dict(self) -> Dict[str, Any]:
        entities_out: Dict[str, Any] = {}
        for k, v in list(self.entity_map.items())[:32]:
            ar_val, gender = _extract_glossary_value(v)
            if not ar_val:
                continue
            entry: Dict[str, str] = {"ar": ar_val}
            if gender in ("male", "female"):
                entry["gender"] = gender
            entities_out[k] = entry
        return {
            "version": 1,
            "entities": entities_out,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }


def build_chapter_context_card(
    texts: Sequence[str],
    glossary: Optional[Dict[str, Any]] = None,
    prev_card_meta: Optional[Dict[str, Any]] = None,
    existing_pairs: Optional[Sequence[Tuple[str, str]]] = None,
    max_static_entries: int = 24,
) -> ChapterContextCard:
    """Build a compact, deterministic chapter-scoped glossary/gender card for KV-prefix caching."""
    merged: Dict[str, Any] = {}

    # 1. Seed from inherited sibling/previous chapter card metadata (lowest precedence)
    if isinstance(prev_card_meta, dict):
        prev_entities = prev_card_meta.get("entities")
        if isinstance(prev_entities, dict):
            for k, v in prev_entities.items():
                if not k:
                    continue
                ar_val, gender = _extract_glossary_value(v)
                if ar_val:
                    merged[str(k)] = {"ar": ar_val, "gender": gender} if gender else ar_val

    # 2. Seed short recurring exact pairs from user-edited/reused bubbles if not already mapped
    if existing_pairs:
        for src_p, ar_p in existing_pairs:
            s_clean = str(src_p or "").strip()
            a_clean = str(ar_p or "").strip()
            if (
                2 <= len(s_clean) <= 18
                and s_clean not in merged
                and not NON_TRANSLATABLE_RE.match(s_clean)
                and match_sfx(s_clean) is None
                and a_clean
                and arabic_ratio(a_clean) >= 0.7
            ):
                merged[s_clean] = a_clean

    # 3. Explicit glossary always wins over inherited metadata
    flat_glossary = normalize_glossary_dict(glossary)
    for k, v in flat_glossary.items():
        if k:
            merged[k] = v

    if not merged:
        return ChapterContextCard()

    # Count occurrences across chapter texts without sub-span collapsing so aliases (e.g. 한도현 & 도현) both count
    counts: Counter[str] = Counter()
    info_by_key: Dict[str, Tuple[str, str]] = {}
    for k, v in merged.items():
        ar_val, gender = _extract_glossary_value(v)
        if ar_val:
            info_by_key[k] = (ar_val, gender)

    prev_keys_lower = set()
    if isinstance(prev_card_meta, dict) and isinstance(prev_card_meta.get("entities"), dict):
        prev_keys_lower = {str(k).lower() for k in prev_card_meta["entities"].keys() if k}

    for raw_txt in texts:
        txt = (raw_txt or "").strip()
        if not txt:
            continue
        txt_lower = txt.lower()
        for k, (ar_val, gender) in info_by_key.items():
            if _find_glossary_spans(txt, txt_lower, k, ar_val, gender):
                counts[k] += 1

    # Prioritize active chapter matches; if texts is sparse/empty (e.g. streaming start), include inherited/gendered keys
    active_keys = [k for k, c in counts.items() if c > 0]
    if not active_keys and prev_keys_lower:
        active_keys = [k for k in info_by_key if k.lower() in prev_keys_lower]
    elif len(active_keys) < min(6, max_static_entries) and prev_keys_lower:
        seen_low = {k.lower() for k in active_keys}
        for k in info_by_key:
            if k.lower() in prev_keys_lower and k.lower() not in seen_low:
                active_keys.append(k)
                seen_low.add(k.lower())

    def _sort_key(k: str) -> Tuple[int, int, int, str]:
        _ar, gender = info_by_key[k]
        is_gendered = 1 if gender in ("male", "female") else 0
        return (-is_gendered, -counts.get(k, 0), -len(k), k.lower())

    active_keys.sort(key=_sort_key)
    selected = active_keys[: max(0, int(max_static_entries))]

    # Deterministic order for the static prefix so KV tokens remain identical across calls
    selected_sorted = sorted(selected, key=_sort_key)
    static_lines: List[str] = []
    entity_map: Dict[str, Any] = {}
    gender_hints: Dict[str, str] = {}
    static_lowers: set[str] = set()
    for k in selected_sorted:
        ar_val, gender = info_by_key[k]
        static_lines.append(_format_glossary_line(k, ar_val, gender))
        static_lowers.add(k.lower())
        if gender in ("male", "female"):
            entity_map[k] = {"ar": ar_val, "gender": gender}
            gender_hints[k] = gender
        else:
            entity_map[k] = {"ar": ar_val}

    return ChapterContextCard(
        static_glossary_lines=tuple(static_lines),
        static_keys_lower=frozenset(static_lowers),
        entity_map=entity_map,
        gender_hints=gender_hints,
    )


def resolve_effective_ctx_window(requested: int) -> int:
    """Resolve effective context window, upgrading legacy hardcoded 1 to DEFAULT_CTX_WINDOW."""
    env_raw = os.environ.get("SCANFLOW_CTX_WINDOW", "").strip()
    if env_raw:
        try:
            return max(0, int(env_raw))
        except ValueError:
            pass
    try:
        req_val = int(requested)
    except (TypeError, ValueError):
        return DEFAULT_CTX_WINDOW
    if req_val <= 0:
        return 0
    if req_val == 1:
        return DEFAULT_CTX_WINDOW
    return req_val


def is_isolated_ocr_noise(text: str) -> bool:
    """Return True for standalone single-letter OCR border artifacts (excluding 'I' and 'A')."""
    core = PUNCT_STRIP_RE.sub("", (text or "").strip())
    return len(core) == 1 and core.isascii() and core.isalpha() and core.upper() not in {"I", "A"}


def is_dialogue_context_worthy(text: str) -> bool:
    """Return True if a bubble carries real dialogue/narration worth keeping in prev_ctx."""
    s = (text or "").strip()
    if not s:
        return False
    if NON_TRANSLATABLE_RE.match(s):
        return False
    if is_isolated_ocr_noise(s):
        return False
    if match_sfx(s) is not None:
        return False
    return True


def is_context_sensitive_utterance(src_text: str, lang: str) -> bool:
    """Return True for short or pronoun-heavy lines whose Arabic form depends on speaker/addressee context."""
    s = (src_text or "").strip()
    if not s:
        return False
    if _SYSTEM_TAG_RE.match(s):
        return False
    s_len = len(s)
    short_limit = 24 if lang == "en" else 16
    if s_len <= short_limit:
        return True
    if s_len <= 36:
        if lang == "en":
            return bool(_EN_CONTEXT_PRONOUN_RE.search(s))
        if lang == "kr":
            return any(tok in s for tok in _KR_CONTEXT_TOKENS) or bool(_KR_CONTEXT_BOUNDED_RE.search(s))
        if lang == "cn":
            return any(tok in s for tok in _CN_CONTEXT_TOKENS)
    return False


_PRESERVE_ACRONYMS = {
    "HP", "MP", "SP", "XP", "EXP", "LV", "NPC", "GM", "UI", "ID", "OK", "VIP", "SS", "SSS",
    "AI", "IQ", "USA", "UK", "CEO", "MVP", "DNA", "RPG", "SFX", "MMA", "UFC", "KBO", "KO",
    "ATK", "DEF", "INT", "STR", "AGI", "VIT", "DEX", "LUK", "DPS", "AOE", "PVP", "PVE",
    "FPS", "MAX", "MIN", "PRO", "NOOB", "BOSS", "TV", "PC", "VR", "AR", "GPS", "USB", "PDF",
}


def unmask_censored_english(text: str) -> str:
    """Unmask common symbol-censored English profanity so MT translates intent instead of literal 'hole'."""
    t = re.sub(r"(?<!\w)F[*@#$]+ING(?!\w)", "fucking", text, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)MOTHER\s*F[*@#$]+ER(?!\w)", "motherfucker", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)A[*@#$]+HOLE(?!\w)", "asshole", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)BAST[*@#$]+RD(?!\w)", "bastard", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)B[*@#$]+TCH(?!\w)", "bitch", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)D[*@#$]+MN(?!\w)", "damn", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)SH[*@#$]+T(?!\w)", "shit", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)A[*@#$]+(?!\w)", "ass", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)S[*@#$]+(?!\w)", "shit", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)F[*@#$]+K(?!\w)", "fuck", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<!\w)F[*@#$]+(?!\w)", "fuck", t, flags=re.IGNORECASE)
    return t


def normalize_english_all_caps(text: str, glossary: Optional[Dict[str, object]] = None) -> str:
    """Converts ALL-CAPS English comic bubbles to sentence case while preserving acronyms & glossary keys."""
    letters = [c for c in text if c.isascii() and c.isalpha()]
    if len(letters) < 6:
        return text
    upper_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
    if upper_ratio < 0.80:
        return text

    protected = set(_PRESERVE_ACRONYMS)
    if glossary:
        for k in glossary.keys():
            if k:
                protected.add(k.upper())

    lowered = text.lower()
    # Sentence-case starts after beginning or [.!?]
    chars = list(lowered)
    cap_next = True
    for idx, ch in enumerate(chars):
        if cap_next and ch.isalpha():
            chars[idx] = ch.upper()
            cap_next = False
        elif ch in ".!?":
            cap_next = True
    out = "".join(chars)

    # Restore standalone "I" / "I'm" / "I've" / "I'll" / "I'd" and protected acronyms
    out = re.sub(r"\bi(?=(?:['’](?:m|ve|ll|d|s))?\b)", "I", out)
    for acr in protected:
        out = re.sub(rf"\b{re.escape(acr.lower())}\b", acr, out)
    return out


_UNIFIED_HY_MT_HEADER = "参考提供的上文信息，把目标文本翻译成阿拉伯语，注意不需要翻译上文，也不要额外解释。"
_STANDALONE_HY_MT_HEADER = "将以下文本翻译为阿拉伯语，注意只需要输出翻译后的结果，不要额外解释："


def build_hy_mt_prompt(
    text: str,
    prev_context: List[str],
    max_ctx_chars: int = DEFAULT_MAX_CTX_CHARS,
    glossary: Optional[Dict[str, object]] = None,
    *,
    chapter_card: Optional[ChapterContextCard] = None,
    force_unified_prefix: bool = False,
) -> str:
    ctx_clean = select_whole_context(prev_context, max_ctx_chars)

    effective_glossary: Dict[str, Any] = {}
    if chapter_card is not None and chapter_card.entity_map:
        effective_glossary.update(chapter_card.entity_map)
    if glossary:
        effective_glossary.update(normalize_glossary_dict(glossary))

    if ctx_clean:
        letters = [c for c in ctx_clean if c.isascii() and c.isalpha()]
        if len(letters) >= 6 and (sum(1 for c in letters if c.isupper()) / len(letters)) >= 0.80:
            ctx_clean = normalize_english_all_caps(ctx_clean, effective_glossary)

    # Match ONLY entities actually present in the active window (prev_ctx + current text)
    # to stay within the val_chat.jsonl training distribution and prevent static gender bleed.
    match_target = f"{ctx_clean}\n{text}" if ctx_clean else text
    matched = match_glossary(match_target, effective_glossary, max_matches=8) if effective_glossary else []

    use_unified = bool(chapter_card is not None or force_unified_prefix or ctx_clean)
    header = _UNIFIED_HY_MT_HEADER if use_unified else _STANDALONE_HY_MT_HEADER

    parts: List[str] = [header]
    if matched:
        lines = [_format_glossary_line(k, ar_val, gender) for k, ar_val, gender in matched]
        parts.append("术语参考：\n" + "\n".join(lines))

    if ctx_clean:
        parts.append(f"上文：\n{ctx_clean}\n\n目标文本：\n{text}")
    elif chapter_card is not None or force_unified_prefix:
        parts.append(f"目标文本：\n{text}")
    else:
        parts.append(text)

    return "\n\n".join(parts)


def build_hy_mt_batch_prompt(
    items: List[str],
    glossary: Optional[Dict[str, object]] = None,
) -> str:
    """Prompt l-tarjamat 2..N bubbles f request wa7ed b tarqim [1]..[N]."""
    header = (
        "将以下每行编号文本逐行翻译为阿拉伯语。"
        "必须严格保留相同的编号格式（[1]、[2]...），每行只输出对应一条翻译，不要合并，不要省略，不要额外解释："
    )
    parts: List[str] = [header]
    joined = "\n".join(items)
    matched = match_glossary(joined, glossary)
    if matched:
        lines = [f"{k} -> {ar_val}" for k, ar_val, _ in matched]
        parts.append("术语参考：\n" + "\n".join(lines))
    numbered = "\n".join(f"[{k + 1}] {s}" for k, s in enumerate(items))
    parts.append(numbered)
    return "\n\n".join(parts)


BATCH_LINE_RE = re.compile(r"^\s*(?:\[(\d+)\]|(\d+)[\.\)])\s*(.+?)\s*$")


def parse_numbered_batch(raw_output: str, expected_count: int) -> Dict[int, str]:
    """Strictly parse `{0..expected_count-1: ar_text}` from numbered batch output.

    Missing, duplicate, or out-of-range indices are omitted rather than shifted onto
    adjacent bubbles. Unnumbered fallback is allowed only for single-item batches.
    """
    if expected_count <= 0:
        return {}
    parsed: Dict[int, str] = {}
    duplicates: set[int] = set()
    saw_numbered = False
    saw_out_of_range = False
    for line in raw_output.splitlines():
        line = line.strip()
        if not line:
            continue
        m = BATCH_LINE_RE.match(line)
        if m:
            saw_numbered = True
            num = int(m.group(1) or m.group(2))
            idx = num - 1
            if idx < 0 or idx >= expected_count:
                saw_out_of_range = True
                continue
            if idx in parsed or idx in duplicates:
                duplicates.add(idx)
                parsed.pop(idx, None)
            else:
                parsed[idx] = clean_output(m.group(3))
    if expected_count == 1 and not saw_numbered and not saw_out_of_range:
        non_empty = [clean_output(ln) for ln in raw_output.splitlines() if ln.strip()]
        if len(non_empty) == 1:
            return {0: non_empty[0]}
    return parsed


def _lookup_sfx_token(raw_tok: str) -> Optional[str]:
    if not raw_tok:
        return None
    low = raw_tok.lower()
    if raw_tok in SFX_MAP:
        return SFX_MAP[raw_tok]
    if low in SFX_MAP:
        return SFX_MAP[low]

    # Elongation normalization for ASCII (e.g. booooom -> boom, ughhh -> ugh, aaargh -> argh)
    if _ASCII_LETTER_RE.search(low) and not _HANGUL_CHAR_RE.search(low) and not _CJK_CHAR_RE.search(low):
        c2 = _ASCII_REPEAT_3_RE.sub(r"\1\1", low)
        if c2 in SFX_MAP:
            return SFX_MAP[c2]
        c1 = _ASCII_REPEAT_3_RE.sub(r"\1", low)
        if c1 in SFX_MAP:
            return SFX_MAP[c1]
        # Collapse any remaining double letters for stretched comic yells (e.g. craaack -> crack)
        c_all = re.sub(r"([a-z])\1+", r"\1", low)
        if c_all in SFX_MAP:
            return SFX_MAP[c_all]
        # Single-stretch variant keeping double 'oo' where needed
        c_oo = re.sub(r"([a-np-z])\1+", r"\1", low)
        c_oo = re.sub(r"o{3,}", "oo", c_oo)
        if c_oo in SFX_MAP:
            return SFX_MAP[c_oo]
        return None

    # Elongation normalization for Hangul / CJK (e.g. 으으으윽 -> 으윽, 콰아아앙 -> 콰앙, 轰隆隆 -> 轰隆)
    c_kc = _HANGUL_CJK_REPEAT_2_RE.sub(r"\1", raw_tok)
    if c_kc in SFX_MAP:
        return SFX_MAP[c_kc]
    # Also try keeping at most 2 repeated syllables (e.g. 쿠구구궁 -> 쿠구궁)
    c_kc2 = re.sub(r"([\uAC00-\uD7AF\u3400-\u4DBF\u4E00-\u9FFF])\1{2,}", r"\1\1", raw_tok)
    if c_kc2 in SFX_MAP:
        return SFX_MAP[c_kc2]
    # Stretch '으' / '아' inside Hangul SFX (e.g. 스으으윽 -> 스으윽, 콰아아앙 -> 콰앙, 으으으윽 -> 으윽)
    c_eu = re.sub(r"으{2,}", "으", raw_tok)
    if c_eu in SFX_MAP:
        return SFX_MAP[c_eu]
    c_a_drop = re.sub(r"아+(?=앙$)", "", raw_tok)
    if c_a_drop in SFX_MAP:
        return SFX_MAP[c_a_drop]
    c_eu_drop = re.sub(r"으+(?=윽$)", "으", raw_tok)
    if c_eu_drop in SFX_MAP:
        return SFX_MAP[c_eu_drop]
    c_eu_strip = re.sub(r"으+", "으", c_kc)
    if c_eu_strip in SFX_MAP:
        return SFX_MAP[c_eu_strip]
    if f"{c_kc[:1]}으{c_kc[1:]}" in SFX_MAP:
        return SFX_MAP[f"{c_kc[:1]}으{c_kc[1:]}"]
    return None


def match_sfx(src_text: str) -> Optional[str]:
    """Ila kan s-segment ghir SFX ma3rouf f SFX_MAP (aw m-mdded / m-kerrer 2-3 mrat), kay-rej3 tarjamto bla LLM."""
    stripped = src_text.strip()
    core = PUNCT_STRIP_RE.sub("", stripped)
    if not core:
        return None
    mapped = _lookup_sfx_token(core)
    if mapped:
        if stripped.startswith(("\"", "“")) and stripped.endswith(("\"", "”")):
            return f"“{mapped}”"
        return mapped

    # Handle 2-3 repeated identical SFX tokens separated by punctuation/spaces (e.g. "Crack. Crack. Crack.")
    tokens = [t for t in _SFX_TOKEN_SPLIT_RE.split(stripped) if t]
    if 2 <= len(tokens) <= 3:
        first_norm = _lookup_sfx_token(tokens[0])
        if first_norm and all(_lookup_sfx_token(tok) == first_norm for tok in tokens[1:]):
            joined = " ".join(first_norm for _ in tokens)
            if stripped.startswith(("\"", "“")) and stripped.endswith(("\"", "”")):
                return f"“{joined}”"
            return joined
    return None


def collapse_repeated_chars(text: str, keep: int = 3) -> str:
    return RUNAWAY_CHAR_RE.sub(lambda m: m.group(1) * keep, text)


def has_runaway_repetition(text: str) -> bool:
    return bool(RUNAWAY_CHAR_RE.search(text))


def normalize_for_overlap(text: str) -> str:
    t = re.sub(r"[\u064B-\u065F\u0670]", "", text)  # 7iyed tachkil
    t = PUNCT_STRIP_RE.sub(" ", t)
    return " ".join(t.split()).lower()


def _scrub_phrases(norm_text: str, phrases: Optional[Collection[str]]) -> str:
    if not phrases or not norm_text:
        return norm_text
    out = norm_text
    for ph in sorted(phrases, key=len, reverse=True):
        if len(ph) >= 4 and ph in out:
            out = out.replace(ph, " ")
    return " ".join(out.split())


def has_context_bleed(
    prev_ar: str,
    cur_ar: str,
    prev_src: str = "",
    cur_src: str = "",
    glossary_ar_phrases: Optional[Collection[str]] = None,
) -> bool:
    """Kay-checki wach cur_ar fih joz2 kbir men prev_ar (context bleed), excluding shared glossary phrases."""
    if not prev_ar or not cur_ar:
        return False
    if prev_src.strip() and prev_src.strip() == cur_src.strip():
        return False
    p_norm = normalize_for_overlap(prev_ar)
    c_norm = normalize_for_overlap(cur_ar)
    if glossary_ar_phrases:
        p_norm = _scrub_phrases(p_norm, glossary_ar_phrases)
        c_norm = _scrub_phrases(c_norm, glossary_ar_phrases)
    p_words = p_norm.split()
    c_words = c_norm.split()
    if len(p_words) < 3 or len(c_words) < 4:
        return False
    # Check 3-word prefix or any 3-word contiguous span (>= 15 chars) from prev_ar inside cur_ar
    prev_prefix = " ".join(p_words[:3])
    if len(prev_prefix) >= 12 and c_norm.startswith(prev_prefix):
        return True
    for start in range(0, len(p_words) - 2):
        ngram = " ".join(p_words[start:start + 3])
        if len(ngram) >= 15 and ngram in c_norm:
            return True
    # Paraphrased bleed: >= 60% of prev_ar content words (len >= 4) reappear inside a longer cur_ar
    p_content = {w for w in p_words if len(w) >= 4}
    c_content = {w for w in c_words if len(w) >= 4}
    if len(p_content) >= 4 and len(c_words) > len(p_words):
        overlap = len(p_content & c_content) / len(p_content)
        if overlap >= 0.6:
            return True
    return False


def ensure_tm_cache_path(path: Optional[str] = None) -> str:
    """Resolve TM cache path, auto-create data/cache/, and migrate root tm_cache.json if present."""
    import shutil

    target = Path(path or DEFAULT_TM_CACHE_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    legacy = Path(LEGACY_TM_CACHE_PATH)
    if target.resolve() != legacy.resolve() and legacy.exists() and not target.exists():
        shutil.move(str(legacy), str(target))
    return str(target)


def tm_key(lang: str, text: str, model: str = "") -> str:
    model_tag = (model or "default").strip().lower()
    return hashlib.sha256(f"{model_tag}:{lang}:{text.strip()}".encode("utf-8")).hexdigest()[:16]


def tm_entry_ar(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        return str(val.get("ar") or "")
    return ""


def make_tm_entry(src: str, ar: str, lang: str = "", model: str = "") -> Dict[str, Any]:
    return {
        "src": src,
        "ar": ar,
        "lang": (lang or "").strip().lower(),
        "model": (model or "default").strip(),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def normalize_tm_entry(key: str, val: Any) -> Dict[str, Any]:
    if isinstance(val, dict):
        model_str = str(val.get("model") or "").strip()
        return {
            "key": key,
            "src": str(val.get("src") or ""),
            "ar": str(val.get("ar") or ""),
            "lang": str(val.get("lang") or ""),
            "model": model_str,
            "updated_at": str(val.get("updated_at") or ""),
            "legacy": not bool(model_str),
        }
    return {
        "key": key,
        "src": "",
        "ar": str(val or ""),
        "lang": "",
        "model": "",
        "updated_at": "",
        "legacy": True,
    }


def load_json_dict(path: Optional[str]) -> Dict[str, Any]:
    if not path:
        return {}
    if Path(path).name == "tm_cache.json":
        path = ensure_tm_cache_path(path)
    if not os.path.exists(path):
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_json_dict(path: str, data: Dict[str, Any]) -> None:
    from core.storage import atomic_write_json

    if Path(path).name == "tm_cache.json":
        path = ensure_tm_cache_path(path)
    target = Path(path)
    with _TM_CACHE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        existing: Dict[str, Any] = {}
        if target.exists():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                existing = {}
        merged = {**existing, **(data or {})}
        atomic_write_json(target, merged)


def delete_tm_cache_entry(path: Optional[str], key: str) -> bool:
    from core.storage import atomic_write_json

    target = Path(ensure_tm_cache_path(path or DEFAULT_TM_CACHE_PATH))
    with _TM_CACHE_LOCK:
        if not target.exists():
            return False
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(existing, dict):
                return False
        except (OSError, ValueError):
            return False
        if key not in existing:
            return False
        existing.pop(key, None)
        atomic_write_json(target, existing)
        return True


def purge_tm_cache(path: Optional[str], mode: str, model: Optional[str] = None) -> Dict[str, Any]:
    from core.storage import atomic_write_json

    if mode not in ("model", "legacy", "all"):
        raise ValueError(f"Unsupported purge mode: {mode}")
    target_model = (model or "").strip().lower()
    if mode == "model" and not target_model:
        raise ValueError("Model name is required when mode='model'")

    target = Path(ensure_tm_cache_path(path or DEFAULT_TM_CACHE_PATH))
    with _TM_CACHE_LOCK:
        existing: Dict[str, Any] = {}
        if target.exists():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                existing = {}

        if mode == "all":
            kept: Dict[str, Any] = {}
        elif mode == "legacy":
            kept = {
                k: v
                for k, v in existing.items()
                if isinstance(v, dict) and bool(str(v.get("model") or "").strip())
            }
        else:  # mode == "model"
            kept = {
                k: v
                for k, v in existing.items()
                if not (
                    isinstance(v, dict)
                    and str(v.get("model") or "").strip().lower() == target_model
                )
            }

        removed = len(existing) - len(kept)
        if target.exists() or len(existing) > 0:
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(target, kept)

        return {
            "ok": True,
            "mode": mode,
            "model": model,
            "removed": removed,
            "remaining": len(kept),
        }


_ARABIC_SANITIZE_RULES = (
    (re.compile(r"المجد\s+لإله\s+الدم"), "المجد لسيد الدم"),
    (re.compile(r"إله\s+الدم"), "سيد الدم"),
    (re.compile(r"إله\s+(السيف|الحرب|القتال|الشياطين|الموت|الدم)"), r"سيد \1"),
    (re.compile(r"آلهة\s+(السيف|الحرب|القتال|الشياطين|الموت|الدم)"), r"أسياد \1"),
    (re.compile(r"يا\s*إلهي[!؟\.\s]*"), "يا للهول! "),
    (re.compile(r"بحق\s+الجحيم"), "بحق السماء"),
    (re.compile(r"إلى\s+الجحيم"), "إلى الهاوية"),
    (re.compile(r"للجحيم"), "للهاوية"),
    (re.compile(r"إله\s+(ال[^\s،.!؟?]+)"), r"سيد \1"),
    (re.compile(r"آلهة\s+(ال[^\s،.!؟?]+)"), r"أسياد \1"),
    (re.compile(r"الجحيم"), "الهاوية"),
    (re.compile(r"(?<![\u0600-\u06ff])الإلهة(?![\u0600-\u06ff])"), "السيدة"),
    (re.compile(r"(?<![\u0600-\u06ff])إلهة(?![\u0600-\u06ff])"), "سيدة"),
    (re.compile(r"(?<![\u0600-\u06ff])الآلهة(?![\u0600-\u06ff])"), "الأسياد"),
    (re.compile(r"(?<![\u0600-\u06ff])الإله(?![\u0600-\u06ff])"), "السيد"),
    (re.compile(r"(?<![\u0600-\u06ff])آلهة(?![\u0600-\u06ff])"), "أسياد"),
    (re.compile(r"(?<![\u0600-\u06ff])إله(?![\u0600-\u06ff])"), "سيد"),
)


def _sanitize_arabic(text: str) -> str:
    """Sanitize religious/blasphemous terms in translated Arabic output."""
    out = text
    for pat, repl in _ARABIC_SANITIZE_RULES:
        out = pat.sub(repl, out)
    return re.sub(r" {2,}", " ", out).strip()


_THINK_TAG_RE = re.compile(r"<think>.*?</think>", flags=re.IGNORECASE | re.DOTALL)
_SPECIAL_TOKEN_RE = re.compile(r"<\|[^|<>]+\|>")
_LEADING_TR_LABEL_RE = re.compile(r"^\s*(?:الترجمة|ترجمة)\s*[:：]\s*")


def clean_output(text: str) -> str:
    t = _THINK_TAG_RE.sub("", text or "")
    t = _SPECIAL_TOKEN_RE.sub("", t)
    t = re.split(r"｜|>#", t, maxsplit=1)[0]
    t = re.sub(r"\s*\n+\s*", " ", t.strip())
    t = _LEADING_TR_LABEL_RE.sub("", t).strip()
    t = re.sub(r"[،,]{2,}", "،", t)
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'«»":
        t = t[1:-1].strip()
    return _sanitize_arabic(t)


def arabic_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 1.0
    ar = len(ARABIC_CHAR_RE.findall(text))
    return min(1.0, ar / len(letters))


_FOREIGN_SCRIPT_RE = re.compile(
    r"[\u1100-\u11FF\u3130-\u318F\uAC00-\uD7AF"  # Hangul & Jamo
    r"\u3040-\u30FF"                              # Hiragana & Katakana
    r"\u3400-\u4DBF\u4E00-\u9FFF"                 # CJK Unified + Ext-A
    r"\u0400-\u04FF"                              # Cyrillic
    r"\u0E00-\u0E7F]"                             # Thai
)
_PROMPT_ECHO_MARKERS = (
    "术语参考",
    "目标文本",
    "上文：",
    "将以下文本翻译",
    "参考提供的上文",
)


def has_foreign_leak(
    out_text: str,
    src_text: str = "",
    glossary: Optional[Dict[str, Any]] = None,
) -> bool:
    if not out_text:
        return False
    if _FOREIGN_SCRIPT_RE.search(out_text):
        return True
    latin_words = re.findall(r"[A-Za-z]{3,}", out_text)
    if latin_words:
        src_lower = (src_text or "").lower()
        allowed_glossary: set[str] = set()
        if glossary and src_text:
            for _k, ar_val, _g in match_glossary(src_text, glossary, max_matches=12):
                for gw in re.findall(r"[A-Za-z]{3,}", ar_val or ""):
                    allowed_glossary.add(gw.lower())
        for w in latin_words:
            wu = w.upper()
            wl = w.lower()
            if wu in _PRESERVE_ACRONYMS:
                continue
            if wl in allowed_glossary:
                continue
            if wl not in src_lower:
                return True
    return False


def has_prompt_echo(out_text: str) -> bool:
    """Return True if the model echoed prompt template instructions back into the output."""
    if not out_text:
        return False
    return any(marker in out_text for marker in _PROMPT_ECHO_MARKERS)


def has_word_loop(out_text: str) -> bool:
    """Return True if the output repeats the same word >=4 times consecutively or a 2-word phrase >=3 times."""
    if not out_text:
        return False
    words = [w for w in normalize_for_overlap(out_text).split() if len(w) >= 2]
    if len(words) < 4:
        return False
    run = 1
    for i in range(1, len(words)):
        if words[i] == words[i - 1]:
            run += 1
            if run >= 4:
                return True
        else:
            run = 1
    if len(words) >= 6:
        bigrams = [(words[i], words[i + 1]) for i in range(len(words) - 1)]
        for i in range(len(bigrams) - 4):
            if bigrams[i] == bigrams[i + 2] == bigrams[i + 4]:
                return True
    return False


def has_severe_length_anomaly(src: str, out: str, lang: str) -> bool:
    """Return True for severe truncation or hallucinated expansion even without context."""
    s_clean = (src or "").strip()
    o_clean = (out or "").strip()
    if not s_clean or not o_clean:
        return False
    s_len = len(s_clean)
    o_len = len(o_clean)
    if s_len >= 25 and o_len <= max(3, int(s_len * 0.15)):
        return True
    if s_len >= 10:
        max_mult = 7.5 if lang == "cn" else (6.0 if lang == "kr" else 4.8)
        if o_len > max(80, int(s_len * max_mult)):
            return True
    return False


def looks_like_leak(src: str, out: str, used_ctx: bool, lang: str) -> bool:
    if not used_ctx:
        return False
    s_len = max(1, len(src.strip()))
    o_len = len(out.strip())
    if lang == "cn":
        return o_len > max(65, s_len * 7.0)
    if lang == "kr":
        return o_len > max(52, s_len * 4.8)
    return o_len > max(45, s_len * 3.8)


def translate_one_instrumented(
    pool: ThreadLocalHTTPPool,
    idx: int,
    src_text: str,
    prev_ctx: List[str],
    lang: str,
    use_context: bool,
    max_ctx_chars: int,
    glossary: Optional[Dict[str, Any]] = None,
    tm_cache: Optional[Dict[str, Any]] = None,
    tm_lock: Optional[threading.Lock] = None,
    model: str = "",
    *,
    chapter_card: Optional[ChapterContextCard] = None,
    force_unified_prefix: bool = False,
) -> dict:
    t0 = time.perf_counter()

    if (
        not src_text.strip()
        or NON_TRANSLATABLE_RE.match(src_text.strip())
        or is_isolated_ocr_noise(src_text)
    ):
        return {
            "id": idx,
            "src": src_text,
            "ar": src_text,
            "bypassed": True,
            "is_sfx": False,
            "cache_hit": False,
            "latency_ms": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_tokens": 0,
            "prompt_tps": 0.0,
            "gen_tps": 0.0,
            "leak_retried": False,
            "needs_review": False,
            "error": None,
        }

    sfx_out = match_sfx(src_text)
    if sfx_out is not None:
        return {
            "id": idx,
            "src": src_text,
            "ar": sfx_out,
            "bypassed": True,
            "is_sfx": True,
            "cache_hit": False,
            "latency_ms": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_tokens": 0,
            "prompt_tps": 0.0,
            "gen_tps": 0.0,
            "leak_retried": False,
            "needs_review": False,
            "error": None,
        }

    norm_src = normalize_english_all_caps(unmask_censored_english(src_text), glossary) if lang == "en" else src_text
    ctx_active = bool(use_context and prev_ctx)
    tm_contextual_skip = bool(ctx_active and is_context_sensitive_utterance(norm_src, lang))

    cache_k = tm_key(lang, src_text, model=model) if (tm_cache is not None and not tm_contextual_skip) else None
    if tm_cache is not None and cache_k is not None:
        if tm_lock:
            with tm_lock:
                cached_ar = tm_entry_ar(tm_cache.get(cache_k))
        else:
            cached_ar = tm_entry_ar(tm_cache.get(cache_k))
        if cached_ar and (not glossary or not check_glossary_compliance(src_text, cached_ar, glossary)):
            return {
                "id": idx,
                "src": src_text,
                "ar": cached_ar,
                "bypassed": False,
                "is_sfx": False,
                "cache_hit": True,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cache_tokens": 0,
                "prompt_tps": 0.0,
                "gen_tps": 0.0,
                "leak_retried": False,
                "needs_review": False,
                "review_reason": None,
                "error": None,
            }

    prompt = build_hy_mt_prompt(
        norm_src,
        prev_ctx if ctx_active else [],
        max_ctx_chars,
        glossary,
        chapter_card=chapter_card,
        force_unified_prefix=force_unified_prefix,
    )
    tok_mult = 4.5 if lang == "cn" else 3.2
    max_tok_cap = 512 if len(norm_src) > 120 else 256
    max_tok = min(max_tok_cap, max(24, int(len(norm_src) * tok_mult) + 16))

    def call(p_text: str, temp: float = 0.2, repeat_penalty: float = 1.12):
        payload = {
            "messages": [{"role": "user", "content": p_text}],
            "temperature": temp,
            "top_p": 0.6,
            "top_k": 20,
            "repeat_penalty": repeat_penalty,
            "max_tokens": max_tok,
            "cache_prompt": True,
            "stop": ["｜", ">#", "<|extra_0|>", "<|eos|>"],
        }
        return pool.post_json("/v1/chat/completions", payload)

    def _is_bad_output(cand_ar: str, used_ctx: bool) -> Optional[str]:
        if not cand_ar.strip():
            return "empty_output"
        if has_prompt_echo(cand_ar):
            return "prompt_echo"
        if has_foreign_leak(cand_ar, norm_src, glossary=glossary):
            return "foreign_leak"
        if has_runaway_repetition(cand_ar) or has_word_loop(cand_ar):
            return "repetition_loop"
        if looks_like_leak(norm_src, cand_ar, used_ctx, lang):
            return "context_leak"
        if has_severe_length_anomaly(norm_src, cand_ar, lang):
            return "length_anomaly"
        if len(norm_src.strip()) >= 4 and arabic_ratio(cand_ar) < 0.35:
            return "low_arabic_ratio"
        return None

    leak_retried = False
    needs_review = False
    review_reason: Optional[str] = None
    try:
        data = call(prompt, temp=0.05)
        ar = clean_output(data["choices"][0]["message"]["content"])
        bad_reason = _is_bad_output(ar, ctx_active)

        if bad_reason is not None:
            leak_retried = True
            retry_prompt = build_hy_mt_prompt(
                norm_src,
                [],
                max_ctx_chars,
                glossary,
                chapter_card=chapter_card,
                force_unified_prefix=force_unified_prefix,
            )
            data = call(retry_prompt, temp=0.0, repeat_penalty=1.18)
            ar = clean_output(data["choices"][0]["message"]["content"])
            bad_reason = _is_bad_output(ar, False)

        # Single targeted auto-retry if glossary compliance failed on otherwise clean output
        if bad_reason is None and glossary and check_glossary_compliance(src_text, ar, glossary):
            leak_retried = True
            retry_prompt = build_hy_mt_prompt(
                norm_src,
                [],
                max_ctx_chars,
                glossary,
                chapter_card=chapter_card,
                force_unified_prefix=force_unified_prefix,
            )
            data_g = call(retry_prompt, temp=0.0, repeat_penalty=1.15)
            ar_g = clean_output(data_g["choices"][0]["message"]["content"])
            if _is_bad_output(ar_g, False) is None:
                prev_miss = len(check_glossary_compliance(src_text, ar, glossary))
                new_miss = len(check_glossary_compliance(src_text, ar_g, glossary))
                if new_miss < prev_miss:
                    ar = ar_g
                    data = data_g

        if has_runaway_repetition(ar):
            ar = collapse_repeated_chars(ar, keep=3)
            needs_review = True
            review_reason = review_reason or "repetition_loop"
        if bad_reason is not None:
            needs_review = True
            review_reason = bad_reason

        if tm_cache is not None and cache_k is not None and ar.strip() and not needs_review:
            entry = make_tm_entry(src_text, ar, lang=lang, model=model)
            if tm_lock:
                with tm_lock:
                    tm_cache[cache_k] = entry
            else:
                tm_cache[cache_k] = entry

        usage = data.get("usage", {})
        timings = data.get("timings", {})

        return {
            "id": idx,
            "src": src_text,
            "ar": ar,
            "bypassed": False,
            "is_sfx": False,
            "cache_hit": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": int(usage.get("prompt_tokens", timings.get("prompt_n", 0))),
            "completion_tokens": int(usage.get("completion_tokens", timings.get("predicted_n", 0))),
            "cache_tokens": int(timings.get("cache_n", 0)),
            "prompt_tps": round(float(timings.get("prompt_per_second", 0.0)), 2),
            "gen_tps": round(float(timings.get("predicted_per_second", 0.0)), 2),
            "leak_retried": leak_retried,
            "needs_review": needs_review,
            "review_reason": review_reason,
            "error": None,
        }
    except Exception as e:
        return {
            "id": idx,
            "src": src_text,
            "ar": "",
            "bypassed": False,
            "is_sfx": False,
            "cache_hit": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_tokens": 0,
            "prompt_tps": 0.0,
            "gen_tps": 0.0,
            "leak_retried": leak_retried,
            "needs_review": True,
            "error": str(e),
        }


def translate_batch_instrumented(
    pool: ThreadLocalHTTPPool,
    batch_items: List[tuple],  # List[(idx, src_text, prev_ctx)]
    lang: str,
    max_ctx_chars: int,
    glossary: Optional[Dict[str, str]] = None,
    tm_cache: Optional[Dict[str, Any]] = None,
    tm_lock: Optional[threading.Lock] = None,
    model: str = "",
) -> List[dict]:
    """Kay-tarjem batch dial 2..N segments f request wa7ed, m3a fallback fardi l-ay star naqes aw khayeb."""
    t0 = time.perf_counter()
    srcs = [s for _, s, _ in batch_items]
    prompt = build_hy_mt_batch_prompt(srcs, glossary)
    tok_mult = 6 if lang == "cn" else 4
    total_chars = sum(len(s) for s in srcs)
    max_tok = min(1024, max(96, total_chars * tok_mult + len(srcs) * 10))

    payload = {
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "top_p": 0.6,
        "top_k": 20,
        "repeat_penalty": 1.12,
        "max_tokens": max_tok,
        "stop": ["｜", ">#", "<|extra_0|>", "<|eos|>"],
    }

    parsed: Dict[int, str] = {}
    p_tok = c_tok = cache_tok = 0
    p_tps = g_tps = 0.0
    try:
        data = pool.post_json("/v1/chat/completions", payload)
        raw_out = data["choices"][0]["message"]["content"]
        parsed = parse_numbered_batch(raw_out, len(batch_items))
        usage = data.get("usage", {})
        timings = data.get("timings", {})
        p_tok = int(usage.get("prompt_tokens", timings.get("prompt_n", 0)))
        c_tok = int(usage.get("completion_tokens", timings.get("predicted_n", 0)))
        cache_tok = int(timings.get("cache_n", 0))
        p_tps = round(float(timings.get("prompt_per_second", 0.0)), 2)
        g_tps = round(float(timings.get("predicted_per_second", 0.0)), 2)
    except Exception:
        parsed = {}

    batch_ms = round((time.perf_counter() - t0) * 1000, 2)
    per_item_ms = round(batch_ms / max(1, len(batch_items)), 2)
    per_p_tok = p_tok // max(1, len(batch_items))
    per_c_tok = c_tok // max(1, len(batch_items))
    per_cache_tok = cache_tok // max(1, len(batch_items))

    out_results: List[dict] = []
    for k, (idx, src_text, prev_ctx) in enumerate(batch_items):
        missing_idx = k not in parsed
        ar = parsed.get(k, "")
        bad = (
            missing_idx
            or not ar.strip()
            or has_foreign_leak(ar, src_text)
            or has_runaway_repetition(ar)
            or (lang != "cn" and len(src_text) > 12 and len(ar) > len(src_text) * 4.0)
        )
        if bad:
            fb = translate_one_instrumented(
                pool, idx, src_text, prev_ctx, lang, False, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
            )
            fb["batch_fallback"] = True
            if not (fb.get("ar") or "").strip() or fb.get("error") is not None:
                fb["needs_review"] = True
            out_results.append(fb)
        else:
            if tm_cache is not None:
                cache_k = tm_key(lang, src_text, model=model)
                entry = make_tm_entry(src_text, ar, lang=lang, model=model)
                if tm_lock:
                    with tm_lock:
                        tm_cache[cache_k] = entry
                else:
                    tm_cache[cache_k] = entry
            out_results.append({
                "id": idx,
                "src": src_text,
                "ar": ar,
                "bypassed": False,
                "cache_hit": False,
                "latency_ms": per_item_ms,
                "prompt_tokens": per_p_tok if k > 0 else p_tok - per_p_tok * (len(batch_items) - 1),
                "completion_tokens": per_c_tok if k > 0 else c_tok - per_c_tok * (len(batch_items) - 1),
                "cache_tokens": per_cache_tok if k > 0 else cache_tok - per_cache_tok * (len(batch_items) - 1),
                "prompt_tps": p_tps,
                "gen_tps": g_tps,
                "leak_retried": False,
                "needs_review": False,
                "batch_fallback": False,
                "error": None,
            })
    return out_results
