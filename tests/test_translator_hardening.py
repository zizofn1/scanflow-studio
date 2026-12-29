"""Tests for Batch 2 (v1.34.3) translator.py hardening."""

from unittest.mock import MagicMock

import translator as tr


def test_has_foreign_leak_extended_scripts_and_acronyms():
    # New scripts
    assert tr.has_foreign_leak("مرحبا ㄱㄴ") is True
    assert tr.has_foreign_leak("مرحبا こんにちは") is True
    assert tr.has_foreign_leak("مرحبا привет") is True
    assert tr.has_foreign_leak("مرحبا สวัสดี") is True
    # Preserved acronyms
    assert tr.has_foreign_leak("أصبح CEO الشركة") is False
    assert tr.has_foreign_leak("نقاط EXP زادت") is False
    assert tr.has_foreign_leak("هو MVP المباراة") is False
    # Unknown Latin word not in src_text
    assert tr.has_foreign_leak("مرحبا banana", src_text="안녕") is True
    # Glossary target allowed even if Latin
    glossary = {"Sword Art": {"ar": "Sword Art"}}
    assert tr.has_foreign_leak("مهارة Sword Art", src_text="Use Sword Art", glossary=glossary) is False


def test_prompt_echo_word_loop_and_length_anomaly():
    assert tr.has_prompt_echo("术语参考：مرحبا") is True
    assert tr.has_prompt_echo("目标文本：اختبار") is True
    assert tr.has_prompt_echo("مرحبا يا صديقي") is False

    assert tr.has_word_loop("نعم نعم نعم نعم") is True
    assert tr.has_word_loop("لا لا بأس لا بأس لا بأس") is True
    assert tr.has_word_loop("نعم لقد فهمت ذلك جيدا") is False

    assert tr.has_severe_length_anomaly("This is a very long sentence that definitely should not vanish", "نعم", "en") is True
    assert tr.has_severe_length_anomaly("Hello there!", "كلمة " * 30, "en") is True
    assert tr.has_severe_length_anomaly("Hello there!", "مرحبا بك هناك!", "en") is False


def test_unmask_censored_english_extended():
    assert tr.unmask_censored_english("f@#k this sh@t") == "fuck this shit"
    assert tr.unmask_censored_english("b*tch d@mn bast*rd") == "bitch damn bastard"


def test_arabic_sanitizer_and_clean_output():
    assert tr.clean_output("<think>internal</think><|im_end|>الترجمة: مرحبا،، يا صديقي") == "مرحبا، يا صديقي"
    assert tr.clean_output("الإله العظيم") == "السيد العظيم"
    assert tr.clean_output("اذهب إلى الجحيم") == "اذهب إلى الهاوية"
    assert tr.clean_output("تبت للهاوية") == "تبت للهاوية"
    assert tr.clean_output("اذهب للجحيم") == "اذهب للهاوية"
    assert tr.clean_output("والله والحمد لله") == "والله والحمد لله"
    assert tr.clean_output("بالله عليك يا الله") == "بالله عليك يا الله"


def test_translate_one_bypasses_stale_tm_on_glossary_mismatch():
    glossary = {"Jiwoo": {"ar": "جيوو", "gender": "male"}}
    key = tr.tm_key("en", "Jiwoo is here", model="m1")
    tm_cache = {key: tr.make_tm_entry("Jiwoo is here", "أحمد هنا", lang="en", model="m1")}

    pool = MagicMock()
    pool.post_json.return_value = {
        "choices": [{"message": {"content": "جيوو هنا"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        "timings": {},
    }

    res = tr.translate_one_instrumented(
        pool, 0, "Jiwoo is here", [], "en", False, 180, glossary, tm_cache, None, model="m1"
    )
    assert res["cache_hit"] is False
    assert res["ar"] == "جيوو هنا"
    assert res["needs_review"] is False
    assert pool.post_json.call_count == 1


def test_translate_one_retries_on_echo_and_sets_review_reason():
    pool = MagicMock()
    pool.post_json.side_effect = [
        {"choices": [{"message": {"content": "术语参考：مرحبا"}}], "usage": {}, "timings": {}},
        {"choices": [{"message": {"content": "术语参考：مرحبا"}}], "usage": {}, "timings": {}},
    ]

    res = tr.translate_one_instrumented(pool, 0, "Hello friend", [], "en", False, 180)
    assert res["leak_retried"] is True
    assert res["needs_review"] is True
    assert res["review_reason"] == "prompt_echo"
    assert pool.post_json.call_count == 2


def test_translate_one_targeted_glossary_retry():
    glossary = {"Kayden": {"ar": "كايدن", "gender": "male"}}
    pool = MagicMock()
    pool.post_json.side_effect = [
        {"choices": [{"message": {"content": "إنه قوي جدا"}}], "usage": {}, "timings": {}},
        {"choices": [{"message": {"content": "كايدن قوي جدا"}}], "usage": {}, "timings": {}},
    ]

    res = tr.translate_one_instrumented(pool, 0, "Kayden is very strong", [], "en", False, 180, glossary)
    assert res["leak_retried"] is True
    assert res["ar"] == "كايدن قوي جدا"
    assert res["needs_review"] is False
    assert pool.post_json.call_count == 2
