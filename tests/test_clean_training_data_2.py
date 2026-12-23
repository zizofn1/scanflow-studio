"""Offline unit & integration tests for scripts/clean_training_data_2.py."""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import clean_training_data_2 as ct2  # noqa: E402


def _write_chapter(base: pathlib.Path, batch: str, series: str, ch: str, items: list, category: str = "action", lang: str = "en") -> None:
    sdir = base / batch / series
    sdir.mkdir(parents=True, exist_ok=True)
    info = sdir / "_info.json"
    if not info.exists():
        info.write_text(json.dumps({"series_folder": series, "category": category, "lang": lang}), encoding="utf-8")
    (sdir / f"{ch}.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")


def _mk_item(idx: int, text: str, ar: str, lang: str = "en", page: int = 1) -> dict:
    return {"id": f"p{page:03d}_b{idx:02d}", "page": page, "lang": lang, "text": text, "ar": ar}


def _make_args(input_root: pathlib.Path, output_dir: pathlib.Path, **overrides):
    defaults = dict(
        input_root=str(input_root),
        batches="1",
        output_dir=str(output_dir),
        min_zh=2,
        min_kr=2,
        min_en=2,
        sfx_cap_per_item=8,
        sfx_max_share=0.05,
        short_cap_per_item=5,
        tiny_chapter_min_valid=3,
        dry_run=False,
        write_clean_chapters=False,
        seed=42,
    )
    defaults.update(overrides)
    import argparse
    return argparse.Namespace(**defaults)


def test_short_valid_dialogue_preserved_and_sensitivity_stats(tmp_path: pathlib.Path):
    inp = tmp_path / "in"
    out = tmp_path / "out"
    items_zh = [
        _mk_item(1, "誰", "من", "zh"),
        _mk_item(2, "好", "حسنًا", "zh"),
        _mk_item(3, "快走吧", "أسرع ولنرحل", "zh"),
        _mk_item(4, "你到底想幹嘛啊？", "ماذا تريد أن تفعل بحق السماء؟", "zh"),
        _mk_item(5, "啊", "آه", "zh"),  # 1-char not in whitelist -> dropped unless SFX? (啊 is SFX? Wait: use non-SFX 1-char)
        _mk_item(6, "丁", "دينغ", "zh"),  # 1-char non-whitelist -> too_short_zh
    ]
    items_kr = [
        _mk_item(1, "끝", "انتهى", "kr"),
        _mk_item(2, "네", "نعم", "kr"),
        _mk_item(3, "아니", "لا", "kr"),
        _mk_item(4, "그래", "حسنًا", "kr"),
        _mk_item(5, "가", "اذهب", "kr"),  # 1-char non-whitelist -> too_short_kr
    ]
    items_en = [
        _mk_item(1, "NO", "لا", "en"),
        _mk_item(2, "OK", "حسنًا", "en"),
        _mk_item(3, "HI", "مرحبًا", "en"),
        _mk_item(4, "XZ", "إكس", "en"),  # 2-char non-word -> short_en_nonword
        _mk_item(5, "What are you doing here?", "ماذا تفعل هنا؟", "en"),
    ]
    _write_chapter(inp, "batch_01", "s_zh", "ch01", items_zh, lang="zh")
    _write_chapter(inp, "batch_01", "s_kr", "ch01", items_kr, lang="kr")
    _write_chapter(inp, "batch_01", "s_en", "ch01", items_en, lang="en")

    train, val, dropped, stats = ct2.run_pipeline(_make_args(inp, out, tiny_chapter_min_valid=2))
    kept_texts = {r.text for r in train + val}

    assert {"誰", "好", "快走吧", "끝", "네", "아니", "그래", "NO", "OK", "HI"}.issubset(kept_texts)
    assert "丁" not in kept_texts
    assert "가" not in kept_texts
    assert "XZ" not in kept_texts

    drop_reasons = {d.text: d.reason for d in dropped}
    assert drop_reasons["丁"] == "too_short_zh"
    assert drop_reasons["가"] == "too_short_kr"
    assert drop_reasons["XZ"] == "short_en_nonword"

    # Sensitivity counts populated for < 4, < 6, < 8
    assert stats.sensitivity_counts[8]["zh"] >= 3
    assert stats.sensitivity_counts[8]["kr"] >= 4
    assert stats.sensitivity_counts[8]["en"] >= 3
    assert len(stats.sensitivity_examples_8["kr"]) >= 1


