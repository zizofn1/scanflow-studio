"""Pure ONNX Runtime / OpenVINO CPU GLiNER v2.1 engine with wordfreq true-casing and Flat-NER NMS."""

from __future__ import annotations

import gc
import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from gliner_ner.labels import LABEL_TO_TYPE, MANHWA_LABELS
from gliner_ner.model_manager import get_model_dir

logger = logging.getLogger(__name__)

try:
    from wordfreq import get_frequency_dict as _wf_freq_dict
    from wordfreq import zipf_frequency as _wf_zipf
except Exception:
    _wf_zipf = None  # type: ignore[assignment]
    _wf_freq_dict = None  # type: ignore[assignment]

try:
    from opencc import OpenCC as _OpenCC

    _T2S = _OpenCC("t2s")
except Exception:
    _T2S = None  # type: ignore[assignment]

_CJK_FREQ_DICTS: Dict[str, Dict[str, float]] = {}

WORD_SPLIT_RE = re.compile(r"\w+(?:[-_']\w+)*|\S")
WORD_SPLIT_CJK_RE = re.compile(r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF]|[A-Za-z0-9]+(?:[-_'][A-Za-z0-9]+)*|\S")
_CJK_KANA_SPACE_RE = re.compile(
    r"(?<=[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF])\s+(?=[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF])"
)
_NER_BRACKET_RE = re.compile(r"[\[\]【】<>《》「」]")
_NER_SIGNAL_KW_RE = re.compile(
    r"\b(?:lord|lady|count|countess|duke|duchess|baron|baroness|prince|princess|"
    r"king|queen|emperor|empress|sir|house|family|order|union|guild|clan|sect|"
    r"academy|kingdom|empire|city|tower|labyrinth|archive|estate|manor|sin|eye|"
    r"magic|skill|technique|ability|spell|martial|sword|blade|wine|tea|master|"
    r"saint|saintess|archbishop|moon|sun|star|knight|shadow|blood|prime|great|"
    r"dark|crimson)\b",
    re.IGNORECASE,
)
_ALPHA_TOK_RE = re.compile(r"[A-Za-z][A-Za-z'-]*")
_I_PRON_FORMS = frozenset({"i", "i'm", "i've", "i'll", "i'd"})
TITLE_NEXT_RE = re.compile(
    r"\b(lord|lady|count|duke|duchess|prince|princess|king|queen|emperor|empress|"
    r"baron|baroness|sir|archbishop|master|saint|saintess|house|family|order|union|"
    r"kingdom|empire|city|labyrinth|archive|guild|clan|sect|tower)\s+(of\s+)?(the\s+)?([a-z][a-z'-]*)",
    re.IGNORECASE,
)

# Universal webtoon credit / colophon / scanlation watermark detector (zero series-specific strings)
_CREDIT_ROLE_RE = re.compile(
    r"\b(?:coloring|color\s*grading|lettering|letterer|typesetting|typesetter|typeset|"
    r"proofread(?:ing|er)?|cleaning|cleaner|redraw(?:ing|er)?|background|assistant|"
    r"original\s*story|original\s*work|original\s*novel|adaptation|line\s*art|script|"
    r"editor|producer|translation|translator|translated\s*by|quality\s*check|raw\s*provider|"
    r"staff|recruitment|recruiting|check\s*out|read\s*more|also\s*read|new\s*series|"
    r"recommended|next\s*chapter|qc|pr|tl|ts|rd|cl|sfx\s*redraw|sfx|pd|studio|media|copyright)\b",
    re.IGNORECASE,
)
_WATERMARK_URL_RE = re.compile(
    r"\b(?:https?://|www\.|[a-z0-9-]+\.(?:com|net|org|io|cc|gg|to|tv|xyz|me|co|top|info|site))\b",
    re.IGNORECASE,
)
_WATERMARK_BANNER_RE = re.compile(
    r"\b(?:scanlation|web\s*toon|read\s+(?:manga|webtoons?|manhwa|comics?)|"
    r"discord\.gg|patreon|ko-fi|join\s+our\s+discord|support\s+us|"
    r"author\s*:|artist\s*:|original\s+novel)\b",
    re.IGNORECASE,
)
_SCAN_TAG_RE = re.compile(r"\b(?:[a-z0-9]*scans?)\b", re.IGNORECASE)
_META_HEADER_RE = re.compile(
    r"^\s*(?:warning|announcement|episode\s+\d+|chapter\s+\d+|notice|disclaimer)\s*[!.:]*\s*$",
    re.IGNORECASE,
)


def detect_bubbles_lang(bubbles: Sequence[Any], fallback: str = "en") -> str:
    """Detect actual dominant script language from OCR bubble text (handles stale metadata)."""
    lat = kr = zh = ja = 0
    for b in list(bubbles)[:120]:
        if isinstance(b, dict):
            txt = str(b.get("text") or "")
        elif isinstance(b, str):
            txt = b
        else:
            continue
        if not txt:
            continue
        lat += len(re.findall(r"[A-Za-z]", txt))
        kr += len(re.findall(r"[\uAC00-\uD7AF]", txt))
        zh += len(re.findall(r"[\u4E00-\u9FFF]", txt))
        ja += len(re.findall(r"[\u3040-\u30FF]", txt))
    tot = lat + kr + zh + ja
    if tot < 6:
        return normalize_lang_code(fallback)
    if kr / tot >= 0.25:
        return "kr"
    if ja / tot >= 0.20:
        return "ja"
    if zh / tot >= 0.25:
        return "zh"
    if lat / tot >= 0.55:
        return "en"
    return normalize_lang_code(fallback)


def normalize_lang_code(lang: str) -> str:
    low = str(lang or "en").strip().lower()
    if low in ("kr", "ko", "kor", "korean"):
        return "kr"
    if low in ("zh", "cn", "zho", "chi", "chinese"):
        return "zh"
    if low in ("ja", "jp", "jpn", "japanese"):
        return "ja"
    return "en"


def is_gibberish_ocr_line(line: str, lang: str = "en") -> bool:
    """Detect corrupted background OCR lines (e.g. illegible handwritten props) via wordfreq OOV ratio."""
    if normalize_lang_code(lang) != "en" or _wf_zipf is None:
        return False
    alpha_words = re.findall(r"[A-Za-z]{3,}", str(line or ""))
    if len(alpha_words) < 8:
        return False
    oov_count = sum(1 for w in alpha_words if word_zipf(w, "en") == 0.0)
    oov_ratio = oov_count / len(alpha_words)
    if len(alpha_words) >= 12 and oov_ratio >= 0.55:
        return True
    if len(alpha_words) >= 8 and oov_ratio >= 0.70:
        return True
    return False


def should_run_ner_on_line(line: str, lang: str = "en") -> bool:
    """Lossless fast pre-filter: skip pure common-English conversational filler bubbles before GLiNER.

    Always keeps lines with brackets, fantasy/structural keywords, mid-sentence capitalized
    names, or any token with Zipf frequency < 5.1.
    """
    if normalize_lang_code(lang) != "en" or _wf_zipf is None:
        return True
    t = str(line or "").strip()
    if not t:
        return False
    if _NER_BRACKET_RE.search(t):
        return True
    if _NER_SIGNAL_KW_RE.search(t):
        return True

    alpha = [c for c in t if c.isalpha()]
    if not alpha:
        return False
    is_all_caps = (sum(1 for c in alpha if c.isupper()) / len(alpha)) > 0.80

    # Keep mixed-case lines containing any non-sentence-start capitalized word (e.g. common first names)
    if not is_all_caps:
        parts = t.split()
        sent_start = True
        for part in parts:
            m = re.match(r"^([^A-Za-z]*)([A-Za-z][A-Za-z'’-]*)(.*)$", part)
            if not m:
                if any(ch in ".!?" for ch in part):
                    sent_start = True
                continue
            _pre, word, post = m.groups()
            low = word.lower()
            if not sent_start and word[0].isupper() and len(word) >= 2 and low not in _I_PRON_FORMS:
                return True
            sent_start = bool(re.search(r"[.!?]", post))

    for tok in _ALPHA_TOK_RE.findall(t):
        if len(tok) >= 3 and word_zipf(tok, "en") < 5.1:
            return True
    return False


def strip_trailing_credits_block(lines: Sequence[str], *, lang: str = "en") -> List[str]:
    """Drop trailing webtoon credit/colophon blocks at the end of a chapter (last 8 lines)."""
    out = list(lines)
    n = len(out)
    if n == 0:
        return out
    tail_start = max(0, n - 12)
    cut_at = n
    for i in range(tail_start, n):
        if is_credit_or_meta_line(out[i]):
            cut_at = i
            break
    return [
        ln
        for ln in out[:cut_at]
        if not is_credit_or_meta_line(ln) and not is_gibberish_ocr_line(ln, lang=lang)
    ]


def _cjk_zipf(word: str, lang: str) -> float:
    """Zero-dep Zipf lookup for ZH (with opencc t2s) and KO via wordfreq.get_frequency_dict."""
    if _wf_freq_dict is None:
        return 0.0
    wf_lang = "ko" if lang in ("kr", "ko") else "zh"
    fdict = _CJK_FREQ_DICTS.get(wf_lang)
    if fdict is None:
        try:
            fdict = _wf_freq_dict(wf_lang)
        except Exception:
            fdict = {}
        _CJK_FREQ_DICTS[wf_lang] = fdict
    q = str(word or "").strip()
    if wf_lang == "zh" and _T2S is not None:
        try:
            q = _T2S.convert(q)
        except Exception:
            pass
    freq = float(fdict.get(q, 0.0))
    if freq <= 0.0:
        return 0.0
    import math

    return float(math.log10(freq * 1e9))


def word_zipf(word: str, lang: str = "en") -> float:
    """Return Zipf log10 frequency of a word in EN, ZH (t2s), or KO (0.0 for OOV / fictional names)."""
    l_code = normalize_lang_code(lang)
    if l_code in ("zh", "kr"):
        return _cjk_zipf(word, l_code)
    w = re.sub(r"[^A-Za-z'-]", "", str(word or "")).lower().strip("-'")
    if not w:
        return 0.0
    if _wf_zipf is not None:
        try:
            return float(_wf_zipf(w, l_code))
        except Exception:
            return 0.0
    return 0.0


def is_credit_or_meta_line(line: str) -> bool:
    """Detect standard webtoon production credits, colophons, and scanlation watermarks."""
    t = str(line or "").strip()
    if not t:
        return True
    if _WATERMARK_URL_RE.search(t) or _WATERMARK_BANNER_RE.search(t):
        return True
    if _META_HEADER_RE.match(t):
        return True
    if len(t.split()) <= 5 and _SCAN_TAG_RE.search(t):
        return True
    role_hits = len(_CREDIT_ROLE_RE.findall(t))
    if role_hits >= 2:
        return True
    if role_hits >= 1 and ("|" in t or "·" in t or "•" in t):
        return True
    if re.match(r"^(?:coloring|color\s*grading|lettering|typesetting|background|pd)\b", t, re.I):
        return True
    return False


# Minimal fallback lowercase set if wordfreq is unavailable
_FALLBACK_COMMON_EN = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "can", "could", "did", "do",
    "does", "for", "from", "get", "go", "had", "has", "have", "he", "her", "here", "him", "his",
    "how", "i", "if", "in", "into", "is", "it", "its", "just", "know", "like", "lord", "lady",
    "make", "me", "more", "my", "no", "not", "now", "of", "on", "one", "only", "or", "other",
    "our", "out", "over", "see", "she", "so", "some", "that", "the", "their", "them", "then",
    "there", "these", "they", "this", "to", "too", "up", "us", "very", "was", "we", "well",
    "were", "what", "when", "where", "which", "who", "will", "with", "would", "you", "your",
})

