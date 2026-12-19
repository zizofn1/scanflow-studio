import argparse
import hashlib
import http.client
import json
import os
import re
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

# Fix Unicode printing on Windows CMD/PowerShell
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    import psutil
except ImportError:
    psutil = None

DEFAULT_SERVER = "http://127.0.0.1:8080"
DEFAULT_TM_CACHE_PATH = os.path.join("data", "cache", "tm_cache.json")
LEGACY_TM_CACHE_PATH = "tm_cache.json"
NON_TRANSLATABLE_RE = re.compile(r"^[\s\d\.\,\!\?\-\—\–\…\~\*\(\)\[\]\"\'\/\\:;+=#@%©]+$")
# Ghir l-7orof l-3arabiya (bla tachkil/tar9im) bach AR% ma t-foutch 100%
ARABIC_CHAR_RE = re.compile(r"[\u0621-\u064A]")
RUNAWAY_CHAR_RE = re.compile(r"(.)\1{5,}")
PUNCT_STRIP_RE = re.compile(r"[\s\.\,\!\?\-\—\–\…\~\*\(\)\[\]\"\'“”‘’«»:;]+")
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
    "펑": "بووم!",
    "퍽": "بام!",
    "짝": "طاخ!",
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
    "砰": "بام!",
    "啪": "طاخ!",
    "嗖": "فووش!",
    "唰": "سلاش!",
    "咔嚓": "كليك!",
    "嗯": "همم...",
    "啊": "آه!",
    "呃": "أوغ...",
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
    "whoosh": "فووش!",
    "swish": "فووش!",
    "click": "كليك!",
    "gulp": "بلع...",
    "hmm": "همم...",
    "huh": "هاه؟",
    "woah": "واو!",
    "whoa": "واو!",
}


class ThreadLocalHTTPPool:
    def __init__(self, base_url: str):
        parsed = urlparse(base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 8080
        self._local = threading.local()

    def _get_conn(self) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=180)
            self._local.conn = conn
        return conn

    def get_json(self, path: str) -> Optional[dict]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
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


def match_glossary(src_text: str, glossary: Optional[Dict[str, object]]) -> List[tuple]:
    """Case-insensitive glossary match returning [(src_key, ar_val, gender_hint), ...]."""
    if not glossary:
        return []
    src_lower = src_text.lower()
    matched = []
    for k, v in glossary.items():
        if not k:
            continue
        if k.lower() in src_lower:
            if isinstance(v, dict):
                ar_val = str(v.get("ar", "")).strip()
                gender = str(v.get("gender", "")).strip().lower()
            else:
                ar_val = str(v).strip()
                gender = ""
            if ar_val:
                matched.append((k, ar_val, gender))
    return matched


_PRESERVE_ACRONYMS = {"HP", "MP", "SP", "XP", "LV", "NPC", "GM", "UI", "ID", "OK", "VIP", "SS", "SSS", "AI", "IQ", "USA", "UK"}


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


def build_hy_mt_prompt(
    text: str,
    prev_context: List[str],
    max_ctx_chars: int = 120,
    glossary: Optional[Dict[str, object]] = None,
) -> str:
    ctx_clean = select_whole_context(prev_context, max_ctx_chars)
    matched = match_glossary(text, glossary)

    # Static instruction first for KV prefix caching in llama-server
    if ctx_clean:
        header = "参考提供的上文信息，把目标文本翻译成阿拉伯语，注意不需要翻译上文，也不要额外解释。"
    else:
        header = "将以下文本翻译为阿拉伯语，注意只需要输出翻译后的结果，不要额外解释："

    parts: List[str] = [header]
    if matched:
        lines = []
        for k, ar_val, gender in matched:
            if gender == "female":
                lines.append(f"{k} -> {ar_val} (أنثى)")
            elif gender == "male":
                lines.append(f"{k} -> {ar_val} (ذكر)")
            else:
                lines.append(f"{k} -> {ar_val}")
        parts.append("术语参考：\n" + "\n".join(lines))

    if ctx_clean:
        parts.append(f"上文：\n{ctx_clean}\n\n目标文本：\n{text}")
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