def test_prefix_dedupe_bluechair_style(tmp_path: pathlib.Path):
    inp = tmp_path / "in"
    out = tmp_path / "out"
    shared = [_mk_item(i, f"Shared dialogue line number {i}!", f"سطر حوار مشترك رقم {i}!", "en") for i in range(1, 26)]
    ch1 = shared + [_mk_item(26, "Unique ending chapter one!", "نهاية فريدة للفصل الأول!", "en")]
    ch2 = shared + [
        _mk_item(26, "Unique tail A chapter two!", "ذيل فريد أ للفصل الثاني!", "en"),
        _mk_item(27, "Unique tail B chapter two!", "ذيل فريد ب للفصل الثاني!", "en"),
        _mk_item(28, "Unique tail C chapter two!", "ذيل فريد ج للفصل الثاني!", "en"),
    ]
    _write_chapter(inp, "batch_01", "bluechair", "ch01", ch1, lang="en")
    _write_chapter(inp, "batch_01", "bluechair", "ch02", ch2, lang="en")

    train, val, dropped, stats = ct2.run_pipeline(_make_args(inp, out, tiny_chapter_min_valid=2))
    assert len(stats.prefix_dedupes) == 1
    assert stats.prefix_dedupes[0] == ("bluechair", "ch01", "ch02", 25)
    assert stats.dropped_by_reason["chapter_prefix_duplicate"] == 25

    kept_texts = {r.text for r in train + val}
    assert "Unique ending chapter one!" in kept_texts
    assert "Unique tail A chapter two!" in kept_texts
    assert "Unique tail C chapter two!" in kept_texts


def test_consecutive_burst_and_global_exact_dedupe(tmp_path: pathlib.Path):
    inp = tmp_path / "in"
    out = tmp_path / "out"
    items = [
        _mk_item(1, "I'M SORRY", "أنا آسف", "en"),
        _mk_item(2, "I'M SORRY", "أنا آسف", "en"),
        _mk_item(3, "I'M SORRY", "أنا آسف", "en"),
        _mk_item(4, "Let's move forward together.", "لنتقدم معًا إلى الأمام.", "en"),
        _mk_item(5, "Wait a second!", "انتظر لحظة!", "en"),
    ]
    items_ch2 = [
        _mk_item(1, "Let's move forward together.", "لنتقدم معًا إلى الأمام.", "en"),
        _mk_item(2, "Wait a second!", "انتظر لحظة!", "en"),
        _mk_item(3, "A brand new sentence here.", "جملة جديدة تمامًا هنا.", "en"),
        _mk_item(4, "Another original line.", "سطر أصلي آخر.", "en"),
    ]
    _write_chapter(inp, "batch_01", "ser1", "ch01", items, lang="en")
    _write_chapter(inp, "batch_01", "ser1", "ch02", items_ch2, lang="en")

    train, val, dropped, stats = ct2.run_pipeline(_make_args(inp, out, tiny_chapter_min_valid=2))
    assert stats.dropped_by_reason["consecutive_burst_duplicate"] == 2
    assert stats.dropped_by_reason["global_exact_duplicate"] == 2

    kept_texts = [r.text for r in train + val]
    assert kept_texts.count("I'M SORRY") == 1
    assert kept_texts.count("Let's move forward together.") == 1


def test_sfx_per_item_and_max_share_cap(tmp_path: pathlib.Path):
    inp = tmp_path / "in"
    out = tmp_path / "out"
    items = []
    # 12 distinct Arabic variants of HUFF (so exact dedupe doesn't collapse them)
    for i in range(1, 13):
        items.append(_mk_item(i, "HUFF", f"لهث رقم {i}", "en", page=i))
    # 10 different SFX words
    for j, w in enumerate(["BAM", "WHAM", "THUD", "SPLASH", "BOOM", "CRASH", "ZAP", "WHOOSH", "SHING", "CRACK"], start=1):
        items.append(_mk_item(100 + j, w, f"صوت مؤثر {j}", "en", page=j))
    # 60 normal dialogue lines -> 5% share allows floor(60 * 0.05 / 0.95) = 3 SFX
    for k in range(1, 61):
        items.append(_mk_item(200 + k, f"This is normal dialogue line {k} in the story.", f"هذا حوار عادي رقم {k} في القصة.", "en", page=1))

    _write_chapter(inp, "batch_01", "sfx_test", "ch01", items, lang="en")
    train, val, dropped, stats = ct2.run_pipeline(
        _make_args(inp, out, sfx_cap_per_item=3, sfx_max_share=0.05, tiny_chapter_min_valid=5)
    )
    assert stats.dropped_by_reason["sfx_per_item_cap"] == 9  # 12 - 3
    assert stats.sfx_kept_count <= 3
    assert stats.dropped_by_reason["sfx_max_share_cap"] > 0


