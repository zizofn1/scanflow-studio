"""Offline unit tests for scripts/test_glossary_qwen3_v3_1.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "glossary_qwen3_v3_1",
    ROOT / "scripts" / "test_glossary_qwen3_v3_1.py",
)
assert _spec and _spec.loader
v31 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(v31)


def test_character_merge_guard_and_ocr_typo_merge() -> None:
    official: dict = {}
    candidates: dict = {}
    ep_lines = [
        "FIRST SON LEO PALATEO AND SECOND SON TONIO PALATEO.",
        "THIRD SON OF COUNT PALATEO, ALLON PALATEO, SPOKE.",
        "HOUSE PALATEO AND HOUSE PALENTO ARE THE SAME NOBLE HOUSE.",
    ]
    llm_res = {
        "new_entries": [
            {"term": "Leo Palateo", "type": "character", "gender": "M", "aliases": ["Allon Palateo", "Count Palateo"]},
            {"term": "Allon Palateo", "type": "character", "gender": "M", "aliases": []},
            {"term": "Count Palateo", "type": "character", "gender": "M", "aliases": []},
            {"term": "House Palateo", "type": "org", "gender": "N/A", "aliases": []},
            {"term": "House Palento", "type": "org", "gender": "N/A", "aliases": []},
        ],
        "merges": [
            # Attempted bad LLM merge between distinct brothers must be rejected
            {"existing_term": "Leo Palateo", "add_aliases": ["Allon Palateo", "Count Palateo"]},
        ],
    }

    v31.apply_quarantine(1, ep_lines, llm_res, official, candidates)

    # All three Palateo family members stay separate
    assert "leo palateo" in official
    assert "allon palateo" in official
    assert "count palateo" in official
    assert "Allon Palateo" not in official["leo palateo"]["aliases"]
    assert "Count Palateo" not in official["leo palateo"]["aliases"]

    # OCR typo House Palento (edit distance 2) merges cleanly into House Palateo
    assert "house palateo" in official
    assert "house palento" not in official
    assert "House Palento" in official["house palateo"]["aliases"]


def test_alias_sanitization_guard() -> None:
    official = {
        "lartania": {
            "term": "Lartania",
            "type": "place",
            "gender": "N/A",
            "aliases": [],
            "first_ep": 34,
        },
        "oculus": {
            "term": "Oculus",
            "type": "place",
            "gender": "N/A",
            "aliases": [],
            "first_ep": 34,
        },
    }
    cleaned = v31.sanitize_aliases(
        "Lartania",
        "place",
        ["the land", "lord of lartania", "Oculus", "Lartanian City"],
        official,
    )
    assert "the land" not in cleaned
    assert "lord of lartania" not in cleaned
    assert "Oculus" not in cleaned
    assert "Lartanian City" in cleaned


def test_possessive_stem_counting_and_generic_noun_filter() -> None:
    lines = [
        "RENEE'S ROBE WAS AMAZING.",
        "AN OUTER GOD APPEARED IN THE LARTANIAN LABYRINTH.",
        "HE OBTAINED A CONSTRAINT AND SAW SAVAGERY IN THE LABYRINTH OF WHISPERS.",
    ]
    hits_renee, _ = v31.count_occurrences(["Renee"], lines)
    hits_lartania, _ = v31.count_occurrences(["Lartania"], lines)
    assert hits_renee == 1
    assert hits_lartania == 1

    official: dict = {}
    candidates: dict = {}
    llm_res = {
        "new_entries": [
            {"term": "Constraint", "type": "item", "gender": "N/A", "aliases": []},
            {"term": "Savagery", "type": "skill", "gender": "N/A", "aliases": []},
            {"term": "Labyrinth of Whispers", "type": "place", "gender": "N/A", "aliases": []},
        ],
        "merges": [],
    }
    stats = v31.apply_quarantine(6, lines, llm_res, official, candidates)
    assert stats["dropped"] == 2
    assert "constraint" not in official and "constraint" not in candidates
    assert "savagery" not in official and "savagery" not in candidates
    assert "labyrinth of whispers" in official


def test_stage3_shortest_first_chaining_injects_base_term() -> None:
    official = {
        "lartanian labyrinth": {
            "term": "Lartanian Labyrinth",
            "type": "place",
            "gender": "N/A",
            "aliases": [],
            "first_ep": 34,
            "context_sentence": "AN OUTER GOD SHOWED UP IN THE LARTANIAN LABYRINTH?",
        },
        "lartania": {
            "term": "Lartania",
            "type": "place",
            "gender": "N/A",
            "aliases": [],
            "first_ep": 34,
            "context_sentence": "THE LABYRINTHIAN CITY LARTANIA.",
        },
    }

    seen_prompts: list[str] = []

    def fake_post(base_url: str, prompt: str, *, temp: float = 0.2, max_tokens: int = 64) -> str:
        seen_prompts.append(prompt)
        if "Lartanian Labyrinth" in prompt:
            return "متاهة لارتانيا"
        return "لارتانيا"

    with patch.object(v31, "is_server_healthy", return_value=True), patch.object(
        v31, "_post_hymt_chat", side_effect=fake_post
    ):
        meta = v31.translate_promoted_terms(official, hy_mt_url="http://127.0.0.1:8080")

    assert meta["status"] == "completed"
    assert meta["translated"] == 2
    assert meta["chained_hits"] == 1
    assert official["lartania"]["ar"] == "لارتانيا"
    assert official["lartanian labyrinth"]["ar"] == "متاهة لارتانيا"
    # Shortest term ("Lartania") was translated first, then injected into "Lartanian Labyrinth" prompt
    assert len(seen_prompts) == 2
    assert "Lartanian Labyrinth" not in seen_prompts[0]
    assert "术语参考：" in seen_prompts[1]
    assert "Lartanian -> لارتانيا" in seen_prompts[1]
