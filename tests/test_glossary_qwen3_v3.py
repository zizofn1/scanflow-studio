"""Offline unit tests for scripts/test_glossary_qwen3_v3.py (Stage 0, 2, 3)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "glossary_qwen3_v3",
    ROOT / "scripts" / "test_glossary_qwen3_v3.py",
)
assert _spec and _spec.loader
v3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(v3)


def test_clean_bubbles_for_ner_strips_noise_and_ep34_credits() -> None:
    bubbles = [
        {"text": "", "lang": "en"},
        {"text": "Hello there!", "score": 0.50},
        {"text": "22"},
        {"text": "0000"},
        {"text": "T"},
        {"text": "???"},
        {"text": "京京京京京"},
        {"text": "彩率"},
        {"text": "口"},
        {"text": "Q00000"},
        {"text": "Original Story |Bom Han Bang-ul Adaptation | Namisa Production | Dora"},
        {"text": "STUDIO LICO"},
        {"text": "ThePatron of Villains"},
        {"text": "Episode 34"},
        {"text": "STARE"},
        {"text": "NOD"},
        {"text": "FWOOM"},
        {"text": "TSK"},
        {"text": "WOW!"},
        {"text": "OH..."},
        {"text": "AN OUTER GOD SHOWED UP IN THE LARTANIAN LABYRINTH?"},
        {"text": "Let's be on our way right after sending this, Evan.", "score": 0.98},
    ]

    kept, stats = v3.clean_bubbles_for_ner(bubbles)
    assert stats["bubbles_total"] == len(bubbles)
    assert stats["bubbles_kept"] == 2
    assert stats["bubbles_filtered"] == len(bubbles) - 2
    assert "Lartanian labyrinth" in kept[0] or "lartanian labyrinth" in kept[0].lower()
    assert "Evan" in kept[1]


def test_apply_quarantine_blocks_gibberish_and_promotes_valid() -> None:
    official: dict = {}
    candidates: dict = {}

    ep2_lines = [
        "Look at this map: rsipe lwe yuy choldaic.",
        "Blue Moon is rising tonight. The blue oro shard glows.",
        "Count Palateo summoned us to the Lartanian Labyrinth.",
        "Renee activated her Eye of Insight against the Godfather.",
        "We saw Asteria on the road and Asteria gates ahead.",
        "Lauria Altia arrived at the banquet.",
    ]

    llm_ep2 = {
        "new_entries": [
            # 0-hit ghost
            {"term": "Phantom City", "type": "place", "gender": "N/A", "aliases": []},
            # Ep 2-style 1-hit gibberish -> quarantine
            {"term": "rsipe", "type": "title", "gender": "N/A", "aliases": []},
            {"term": "lwe", "type": "title", "gender": "N/A", "aliases": []},
            {"term": "yuy", "type": "title", "gender": "N/A", "aliases": []},
            {"term": "choldaic", "type": "title", "gender": "N/A", "aliases": []},
            # 2-hit term (term + OCR alias) -> promote immediately
            {"term": "Blue Moon", "type": "item", "gender": "N/A", "aliases": ["blue oro"]},
            # 2-hit plain place -> promote immediately
            {"term": "Asteria", "type": "place", "gender": "N/A", "aliases": []},
            # 1-hit strong indicators -> promote immediately
            {"term": "Count Palateo", "type": "character", "gender": "M", "aliases": []},
            {"term": "Lartanian Labyrinth", "type": "place", "gender": "N/A", "aliases": []},
            {"term": "Eye of Insight", "type": "skill", "gender": "N/A", "aliases": []},
            {"term": "Godfather", "type": "title", "gender": "N/A", "aliases": []},
            # 1-hit character with explicit gender -> promote immediately
            {"term": "Renee", "type": "character", "gender": "F", "aliases": []},
            # 1-hit character with explicit gender -> promote, then test merge
            {"term": "Lauria Altia", "type": "character", "gender": "F", "aliases": []},
            # 1-hit unknown item -> quarantine in Ep 2, promote in Ep 3
            {"term": "Obsidian Key", "type": "item", "gender": "N/A", "aliases": []},
        ],
        "merges": [],
    }
    ep2_lines.append("He pocketed the Obsidian Key quietly.")

    stats2 = v3.apply_quarantine(2, ep2_lines, llm_ep2, official, candidates)
    assert stats2["dropped"] == 1  # Phantom City

    for noise in ("rsipe", "lwe", "yuy", "choldaic"):
        assert noise not in official
        assert noise in candidates

    for expected in (
        "blue moon",
        "asteria",
        "count palateo",
        "lartanian labyrinth",
        "eye of insight",
        "godfather",
        "renee",
        "lauria altia",
    ):
        assert expected in official

    assert "blue oro" in official["blue moon"]["aliases"]
    assert "obsidian key" not in official
    assert "obsidian key" in candidates

    # Ep 3: Obsidian Key reappears (promoted from quarantine) & Duchess Altia merges into Lauria Altia
    ep3_lines = [
        "She unlocked the door using the Obsidian Key.",
        "Duchess Altia smiled coldly.",
    ]
    llm_ep3 = {
        "new_entries": [
            {"term": "Obsidian Key", "type": "item", "gender": "N/A", "aliases": []},
        ],
        "merges": [
            {"existing_term": "Lauria Altia", "add_aliases": ["Duchess Altia"]},
        ],
    }
    stats3 = v3.apply_quarantine(3, ep3_lines, llm_ep3, official, candidates)
    assert stats3["promoted_from_quarantine"] == 1
    assert "obsidian key" in official
    assert "obsidian key" not in candidates
    assert "Duchess Altia" in official["lauria altia"]["aliases"]
    assert stats3["merged"] == 1


def test_stage3_translation_guard_and_unavailable_skip() -> None:
    official = {
        "renee": {
            "term": "Renee",
            "type": "character",
            "gender": "F",
            "aliases": [],
            "first_ep": 34,
            "context_sentence": "Renee entered the room.",
        },
        "godfather": {
            "term": "Godfather",
            "type": "title",
            "gender": "N/A",
            "aliases": [],
            "first_ep": 34,
            "context_sentence": "The Godfather spoke.",
        },
    }

    # Case 1: unavailable server skips cleanly
    with patch.object(v3, "is_server_healthy", return_value=False):
        meta = v3.translate_promoted_terms(official, hy_mt_url="http://127.0.0.1:9999", auto_start_hymt=False)
    assert meta["status"] == "skipped"
    assert meta["translated"] == 0

    # Case 2: foreign leak rejected on first try, clean Arabic accepted on retry
    responses = [
        "رينيه ภาษาไทย",  # Thai leak -> triggers retry
        "رينيه",           # Clean retry
        "الأب الروحي",     # Clean first try
    ]
    with patch.object(v3, "is_server_healthy", return_value=True), patch.object(
        v3, "_post_hymt_chat", side_effect=responses
    ):
        meta = v3.translate_promoted_terms(official, hy_mt_url="http://127.0.0.1:8080")
    assert meta["status"] == "completed"
    assert meta["translated"] == 2
    assert meta["rejected"] == 0
    assert official["renee"]["ar"] == "رينيه"
    assert official["godfather"]["ar"] == "الأب الروحي"