def test_credits_ui_leaks_and_authors_note(tmp_path: pathlib.Path):
    inp = tmp_path / "in"
    out = tmp_path / "out"
    mixed_items = [
        _mk_item(1, "Join us on Discord https://discord.gg/abc", "انضموا إلينا على ديسكورد", "en", page=1),
        _mk_item(2, "STORY/ART: Someone", "القصة والرسم: شخص", "en", page=1),
        _mk_item(3, "SOL", "سول", "en", page=2),
        _mk_item(4, "LED", "ليد", "en", page=2),
        _mk_item(5, "DCS", "دي سي إس", "en", page=2),
        _mk_item(6, "ABZ", "إي بي زد", "en", page=2),
        _mk_item(7, "I cannot translate this content.", "I cannot translate this content.", "en", page=3),
        _mk_item(8, "He spoke softly.", "تحدث بصوت هادئ 가나다", "en", page=3),
        _mk_item(9, "She smiled back.", "ابتسمت له very long latin phrase here", "en", page=3),
        _mk_item(10, "Finally we arrived at the gate.", "أخيرًا وصلنا إلى البوابة.", "en", page=4),
        _mk_item(11, "Hold on, I hear footsteps!", "انتظر، أسمع خطوات!", "en", page=4),
        _mk_item(12, "Are you ready for the test?", "هل أنت مستعد للاختبار؟", "en", page=4),
        _mk_item(13, "Let's check the map first.", "دعنا نتفقد الخريطة أولًا.", "en", page=4),
    ]
    authors_note = [
        _mk_item(1, "I came up with this comic in middle school.", "ابتكرت هذه القصة في الإعدادية.", "en"),
        _mk_item(2, "Some characters were created on Neopets and Tumblr.", "بعض الشخصيات من نيوبيتس وتمبلر.", "en"),
        _mk_item(3, "Thanks for funding the plush on Kickstarter and Patreon!", "شكرًا لتمويل الدمية على كيك ستارتر!", "en"),
        _mk_item(4, "Join our Discord for my next project!", "انضموا لديسكورد من أجل مشروعي القادم!", "en"),
    ]
    tiny_ch = [
        _mk_item(1, "Thanks for reading!", "شكرًا للقراءة!", "en"),
        _mk_item(2, "Only one real line survives.", "سطر حقيقي واحد فقط.", "en"),
    ]
    _write_chapter(inp, "batch_01", "noise_ser", "ch01", mixed_items, lang="en")
    _write_chapter(inp, "batch_01", "noise_ser", "ch02", authors_note, lang="en")
    _write_chapter(inp, "batch_01", "noise_ser", "ch03", tiny_ch, lang="en")

    train, val, dropped, stats = ct2.run_pipeline(_make_args(inp, out, tiny_chapter_min_valid=3))
    kept_texts = {r.text for r in train + val}
    assert "Finally we arrived at the gate." in kept_texts
    assert "Join us on Discord https://discord.gg/abc" not in kept_texts
    assert "STORY/ART: Someone" not in kept_texts
    assert "SOL" not in kept_texts
    assert "ABZ" not in kept_texts
    assert "He spoke softly." not in kept_texts
    assert "She smiled back." not in kept_texts
    assert stats.dropped_by_reason["authors_note_chapter"] == 4
    assert stats.dropped_by_reason["tiny_chapter"] == 1
    assert stats.dropped_by_reason["foreign_script_leak_ar"] >= 1
    assert stats.dropped_by_reason["latin_leak_ar"] >= 1


def test_twin_series_zero_leakage_and_exports(tmp_path: pathlib.Path):
    inp = tmp_path / "in"
    out = tmp_path / "out"

    series_specs = [
        ("absolute_sword_sense", "kr", "murim"),
        ("en_absolute_sword_sense", "en", "murim"),
        ("greatest_estate_developer_kr", "kr", "fantasy"),
        ("greatest_estate_developer_zh", "zh", "fantasy"),
        ("solo_series_a", "kr", "action"),
        ("solo_series_b", "en", "action"),
        ("solo_series_c", "zh", "action"),
        ("solo_series_d", "en", "drama"),
        ("solo_series_e", "kr", "drama"),
        ("solo_series_f", "zh", "drama"),
    ]
    for sname, lang, cat in series_specs:
        items = [
            _mk_item(i, f"Dialogue {sname} line {i}!", f"حوار {sname} سطر {i}!", lang=lang)
            for i in range(1, 6)
        ]
        _write_chapter(inp, "batch_01", sname, "ch01", items, category=cat, lang=lang)

    args = _make_args(inp, out, write_clean_chapters=True, tiny_chapter_min_valid=2)
    train, val, dropped, stats = ct2.run_pipeline(args)
    report_md = ct2.render_report(stats, args)
    ct2.write_outputs(out, train, val, dropped, report_md, write_clean_chapters=True)

    assert stats.split_summary["overlap"] == 0
    train_canons = {r.canonical_series for r in train}
    val_canons = {r.canonical_series for r in val}
    assert train_canons.isdisjoint(val_canons)

    # Check twin groups kept together
    twin_map = {ck: split for ck, _folders, split in stats.twin_groups}
    assert "absolute_sword_sense" in twin_map
    assert "greatest_estate_developer" in twin_map

    # Check expected export files exist
    for fname in (
        "train_sft.jsonl",
        "val_sft.jsonl",
        "pairs_train.jsonl",
        "pairs_train_kr.jsonl",
        "pairs_train_zh.jsonl",
        "pairs_train_en.jsonl",
        "dropped_audit.jsonl",
        "cleaning_report.md",
    ):
        assert (out / fname).exists(), f"Missing {fname}"
    assert (out / "chapters").is_dir()
