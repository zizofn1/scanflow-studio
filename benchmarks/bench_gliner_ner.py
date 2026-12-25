"""Standalone read-only benchmark comparing GLiNER ONNX (INT8) vs Qwen3-4B NER.

Tests:
  1. The Patron Of Villains Ep 34 (6 gold targets + Stage 0/2 integration + threshold sweep)
  2. Cumulative Ep 01 -> 02 -> 03 speed and entity count
  3. Multilingual KR & ZH smoke test using gliner_multi-v2.1
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import onnxruntime as ort
import psutil
from tokenizers import Tokenizer

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.glossary_extractor import (
    apply_quarantine,
    clean_bubbles_for_ner,
    normalize_dedupe_key,
)

MODELS_BASE = REPO_ROOT / "models" / "gliner_bench"
CORPUS_DIR = REPO_ROOT / "decrypted_patron_of_villains"
MULTILANG_CORPUS = REPO_ROOT / "benchmarks" / "reports" / "bench2_unseen_corpus.json"
OUT_JSON = REPO_ROOT / "benchmarks" / "reports" / "gliner_ner_bench.json"

TARGET_ENTITIES = [
    "Renee",
    "Lavard Greystone",
    "Godfather",
    "Lartania",
    "Oculus",
    "Eye of Insight",
]

# Prompt labels tailored for manhwa glossary extraction -> ScanFlow types
LABEL_TO_TYPE: Dict[str, str] = {
    "person": "character",
    "character": "character",
    "title": "title",
    "place": "place",
    "location": "place",
    "organization": "org",
    "guild": "org",
    "skill": "skill",
    "ability": "skill",
    "artifact": "item",
    "item": "item",
}

DEFAULT_LABELS = ["character", "title", "place", "organization", "skill", "item"]

WORD_SPLIT_RE = re.compile(r"\w+(?:[-_']\w+)*|\S")


def _infer_gender_from_term(term: str, typ: str) -> str:
    if typ != "character":
        return "N/A"
    tl = term.lower().strip()
    if re.match(r"^(?:lady|duchess|princess|queen|baroness|empress|saintess|miss|madam)\b", tl):
        return "F"
    if re.match(r"^(?:lord|count|duke|prince|king|baron|sir|emperor|archbishop|master|mister|mr\.?)\b", tl):
        return "M"
    return "N/A"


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


class OnnxGlinerEngine:
    def __init__(self, model_dir: Path, intra_op_threads: int = 6):
        self.model_dir = Path(model_dir)
        cfg_path = self.model_dir / "gliner_config.json"
        tok_path = self.model_dir / "tokenizer.json"
        onnx_path = self.model_dir / "onnx" / "model_int8.onnx"

        t0 = time.perf_counter()
        self.cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.max_width = int(self.cfg.get("max_width", 12))
        self.max_len = int(self.cfg.get("max_len", 384))
        self.ent_token = self.cfg.get("ent_token", "<<ENT>>")
        self.sep_token = self.cfg.get("sep_token", "<<SEP>>")

        raw_tok = Tokenizer.from_file(str(tok_path))
        self.tokenizer = raw_tok.compile() if hasattr(raw_tok, "compile") else raw_tok
        self.cls_id = self._tok_id("[CLS]", 1)
        self.sep_id = self._tok_id("[SEP]", 2)
        self.unk_id = self._tok_id("[UNK]", 3)
        self.ent_tok_id = self._tok_id(self.ent_token, int(self.cfg.get("class_token_index", 128002)))
        self.sep_tok_id = self._tok_id(self.sep_token, self.ent_tok_id + 1)

        so = ort.SessionOptions()
        so.intra_op_num_threads = intra_op_threads
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(str(onnx_path), sess_options=so, providers=["CPUExecutionProvider"])
        self.input_meta = {inp.name: (inp.shape, _ort_dtype_to_np(inp.type)) for inp in self.sess.get_inputs()}
        self.output_names = [o.name for o in self.sess.get_outputs()]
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

    def _build_chunk_inputs(
        self,
        words: List[str],
        labels: Sequence[str],
    ) -> Dict[str, np.ndarray]:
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
                input_ids.extend([])  # already added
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
        ort_inputs: Dict[str, np.ndarray] = {}
        for name, (_shape, np_dt) in self.input_meta.items():
            if name in raw:
                ort_inputs[name] = raw[name].astype(np_dt, copy=False)
        return ort_inputs

    def predict_lines(
        self,
        lines: Sequence[str],
        labels: Sequence[str] = DEFAULT_LABELS,
        *,
        max_chunk_words: int = 160,
        min_threshold: float = 0.25,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Run GLiNER across dialogue lines, returning all raw candidate spans >= min_threshold."""
        t0 = time.perf_counter()
        chunks: List[Tuple[str, List[str]]] = []
        buf_lines: List[str] = []
        buf_words: List[str] = []
        for ln in lines:
            ws = WORD_SPLIT_RE.findall(ln)
            if not ws:
                continue
            if buf_words and len(buf_words) + len(ws) > max_chunk_words:
                chunks.append((" ".join(buf_lines), buf_words))
                buf_lines = []
                buf_words = []
            buf_lines.append(ln)
            buf_words.extend(ws)
        if buf_words:
            chunks.append((" ".join(buf_lines), buf_words))

        all_spans: List[Dict[str, Any]] = []
        for _chunk_text, words in chunks:
            ort_in = self._build_chunk_inputs(words, labels)
            outputs = self.sess.run(None, ort_in)
            logits = outputs[0]  # expected [B, num_words, max_width, num_labels]
            probs = _sigmoid(logits[0].astype(np.float32, copy=False))
            num_words = len(words)

            # Find all (start, width, label_idx) above min_threshold
            hits = np.argwhere(probs >= min_threshold)
            chunk_cands: List[Dict[str, Any]] = []
            for start, width, lbl_idx in hits:
                s = int(start)
                w = int(width)
                e = s + w
                if e >= num_words:
                    continue
                score = float(probs[s, w, int(lbl_idx)])
                span_words = words[s : e + 1]
                # Reconstruct clean spacing around punctuation
                text = " ".join(span_words)
                text = re.sub(r"\s+([.,!?;:')\]])", r"\1", text)
                text = re.sub(r"([(\[])\s+", r"\1", text)
                text = re.sub(r"\s*'\s*", "'", text)
                raw_label = labels[int(lbl_idx)]
                chunk_cands.append({
                    "start": s,
                    "end": e,
                    "text": text.strip(),
                    "label": raw_label,
                    "type": LABEL_TO_TYPE.get(raw_label.lower(), "title"),
                    "score": round(score, 4),
                })

            all_spans.extend(chunk_cands)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return all_spans, {
            "chunks": len(chunks),
            "elapsed_ms": elapsed_ms,
            "raw_spans": len(all_spans),
        }

    @staticmethod
    def filter_and_format(
        raw_spans: List[Dict[str, Any]],
        threshold: float,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Deduplicate spans >= threshold into ScanFlow Stage-2 `new_entries` format."""
        best_by_key: Dict[str, Dict[str, Any]] = {}
        for sp in raw_spans:
            if sp["score"] < threshold:
                continue
            txt = sp["text"].strip(" .,:;\"'!?")
            if len(txt) < 2:
                continue
            k = normalize_dedupe_key(txt)
            if not k:
                continue
            prev = best_by_key.get(k)
            if prev is None or sp["score"] > prev["score"]:
                best_by_key[k] = {**sp, "text": txt}

        new_entries = []
        for sp in sorted(best_by_key.values(), key=lambda x: -x["score"]):
            typ = sp["type"]
            new_entries.append({
                "term": sp["text"],
                "type": typ,
                "gender": _infer_gender_from_term(sp["text"], typ),
                "aliases": [],
            })
        return {"new_entries": new_entries, "merges": []}


def load_episode(ep_num: int) -> List[Dict[str, Any]]:
    path = CORPUS_DIR / f"The_Patron_Of_Villains_Episode_{ep_num:02d}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def target_recall(official_entries: Dict[str, Dict[str, Any]]) -> Tuple[int, List[str], List[str]]:
    found = []
    missing = []
    keys = {normalize_dedupe_key(e["term"]) for e in official_entries.values()}
    aliases = {
        normalize_dedupe_key(a)
        for e in official_entries.values()
        for a in e.get("aliases", [])
    }
    all_k = keys | aliases
    for tgt in TARGET_ENTITIES:
        tk = normalize_dedupe_key(tgt)
        if tk in all_k or any(tk in k for k in all_k):
            found.append(tgt)
        else:
            missing.append(tgt)
    return len(found), found, missing


def bench_model(name: str, model_dir: Path) -> Dict[str, Any]:
    print(f"\n==================== {name} ====================")
    proc = psutil.Process(os.getpid())
    rss_before = proc.memory_info().rss / (1024 * 1024)
    eng = OnnxGlinerEngine(model_dir, intra_op_threads=6)
    rss_after = proc.memory_info().rss / (1024 * 1024)
    print(f"Load: {eng.load_ms:.1f} ms | RAM delta: {rss_after - rss_before:+.1f} MB (RSS={rss_after:.1f} MB)")
    print(f"Inputs: {list(eng.input_meta.keys())} | Outputs: {eng.output_names}")

    # Test 1: Ep 34
    ep34_bubbles = load_episode(34)
    ep34_lines, ep34_pre = clean_bubbles_for_ner(ep34_bubbles, lang="en")
    raw_spans, infer_meta = eng.predict_lines(ep34_lines, DEFAULT_LABELS, min_threshold=0.25)
    print(f"Ep 34 inference ({infer_meta['chunks']} chunks): {infer_meta['elapsed_ms']:.1f} ms | raw_spans>=0.25: {infer_meta['raw_spans']}")

    ep34_thresholds: Dict[str, Any] = {}
    for thr in (0.35, 0.45, 0.55):
        llm_res = eng.filter_and_format(raw_spans, thr)
        official: Dict[str, Dict[str, Any]] = {}
        candidates: Dict[str, Dict[str, Any]] = {}
        t_s2 = time.perf_counter()
        q_stats = apply_quarantine("Ep 34", ep34_lines, llm_res, official, candidates)
        s2_ms = round((time.perf_counter() - t_s2) * 1000.0, 1)
        rec_n, found, missing = target_recall(official)
        promoted_list = [e["term"] for e in official.values()]
        ep34_thresholds[str(thr)] = {
            "recall": f"{rec_n}/{len(TARGET_ENTITIES)}",
            "found": found,
            "missing": missing,
            "promoted_count": len(promoted_list),
            "promoted_terms": promoted_list,
            "quarantined_count": q_stats["quarantined"],
            "dropped_count": q_stats["dropped"],
            "stage2_ms": s2_ms,
        }
        print(
            f"  thr={thr:.2f}: recall={rec_n}/6 {missing if missing else 'PERFECT'} "
            f"| promoted={len(promoted_list)} | Q={q_stats['quarantined']} | drop={q_stats['dropped']} "
            f"| S2={s2_ms:.1f}ms"
        )
        print(f"    promoted: {promoted_list}")

    # Test 2: Cumulative Ep 01 -> 02 -> 03 at thr=0.45
    cum_official: Dict[str, Dict[str, Any]] = {}
    cum_candidates: Dict[str, Dict[str, Any]] = {}
    cum_eps = []
    t_cum_total = 0.0
    for ep in (1, 2, 3):
        b = load_episode(ep)
        lines, _pre = clean_bubbles_for_ner(b, lang="en")
        spans, meta = eng.predict_lines(lines, DEFAULT_LABELS, min_threshold=0.45)
        llm_res = eng.filter_and_format(spans, 0.45)
        qs = apply_quarantine(f"Ep {ep:02d}", lines, llm_res, cum_official, cum_candidates)
        t_cum_total += meta["elapsed_ms"]
        cum_eps.append({
            "ep": ep,
            "chunks": meta["chunks"],
            "elapsed_ms": meta["elapsed_ms"],
            "added": qs["added"],
            "quarantined": qs["quarantined"],
            "added_terms": qs["added_terms"],
        })
        print(f"  Ep {ep:02d}: {meta['elapsed_ms']:.1f} ms ({meta['chunks']} chks) | +{qs['added']} promoted, {qs['quarantined']} Q")
    print(f"  Cumulative 3-ep total: {t_cum_total:.1f} ms ({t_cum_total/1000:.2f}s) | total official={len(cum_official)}")

    result: Dict[str, Any] = {
        "model": name,
        "load_ms": eng.load_ms,
        "rss_before_mb": round(rss_before, 1),
        "rss_after_mb": round(rss_after, 1),
        "rss_delta_mb": round(rss_after - rss_before, 1),
        "ep34_infer": infer_meta,
        "ep34_thresholds": ep34_thresholds,
        "ep01_03_total_ms": round(t_cum_total, 1),
        "ep01_03_total_official": len(cum_official),
        "ep01_03": cum_eps,
    }

    # Test 3: Multilingual smoke test for multi model
    if "multi" in name and MULTILANG_CORPUS.exists():
        mc = json.loads(MULTILANG_CORPUS.read_text(encoding="utf-8"))
        ml_res: Dict[str, Any] = {}
        for lang_key in ("kr", "zh"):
            entries = mc.get(lang_key) or mc.get("langs", {}).get(lang_key) or []
            if not entries:
                continue
            texts = []
            for item in entries:
                if isinstance(item, str):
                    texts.append(item)
                elif isinstance(item, dict):
                    t = item.get("text") or item.get("src") or ""
                    if t:
                        texts.append(str(t))
            texts = texts[:60]
            if not texts:
                continue
            sp, m = eng.predict_lines(texts, DEFAULT_LABELS, min_threshold=0.45)
            fmt = eng.filter_and_format(sp, 0.45)
            ml_res[lang_key] = {
                "lines": len(texts),
                "elapsed_ms": m["elapsed_ms"],
                "extracted": [f"{e['term']} ({e['type']})" for e in fmt["new_entries"][:20]],
            }
            print(f"  Multilang [{lang_key.upper()}]: {len(texts)} lines in {m['elapsed_ms']:.1f} ms -> {ml_res[lang_key]['extracted'][:12]}")
        result["multilang"] = ml_res

    return result


def main() -> None:
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    results = []
    for name in ("gliner_medium-v2.1", "gliner_multi-v2.1"):
        mdir = MODELS_BASE / name
        if not (mdir / "onnx" / "model_int8.onnx").exists():
            print(f"[SKIP] Missing {mdir}")
            continue
        results.append(bench_model(name, mdir))

    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved report -> {OUT_JSON}")


if __name__ == "__main__":
    main()
