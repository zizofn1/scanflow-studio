"""Offline unit tests for hardware-aware LLM tuning, KV-friendly prompts, and manhwa context upgrades.

Uses only `tmp_path` and mocks: never kills live processes or mutates `data/`, `models/`, or `models_ov/`.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

import core.llama_manager as llama_manager
import core.settings as core_settings
import translator as tr
from core.models import TranslateRequest
from core.pipeline import translate_stage
from routers import glossaries as glossaries_router


def _flag_val(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _clear_llm_env(monkeypatch) -> None:
    for var in (
        "SCANFLOW_LLM_THREADS",
        "SCANFLOW_LLM_BATCH_THREADS",
        "SCANFLOW_LLM_BATCH",
        "SCANFLOW_LLM_KV_TYPE",
        "SCANFLOW_LLM_CTX_SIZE",
        "SCANFLOW_LLM_CACHE_RAM_MB",
        "SCANFLOW_CTX_WINDOW",
    ):
        monkeypatch.delenv(var, raising=False)


# ---------------------------------------------------------------------------
# 1. Hardware-aware llama-server CLI tuning & 2-core fallback
# ---------------------------------------------------------------------------


def test_llm_runtime_plan_meteor_lake_and_fallbacks(monkeypatch):
    _clear_llm_env(monkeypatch)

    # Intel Core Ultra 5 135U (12c/14t, 15.43 GB RAM)
    for slots in (2, 4, 6):
        for prof in ("turbo", "q8"):
            args = core_settings.build_llama_server_args(
                prof, slots, model_path="models/test.gguf",
                physical_cores=12, logical_cores=14, total_ram_gb=15.43,
            )
            assert _flag_val(args, "-np") == str(slots)
            assert _flag_val(args, "-t") == "4"
            assert _flag_val(args, "-b") == "256"
            assert _flag_val(args, "-ub") == "256"
            assert _flag_val(args, "-ctk") == "q8_0"
            assert _flag_val(args, "-ctv") == "q8_0"
            assert _flag_val(args, "-fa") == "on"
            assert _flag_val(args, "-c") == str(slots * 1024)
            assert _flag_val(args, "-cram") == "256"
            assert _flag_val(args, "--cache-reuse") == "64"
            assert _flag_val(args, "-sps") == "0.5"
            assert "-cb" in args
            assert "--no-mmap" not in args

        q_args = core_settings.build_llama_server_args(
            "quality", slots, model_path="models/7b.gguf",
            physical_cores=12, logical_cores=14, total_ram_gb=15.43,
        )
        assert _flag_val(q_args, "-np") == str(slots)
        expected_q_ctx = {2: "2048", 4: "3072", 6: "4096"}[slots]
        assert _flag_val(q_args, "-c") == expected_q_ctx

    # 2-core fallback matches exact legacy flags
    fb_args = core_settings.build_llama_server_args(
        "turbo", 2, model_path="models/t.gguf",
        physical_cores=2, logical_cores=4, total_ram_gb=8.0,
    )
    assert _flag_val(fb_args, "-t") == "2"
    assert _flag_val(fb_args, "-c") == "3072"
    assert "-cram" not in fb_args
    assert "--cache-reuse" not in fb_args

    # Low-RAM quad-core still falls back conservatively
    low_ram_plan = core_settings.resolve_llm_runtime_plan(
        "turbo", 4, physical_cores=4, logical_cores=8, total_ram_gb=7.5,
    )
    assert low_ram_plan["tier"] == "low_core_fallback"

    # Env overrides take precedence
    monkeypatch.setenv("SCANFLOW_LLM_THREADS", "6")
    monkeypatch.setenv("SCANFLOW_LLM_BATCH", "512")
    monkeypatch.setenv("SCANFLOW_LLM_KV_TYPE", "f16")
    monkeypatch.setenv("SCANFLOW_LLM_CTX_SIZE", "4096")
    ovr = core_settings.build_llama_server_args(
        "turbo", 2, model_path="models/t.gguf",
        physical_cores=12, logical_cores=14, total_ram_gb=15.43,
    )
    assert _flag_val(ovr, "-t") == "6"
    assert _flag_val(ovr, "-b") == "512"
    assert _flag_val(ovr, "-ub") == "512"
    assert _flag_val(ovr, "-ctk") == "f16"
    assert _flag_val(ovr, "-ctv") == "f16"
    assert _flag_val(ovr, "-c") == "4096"
    assert _flag_val(ovr, "-np") == "2"


def test_memory_stats_includes_system_available_mb(monkeypatch):
    monkeypatch.setattr(llama_manager, "_find_llama_pids_on_port", lambda port=None: [])
    stats = llama_manager.get_memory_stats()
    assert "system_available_mb" in stats
    assert stats["system_available_mb"] >= 0.0
    assert "system_used_mb" in stats
    assert "system_total_mb" in stats


# ---------------------------------------------------------------------------
# 2. Nested glossary normalization & boundary-aware matching
# ---------------------------------------------------------------------------


def test_normalize_and_boundary_aware_glossary_matching():
    nested = {
        "characters": {
            "윤서연": {"ar": "يون سيو يون", "gender": "female"},
            "한도현": {"ar": "هان دو هيون", "gender": "male"},
            "도현": {"ar": "دو هيون", "gender": "male"},
        },
        "terms": {
            "길드장": "رئيس النقابة",
            "길드": "نقابة",
            "Blood God": "سيد الدم",
            "God": "السيد الأعلى",
            "Elf": "جني",
            "Orc": "أورك",
            "Sigh": "تنهيدة...",
            "STEP": "خطوة!",
            "神": "السيد الأعلى",
        },
    }

    flat = tr.normalize_glossary_dict(nested)
    assert flat["윤서연"] == {"ar": "يون سيو يون", "gender": "female"}
    assert flat["길드장"] == "رئيس النقابة"

    # Blocks classic substring false positives
    en_trap = "He flattened himself against the scorched stone, out of sight, as they stepped forward."
    assert tr.match_glossary(en_trap, nested) == []

    # Matches possessive/plural ASCII terms & suppresses shorter 'God' covered by 'Blood God'
    en_pos = tr.match_glossary("I serve the Blood God's will!", nested)
    en_keys = [k for k, _, _ in en_pos]
    assert "Blood God" in en_keys
    assert "God" not in en_keys

    # Blocks embedded single-char CJK '神' inside compound word '丰神'
    assert tr.match_glossary("丰神迥异", nested) == []
    assert [k for k, _, _ in tr.match_glossary("神!", nested)] == ["神"]

    # Sub-span deduplication: '길드' inside '길드장' is omitted, '도현' inside '한도현' is omitted
    kr_keys = [k for k, _, _ in tr.match_glossary("길드장 한도현이 웃었다.", nested)]
    assert "길드장" in kr_keys and "길드" not in kr_keys
    assert "한도현" in kr_keys and "도현" not in kr_keys


# ---------------------------------------------------------------------------
# 3. ChapterContextCard & KV-friendly unified prefix invariance
# ---------------------------------------------------------------------------


def test_chapter_context_card_and_kv_prefix_stability():
    glossary = {
        "characters": {
            "한도현": {"ar": "هان دو هيون", "gender": "male"},
            "윤서연": {"ar": "يون سيو يون", "gender": "female"},
        },
        "terms": {
            "백호 길드": "نقابة النمر الأبيض",
            "게이트": "بوابة",
            "던전": "زنزانة",
        },
    }
    texts = [
        "한도현은 게이트 앞에 섰다.",
        "윤서연은 백호 길드 소속이다.",
        "네!",
        "도망쳐!",
    ]
    card = tr.build_chapter_context_card(texts, glossary, max_static_entries=16)
    assert any("윤서연 -> يون سيو يون (أنثى)" in ln for ln in card.static_glossary_lines)
    assert any("한도현 -> هان دو هيون (ذكر)" in ln for ln in card.static_glossary_lines)

    p_long = tr.build_hy_mt_prompt(
        "한도현은 윤서연에게 소리쳤다.", ["게이트가 닫혔다."], 180, glossary, chapter_card=card
    )
    p_short = tr.build_hy_mt_prompt(
        "네!", ["윤서연: 도망쳐!"], 180, glossary, chapter_card=card
    )
    p_retry = tr.build_hy_mt_prompt(
        "도망쳐!", [], 180, glossary, chapter_card=card
    )
    p_overflow = tr.build_hy_mt_prompt(
        "던전 보스", ["게이트가 닫혔다."], 180, {**glossary, "보스": "الزعيم"}, chapter_card=card
    )

    # Prompts keep unified instruction header for KV reuse, but ONLY inject entities
    # that actually appear in prev_ctx or text (no static gender bleed!).
    assert p_long.startswith(tr._UNIFIED_HY_MT_HEADER)
    assert "한도현 -> هان دو هيون (ذكر)" in p_long
    assert "윤서연 -> يون سيو يون (أنثى)" in p_long

    assert p_short.startswith(tr._UNIFIED_HY_MT_HEADER)
    assert "윤서연 -> يون سيو يون (أنثى)" in p_short  # present in prev_ctx
    assert "한도현 -> هان دو هيون (ذكر)" not in p_short

    assert p_retry.startswith(tr._UNIFIED_HY_MT_HEADER)
    assert "术语参考：" not in p_retry  # neither entity appears in text or empty prev_ctx

    assert p_overflow.startswith(tr._UNIFIED_HY_MT_HEADER)
    assert "보스 -> الزعيم" in p_overflow
    assert "게이트 -> بوابة" in p_overflow  # present in prev_ctx
    assert "윤서연 -> يون سيو يون (أنثى)" not in p_overflow


# ---------------------------------------------------------------------------
# 4. Expanded SFX, OCR noise bypass, short-line context, safe TM cache
# ---------------------------------------------------------------------------


def test_expanded_sfx_noise_and_context_worthiness():
    assert tr.match_sfx("으으으윽...") == "أوغ..."
    assert tr.match_sfx("콰아아앙!") == "بوووم!"
    assert tr.match_sfx("BOOOOOM!") == "بوووم!"
    assert tr.match_sfx("Crack. Crack. Crack.") == "طاخ! طاخ! طاخ!"
    assert tr.match_sfx("轰隆隆！") == "بوووم!"

    # Single-letter noise artifacts bypassed (excluding 'I' and 'A')
    assert tr.is_isolated_ocr_noise("G") is True
    assert tr.is_isolated_ocr_noise("S") is True
    assert tr.is_isolated_ocr_noise("I") is False
    assert tr.is_isolated_ocr_noise("A") is False

    res_sfx = tr.translate_one_instrumented(
        None, 0, "콰아아앙!", [], "kr", False, 180
    )
    assert res_sfx["bypassed"] is True
    assert res_sfx["is_sfx"] is True
    assert res_sfx["ar"] == "بوووم!"

    res_noise = tr.translate_one_instrumented(
        None, 1, "G", [], "en", False, 180
    )
    assert res_noise["bypassed"] is True
    assert res_noise["is_sfx"] is False

    assert tr.is_dialogue_context_worthy("쿵—!") is False
    assert tr.is_dialogue_context_worthy("123") is False
    assert tr.is_dialogue_context_worthy("G") is False
    assert tr.is_dialogue_context_worthy("도망쳐!") is True


def test_short_line_context_and_safe_tm_cache():
    prompts_seen: list[str] = []

    class FakePool:
        def post_json(self, path, payload):
            prompts_seen.append(payload["messages"][0]["content"])
            return {
                "choices": [{"message": {"content": "اهربي!"}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 4},
                "timings": {"cache_n": 50, "prompt_per_second": 200.0, "predicted_per_second": 19.0},
            }

    pool = FakePool()
    tm_cache: dict = {}
    card = tr.build_chapter_context_card(["윤서연", "도망쳐!"], {"윤서연": {"ar": "يون سيو يون", "gender": "female"}})

    # Short line MUST receive context AND MUST NOT poison global tm_cache
    r1 = tr.translate_one_instrumented(
        pool, 0, "도망쳐!", ["윤서연이 쓰러졌다."], "kr", True, 180,
        None, tm_cache, None, model="test-m", chapter_card=card,
    )
    assert r1["cache_hit"] is False
    assert "윤서연이 쓰러졌다." in prompts_seen[-1]
    assert tr.tm_key("kr", "도망쳐!", model="test-m") not in tm_cache

    # System tag IS safe to cache even with active context
    r_sys = tr.translate_one_instrumented(
        pool, 1, "[퀘스트 완료]", ["윤서연이 쓰러졌다."], "kr", True, 180,
        None, tm_cache, None, model="test-m", chapter_card=card,
    )
    assert r_sys["cache_hit"] is False
    assert tr.tm_key("kr", "[퀘스트 완료]", model="test-m") in tm_cache

    # Second call to system tag hits cache
    r_sys2 = tr.translate_one_instrumented(
        pool, 2, "[퀘스트 완료]", ["다른 장면이다."], "kr", True, 180,
        None, tm_cache, None, model="test-m", chapter_card=card,
    )
    assert r_sys2["cache_hit"] is True

    # Context-free call to short line still caches normally (backward compatibility)
    r_noctx = tr.translate_one_instrumented(
        pool, 3, "도망쳐!", [], "kr", False, 180,
        None, tm_cache, None, model="test-m",
    )
    assert r_noctx["cache_hit"] is False
    assert tr.tm_key("kr", "도망쳐!", model="test-m") in tm_cache


def test_glossary_aware_context_bleed_and_ctx_window_upgrade(monkeypatch):
    _clear_llm_env(monkeypatch)
    assert tr.resolve_effective_ctx_window(0) == 0
    assert tr.resolve_effective_ctx_window(1) == tr.DEFAULT_CTX_WINDOW
    assert tr.resolve_effective_ctx_window(4) == 4

    # Shared 4-word canonical glossary title must NOT trigger false bleed when glossary phrases are supplied
    prev_ar = "الأخ الأكبر في الطائفة قوي جداً"
    cur_ar = "الأخ الأكبر في الطائفة وصل الآن"
    assert tr.has_context_bleed(prev_ar, cur_ar, "A", "B") is True
    phrases = tr.extract_glossary_ar_phrases({"师兄": "الأخ الأكبر في الطائفة"})
    assert tr.has_context_bleed(prev_ar, cur_ar, "A", "B", glossary_ar_phrases=phrases) is False


# ---------------------------------------------------------------------------
# 5. Cross-chapter context_card persistence & sibling inheritance
# ---------------------------------------------------------------------------


def test_translate_stage_persists_and_inherits_context_card(tmp_path, monkeypatch):
    captures = tmp_path / "captures"
    ch1 = captures / "series_ch01"
    ch2 = captures / "series_ch02"
    ch1.mkdir(parents=True)
    ch2.mkdir(parents=True)

    # Seed sibling chapter 1 with persisted context_card
    (ch1 / "chapter_info.json").write_text(
        json.dumps({
            "series": "RedGate",
            "lang": "kr",
            "context_card": {
                "version": 1,
                "entities": {"윤서연": {"ar": "يون سيو يون", "gender": "female"}},
            },
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (ch2 / "chapter_info.json").write_text(
        json.dumps({"series": "RedGate", "lang": "kr"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ch2 / "ocr_bubbles.json").write_text(
        json.dumps([{
            "image": str(ch2 / "001.webp"),
            "num_bubbles": 3,
            "bubbles": [
                {"id": 1, "text": "윤서연이 돌아왔다.", "script": "korean"},
                {"id": 2, "text": "쿵—!", "script": "korean"},
                {"id": 3, "text": "도망쳐!", "script": "korean"},
            ],
        }], ensure_ascii=False),
        encoding="utf-8",
    )

    seen_calls: list[dict] = []

    class DummyPool:
        def __init__(self, *a, **kw):
            pass

        def close(self):
            pass

    def fake_tr(pool, idx, src, prev_ctx, lang, use_ctx, max_ctx, glossary, tm_cache, tm_lock, model="", chapter_card=None, force_unified_prefix=False):
        seen_calls.append({
            "src": src,
            "prev_ctx": list(prev_ctx),
            "use_ctx": use_ctx,
            "has_card": chapter_card is not None,
            "gender_hints": dict(chapter_card.gender_hints) if chapter_card else {},
        })
        return {
            "id": idx, "src": src, "ar": "ترجمة", "bypassed": src == "쿵—!",
            "is_sfx": src == "쿵—!", "cache_hit": False, "needs_review": False, "error": None,
        }

    monkeypatch.setattr(translate_stage, "ensure_llm_running", lambda: None)
    monkeypatch.setattr(translate_stage, "resolve_series_glossary", lambda *a, **k: {})
    monkeypatch.setattr(translate_stage, "invalidate_captures_cache", lambda *a, **k: None)
    monkeypatch.setattr(translate_stage.vault, "pack_chapter_vault", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(tr, "ThreadLocalHTTPPool", DummyPool)
    monkeypatch.setattr(tr, "fetch_server_info", lambda pool: {"model": "test-m", "total_slots": 2})
    monkeypatch.setattr(tr, "ensure_tm_cache_path", lambda p: str(tmp_path / "tm_cache.json"))
    monkeypatch.setattr(tr, "load_json_dict", lambda p: {})
    monkeypatch.setattr(tr, "save_json_dict", lambda p, d: None)
    monkeypatch.setattr(tr, "translate_one_instrumented", fake_tr)

    out = translate_stage.run_translate_sync(
        ch2,
        TranslateRequest(folder="series_ch02", lang="kr", series="RedGate", ctx_window=1),
        cancel_event=threading.Event(),
    )
    assert out["ok"] is True

    # Short line '도망쳐!' MUST inherit dialogue context bridging over SFX '쿵—!'
    call_run = next(c for c in seen_calls if c["src"] == "도망쳐!")
    assert call_run["use_ctx"] is True
    assert call_run["prev_ctx"] == ["윤서연이 돌아왔다."]
    assert call_run["gender_hints"].get("윤서연") == "female"

    # Chapter 2 chapter_info.json persists context_card
    meta2 = json.loads((ch2 / "chapter_info.json").read_text(encoding="utf-8"))
    assert meta2["context_card"]["entities"]["윤서연"] == {"ar": "يون سيو يون", "gender": "female"}


def test_resolve_series_glossary_rejects_traversal_and_unpacks_nested(tmp_path):
    outside = tmp_path / "evil.json"
    outside.write_text(json.dumps({"a": "b"}), encoding="utf-8")
    with pytest.raises(ValueError):
        glossaries_router.resolve_series_glossary(None, str(outside))