def match_sfx(src_text: str) -> Optional[str]:
    """Ila kan s-segment ghir SFX ma3rouf f SFX_MAP, kay-rej3 tarjamto bla LLM."""
    stripped = src_text.strip()
    core = PUNCT_STRIP_RE.sub("", stripped)
    if not core:
        return None
    mapped = SFX_MAP.get(core) or SFX_MAP.get(core.lower())
    if mapped:
        if stripped.startswith(("\"", "“")) and stripped.endswith(("\"", "”")):
            return f"“{mapped}”"
        return mapped
    return None


def collapse_repeated_chars(text: str, keep: int = 3) -> str:
    return RUNAWAY_CHAR_RE.sub(lambda m: m.group(1) * keep, text)


def has_runaway_repetition(text: str) -> bool:
    return bool(RUNAWAY_CHAR_RE.search(text))


def normalize_for_overlap(text: str) -> str:
    t = re.sub(r"[\u064B-\u065F\u0670]", "", text)  # 7iyed tachkil
    t = PUNCT_STRIP_RE.sub(" ", t)
    return " ".join(t.split()).lower()


def has_context_bleed(prev_ar: str, cur_ar: str, prev_src: str = "", cur_src: str = "") -> bool:
    """Kay-checki wach cur_ar fih joz2 kbir men prev_ar (context bleed)."""
    if not prev_ar or not cur_ar:
        return False
    if prev_src.strip() and prev_src.strip() == cur_src.strip():
        return False
    p_norm = normalize_for_overlap(prev_ar)
    c_norm = normalize_for_overlap(cur_ar)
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


def load_json_dict(path: Optional[str]) -> Dict[str, str]:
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


def save_json_dict(path: str, data: Dict[str, str]) -> None:
    from core.storage import atomic_write_json

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, data)


_ARABIC_SANITIZE_RULES = (
    (re.compile(r"المجد\s+لإله\s+الدم"), "المجد لسيد الدم"),
    (re.compile(r"إله\s+الدم"), "سيد الدم"),
    (re.compile(r"إله\s+(السيف|الحرب|القتال|الشياطين|الموت|الدم)"), r"سيد \1"),
    (re.compile(r"آلهة\s+(السيف|الحرب|القتال|الشياطين|الموت|الدم)"), r"أسياد \1"),
    (re.compile(r"يا\s*إلهي[!؟\.\s]*"), "يا للهول! "),
    (re.compile(r"بحق\s+الجحيم"), "بحق السماء"),
    (re.compile(r"إله\s+(ال[^\s،.!؟?]+)"), r"سيد \1"),
    (re.compile(r"آلهة\s+(ال[^\s،.!؟?]+)"), r"أسياد \1"),
    (re.compile(r"الجحيم"), "الهاوية"),
    (re.compile(r"(?<![\u0600-\u06ff])آلهة(?![\u0600-\u06ff])"), "أسياد"),
    (re.compile(r"(?<![\u0600-\u06ff])إله(?![\u0600-\u06ff])"), "سيد"),
)


def _sanitize_arabic(text: str) -> str:
    """Sanitize religious/blasphemous terms in translated Arabic output."""
    out = text
    for pat, repl in _ARABIC_SANITIZE_RULES:
        out = pat.sub(repl, out)
    return re.sub(r" {2,}", " ", out).strip()


def clean_output(text: str) -> str:
    t = re.split(r"｜|>#", text, maxsplit=1)[0]
    t = re.sub(r"\s*\n+\s*", " ", t.strip())
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'«»":
        t = t[1:-1].strip()
    return _sanitize_arabic(t)


def arabic_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 1.0
    ar = len(ARABIC_CHAR_RE.findall(text))
    return min(1.0, ar / len(letters))


def has_foreign_leak(out_text: str, src_text: str = "") -> bool:
    if re.search(r"[\uAC00-\uD7AF\u4E00-\u9FFF]", out_text):
        return True
    latin_words = re.findall(r"[A-Za-z]{3,}", out_text)
    if latin_words:
        src_lower = (src_text or "").lower()
        for w in latin_words:
            if w.lower() not in src_lower:
                return True
    return False