_STRUCT_TITLE_PREFIXES = frozenset({
    "lord", "lady", "count", "duke", "duchess", "prince", "princess", "sir",
    "house", "baron", "baroness", "saint", "saintess", "archbishop",
})


def restore_webtoon_casing(line: str, *, oov_zipf_threshold: float = 2.8) -> str:
    """Restore natural capitalization on ALL-CAPS webtoon dialogue using wordfreq.

    Common English words (`zipf >= 2.8`) stay lowercase (unless sentence-start or `I`);
    rare / fictional words (`zipf < 2.8`) keep Capitalized form so DeBERTa-v3 spots
    proper-noun boundaries reliably without falsely capitalizing ordinary English words.
    """
    t = re.sub(r"\s+", " ", str(line or "")).strip()
    if not t:
        return t

    alpha = [c for c in t if c.isalpha()]
    if not alpha:
        return t
    upper_ratio = sum(1 for c in alpha if c.isupper()) / len(alpha)
    if upper_ratio <= 0.80:
        return t

    def _convert_token(tok: str, is_sent_start: bool) -> str:
        low = tok.lower()
        core = re.sub(r"['’]s$", "", low)
        if core == "i" or low in ("i'm", "i've", "i'll", "i'd"):
            return "I" + tok[1:]
        if is_sent_start:
            return low.capitalize()
        if len(core) <= 2:
            return low
        if _wf_zipf is not None:
            zf = word_zipf(core, "en")
            # Keep common English words lowercase; capitalize rare/fictional proper nouns
            return low if zf >= oov_zipf_threshold else low.capitalize()
        return low if core in _FALLBACK_COMMON_EN else low.capitalize()

    parts = re.split(r"(\s+)", t)
    out: List[str] = []
    sent_start = True
    for part in parts:
        if not part or part.isspace():
            out.append(part)
            continue
        m = re.match(r"^([^A-Za-z]*)([A-Za-z][A-Za-z'’-]*)(.*)$", part)
        if not m:
            out.append(part)
            if any(ch in ".!?" for ch in part):
                sent_start = True
            continue
        pre, word, post = m.groups()
        out.append(pre + _convert_token(word, sent_start) + post)
        sent_start = bool(re.search(r"[.!?]", post))

    restored = "".join(out)

    def _cap_after_title(match: re.Match[str]) -> str:
        kw, of_part, the_part, nxt = match.groups()
        kw_low = kw.lower()
        nxt_low = nxt.lower()
        if kw_low in _STRUCT_TITLE_PREFIXES:
            return f"{kw.capitalize()} {of_part or ''}{the_part or ''}{nxt.capitalize()}"
        if _wf_zipf is not None and word_zipf(nxt_low, "en") >= 3.2:
            return match.group(0)
        return f"{kw.capitalize()} {of_part or ''}{the_part or ''}{nxt.capitalize()}"

    return TITLE_NEXT_RE.sub(_cap_after_title, restored)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -50.0, 50.0)))


