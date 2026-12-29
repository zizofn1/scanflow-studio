"""Tests for Batch 4 (v1.34.5) glossary & GLiNER NER hardening."""

from unittest.mock import MagicMock, patch

import numpy as np

from core import glossary_extractor as ge
from gliner_ner import engine as gliner_engine
from gliner_ner import postprocess as pp


def test_predict_lines_rejects_cross_bubble_spans():
    """Spans crossing a synthetic line break or spanning two distinct line IDs must be rejected."""
    eng = object.__new__(gliner_engine.GlinerOnnxEngine)
    eng.cfg = MagicMock(
        labels=["character"],
        base_threshold=0.5,
        flat_ner=False,
        restore_casing=False,
        prefilter_lines=False,
        max_chunk_words=100,
    )
    eng.max_width = 4
    eng.backend = "mock"
    eng._build_chunk_inputs = lambda words, labels: {"words": words}

    # Lines: ["Yoon", "Hyeyoon"] + ["."] (line_id=-1) + ["Han", "Heejin"]
    # Indices: 0="Yoon", 1="Hyeyoon", 2=".", 3="Han", 4="Heejin"
    def fake_forward(inputs):
        n = len(inputs["words"])
        logits = np.full((1, n, eng.max_width, 1), -10.0, dtype=np.float32)
        # Intra-line span [0..1] "Yoon Hyeyoon" -> keep
        logits[0, 0, 1, 0] = 5.0
        # Cross-line span [1..3] "Hyeyoon . Han" -> reject
        logits[0, 1, 2, 0] = 5.0
        # Intra-line span [3..4] "Han Heejin" -> keep
        logits[0, 3, 1, 0] = 5.0
        return logits

    eng._run_forward = fake_forward
    spans, _meta = eng.predict_lines(["Yoon Hyeyoon", "Han Heejin"], lang="en")
    texts = [s["text"] for s in spans]
    assert "Yoon Hyeyoon" in texts
    assert "Han Heejin" in texts
    assert len(texts) == 2


def test_clean_term_capitalization_and_acronyms():
    assert ge.clean_term("mr. Oh") == "Mr. Oh"
    assert ge.clean_term("mr. oh") == "Mr. Oh"
    assert ge.clean_term("ceo park") == "CEO Park"
    assert ge.clean_term("CEO") == "CEO"


def test_try_template_arabic_translation_modern_titles():
    wave = {"Jang": "جانغ", "Oh": "أوه"}
    ar1, _ = ge._try_template_arabic_translation("President Jang", "M", wave, "http://127.0.0.1:8080", None)
    ar2, _ = ge._try_template_arabic_translation("Mr. Oh", "M", wave, "http://127.0.0.1:8080", None)
    assert ar1 == "الرئيس جانغ"
    assert ar2 == "السيد أوه"


def test_is_valid_arabic_term_hardened():
    assert ge._is_valid_arabic_term("كايدن", "Kayden") is True
    assert ge._is_valid_arabic_term("术语参考：كايدن", "Kayden") is False
    assert ge._is_valid_arabic_term("آاااااااه", "Ah") is False
    assert ge._is_valid_arabic_term("نص طويل جدا جدا " * 8, "Kayden") is False


def test_translate_promoted_terms_checks_start_llm_return():
    entries = {"kayden": {"term": "Kayden", "type": "character", "gender": "M", "aliases": []}}
    with (
        patch("core.settings.resolve_model_path", return_value="models/Hy-MT3-7B.gguf"),
        patch("core.llama_manager.probe_llama_sync", return_value={"online": True, "detected_profile": "turbo", "total_slots": 2}),
        patch("core.llama_manager.stop_llm"),
        patch("core.llama_manager.start_llm", return_value={"ok": False, "error": "boom"}) as m_start,
        patch.object(ge, "_post_hymt_chat", return_value="كايدن"),
    ):
        res = ge.translate_promoted_terms(entries, ensure_running=True, prefer_quality_7b=True, max_workers=1)

    assert res["swapped_to_7b"] is False
    assert res["model_profile"] == "turbo"
    assert m_start.call_count == 2  # initial failed 7B attempt + fallback restore


def test_audit_glossary_entries():
    entries = {
        "Kayden": {"ar": "كايدن", "type": "character"},
        "EmptyTerm": {"ar": "", "type": "title"},
        "LeakTerm": {"ar": "مرحبا 안녕", "type": "title"},
        "sword": {"ar": "سيف", "type": "item"},
        "The Kayden": {"ar": "كايدن", "type": "character"},
    }
    report = ge.audit_glossary_entries(entries)
    codes = {(i["key"], i["code"]) for i in report["issues"]}
    assert report["total"] == 5
    assert ("EmptyTerm", "empty_ar") in codes
    assert ("LeakTerm", "foreign_leak") in codes
    assert ("sword", "junk_term") in codes
    assert ("The Kayden", "duplicate_key") in codes


def test_normalize_candidate_term_strips_en_and_kr_honorifics():
    assert pp.normalize_candidate_term("Jiwoo hyung", lang="en") == "Jiwoo"
    assert pp.normalize_candidate_term("Jiyoung noona", lang="en") == "Jiyoung"
    assert pp.normalize_candidate_term("김민수 선수", lang="kr") == "김민수"
    assert pp.normalize_candidate_term("한도현님", lang="kr") == "한도현"


def test_consolidate_official_entries_kr_space_collapsed():
    entries = {
        "한도현": {"term": "한도현", "type": "character", "gender": "M", "hits": 5, "aliases": []},
        "한 도현": {"term": "한 도현", "type": "character", "gender": "M", "hits": 2, "aliases": []},
    }
    pp.consolidate_official_entries(entries, lang="kr")
    assert len(entries) == 1
    assert "한도현" in entries
    assert entries["한도현"]["hits"] == 7
    assert "한 도현" in entries["한도현"]["aliases"]
