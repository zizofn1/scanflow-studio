"""Offline unit & integration tests for upgraded gliner_ner and zero-swap ScanFlow integration.

Uses `tmp_path` + mocks ONLY — never mutates live `data/`, `glossaries/`, or `models/`.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.glossary_extractor as ge
import core.llama_manager as llama_manager
import core.settings as core_settings
import routers.settings as settings_router
import gliner_ner
from gliner_ner import (
    GlinerConfig,
    consolidate_and_format,
    consolidate_official_entries,
    extract_structural_boosters,
    infer_character_genders_cumulative,
    is_clean_candidate,
    is_gibberish_ocr_line,
    normalize_candidate_term,
    passes_confidence_gate,
    resolve_model_for_lang,
    should_run_ner_on_line,
)


# ---------------------------------------------------------------------------
# 1. Gibberish OCR filter & lossless smart pre-filtering
# ---------------------------------------------------------------------------


def test_is_gibberish_ocr_line_filters_corrupted_props_and_spares_dialogue():
    bad = (
        "Miraing dian rsipe filtant loacreo opio blue ore bldaic "
        "choldaic leigort gadey otraho lve yuy leugurt"
    )
    good = (
        "Lady Khalia met Count Valerian at the Krono Swordsmanship Academy "
        "before departing for the eastern frontier."
    )
    assert is_gibberish_ocr_line(bad, lang="en") is True
    assert is_gibberish_ocr_line(good, lang="en") is False
    # Non-English bypasses English wordfreq gibberish check
    assert is_gibberish_ocr_line(bad, lang="kr") is False


def test_should_run_ner_on_line_skips_filler_keeps_signals():
    # Pure common conversational filler -> skipped
    assert should_run_ner_on_line("What are you doing right now?", lang="en") is False
    assert should_run_ner_on_line("I don't know what you mean.", lang="en") is False
    assert should_run_ner_on_line("Wait a second, are you sure?", lang="en") is False

    # Signals kept: brackets, titles/keywords, mid-sentence capitalized names, rare words
    assert should_run_ner_on_line("[Aura Slash]", lang="en") is True
    assert should_run_ner_on_line("Where is the lord going?", lang="en") is True
    assert should_run_ner_on_line("I saw Laura yesterday.", lang="en") is True
    assert should_run_ner_on_line("She arrived from Hayle.", lang="en") is True
    # Non-English never filtered
    assert should_run_ner_on_line("지금 뭐 하는 거야?", lang="kr") is True


# ---------------------------------------------------------------------------
# 2. Universal skill boosters (brackets + appositive + declarative)
# ---------------------------------------------------------------------------


def test_universal_skill_boosters_en_kr_zh():
    lines = [
        "System activated: [Aura Slash]!",
        "【검기】 발동!",
        "《天剑诀》启动！",
        "Nova, the unique magic, shattered the barrier.",
        "He revealed an ancient technique called: Crimson Lotus.",
        "[Yes] [Wait]",  # too common English -> ignored
        "[This is not a skill name]",  # contains verb -> ignored
    ]
    en_hits = {h["text"]: h["type"] for h in extract_structural_boosters(lines, lang="en")}
    assert en_hits.get("Aura Slash") == "skill"
    assert en_hits.get("Nova") == "skill"
    assert en_hits.get("Crimson Lotus") == "skill"
    assert "Yes" not in en_hits
    assert "Wait" not in en_hits

    kr_hits = {h["text"]: h["type"] for h in extract_structural_boosters(lines, lang="kr")}
    assert "검기" in kr_hits

    zh_hits = {h["text"]: h["type"] for h in extract_structural_boosters(lines, lang="zh")}
    assert "天剑诀" in zh_hits


# ---------------------------------------------------------------------------
# 3. Consolidation fixes: key drift, space-collapsed "The...", Levenshtein, SFX, protected
# ---------------------------------------------------------------------------


def test_consolidate_official_entries_handles_key_drift_spaces_typos_and_sfx():
    official = {
        # Dict-key drift (key is "kiril" after Stage 2 promoted term to "Kiril Farreira")
        "kiril": {
            "term": "Kiril Farreira",
            "type": "character",
            "gender": "N/A",
            "aliases": ["Kiril"],
            "hits": 8,
        },
        "lady kiril farreira": {
            "term": "Lady Kiril Farreira",
            "type": "character",
            "gender": "F",
            "aliases": [],
            "hits": 1,
        },
        # OCR space-collapsed leading "The..." duplicate
        "union of eastern kingdoms": {
            "term": "Union of Eastern Kingdoms",
            "type": "org",
            "gender": "N/A",
            "aliases": [],
            "hits": 4,
        },
        "theunion ofeastern kingdoms": {
            "term": "Theunion Ofeastern Kingdoms",
            "type": "org",
            "gender": "N/A",
            "aliases": [],
            "hits": 1,
        },
        # Levenshtein d=1 OCR typo (long org name)
        "krono academy": {
            "term": "Krono Academy",
            "type": "org",
            "gender": "N/A",
            "aliases": [],
            "hits": 5,
        },
        "krano academy": {
            "term": "Krano Academy",
            "type": "org",
            "gender": "N/A",
            "aliases": [],
            "hits": 1,
        },
        # Distinct recurring short character names MUST stay separate
        "marcus": {"term": "Marcus", "type": "character", "gender": "M", "aliases": [], "hits": 4},
        "markus": {"term": "Markus", "type": "character", "gender": "M", "aliases": [], "hits": 3},
        # Isolated 1-word OOV SFX bubble
        "zwoomx": {"term": "Zwoomx", "type": "character", "gender": "N/A", "aliases": [], "hits": 2},
        # Protected pre-existing user entry (must NEVER be removed)
        "protected_sfx": {"term": "Kraboomx", "type": "character", "gender": "M", "aliases": [], "hits": 1},
    }
    bw_map = {"zwoomx": 1, "kraboomx": 1, "kiril farreira": 9, "marcus": 6, "markus": 6}

    consolidate_official_entries(
        official,
        lang="en",
        protected_keys={"protected_sfx"},
        bubble_width_map=bw_map,
    )

    assert "lady kiril farreira" not in official
    assert "kiril" in official
    assert "Lady Kiril Farreira" in official["kiril"]["aliases"]
    assert official["kiril"]["gender"] == "F"
    assert official["kiril"]["hits"] == 9

    assert "theunion ofeastern kingdoms" not in official
    assert "union of eastern kingdoms" in official
    assert official["union of eastern kingdoms"]["hits"] == 5

    assert "krano academy" not in official
    assert "krono academy" in official
    assert "Krano Academy" in official["krono academy"]["aliases"]

    # Distinct recurring short names preserved
    assert "marcus" in official and "markus" in official

    # Isolated 1-word OOV SFX removed, protected entry untouched
    assert "zwoomx" not in official
    assert "protected_sfx" in official


# ---------------------------------------------------------------------------
# 4. Multilingual KR/ZH support & auto-routing
# ---------------------------------------------------------------------------


def test_cjk_hangul_safety_particle_strip_and_gender():
    # core/glossary_extractor CJK/Hangul helpers
    assert ge.clean_term("「김도현」") == "김도현"
    assert ge.clean_term("林风。") == "林风"
    assert ge.is_junk_term("서진") is False
    assert ge.is_junk_term("林风") is False

    # count_occurrences works with Korean glued particles and unspaced Chinese
    hits_kr, _ = ge.count_occurrences(["김도현"], ["김도현은 문을 열었다. 김도현이 웃었다."])
    assert hits_kr == 2
    hits_zh, _ = ge.count_occurrences(["林风"], ["林风说道，林风拔出长剑。"])
    assert hits_zh == 2

    # Particle stripping in gliner_ner
    assert normalize_candidate_term("김도현은", lang="kr") == "김도현"
    assert normalize_candidate_term("서진이", lang="kr") == "서진"
    assert is_clean_candidate("나", "character", lang="kr") is False
    assert is_clean_candidate("김도현", "character", lang="kr") is True
    assert passes_confidence_gate("김도현", "character", 0.55, lang="kr") is True

    # KR/ZH gender inference
    kr_entries = {
        "서아": {"term": "서아", "type": "character", "gender": "N/A", "aliases": []},
        "김도현": {"term": "김도현", "type": "character", "gender": "N/A", "aliases": []},
    }
    infer_character_genders_cumulative(
        kr_entries,
        ["서아 아가씨가 웃었다. 그녀는 강하다.", "김도현 도련님은 검을 들었다. 그가 출발했다."],
        lang="kr",
    )
    assert kr_entries["서아"]["gender"] == "F"
    assert kr_entries["김도현"]["gender"] == "M"

    zh_entries = {
        "苏婉": {"term": "苏婉", "type": "character", "gender": "N/A", "aliases": []},
        "林风": {"term": "林风", "type": "character", "gender": "N/A", "aliases": []},
    }
    infer_character_genders_cumulative(
        zh_entries,
        ["苏婉小姐微微一笑，她转身离开。", "林风少爷拔剑而出，他目光冷峻。"],
        lang="zh",
    )
    assert zh_entries["苏婉"]["gender"] == "F"
    assert zh_entries["林风"]["gender"] == "M"


def test_resolve_model_for_lang_routes_cjk_to_multi(tmp_path):
    for key in ("gliner_large-v2.1", "gliner_multi-v2.1"):
        d = tmp_path / key / "onnx"
        d.mkdir(parents=True)
        (tmp_path / key / "tokenizer.json").write_text("{}", encoding="utf-8")
        (tmp_path / key / "gliner_config.json").write_text("{}", encoding="utf-8")
        (d / "model_fp16.onnx").write_bytes(b"ONNX")

    assert resolve_model_for_lang("gliner_large-v2.1", "en", base_dir=tmp_path) == "gliner_large-v2.1"
    assert resolve_model_for_lang("gliner_large-v2.1", "kr", base_dir=tmp_path) == "gliner_multi-v2.1"
    assert resolve_model_for_lang("gliner_large-v2.1", "zh", base_dir=tmp_path) == "gliner_multi-v2.1"


# ---------------------------------------------------------------------------
# 5. Settings discovery, validation & priority for GLiNER models
# ---------------------------------------------------------------------------


def test_settings_gliner_discovery_validation_and_priority(tmp_path, monkeypatch):
    models_dir = tmp_path / "models"
    gliner_dir = models_dir / "gliner"
    for key in ("gliner_medium-v2.1", "gliner_large-v2.1"):
        d = gliner_dir / key / "onnx"
        d.mkdir(parents=True)
        (gliner_dir / key / "tokenizer.json").write_text("{}", encoding="utf-8")
        (gliner_dir / key / "gliner_config.json").write_text("{}", encoding="utf-8")
        (d / "model_fp16.onnx").write_bytes(b"ONNX")
    (models_dir / "Qwen3-4B-Q4_K_M.gguf").write_bytes(b"0" * 512)

    settings_path = tmp_path / "settings.json"
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir()
    monkeypatch.setattr(core_config, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(core_settings, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(core_settings, "MODELS_DIR", models_dir)
    monkeypatch.setattr(llama_manager, "MODELS_DIR", models_dir)
    monkeypatch.setattr(core_config, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(settings_router, "CAPTURES_DIR", captures_dir)

    async def _offline_llama():
        return {"online": False, "url": "http://127.0.0.1:8080", "model_path": "", "total_slots": 0, "detected_profile": None}

    monkeypatch.setattr(settings_router, "_fetch_llama_live", _offline_llama)

    app = FastAPI()
    app.include_router(settings_router.router)
    client = TestClient(app)

    r_get = client.get("/api/settings")
    assert r_get.status_code == 200
    body = r_get.json()
    # Auto prefers installed gliner_large-v2.1 over Qwen3-4B
    assert body["resolved_ner_model"] == "gliner:gliner_large-v2.1"
    avail = body["available_ner_models"]
    assert avail[0]["filename"] == "gliner:gliner_large-v2.1"
    assert avail[0]["engine"] == "gliner"
    assert avail[0]["zero_swap"] is True
    assert avail[0]["recommended"] is True
    assert avail[1]["filename"] == "gliner:gliner_medium-v2.1"
    assert avail[2]["filename"] == "Qwen3-4B-Q4_K_M.gguf"

    # Reject invalid / traversal GLiNER values
    assert client.put("/api/settings", json={"ner_model": "gliner:../evil"}).status_code == 422
    assert client.put("/api/settings", json={"ner_model": "gliner:gliner_multi-v2.1"}).status_code == 422

    # Valid GLiNER selection persists
    r_put = client.put("/api/settings", json={"ner_model": "gliner:gliner_medium-v2.1"})
    assert r_put.status_code == 200
    assert r_put.json()["ner_model"] == "gliner:gliner_medium-v2.1"
    assert r_put.json()["resolved_ner_model"] == "gliner:gliner_medium-v2.1"
    assert llama_manager.find_ner_model_path(models_dir) is None
    assert llama_manager.is_ner_model_available(models_dir) is True


# ---------------------------------------------------------------------------
# 6. Zero-swap GLiNER dispatch in extract_glossary_for_chapters
# ---------------------------------------------------------------------------


def test_extract_glossary_for_chapters_gliner_zero_swap_and_unload(tmp_path, monkeypatch):
    q_dir = tmp_path / ".quarantine"
    models_dir = tmp_path / "gliner"
    events: list[str] = []

    class _FakeExtractor:
        def __init__(self, cfg):
            events.append(f"init:{cfg.model_key}")

        def extract_chapter(
            self,
            ep_label,
            raw_bubbles,
            official_entries,
            candidates,
            *,
            lang="en",
            score_accumulator=None,
            bw_accumulator=None,
            line_accumulator=None,
        ):
            events.append(f"extract:{ep_label}:{lang}")
            official_entries["krono academy"] = {
                "term": "Krono Academy",
                "type": "org",
                "gender": "N/A",
                "aliases": [],
                "hits": 2,
                "context_sentence": "Welcome to Krono Academy.",
            }
            if line_accumulator is not None:
                line_accumulator.append("Welcome to Krono Academy.")
            return {"chapter": ep_label, "elapsed_ms": 120.0, "added": 1, "quarantined": 0}

        def unload(self):
            events.append("unload")

    monkeypatch.setattr(gliner_ner, "GlinerGlossaryExtractor", _FakeExtractor)
    monkeypatch.setattr(gliner_ner, "resolve_model_for_lang", lambda key, lang, base_dir=None: key)
    monkeypatch.setattr(
        ge,
        "run_with_ner_model",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("run_with_ner_model must NOT run for GLiNER!")),
    )
    monkeypatch.setattr(
        ge,
        "translate_promoted_terms",
        lambda entries, **kw: (
            [e.__setitem__("ar", "أكاديمية كرونو") for e in entries.values()],
            {"status": "completed", "translated": len(entries), "rejected": 0, "chained_hits": 0},
        )[1],
    )

    existing = {"Renee": {"ar": "ريني اليدوية", "type": "character", "gender": "F"}}
    res = ge.extract_glossary_for_chapters(
        "TestSeries",
        [("Ep 01", [{"text": "Welcome to Krono Academy."}])],
        existing,
        lang="en",
        quarantine_dir=q_dir,
        ensure_hymt=False,
        ner_config={"engine": "gliner", "model_key": "gliner_large-v2.1", "models_dir": models_dir},
    )

    assert res["engine"] == "gliner_hymt3"
    assert "init:gliner_large-v2.1" in events
    assert "extract:Ep 01:en" in events
    assert "unload" in events
    assert "Krono Academy" in res["draft_entries"]
    assert res["draft_entries"]["Krono Academy"]["ar"] == "أكاديمية كرونو"
    assert "Renee" not in res["draft_entries"]


def test_scribble_guard_common_sfx_and_prefix_org_folding():
    from gliner_ner.postprocess import _only_in_ocr_scribble

    scribble_lines = [
        "Let us write monthly. zxqvot tom at the orphanage. lvaq yagz.",
        "Another note: zxqvot rvipe choldaic.",
    ]
    real_lines = [
        "Zxqvot arrived at the academy yesterday.",
        "Another note: zxqvot rvipe choldaic.",
    ]
    assert _only_in_ocr_scribble("Zxqvot", scribble_lines) is True
    assert _only_in_ocr_scribble("Zxqvot", real_lines) is False

    # Common 1-word SFX in an isolated 1-word bubble is rejected
    assert passes_confidence_gate("Clasp", "skill", 0.95, max_bubble_words=1, lang="en") is False
    assert passes_confidence_gate("Clasp", "skill", 0.95, max_bubble_words=5, lang="en") is True

    # Prefix org folding ("Krono" -> "Krono Swordsmanship Academy") + isolated common 1-word SFX removal
    official = {
        "krono": {"term": "Krono", "type": "character", "gender": "N/A", "aliases": [], "hits": 3},
        "krono swordsmanship academy": {
            "term": "Krono Swordsmanship Academy",
            "type": "org",
            "gender": "N/A",
            "aliases": [],
            "hits": 2,
        },
        "clasp": {"term": "Clasp", "type": "skill", "gender": "N/A", "aliases": [], "hits": 2},
    }
    consolidate_official_entries(official, lang="en", bubble_width_map={"clasp": 1, "krono": 3})
    assert "krono" not in official
    assert "Krono" in official["krono swordsmanship academy"]["aliases"]
    assert official["krono swordsmanship academy"]["hits"] == 5
    assert "clasp" not in official


def test_phase1_script_detect_watermarks_cjk_zipf_and_filters():
    from gliner_ner import detect_bubbles_lang, is_credit_or_meta_line, word_zipf

    # Script auto-detection overrides stale metadata
    assert detect_bubbles_lang([{"text": "Hello world, welcome to the kingdom!"}], fallback="ch") == "en"
    assert detect_bubbles_lang([{"text": "안녕하세요, 오늘도 좋은 하루입니다."}], fallback="en") == "kr"
    assert detect_bubbles_lang([{"text": "歡迎來到這個奇幻世界！"}], fallback="en") == "zh"

    # Scanlation watermarks & URLs rejected
    assert is_credit_or_meta_line("AMEGA SCANS") is True
    assert is_credit_or_meta_line("VORTEX SCANS") is True
    assert is_credit_or_meta_line("MANHWA18.CC Read Webtoons") is True
    assert is_credit_or_meta_line("WARNING") is True
    assert is_credit_or_meta_line("Lady Khalia entered the palace.") is False

    # Zero-dep CJK wordfreq + opencc t2s
    assert word_zipf("電視", "zh") >= 4.5
    assert word_zipf("科薩克", "zh") == 0.0
    assert word_zipf("세상", "kr") >= 4.5
    assert word_zipf("강건우", "kr") == 0.0

    # OCR-glued The/A/An, mixed-case SFX, finite-verb clauses, generic role nouns
    assert is_clean_candidate("Thesea", "place", lang="en") is False
    assert is_clean_candidate("Thetrue Gods", "org", lang="en") is False
    assert is_clean_candidate("Aninvitation", "item", lang="en") is False
    assert is_clean_candidate("Asecretmove", "skill", lang="en") is False
    assert is_clean_candidate("RuSH", "character", raw_text="RuSH", lang="en") is False
    assert is_clean_candidate("McDonald", "character", raw_text="McDonald", lang="en") is True
    assert is_clean_candidate("Union of Kingdoms Will Collapse", "org", lang="en") is False
    assert is_clean_candidate("Boyfriend", "character", lang="en") is False
    assert is_clean_candidate("Editor", "character", lang="en") is False
    assert is_clean_candidate("Notification", "skill", lang="en") is False
    assert is_clean_candidate("도련님", "character", lang="kr") is False
    assert normalize_candidate_term("소담검이다", lang="kr") == "소담검"

    # Consolidations: geo place inference, Kingdom of X <-> X Kingdom, Title First -> First Last, surname, subsequence
    official = {
        "king of kolloni": {"term": "King of Kolloni", "type": "title", "gender": "M", "aliases": [], "hits": 2},
        "kolloni": {"term": "Kolloni", "type": "character", "gender": "M", "aliases": [], "hits": 3},
        "asteria kingdom": {"term": "Asteria Kingdom", "type": "place", "gender": "N/A", "aliases": [], "hits": 4},
        "kingdom of asteria": {"term": "Kingdom of Asteria", "type": "place", "gender": "N/A", "aliases": [], "hits": 1},
        "lord carmine": {"term": "Lord Carmine", "type": "character", "gender": "M", "aliases": [], "hits": 1},
        "carmine comalon": {"term": "Carmine Comalon", "type": "character", "gender": "M", "aliases": [], "hits": 4},
        "greystone": {"term": "Greystone", "type": "item", "gender": "N/A", "aliases": [], "hits": 1},
        "lavard greystone": {"term": "Lavard Greystone", "type": "character", "gender": "M", "aliases": [], "hits": 5},
        "azure tower": {"term": "Azure Tower", "type": "place", "gender": "N/A", "aliases": [], "hits": 1},
        "azure arcane tower": {"term": "Azure Arcane Tower", "type": "place", "gender": "N/A", "aliases": [], "hits": 3},
    }
    consolidate_official_entries(official, lang="en")
    assert official["kolloni"]["type"] == "place"
    assert official["kolloni"]["gender"] == "N/A"
    assert "kingdom of asteria" not in official
    assert "lord carmine" not in official
    assert "greystone" not in official
    assert "azure tower" not in official


def test_stage3_deterministic_arabic_templates_and_guards():
    wave = {"Palateo": "بالاتيو", "Lartania": "لارتانيا", "Genonia": "غينونيا", "Rosario": "روساريو"}
    ar, ch = ge._try_template_arabic_translation("House Palateo", "N/A", wave, "http://127.0.0.1:8080", None)
    assert ar == "آل بالاتيو" and ch is True
    ar, ch = ge._try_template_arabic_translation("Count Genonia", "M", wave, "http://127.0.0.1:8080", None)
    assert ar == "الكونت غينونيا" and ch is True
    ar, ch = ge._try_template_arabic_translation("Countess Genonia", "F", wave, "http://127.0.0.1:8080", None)
    assert ar == "الكونتيسة غينونيا" and ch is True
    ar, ch = ge._try_template_arabic_translation("Holy Kingdom of Rosario", "N/A", wave, "http://127.0.0.1:8080", None)
    assert ar == "مملكة روساريو المقدسة" and ch is True
    ar, ch = ge._try_template_arabic_translation("Lartanian Labyrinth", "N/A", wave, "http://127.0.0.1:8080", None)
    assert ar == "متاهة لارتانيا" and ch is True
    ar, _ = ge._try_template_arabic_translation("Violet Tower", "N/A", wave, "http://127.0.0.1:8080", None)
    assert ar == "البرج البنفسجي"
    ar, _ = ge._try_template_arabic_translation("Godfather", "N/A", wave, "http://127.0.0.1:8080", None)
    assert ar == "العراب"
    ar, _ = ge._try_template_arabic_translation("Triumvirate", "N/A", wave, "http://127.0.0.1:8080", None)
    assert ar == "الحكم الثلاثي"
    ar, _ = ge._try_template_arabic_translation("Origin", "N/A", wave, "http://127.0.0.1:8080", None)
    assert ar == "الأصل"
    # Hyphen & stutter guards
    assert ge._is_valid_arabic_term("أو-جين", "Origin") is False
    assert ge._is_valid_arabic_term("تشكيل التشكيلات", "Config") is False
    assert ge._is_valid_arabic_term("الأصل", "Origin") is True