def _ort_dtype_to_np(ort_type: str) -> Any:
    t = ort_type.lower()
    if "bool" in t:
        return np.bool_
    if "int32" in t:
        return np.int32
    if "float16" in t:
        return np.float16
    if "float" in t:
        return np.float32
    return np.int64


def _flat_ner_nms(spans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Greedy non-overlapping span selection ordered by confidence descending."""
    if len(spans) <= 1:
        return spans
    ordered = sorted(spans, key=lambda s: (-float(s["score"]), -(s["end"] - s["start"])))
    kept: List[Dict[str, Any]] = []
    for cand in ordered:
        cs, ce = int(cand["start"]), int(cand["end"])
        if any(not (ce < int(k["start"]) or cs > int(k["end"])) for k in kept):
            continue
        kept.append(cand)
    return kept


def _join_span_words(span_words: Sequence[str]) -> str:
    text = " ".join(span_words)
    text = re.sub(r"\s+([.,!?;:')\]])", r"\1", text)
    text = re.sub(r"([(\[])\s+", r"\1", text)
    text = re.sub(r"\s*['’]\s*", "'", text)
    text = re.sub(r"\s*-\s*", "-", text)
    text = _CJK_KANA_SPACE_RE.sub("", text)
    return text.strip()


@dataclass
class GlinerConfig:
    model_key: str = "gliner_large-v2.1"
    model_dir: Optional[Path] = None
    backend: str = "ort"          # "ort" | "openvino"
    ov_cache_dir: Optional[Path] = Path("models") / "gliner" / "ov_cache"
    num_threads: int = 8
    max_chunk_words: int = 160
    base_threshold: float = 0.35  # Retain low-threshold candidates for adaptive wordfreq gating
    threshold: float = 0.50       # Default threshold for common multi-word spans
    flat_ner: bool = True
    labels: Tuple[str, ...] = tuple(MANHWA_LABELS)
    restore_casing: bool = True
    prefilter_lines: bool = False


class GlinerOnnxEngine:
    """Zero-PyTorch GLiNER v2.1 inference engine supporting ONNX Runtime and OpenVINO CPU."""

    def __init__(self, config: Optional[GlinerConfig] = None):
        self.cfg = config or GlinerConfig()
        self.model_dir = Path(self.cfg.model_dir) if self.cfg.model_dir else get_model_dir(self.cfg.model_key)
        cfg_path = self.model_dir / "gliner_config.json"
        tok_path = self.model_dir / "tokenizer.json"
        onnx_path = self.model_dir / "onnx" / "model_fp16.onnx"
        if not onnx_path.exists():
            alt = self.model_dir / "onnx" / "model.onnx"
            if alt.exists():
                onnx_path = alt
            else:
                raise FileNotFoundError(f"GLiNER ONNX model not found under {self.model_dir / 'onnx'}")

        t0 = time.perf_counter()
        self.model_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.max_width = int(self.model_cfg.get("max_width", 12))
        self.max_len = int(self.model_cfg.get("max_len", 384))
        self.ent_token = str(self.model_cfg.get("ent_token", "<<ENT>>"))
        self.sep_token = str(self.model_cfg.get("sep_token", "<<SEP>>"))

        from tokenizers import Tokenizer

        raw_tok = Tokenizer.from_file(str(tok_path))
        self.tokenizer = raw_tok.compile() if hasattr(raw_tok, "compile") else raw_tok
        self.cls_id = self._tok_id("[CLS]", 1)
        self.sep_id = self._tok_id("[SEP]", 2)
        self.unk_id = self._tok_id("[UNK]", 3)
        self.ent_tok_id = self._tok_id(self.ent_token, int(self.model_cfg.get("class_token_index", 128002)))
        self.sep_tok_id = self._tok_id(self.sep_token, self.ent_tok_id + 1)

        self.backend = self.cfg.backend.lower().strip()
        self._sess: Any = None
        self._ov_compiled: Any = None
        self._input_meta: Dict[str, Tuple[Any, Any]] = {}

        if self.backend == "openvino":
            import openvino as ov

            core = ov.Core()
            if self.cfg.ov_cache_dir:
                cache_path = Path(self.cfg.ov_cache_dir)
                cache_path.mkdir(parents=True, exist_ok=True)
                core.set_property({"CACHE_DIR": str(cache_path)})
            self._ov_compiled = core.compile_model(
                str(onnx_path),
                "CPU",
                {
                    "INFERENCE_NUM_THREADS": int(self.cfg.num_threads),
                    "PERFORMANCE_HINT": "LATENCY",
                },
            )
            for inp in self._ov_compiled.inputs:
                name = inp.get_any_name()
                self._input_meta[name] = (inp.partial_shape, _ort_dtype_to_np(str(inp.element_type)))
        else:
            import onnxruntime as ort

            so = ort.SessionOptions()
            so.intra_op_num_threads = int(self.cfg.num_threads)
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
            self._sess = ort.InferenceSession(
                str(onnx_path),
                sess_options=so,
                providers=["CPUExecutionProvider"],
            )
            for inp in self._sess.get_inputs():
                self._input_meta[inp.name] = (inp.shape, _ort_dtype_to_np(inp.type))

        self.load_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    def _tok_id(self, tok: str, fallback: int) -> int:
        if hasattr(self.tokenizer, "token_to_id"):
            tid = self.tokenizer.token_to_id(tok)
            if tid is not None:
                return int(tid)
        vocab = self.tokenizer.get_vocab() if hasattr(self.tokenizer, "get_vocab") else {}
        if tok in vocab:
            return int(vocab[tok])
        enc = self.tokenizer.encode(tok, add_special_tokens=False)
        if enc.ids and len(enc.ids) == 1:
            return int(enc.ids[0])
        return fallback

    def _encode_word(self, word: str) -> List[int]:
        enc = self.tokenizer.encode(word, add_special_tokens=False)
        return enc.ids if enc.ids else [self.unk_id]

    def _build_chunk_inputs(self, words: List[str], labels: Sequence[str]) -> Dict[str, np.ndarray]:
        input_ids: List[int] = [self.cls_id]
        words_mask: List[int] = [0]

        for label in labels:
            input_ids.append(self.ent_tok_id)
            words_mask.append(0)
            l_ids = self._encode_word(label)
            input_ids.extend(l_ids)
            words_mask.extend([0] * len(l_ids))

        input_ids.append(self.sep_tok_id)
        words_mask.append(0)

        for w_idx, w in enumerate(words, start=1):
            w_ids = self._encode_word(w)
            input_ids.extend(w_ids)
            words_mask.append(w_idx)
            if len(w_ids) > 1:
                words_mask.extend([0] * (len(w_ids) - 1))

        input_ids.append(self.sep_id)
        words_mask.append(0)

        seq_len = len(input_ids)
        num_words = len(words)
        span_idx_list: List[List[int]] = []
        span_mask_list: List[bool] = []
        for i in range(num_words):
            for width in range(self.max_width):
                end = i + width
                span_idx_list.append([i, min(end, num_words - 1)])
                span_mask_list.append(end < num_words)

        raw = {
            "input_ids": np.asarray([input_ids], dtype=np.int64),
            "attention_mask": np.ones((1, seq_len), dtype=np.int64),
            "words_mask": np.asarray([words_mask], dtype=np.int64),
            "text_lengths": np.asarray([[num_words]], dtype=np.int64),
            "span_idx": np.asarray([span_idx_list], dtype=np.int64),
            "span_mask": np.asarray([span_mask_list], dtype=np.bool_),
        }
        return {
            name: raw[name].astype(np_dt, copy=False)
            for name, (_shape, np_dt) in self._input_meta.items()
            if name in raw
        }

    def _run_forward(self, inputs: Dict[str, np.ndarray]) -> np.ndarray:
        if self._ov_compiled is not None:
            res = self._ov_compiled(inputs)
            return np.asarray(res[self._ov_compiled.output(0)])
        return np.asarray(self._sess.run(None, inputs)[0])

    def predict_lines(
        self,
        lines: Sequence[str],
        *,
        lang: str = "en",
        labels: Optional[Sequence[str]] = None,
        min_threshold: Optional[float] = None,
        flat_ner: Optional[bool] = None,
        restore_casing: Optional[bool] = None,
        prefilter: Optional[bool] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        lang_code = normalize_lang_code(lang)
        eff_labels = list(labels or self.cfg.labels)
        eff_thr = float(self.cfg.base_threshold if min_threshold is None else min_threshold)
        eff_flat = bool(self.cfg.flat_ner if flat_ner is None else flat_ner)
        eff_case = bool(self.cfg.restore_casing if restore_casing is None else restore_casing) and (lang_code == "en")
        eff_prefilter = bool(self.cfg.prefilter_lines if prefilter is None else prefilter)

        t0 = time.perf_counter()
        prepared_lines = [restore_webtoon_casing(ln) if eff_case else str(ln) for ln in lines]
        lines_total = len(prepared_lines)
        if eff_prefilter and lang_code == "en":
            ner_lines = [ln for ln in prepared_lines if should_run_ner_on_line(ln, lang=lang_code)]
        else:
            ner_lines = prepared_lines
        lines_sent = len(ner_lines)

        splitter = WORD_SPLIT_CJK_RE if lang_code in ("zh", "ja") else WORD_SPLIT_RE
        _term_punct = {".", "!", "?", "。", "！", "？"}
        chunks: List[Tuple[List[str], List[int]]] = []
        buf_words: List[str] = []
        buf_line_ids: List[int] = []
        for line_idx, ln in enumerate(ner_lines):
            ws = splitter.findall(ln)
            if not ws:
                continue
            extra = 1 if (buf_words and buf_words[-1][-1:] not in _term_punct) else 0
            if buf_words and len(buf_words) + extra + len(ws) > self.cfg.max_chunk_words:
                chunks.append((buf_words, buf_line_ids))
                buf_words = []
                buf_line_ids = []
            elif extra:
                buf_words.append(".")
                buf_line_ids.append(-1)
            buf_words.extend(ws)
            buf_line_ids.extend([line_idx] * len(ws))
        if buf_words:
            chunks.append((buf_words, buf_line_ids))

        all_spans: List[Dict[str, Any]] = []
        for words, line_ids in chunks:
            inputs = self._build_chunk_inputs(words, eff_labels)
            logits = self._run_forward(inputs)
            probs = _sigmoid(logits[0].astype(np.float32, copy=False))
            num_words = len(words)

            hits = np.argwhere(probs >= eff_thr)
            chunk_spans: List[Dict[str, Any]] = []
            for start, width, lbl_idx in hits:
                s = int(start)
                w = int(width)
                e = s + w
                if e >= num_words:
                    continue
                span_lids = line_ids[s : e + 1]
                if any(lid < 0 for lid in span_lids) or len(set(span_lids)) > 1:
                    continue
                score = float(probs[s, w, int(lbl_idx)])
                raw_label = eff_labels[int(lbl_idx)]
                text = _join_span_words(words[s : e + 1])
                if not text:
                    continue
                chunk_spans.append({
                    "start": s,
                    "end": e,
                    "text": text,
                    "label": raw_label,
                    "type": LABEL_TO_TYPE.get(raw_label.lower(), "title"),
                    "score": round(score, 4),
                    "prev_tok": words[s - 1] if (s > 0 and line_ids[s - 1] == line_ids[s]) else "",
                })

            if eff_flat:
                chunk_spans = _flat_ner_nms(chunk_spans)
            all_spans.extend(chunk_spans)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return all_spans, {
            "chunks": len(chunks),
            "elapsed_ms": elapsed_ms,
            "raw_spans": len(all_spans),
            "backend": self.backend,
            "lines_total": lines_total,
            "lines_sent": lines_sent,
        }

    def unload(self) -> None:
        self._sess = None
        self._ov_compiled = None
        gc.collect()
