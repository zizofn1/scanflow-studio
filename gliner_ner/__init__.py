"""ScanFlow Studio — Self-contained GLiNER FP16 ONNX NER package for fast glossary extraction."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.glossary_extractor import apply_quarantine, clean_bubbles_for_ner
from gliner_ner.engine import (
    GlinerConfig,
    GlinerOnnxEngine,
    detect_bubbles_lang,
    is_credit_or_meta_line,
    is_gibberish_ocr_line,
    normalize_lang_code,
    restore_webtoon_casing,
    should_run_ner_on_line,
    strip_trailing_credits_block,
    word_zipf,
)
from gliner_ner.labels import LABEL_TO_TYPE, MANHWA_LABELS, MODEL_REGISTRY
from gliner_ner.model_manager import ensure_model_downloaded, get_model_dir, is_model_installed, list_installed_models
from gliner_ner.postprocess import (
    consolidate_and_format,
    consolidate_official_entries,
    extract_structural_boosters,
    infer_character_genders_cumulative,
    is_clean_candidate,
    is_ocr_gibberish,
    normalize_candidate_term,
    passes_confidence_gate,
    promote_high_confidence_oov,
)


def resolve_model_for_lang(
    configured_model_key: str,
    lang: str,
    base_dir: Optional[Path] = None,
) -> str:
    """Route EN -> configured model (or best installed EN model), KR/ZH/JA -> gliner_multi-v2.1."""
    lang_code = normalize_lang_code(lang)
    if lang_code != "en":
        if is_model_installed("gliner_multi-v2.1", base_dir=base_dir):
            return "gliner_multi-v2.1"
        return configured_model_key
    if is_model_installed(configured_model_key, base_dir=base_dir):
        return configured_model_key
    for cand in ("gliner_large-v2.1", "gliner_medium-v2.1", "gliner_multi-v2.1"):
        if is_model_installed(cand, base_dir=base_dir):
            return cand
    return configured_model_key


class GlinerGlossaryExtractor:
    """High-speed, zero-swap glossary extractor combining GLiNER FP16 + 7 general NLP algorithms."""

    def __init__(self, config: Optional[GlinerConfig] = None):
        self.cfg = config or GlinerConfig()
        self.engine = GlinerOnnxEngine(self.cfg)

    def extract_chapter(
        self,
        ep_label: Any,
        raw_bubbles: List[Dict[str, Any]],
        official_entries: Dict[str, Dict[str, Any]],
        candidates: Dict[str, Dict[str, Any]],
        *,
        lang: str = "en",
        series_name: str = "",
        enable_boosters: bool = True,
        oov_promote_score: float = 0.70,
        score_accumulator: Optional[Dict[str, float]] = None,
        bw_accumulator: Optional[Dict[str, int]] = None,
        line_accumulator: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        lang_code = detect_bubbles_lang(raw_bubbles, fallback=lang)
        lines, pre_stats = clean_bubbles_for_ner(raw_bubbles, lang=lang_code, series_name=series_name)
        lines = strip_trailing_credits_block(lines, lang=lang_code)
        if not lines:
            return {"chapter": ep_label, **pre_stats, "elapsed_ms": 0.0, "added": 0, "quarantined": 0}

        if lang_code == "en" and self.cfg.restore_casing:
            restored_lines = [restore_webtoon_casing(ln) for ln in lines]
        else:
            restored_lines = list(lines)
        if line_accumulator is not None:
            line_accumulator.extend(restored_lines)

        raw_spans, infer_meta = self.engine.predict_lines(
            restored_lines,
            lang=lang_code,
            min_threshold=self.cfg.base_threshold,
            restore_casing=False,
        )
        formatted = consolidate_and_format(
            raw_spans,
            restored_lines,
            lang=lang_code,
            threshold=self.cfg.threshold,
            enable_boosters=enable_boosters,
        )
        ep_score_map = formatted.pop("_score_map", {})
        ep_bw_map = formatted.pop("_bw_map", {})
        if score_accumulator is not None:
            for k, v in ep_score_map.items():
                score_accumulator[k] = max(score_accumulator.get(k, 0.0), float(v))
            active_scores = score_accumulator
        else:
            active_scores = ep_score_map
        if bw_accumulator is not None:
            for k, v in ep_bw_map.items():
                bw_accumulator[k] = max(bw_accumulator.get(k, 0), int(v))
            active_bw = bw_accumulator
        else:
            active_bw = ep_bw_map

        q_stats = apply_quarantine(ep_label, lines, formatted, official_entries, candidates)
        oov_prom = promote_high_confidence_oov(
            official_entries,
            candidates,
            active_scores,
            bubble_width_map=active_bw,
            oov_promote_score=oov_promote_score,
            lang=lang_code,
        )
        return {
            "chapter": ep_label,
            **pre_stats,
            "chunks": infer_meta["chunks"],
            "lines_total": infer_meta.get("lines_total", len(restored_lines)),
            "lines_sent": infer_meta.get("lines_sent", len(restored_lines)),
            "elapsed_ms": infer_meta["elapsed_ms"],
            "raw_spans": infer_meta["raw_spans"],
            "oov_promoted": oov_prom,
            **q_stats,
        }

    def extract_chapters(
        self,
        chapter_batches: Sequence[Tuple[str, List[Dict[str, Any]]]],
        *,
        lang: str = "en",
        enable_boosters: bool = True,
        infer_gender: bool = True,
        consolidate: bool = True,
        oov_promote_score: float = 0.70,
    ) -> Dict[str, Any]:
        all_b = [b for _lbl, bs in chapter_batches for b in bs[:30]]
        lang_code = detect_bubbles_lang(all_b, fallback=lang) if all_b else normalize_lang_code(lang)
        official: Dict[str, Dict[str, Any]] = {}
        candidates: Dict[str, Dict[str, Any]] = {}
        score_acc: Dict[str, float] = {}
        bw_acc: Dict[str, int] = {}
        all_lines: List[str] = []
        per_ch: List[Dict[str, Any]] = []
        total_ms = 0.0

        for label, bubbles in chapter_batches:
            st = self.extract_chapter(
                label,
                bubbles,
                official,
                candidates,
                lang=lang_code,
                enable_boosters=enable_boosters,
                oov_promote_score=oov_promote_score,
                score_accumulator=score_acc,
                bw_accumulator=bw_acc,
                line_accumulator=all_lines,
            )
            total_ms += float(st.get("elapsed_ms", 0.0))
            per_ch.append(st)

        if consolidate:
            consolidate_official_entries(official, lang=lang_code, bubble_width_map=bw_acc)
        if infer_gender:
            infer_character_genders_cumulative(official, all_lines, lang=lang_code)

        return {
            "entries": list(official.values()),
            "official_map": official,
            "quarantined_count": len(candidates),
            "total_elapsed_s": round(total_ms / 1000.0, 2),
            "chapters": per_ch,
        }

    def unload(self) -> None:
        self.engine.unload()


__all__ = [
    "GlinerConfig",
    "GlinerGlossaryExtractor",
    "GlinerOnnxEngine",
    "LABEL_TO_TYPE",
    "MANHWA_LABELS",
    "MODEL_REGISTRY",
    "consolidate_and_format",
    "consolidate_official_entries",
    "detect_bubbles_lang",
    "ensure_model_downloaded",
    "extract_structural_boosters",
    "get_model_dir",
    "infer_character_genders_cumulative",
    "is_clean_candidate",
    "is_credit_or_meta_line",
    "is_gibberish_ocr_line",
    "is_model_installed",
    "is_ocr_gibberish",
    "list_installed_models",
    "normalize_candidate_term",
    "normalize_lang_code",
    "passes_confidence_gate",
    "promote_high_confidence_oov",
    "resolve_model_for_lang",
    "restore_webtoon_casing",
    "should_run_ner_on_line",
    "word_zipf",
]
