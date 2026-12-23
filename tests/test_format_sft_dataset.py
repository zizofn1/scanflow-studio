"""Offline unit tests for scripts/format_sft_dataset.py (uses tmp_path only)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import opencc
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import scripts.format_sft_dataset as fmt  # noqa: E402
from translator import build_hy_mt_prompt  # noqa: E402


def test_pre_sft_leak_filtering_and_ortho_normalization():
    assert fmt.check_pre_sft_drop_reason({"text": "   ", "ar": "مرحبا"}) == "empty_text_or_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "Hello", "ar": ""}) == "empty_text_or_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "Hello", "ar": "MATE"}) == "no_arabic_in_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "Hello", "ar": "[99] Jn6p42"}) == "no_arabic_in_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "안녕", "ar": "مرحبا ㅠㅠ"}) == "cjk_hangul_leak_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "안녕", "ar": "الصواب «어이»"}) == "cjk_hangul_leak_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "你好", "ar": "قال 月下緣 ثم"}) == "cjk_hangul_leak_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "こんにちは", "ar": "مرحبا あ"}) == "cjk_hangul_leak_ar"
    assert fmt.check_pre_sft_drop_reason({"text": "Hello", "ar": "أنتِ بخير؟"}) is None

    # Orthographic normalization preserves gender diacritics
    raw = "حقاً..   أنتَ  و أنتِ....  بخير؟"
    norm = fmt.normalize_arabic_ortho(raw)
    assert norm == "حقًا... أنتَ و أنتِ... بخير؟"
    assert fmt.normalize_arabic_ortho("حقّاً") == "حقًّا"


def test_zh_chapter_balancing_script_consistency():
    t2s = opencc.OpenCC("t2s")
    s2t = opencc.OpenCC("s2t")

    # 4 chapters initially all Traditional Chinese, same category, same row count
    raw_rows = []
    for i in range(4):
        raw_rows.extend(
            [
                {
                    "id": f"p001_b0{j+1}",
                    "series": f"zh_series_{i}",
                    "canonical_series": f"zh_series_{i}",
                    "chapter": "ch01",
                    "lang": "zh",
                    "category": "murim_cultivation",
                    "is_sfx": False,
                    "text": txt,
                    "ar": "ترجمة عربية صحيحة.",
                }
                for j, txt in enumerate(
                    [
                        "這個世界真的非常複雜，修煉者必須堅持。",
                        "張三剛才說的話讓整個宗門都震驚了。",
                    ]
                )
            ]
        )

    glossaries = {
        f"zh_series_{i}": {"張三": {"ar": "تشانغ سان", "gender": "male"}, "修煉": "التدريب"}
        for i in range(4)
    }

    records, dropped, stats = fmt.format_split(
        "train",
        raw_rows,
        glossaries,
        ctx_window=2,
        max_ctx_chars=180,
        standalone_ratio=0.0,
        zh_script_balance=0.50,
        seed=42,
        t2s=t2s,
        s2t=s2t,
    )

    assert len(dropped) == 0
    assert len(records) == len(raw_rows)
    assert stats["zh_after_rows"]["hans"] == 4
    assert stats["zh_after_rows"]["hant"] == 4

    # Verify within every chapter, target text, prev_ctx, and glossary keys match chapter script
    for rec in records:
        meta = rec["meta"]
        prompt = rec["messages"][0]["content"]
        if meta["zh_script"] == "hans":
            assert "張三" not in prompt
            assert "這個" not in prompt
            assert "修煉" not in prompt
            if meta["has_glossary"]:
                assert "张三 -> تشانغ سان (ذكر)" in prompt or "修炼 -> التدريب" in prompt
            if meta["has_ctx"]:
                assert "这个世界真的非常复杂" in prompt
        else:
            assert "张三" not in prompt
            assert "这个" not in prompt
            assert "修炼" not in prompt
            if meta["has_glossary"]:
                assert "張三 -> تشانغ سان (ذكر)" in prompt or "修煉 -> التدريب" in prompt
            if meta["has_ctx"]:
                assert "這個世界真的非常複雜" in prompt


def test_prev_ctx_skips_sfx_numbers_and_single_char_and_respects_standalone_ratio():
    t2s = opencc.OpenCC("t2s")
    s2t = opencc.OpenCC("s2t")

    rows = [
        {"id": "b1", "series": "s1", "canonical_series": "s1", "chapter": "ch1", "lang": "en", "category": "action", "is_sfx": False, "text": "Wait right there!", "ar": "انتظر هناك!"},
        {"id": "b2", "series": "s1", "canonical_series": "s1", "chapter": "ch1", "lang": "en", "category": "action", "is_sfx": True, "text": "BOOM!", "ar": "بوووم!"},
        {"id": "b3", "series": "s1", "canonical_series": "s1", "chapter": "ch1", "lang": "en", "category": "action", "is_sfx": False, "text": "123", "ar": "١٢٣"},
        {"id": "b4", "series": "s1", "canonical_series": "s1", "chapter": "ch1", "lang": "en", "category": "action", "is_sfx": False, "text": "A", "ar": "أ"},
        {"id": "b5", "series": "s1", "canonical_series": "s1", "chapter": "ch1", "lang": "en", "category": "action", "is_sfx": False, "text": "I am coming now.", "ar": "أنا قادم الآن."},
    ]

    recs_ctx, _, _ = fmt.format_split(
        "train", rows, {}, ctx_window=2, max_ctx_chars=180,
        standalone_ratio=0.0, zh_script_balance=0.5, seed=42, t2s=t2s, s2t=s2t,
    )
    b5_prompt = recs_ctx[4]["messages"][0]["content"]
    assert "Wait right there!" in b5_prompt
    assert "BOOM!" not in b5_prompt
    assert "123" not in b5_prompt
    assert "\nA\n" not in b5_prompt

    # standalone_ratio = 1.0 -> zero rows have context
    recs_solo, _, stats_solo = fmt.format_split(
        "train", rows, {}, ctx_window=2, max_ctx_chars=180,
        standalone_ratio=1.0, zh_script_balance=0.5, seed=42, t2s=t2s, s2t=s2t,
    )
    assert stats_solo["has_ctx"] == 0
    assert all(not r["meta"]["has_ctx"] for r in recs_solo)

    # standalone_ratio = 0.30 on 200 bubbles should be near 30% standalone
    many_rows = [
        {"id": f"b{i}", "series": "s1", "canonical_series": "s1", "chapter": "ch1", "lang": "en", "category": "action", "is_sfx": False, "text": f"Dialogue line number {i}.", "ar": f"سطر حوار رقم {i}."}
        for i in range(200)
    ]
    _, _, stats_30 = fmt.format_split(
        "train", many_rows, {}, ctx_window=2, max_ctx_chars=180,
        standalone_ratio=0.30, zh_script_balance=0.5, seed=42, t2s=t2s, s2t=s2t,
    )
    solo_frac = stats_30["standalone"] / stats_30["output_rows"]
    assert 0.20 <= solo_frac <= 0.42


def test_exact_prompt_parity_with_translator_and_novel_token_cap():
    t2s = opencc.OpenCC("t2s")
    s2t = opencc.OpenCC("s2t")

    glossary = {
        "Alice": {"ar": "أليس", "gender": "female"},
        "Bob": {"ar": "بوب", "gender": "male"},
    }
    rows = [
        {"id": "b1", "series": "en_s", "canonical_series": "en_s", "chapter": "ch1", "lang": "en", "category": "drama", "is_sfx": False, "text": "Where did Alice go?", "ar": "أين ذهبت أليس؟"},
        {"id": "b2", "series": "en_s", "canonical_series": "en_s", "chapter": "ch1", "lang": "en", "category": "drama", "is_sfx": False, "text": "Alice met Bob.", "ar": "أليس قابلت بوب."},
    ]
    recs, _, _ = fmt.format_split(
        "train", rows, {"en_s": glossary}, ctx_window=2, max_ctx_chars=180,
        standalone_ratio=0.0, zh_script_balance=0.5, seed=1, t2s=t2s, s2t=s2t,
    )
    expected_b1 = build_hy_mt_prompt(
        "Where did Alice go?", [], max_ctx_chars=180, glossary=glossary, force_unified_prefix=True
    )
    expected_b2 = build_hy_mt_prompt(
        "Alice met Bob.", ["Where did Alice go?"], max_ctx_chars=180, glossary=glossary, force_unified_prefix=True
    )
    assert recs[0]["messages"][0]["content"] == expected_b1
    assert recs[1]["messages"][0]["content"] == expected_b2
    assert "Alice -> أليس (أنثى)" in expected_b2
    assert "Bob -> بوب (ذكر)" in expected_b2

    # Novel cap keeps user + assistant <= 2048 estimated tokens
    long_prev = "This is a long narrative paragraph about the stormy sea and the ship sailing through dark waves. " * 25
    cur_para = "He stood at the bow and stared into the fog."
    novel_rows = [
        {"id": "n1", "series": "en_novel_test", "canonical_series": "novel_test", "chapter": "ch1", "lang": "en", "category": "drama", "is_sfx": False, "text": long_prev.strip(), "ar": "فقرة عربية طويلة عن البحر العاصف. " * 15},
        {"id": "n2", "series": "en_novel_test", "canonical_series": "novel_test", "chapter": "ch1", "lang": "en", "category": "drama", "is_sfx": False, "text": cur_para, "ar": "وقف عند المقدمة وحدّق في الضباب."},
    ]
    n_recs, _, n_stats = fmt.format_split(
        "train", novel_rows, {}, ctx_window=2, max_ctx_chars=180,
        standalone_ratio=0.0, zh_script_balance=0.5, seed=1, t2s=t2s, s2t=s2t,
    )
    assert n_recs[1]["meta"]["is_novel"] is True
    assert n_stats["novel_tokens"]["max"] <= 2048
    assert n_stats["novel_overflow_count"] == 0


def test_end_to_end_cli_dry_run_and_write(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    g_root = tmp_path / "glossaries"
    in_dir.mkdir()
    (g_root / "batch_01" / "train_zh").mkdir(parents=True)
    (g_root / "batch_01" / "val_kr").mkdir(parents=True)

    (g_root / "batch_01" / "train_zh" / "glossary.json").write_text(
        json.dumps(
            {
                "series": "train_zh",
                "genre_tone": "murim",
                "characters": [{"src": "張三", "aliases": ["三"], "ar": "تشانغ سان", "gender": "M"}],
                "places_orgs": [],
                "terms_skills": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    train_rows = [
        {"id": "p1_b1", "series": "train_zh", "canonical_series": "train_zh", "chapter": "ch1", "lang": "zh", "category": "murim", "is_sfx": False, "text": "張三你好嗎？", "ar": "مرحبا تشانغ سان، كيف حالك؟"},
        {"id": "p1_b2", "series": "train_zh", "canonical_series": "train_zh", "chapter": "ch1", "lang": "zh", "category": "murim", "is_sfx": False, "text": "我很好。", "ar": "أنا بخير جداً."},
        {"id": "p1_b3", "series": "train_zh", "canonical_series": "train_zh", "chapter": "ch1", "lang": "zh", "category": "murim", "is_sfx": False, "text": "leak", "ar": "BAD_NO_AR"},
    ]
    val_rows = [
        {"id": "p1_b1", "series": "val_kr", "canonical_series": "val_kr", "chapter": "ch1", "lang": "kr", "category": "drama", "is_sfx": False, "text": "안녕하세요.", "ar": "مرحبًا."},
    ]
    (in_dir / "train_sft.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in train_rows) + "\n", encoding="utf-8"
    )
    (in_dir / "val_sft.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in val_rows) + "\n", encoding="utf-8"
    )

    base_args = [
        "--input-dir", str(in_dir),
        "--output-dir", str(out_dir),
        "--glossary-root", str(g_root),
        "--standalone-ratio", "0.0",
        "--seed", "42",
    ]
    assert fmt.main(base_args + ["--dry-run"]) == 0
    assert not out_dir.exists()

    assert fmt.main(base_args) == 0
    for fname in ("train_chat.jsonl", "val_chat.jsonl", "dropped_pre_sft.jsonl", "sft_format_report.md"):
        assert (out_dir / fname).exists()

    train_out = [json.loads(l) for l in (out_dir / "train_chat.jsonl").read_text(encoding="utf-8").splitlines()]
    dropped_out = [json.loads(l) for l in (out_dir / "dropped_pre_sft.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(train_out) == 2
    assert len(dropped_out) == 1
    assert dropped_out[0]["drop_reason"] == "no_arabic_in_ar"
    assert train_out[1]["messages"][1]["content"] == "أنا بخير جدًا."
    assert train_out[0]["meta"]["has_glossary"] is True

    # Overlapping canonical_series must fail loudly
    bad_val = [dict(val_rows[0], canonical_series="train_zh")]
    (in_dir / "val_sft.jsonl").write_text(json.dumps(bad_val[0], ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="canonical_series overlap"):
        fmt.main(base_args)
