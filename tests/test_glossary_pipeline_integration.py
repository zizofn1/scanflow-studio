"""Offline integration & unit tests for the two-stage glossary pipeline, translator matching,
compliance guard, llama_manager NER handoff, and /api/glossaries/{series}/auto endpoint.

Uses `tmp_path` and mocks ONLY — never mutates live `data/`, `glossaries/`, or `models/`,
and never terminates real user processes.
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
import core.pipeline.progress as progress
import routers.glossaries as glossaries_router
import translator as tr


# ---------------------------------------------------------------------------
# 1. Stage 0: clean_bubbles_for_ner
# ---------------------------------------------------------------------------


def test_stage0_cleans_sfx_fillers_low_conf_and_credits():
    raw_bubbles = [
        {"text": "", "score": 0.99},
        {"text": "RENEE IS HERE", "score": 0.50},  # low conf
        {"text": "12345!!", "score": 0.99},
        {"text": "OH...", "score": 0.99},
        {"text": "YES.", "score": 0.99},
        {"text": "NO.", "score": 0.99},
        {"text": "I SEE...", "score": 0.99},
        {"text": "WHAT?!", "score": 0.99},
        {"text": "GRIT", "score": 0.99},
        {"text": "FWOOM", "score": 0.99},
        {"text": "FWIP", "score": 0.99},
        {"text": "SLICE", "score": 0.99},
        {"text": "JOLT", "score": 0.99},
        {"text": "CREAK", "score": 0.99},
        {"text": "CLACK", "score": 0.99},
        {"text": "Episode 34", "score": 0.99},
        {"text": "Original Story | Author", "score": 0.99},
        {"text": "AAAAAAAAAAAA", "score": 0.99},
        {"text": "RENEE MET LAVARD GREYSTONE AT THE LABYRINTH.", "score": 0.95},
    ]
    kept, stats = ge.clean_bubbles_for_ner(raw_bubbles, lang="en")
    assert stats["bubbles_total"] == len(raw_bubbles)
    assert stats["bubbles_kept"] == 1
    assert "Renee met lavard greystone at the labyrinth." in kept[0]


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 2. Stage 2: Guards + Cross-Chapter Quarantine Persistence
# ---------------------------------------------------------------------------


def test_stage2_the_dedupe_x_of_y_character_and_alias_guards():
    # Leading "The " dedupe
    assert ge.normalize_dedupe_key("The Great Moon") == ge.normalize_dedupe_key("Great Moon")
    assert (
        ge.normalize_dedupe_key("The Order of the Solar Eclipse")
        == ge.normalize_dedupe_key("Order of the Solar Eclipse")
    )

    # Hard character separation guard
    assert ge.are_conflicting_characters("Count Palateo", "Leo Palateo") is True
    assert ge.are_conflicting_characters("Leo Palateo", "Tonio Palateo") is True
    assert ge.are_conflicting_characters("Leo Palateo", "Allon Palateo") is True
    assert ge.are_conflicting_characters("Count Palateo", "Palateo") is False

    # X of Y merge guard
    assert ge.are_conflicting_of_terms("Sin of Wrath", "Sin of Sloth") is True
    assert ge.are_conflicting_of_terms("Sin of Wrath", "The Sin of Wrath") is False

    # Alias sanitizer
    official = {
        "lartania": {"term": "Lartania", "type": "place", "gender": "N/A", "aliases": []},
        "sin of wrath": {"term": "Sin of Wrath", "type": "skill", "gender": "N/A", "aliases": []},
    }
    safe = ge.sanitize_aliases(
        "Count Palateo",
        "character",
        ["the land", "lord of lartania", "Leo Palateo", "grit", "Lartania", "Palateo"],
        official,
    )
    assert safe == ["Palateo"]

    # Generic blocklist vs proper nouns
    assert ge.is_junk_term("Constraint") is True
    assert ge.is_junk_term("Hand Seals") is True
    assert ge.is_junk_term("The Golem Soldiers of the Labyrinth") is True
    assert ge.is_junk_term("Puppet") is True
    assert ge.is_junk_term("Grit") is True
    assert ge.is_junk_term("Labyrinth of Whispers") is False
    assert ge.is_junk_term("The Union of Eastern Kingdoms") is False
    assert ge.is_junk_term("Five Prime Sins") is False

    # apply_quarantine keeps Sin of Wrath and Sin of Sloth separate
    ep_lines = [
        "Sin of Wrath awakens!",
        "Sin of Wrath burns.",
        "Sin of Sloth spreads.",
        "Sin of Sloth sleeps.",
    ]
    llm_res = {
        "new_entries": [
            {"term": "Sin of Sloth", "type": "skill", "gender": "N/A", "aliases": []},
        ],
        "merges": [
            {"existing_term": "Sin of Wrath", "add_aliases": ["Sin of Sloth"]},
        ],
    }
    cands: dict = {}
    ge.apply_quarantine(1, ep_lines, llm_res, official, cands)
    assert "sin of wrath" in official
    assert "sin of sloth" in official
    assert "Sin of Sloth" not in official["sin of wrath"]["aliases"]


def test_stage2_cross_chapter_quarantine_persistence(tmp_path):
    q_dir = tmp_path / ".quarantine"
    official: dict = {}
    cands = ge.load_series_quarantine("Test Series", quarantine_dir=q_dir)
    assert cands == {}

    # Chapter 1: term appears once (not strong indicator) -> quarantined
    ep1_lines = ["The Bloodmoon rose over the valley."]
    res1 = {"new_entries": [{"term": "Bloodmoon", "type": "title", "gender": "N/A", "aliases": []}], "merges": []}
    s1 = ge.apply_quarantine(1, ep1_lines, res1, official, cands)
    assert s1["added"] == 0
    assert s1["quarantined"] == 1
    ge.save_series_quarantine("Test Series", cands, quarantine_dir=q_dir)

    # Chapter 2: reload quarantine sidecar -> term appears again -> promoted!
    cands2 = ge.load_series_quarantine("Test Series", quarantine_dir=q_dir)
    assert "bloodmoon" in cands2
    ep2_lines = ["They waited for the Bloodmoon."]
    s2 = ge.apply_quarantine(2, ep2_lines, res1, official, cands2)
    assert s2["added"] == 1
    assert s2["promoted_from_quarantine"] == 1
    assert "bloodmoon" in official


# ---------------------------------------------------------------------------
# 4. translator.py matching & post-pass compliance guard
# ---------------------------------------------------------------------------


def test_translator_matching_case_alias_stem_and_longest_first():
    glossary = {
        "Renee": {"ar": "ريني", "gender": "F", "type": "character", "aliases": ["Rene"]},
        "Leo": {"ar": "ليو", "gender": "M", "type": "character", "aliases": []},
        "Lartania": {"ar": "لارتانيا", "gender": "N/A", "type": "place", "aliases": []},
        "Lartanian Labyrinth": {"ar": "متاهة لارتانيا", "gender": "N/A", "type": "place", "aliases": []},
        "Eye": {"ar": "عين", "gender": "N/A", "type": "item", "aliases": []},
        "Eye of Insight": {"ar": "عين البصيرة", "gender": "N/A", "type": "skill", "aliases": []},
    }

    # Case-insensitive + possessive + longest-match-first
    prompt = tr.build_hy_mt_prompt(
        "RENEE'S EYE OF INSIGHT AND LEO'S LARTANIAN LABYRINTH!",
        [],
        glossary=glossary,
    )
    assert "Renee -> ريني (أنثى)" in prompt
    assert "Leo -> ليو (ذكر)" in prompt
    assert "Eye of Insight -> عين البصيرة" in prompt
    assert "Lartanian Labyrinth -> متاهة لارتانيا" in prompt
    # Shorter shadowed terms must NOT also be emitted
    assert "Eye -> عين\n" not in prompt
    assert "Lartania -> لارتانيا\n" not in prompt

    # Alias match
    m_alias = tr.match_glossary("Where is RENE?", glossary)
    assert m_alias == [("Rene", "ريني", "female")]

    # Adjective stem match (Lartania -> LARTANIAN)
    m_stem = tr.match_glossary("The LARTANIAN army arrived.", glossary)
    assert m_stem == [("Lartania", "لارتانيا", "")]


def test_post_pass_glossary_compliance_guard():
    glossary = {
        "Eye of Insight": {"ar": "عين البصيرة", "type": "skill", "gender": "N/A"},
    }

    # Mismatched bubble gets flagged with review_reason
    bad_bubble = {
        "text": "I activated the EYE OF INSIGHT!",
        "translation": "لقد فعلت قدرة الرؤية!",
        "needs_review": False,
    }
    flagged = tr.apply_glossary_compliance_guard(bad_bubble, glossary)
    assert flagged is True
    assert bad_bubble["needs_review"] is True
    assert "glossary_mismatch: Eye of Insight -> عين البصيرة" in bad_bubble["review_reason"]

    # Compliant bubble (tolerating prefix و + ta-marbuta ه) is spared
    good_bubble = {
        "text": "I activated the EYE OF INSIGHT!",
        "translation": "لقد فعلت وعين البصيره!",
        "needs_review": False,
    }
    assert tr.apply_glossary_compliance_guard(good_bubble, glossary) is False
    assert good_bubble["needs_review"] is False
    assert "review_reason" not in good_bubble

    # User-edited bubble is NEVER mutated
    user_bubble = {
        "text": "I activated the EYE OF INSIGHT!",
        "translation": "ترجمة يدوية مختلفة",
        "needs_review": False,
        "edited_by": "user",
    }
    assert tr.apply_glossary_compliance_guard(user_bubble, glossary) is False
    assert user_bubble["needs_review"] is False
    assert "review_reason" not in user_bubble


# ---------------------------------------------------------------------------
# 5. POST /api/glossaries/{series}/auto (409 conflict & rich draft payload)
# ---------------------------------------------------------------------------


def test_auto_glossary_endpoint_409_and_rich_draft_no_disk_write(tmp_path, monkeypatch):
    g_dir = tmp_path / "glossaries"
    priv_dir = g_dir / "private"
    g_dir.mkdir(parents=True)
    priv_dir.mkdir(parents=True)
    monkeypatch.setattr(core_config, "GLOSSARIES_DIR", g_dir)
    monkeypatch.setattr(glossaries_router, "GLOSSARIES_DIR", g_dir)
    monkeypatch.setattr(glossaries_router, "PRIVATE_GLOSSARIES_DIR", priv_dir)

    app = FastAPI()
    app.include_router(glossaries_router.router)
    client = TestClient(app)

    # 1. Active pipeline -> 409 Conflict
    monkeypatch.setattr(progress, "is_any_pipeline_job_active", lambda: True)
    r_conflict = client.post("/api/glossaries/demo/auto", json={"folder": "ch1"})
    assert r_conflict.status_code == 409

    # 2. Idle -> returns rich draft without writing to glossaries/demo.json
    monkeypatch.setattr(progress, "is_any_pipeline_job_active", lambda: False)
    monkeypatch.setattr(
        glossaries_router,
        "_read_glossary_auto_inputs_sync",
        lambda folder: (
            {"title": "Ep 1", "lang": "en"},
            [{"bubbles": [{"text": "RENEE entered the Labyrinth."}]}],
        ),
    )
    monkeypatch.setattr(
        llama_manager,
        "is_ner_model_available",
        lambda *a, **kw: True,
    )
    monkeypatch.setattr(
        ge,
        "extract_glossary_for_chapters",
        lambda *a, **kw: {
            "draft_entries": {
                "Renee": {
                    "ar": "ريني",
                    "type": "character",
                    "gender": "F",
                    "aliases": ["Rene"],
                    "hits": 3,
                    "context_sentence": "Renee entered the Labyrinth.",
                }
            },
            "quarantined_count": 2,
            "stage3": {"status": "completed", "translated": 1, "rejected": 0, "chained_hits": 0},
            "chapters": [],
        },
    )

    r_ok = client.post("/api/glossaries/demo/auto", json={"folder": "ch1"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert body["draft"] is True
    assert body["engine"] == "gliner_hymt3"
    assert body["added"] == 1
    assert body["quarantined_count"] == 2
    assert body["draft_entries"]["Renee"]["ar"] == "ريني"
    assert body["draft_entries"]["Renee"]["gender"] == "F"
    assert body["draft_entries"]["Renee"]["type"] == "character"
    assert not (g_dir / "demo.json").exists()
