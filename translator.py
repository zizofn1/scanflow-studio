import hashlib
import http.client
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

# Fix Unicode printing on Windows CMD/PowerShell
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_SERVER = "http://127.0.0.1:8080"
DEFAULT_TM_CACHE_PATH = os.path.join("data", "cache", "tm_cache.json")
LEGACY_TM_CACHE_PATH = "tm_cache.json"
_TM_CACHE_LOCK = threading.Lock()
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


def translate_one_instrumented(
    pool: ThreadLocalHTTPPool,
    idx: int,
    src_text: str,
    prev_ctx: List[str],
    lang: str,
    use_context: bool,
    max_ctx_chars: int,
    glossary: Optional[Dict[str, str]] = None,
    tm_cache: Optional[Dict[str, Any]] = None,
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
                cached_ar = tm_entry_ar(tm_cache.get(cache_k))
        else:
            cached_ar = tm_entry_ar(tm_cache.get(cache_k))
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