def looks_like_leak(src: str, out: str, used_ctx: bool, lang: str) -> bool:
    if not used_ctx:
        return False
    s_len = max(1, len(src.strip()))
    o_len = len(out.strip())
    if s_len <= 18:
        mult = 6.8 if lang == "cn" else (5.2 if lang == "kr" else 4.5)
        floor = 60 if lang == "cn" else (50 if lang == "kr" else 45)
        if o_len > max(floor, s_len * mult):
            return True
        return False
    if lang != "cn" and o_len > s_len * (4.5 if lang == "kr" else 3.2):
        return True
    if lang == "cn" and o_len > s_len * 7.0:
        return True
    return False


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def translate_one_instrumented(
    pool: ThreadLocalHTTPPool,
    idx: int,
    src_text: str,
    prev_ctx: List[str],
    lang: str,
    use_context: bool,
    max_ctx_chars: int,
    glossary: Optional[Dict[str, str]] = None,
    tm_cache: Optional[Dict[str, str]] = None,
    tm_lock: Optional[threading.Lock] = None,
    model: str = "",
) -> dict:
    t0 = time.perf_counter()

    if not src_text.strip() or NON_TRANSLATABLE_RE.match(src_text.strip()):
        return {
            "id": idx,
            "src": src_text,
            "ar": src_text,
            "bypassed": True,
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

    cache_k = tm_key(lang, src_text, model=model) if tm_cache is not None else None
    if tm_cache is not None and cache_k is not None:
        if tm_lock:
            with tm_lock:
                cached_ar = tm_cache.get(cache_k)
        else:
            cached_ar = tm_cache.get(cache_k)
        if cached_ar:
            return {
                "id": idx,
                "src": src_text,
                "ar": cached_ar,
                "bypassed": False,
                "cache_hit": True,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cache_tokens": 0,
                "prompt_tps": 0.0,
                "gen_tps": 0.0,
                "leak_retried": False,
                "needs_review": False,
                "error": None,
            }

    norm_src = normalize_english_all_caps(src_text, glossary) if lang == "en" else src_text
    ctx_active = use_context and bool(prev_ctx) and len(norm_src.strip()) > 12
    prompt = build_hy_mt_prompt(norm_src, prev_ctx if ctx_active else [], max_ctx_chars, glossary)
    tok_mult = 4.5 if lang == "cn" else 3.2
    max_tok = min(256, max(24, int(len(norm_src) * tok_mult) + 16))

    def call(p_text: str, temp: float = 0.2):
        payload = {
            "messages": [{"role": "user", "content": p_text}],
            "temperature": temp,
            "top_p": 0.6,
            "top_k": 20,
            "repeat_penalty": 1.12,
            "max_tokens": max_tok,
            "cache_prompt": True,
            "stop": ["｜", ">#", "<|extra_0|>", "<|eos|>"],
        }
        return pool.post_json("/v1/chat/completions", payload)

    leak_retried = False
    needs_review = False
    try:
        data = call(prompt, temp=0.2)
        ar = clean_output(data["choices"][0]["message"]["content"])

        if (
            looks_like_leak(norm_src, ar, ctx_active, lang)
            or has_foreign_leak(ar, norm_src)
            or has_runaway_repetition(ar)
        ):
            leak_retried = True
            data = call(build_hy_mt_prompt(norm_src, [], max_ctx_chars, glossary), temp=0.0)
            ar = clean_output(data["choices"][0]["message"]["content"])

        if has_runaway_repetition(ar):
            ar = collapse_repeated_chars(ar, keep=3)
            needs_review = True
        if has_foreign_leak(ar, norm_src) or not ar.strip():
            needs_review = True

        if tm_cache is not None and cache_k is not None and ar.strip() and not needs_review:
            if tm_lock:
                with tm_lock:
                    tm_cache[cache_k] = ar
            else:
                tm_cache[cache_k] = ar

        usage = data.get("usage", {})
        timings = data.get("timings", {})

        return {
            "id": idx,
            "src": src_text,
            "ar": ar,
            "bypassed": False,
            "cache_hit": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": int(usage.get("prompt_tokens", timings.get("prompt_n", 0))),
            "completion_tokens": int(usage.get("completion_tokens", timings.get("predicted_n", 0))),
            "cache_tokens": int(timings.get("cache_n", 0)),
            "prompt_tps": round(float(timings.get("prompt_per_second", 0.0)), 2),
            "gen_tps": round(float(timings.get("predicted_per_second", 0.0)), 2),
            "leak_retried": leak_retried,
            "needs_review": needs_review,
            "error": None,
        }
    except Exception as e:
        return {
            "id": idx,
            "src": src_text,
            "ar": "",
            "bypassed": False,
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
    tm_cache: Optional[Dict[str, str]] = None,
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
                if tm_lock:
                    with tm_lock:
                        tm_cache[cache_k] = ar
                else:
                    tm_cache[cache_k] = ar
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


def benchmark_file(
    pool: ThreadLocalHTTPPool,
    file_path: str,
    lang: str,
    workers: int,
    use_context: bool,
    ctx_window: int,
    max_ctx_chars: int,
    max_segments: int,
    slot_ctx: Optional[int],
    out_dir: str,
    glossary: Optional[Dict[str, str]] = None,
    tm_cache: Optional[Dict[str, str]] = None,
    tm_lock: Optional[threading.Lock] = None,
    batch_size: int = 1,
    model: str = "",
) -> dict:
    raw = Path(file_path).read_text(encoding="utf-8", errors="replace")
    all_segments = segment_text(raw, lang=lang)
    total_available = len(all_segments)
    segments = all_segments[:max_segments] if max_segments > 0 else all_segments
    n = len(segments)

    unique_segs = len(set(segments))
    duplicate_src_count = n - unique_segs

    ram_before_mb = psutil.virtual_memory().used / (1024 * 1024) if psutil else None
    peak_ram_mb = ram_before_mb

    tasks = []
    for i, seg in enumerate(segments):
        prev_ctx = segments[max(0, i - ctx_window):i]
        tasks.append((i, seg, prev_ctx))

    results: List[Optional[dict]] = [None] * n
    t_start = time.perf_counter()

    if batch_size > 1:
        # Pre-filter bypassed/SFX/cached items so batches only hold real LLM items
        llm_queue = []
        done_count = 0
        for i, seg, prev_ctx in tasks:
            if not seg.strip() or NON_TRANSLATABLE_RE.match(seg.strip()) or match_sfx(seg) is not None:
                results[i] = translate_one_instrumented(
                    pool, i, seg, prev_ctx, lang, False, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                )
                done_count += 1
                continue
            if tm_cache is not None:
                cache_k = tm_key(lang, seg, model=model)
                if cache_k in tm_cache:
                    results[i] = translate_one_instrumented(
                        pool, i, seg, prev_ctx, lang, False, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                    )
                    done_count += 1
                    continue
            llm_queue.append((i, seg, prev_ctx))

        batches = [llm_queue[k:k + batch_size] for k in range(0, len(llm_queue), batch_size)]
        with ThreadPoolExecutor(max_workers=min(workers, max(1, len(batches)))) as ex:
            fut_map = {
                ex.submit(
                    translate_batch_instrumented,
                    pool, b, lang, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                ): b
                for b in batches
            }
            for fut in as_completed(fut_map):
                for res in fut.result():
                    results[res["id"]] = res
                    done_count += 1
                if psutil:
                    cur_ram = psutil.virtual_memory().used / (1024 * 1024)
                    peak_ram_mb = max(peak_ram_mb, cur_ram)
                elapsed_now = time.perf_counter() - t_start
                print(f"  [{lang.upper()}] Progress: {done_count}/{n} ({elapsed_now:.1f}s)", flush=True)
    else:
        with ThreadPoolExecutor(max_workers=min(workers, max(1, n))) as ex:
            fut_map = {
                ex.submit(
                    translate_one_instrumented,
                    pool, i, seg, prev_ctx, lang, use_context, max_ctx_chars, glossary, tm_cache, tm_lock, model=model
                ): i
                for i, seg, prev_ctx in tasks
            }
            done_count = 0
            for fut in as_completed(fut_map):
                res = fut.result()
                results[res["id"]] = res
                done_count += 1
                if psutil and done_count % 5 == 0:
                    cur_ram = psutil.virtual_memory().used / (1024 * 1024)
                    peak_ram_mb = max(peak_ram_mb, cur_ram)
                if done_count % 10 == 0 or done_count == n:
                    elapsed_now = time.perf_counter() - t_start
                    print(f"  [{lang.upper()}] Progress: {done_count}/{n} ({elapsed_now:.1f}s)", flush=True)

    # Post-pass: check overlap bleed m3a s-stoura li qbel w retry bla context b temp=0.0
    bleed_retries = 0
    if use_context and batch_size <= 1 and n > 1:
        for i in range(1, n):
            cur = results[i]
            if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                continue
            bleed_found = False
            for j in range(max(0, i - ctx_window), i):
                prev = results[j]
                if prev and has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"]):
                    bleed_found = True
                    break
            if bleed_found:
                bleed_retries += 1
                fixed = translate_one_instrumented(
                    pool, i, cur["src"], [], lang, False, max_ctx_chars, glossary, None, None
                )
                fixed["leak_retried"] = True
                results[i] = fixed
                if tm_cache is not None and fixed["ar"].strip() and not fixed["needs_review"]:
                    cache_k = tm_key(lang, fixed["src"], model=model)
                    if tm_lock:
                        with tm_lock:
                            tm_cache[cache_k] = fixed["ar"]
                    else:
                        tm_cache[cache_k] = fixed["ar"]

    wall_sec = time.perf_counter() - t_start

    llm_items = [r for r in results if not r["bypassed"] and not r["cache_hit"] and r["error"] is None]
    bypassed_count = sum(1 for r in results if r["bypassed"])
    cache_hits = sum(1 for r in results if r["cache_hit"])
    errors = [r for r in results if r["error"] is not None]
    leak_retries = sum(1 for r in results if r["leak_retried"])
    batch_fallbacks = sum(1 for r in results if r.get("batch_fallback"))
    needs_review_count = sum(1 for r in results if r.get("needs_review"))

    latencies = [r["latency_ms"] for r in llm_items]
    p_toks = [r["prompt_tokens"] for r in llm_items]
    c_toks = [r["completion_tokens"] for r in llm_items]
    cache_toks = [r["cache_tokens"] for r in llm_items]
    p_tps = [r["prompt_tps"] for r in llm_items if r["prompt_tps"] > 0]
    g_tps = [r["gen_tps"] for r in llm_items if r["gen_tps"] > 0]

    first_10_ctx = round(statistics.mean(p_toks[:10]), 1) if p_toks else 0.0
    last_10_ctx = round(statistics.mean(p_toks[-10:]), 1) if p_toks else 0.0
    max_p_tok = max(p_toks) if p_toks else 0
    ctx_usage_pct = round((max_p_tok / slot_ctx) * 100, 1) if (slot_ctx and max_p_tok) else None

    ar_ratios = [arabic_ratio(r["ar"]) for r in llm_items]
    low_arabic_items = [
        {"id": r["id"], "src": r["src"][:60], "ar": r["ar"][:60], "ar_ratio": round(arabic_ratio(r["ar"]), 2)}
        for r in llm_items if arabic_ratio(r["ar"]) < 0.50 and len(r["ar"]) > 4
    ]
    empty_count = sum(1 for r in llm_items if not r["ar"].strip())
    adj_dup_count = sum(
        1 for i in range(1, n)
        if results[i]["ar"] == results[i - 1]["ar"]
        and results[i]["src"] != results[i - 1]["src"]
        and not results[i]["bypassed"]
    )

    total_p_tok = sum(p_toks)
    total_c_tok = sum(c_toks)
    eff_gen_tps = round(total_c_tok / wall_sec, 2) if wall_sec > 0 else 0.0

    os.makedirs(out_dir, exist_ok=True)
    out_txt = os.path.join(out_dir, f"{Path(file_path).stem}_ar.txt")
    with open(out_txt, "w", encoding="utf-8") as f:
        for r in results:
            f.write(f"[{r['id']:03d}] SRC: {r['src']}\n")
            f.write(f"      AR : {r['ar']}\n\n")

    return {
        "file": file_path,
        "lang": lang,
        "segments_available": total_available,
        "segments_tested": n,
        "bypassed_non_translatable": bypassed_count,
        "duplicate_src_potential_cache": duplicate_src_count,
        "timing": {
            "wall_time_sec": round(wall_sec, 3),
            "sec_per_segment": round(wall_sec / max(1, n), 3),
            "latency_avg_ms": round(statistics.mean(latencies), 1) if latencies else 0.0,
            "latency_p50_ms": round(percentile(latencies, 50), 1),
            "latency_p95_ms": round(percentile(latencies, 95), 1),
            "prompt_tok_per_sec_avg": round(statistics.mean(p_tps), 1) if p_tps else 0.0,
            "gen_tok_per_sec_avg": round(statistics.mean(g_tps), 1) if g_tps else 0.0,
            "effective_parallel_gen_tps": eff_gen_tps,
        },
        "context": {
            "total_prompt_tokens": total_p_tok,
            "total_completion_tokens": total_c_tok,
            "total_kv_cached_tokens": sum(cache_toks),
            "prompt_tokens_min": min(p_toks) if p_toks else 0,
            "prompt_tokens_avg": round(statistics.mean(p_toks), 1) if p_toks else 0.0,
            "prompt_tokens_max": max_p_tok,
            "slot_ctx_limit": slot_ctx,
            "slot_ctx_peak_pct": ctx_usage_pct,
            "drift_first10_vs_last10": f"{first_10_ctx} -> {last_10_ctx} tok",
        },
        "quality_audit": {
            "avg_arabic_ratio": round(statistics.mean(ar_ratios), 3) if ar_ratios else 0.0,
            "low_arabic_count": len(low_arabic_items),
            "empty_outputs": empty_count,
            "leak_guard_retries": leak_retries,
            "bleed_postpass_retries": bleed_retries,
            "batch_fallbacks": batch_fallbacks,
            "needs_review_count": needs_review_count,
            "tm_cache_hits": cache_hits,
            "adjacent_duplicate_outputs": adj_dup_count,
            "http_errors": len(errors),
            "flagged_samples": low_arabic_items[:5],
        },
        "system": {
            "ram_before_mb": round(ram_before_mb, 1) if ram_before_mb else None,
            "ram_peak_mb": round(peak_ram_mb, 1) if peak_ram_mb else None,
        },
        "output_txt": out_txt,
        "samples": [
            {"id": r["id"], "src": r["src"], "ar": r["ar"], "ms": r["latency_ms"], "p_tok": r["prompt_tokens"]}
            for r in results[:3]
        ],
    }


def print_summary_table(reports: List[dict], server_info: dict, args):
    print("\n" + "=" * 95)
    print(f"BENCHMARK SUMMARY | Model: {server_info['model']} | Workers: {args.workers} | "
          f"Context: {'ON' if not args.no_context else 'OFF'} | SlotCtx: {server_info['slot_ctx']}")
    print("=" * 95)
    header = (
        f"{'File':<10} | {'Segs':>5} | {'Wall(s)':>7} | {'P95(ms)':>7} | "
        f"{'Eff t/s':>7} | {'Ctx Avg/Max':>11} | {'Drift(10->10)':>14} | {'AR%':>5} | {'Leak/Err':>8}"
    )
    print(header)
    print("-" * 95)
    for r in reports:
        t = r["timing"]
        c = r["context"]
        q = r["quality_audit"]
        ctx_str = f"{c['prompt_tokens_avg']:.0f}/{c['prompt_tokens_max']}"
        drift_str = c["drift_first10_vs_last10"].replace(" tok", "")
        leak_err = f"{q['leak_guard_retries']}/{q['http_errors']}"
        print(
            f"{os.path.basename(r['file']):<10} | {r['segments_tested']:>5} | "
            f"{t['wall_time_sec']:>7.2f} | {t['latency_p95_ms']:>7.0f} | "
            f"{t['effective_parallel_gen_tps']:>7.1f} | {ctx_str:>11} | "
            f"{drift_str:>14} | {q['avg_arabic_ratio']*100:>4.1f}% | {leak_err:>8}"
        )
    print("=" * 95)


def main():
    parser = argparse.ArgumentParser(description="Full Benchmark Suite for Local Webtoon Translation")
    parser.add_argument("--server", default=DEFAULT_SERVER, help="llama-server base URL")
    parser.add_argument("--workers", type=int, default=2, help="Parallel threads (match llama-server -np)")
    parser.add_argument("--max-segments", type=int, default=40, help="Max segments per file (0 = ALL)")
    parser.add_argument("--no-context", action="store_true", help="Disable sliding context window")
    parser.add_argument("--ctx-window", type=int, default=2, help="Previous bubbles in context")
    parser.add_argument("--max-ctx-chars", type=int, default=120, help="Max chars in context")
    parser.add_argument("--out-dir", default="benchmarks/bench_out_latest", help="Folder for Arabic output texts")
    parser.add_argument("--glossary", default=None, help="Optional JSON glossary file (src -> ar)")
    parser.add_argument("--tm-cache", default=None, help="Optional JSON TM cache file to read/write (e.g. data/cache/tm_cache.json)")
    parser.add_argument("--batch-size", type=int, default=1, help="Number of bubbles per LLM request (e.g. 5)")
    args = parser.parse_args()

    glossary = load_json_dict(args.glossary)
    if glossary:
        print(f"Loaded glossary: {len(glossary)} entries from {args.glossary}")

    tm_cache = load_json_dict(args.tm_cache) if args.tm_cache else None
    tm_lock = threading.Lock() if tm_cache is not None else None
    if tm_cache is not None:
        print(f"Loaded TM cache: {len(tm_cache)} entries from {args.tm_cache}")

    pool = ThreadLocalHTTPPool(args.server)
    server_info = fetch_server_info(pool)
    print(f"Connected to {args.server} -> {server_info}")

    test_files = [
        ("cn", "samples/cn.txt"),
        ("en", "samples/en.txt"),
        ("kr", "samples/KR.txt"),
    ]

    reports = []
    for lang, path in test_files:
        if not os.path.exists(path):
            print(f"[SKIP] {path} not found")
            continue
        print(f"\n>>> Benchmarking {path} (lang={lang}, workers={args.workers}, max_segments={args.max_segments})...")
        rep = benchmark_file(
            pool=pool,
            file_path=path,
            lang=lang,
            workers=args.workers,
            use_context=not args.no_context,
            ctx_window=args.ctx_window,
            max_ctx_chars=args.max_ctx_chars,
            max_segments=args.max_segments,
            slot_ctx=server_info["slot_ctx"],
            out_dir=args.out_dir,
            glossary=glossary,
            tm_cache=tm_cache,
            tm_lock=tm_lock,
            batch_size=args.batch_size,
            model=server_info.get("model", ""),
        )
        reports.append(rep)

    if args.tm_cache and tm_cache is not None:
        save_json_dict(args.tm_cache, tm_cache)
        print(f"Saved TM cache   -> {args.tm_cache} ({len(tm_cache)} entries)")

    print_summary_table(reports, server_info, args)

    full_report = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "server_info": server_info,
        "config": vars(args),
        "reports": reports,
    }
    os.makedirs("benchmarks/reports", exist_ok=True)
    report_name = Path(args.out_dir).name
    report_path = os.path.join("benchmarks", "reports", f"benchmark_report_{report_name}.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(full_report, f, ensure_ascii=False, indent=2)

    print(f"\nFull JSON report -> {report_path}")
    print(f"Arabic outputs   -> {args.out_dir}/")


if __name__ == "__main__":
    main()
