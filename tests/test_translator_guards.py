"""Offline unit tests for translator.py guards (leaks, bleed, SFX, repetition, batch parsing)."""

import translator as tr


def test_has_foreign_leak():
    assert tr.has_foreign_leak("مرحبا 안녕", src_text="안녕") is True
    assert tr.has_foreign_leak("مرحبا 你好", src_text="你好") is True
    assert tr.has_foreign_leak("مرحبا hello", src_text="안녕") is True
    assert tr.has_foreign_leak("تفعيل System", src_text="System 활성화") is False
    assert tr.has_foreign_leak("مرحباً بك في العالم الجديد!", src_text="환영합니다") is False


def test_looks_like_leak():
    huge = "كلمة " * 40
    assert tr.looks_like_leak("hi", huge, used_ctx=False, lang="en") is False
    assert tr.looks_like_leak("응", huge, used_ctx=True, lang="kr") is True
    assert tr.looks_like_leak("嗯", huge, used_ctx=True, lang="cn") is True
    assert tr.looks_like_leak("go", huge, used_ctx=True, lang="en") is True
    assert tr.looks_like_leak("안녕하세요 여러분", "مرحباً بكم جميعاً", used_ctx=True, lang="kr") is False


def test_has_context_bleed():
    # Identical source should not count as context bleed
    assert (
        tr.has_context_bleed(
            "مرحباً بك في هذه المدينة الكبيرة",
            "مرحباً بك في هذه المدينة الكبيرة",
            prev_src="Hello",
            cur_src="Hello",
        )
        is False
    )

    # 3-word prefix copied from prev_ar
    assert (
        tr.has_context_bleed(
            "سأذهب إلى المدرسة غداً صباحاً",
            "سأذهب إلى المدرسة ولكنني متعب جداً",
            prev_src="A",
            cur_src="B",
        )
        is True
    )

    # Contiguous 3-word span (>= 15 chars) inside cur_ar
    assert (
        tr.has_context_bleed(
            "نعم، القائد السامي أمرنا بذلك",
            "أظن أن القائد السامي أمرنا بالرحيل فوراً",
            prev_src="A",
            cur_src="B",
        )
        is True
    )

    # Paraphrased overlap (>= 60% of len>=4 words in longer cur_ar)
    assert (
        tr.has_context_bleed(
            "المعركة الحاسمة ستبدأ عند الفجر القريب",
            "أعتقد أن المعركة الحاسمة قد ستبدأ قريباً جداً عند الفجر المنتظر",
            prev_src="A",
            cur_src="B",
        )
        is True
    )

    # Unrelated Arabic sentences
    assert (
        tr.has_context_bleed(
            "السماء تمطر بغزارة اليوم",
            "لماذا لم تحضر الكتاب معك؟",
            prev_src="A",
            cur_src="B",
        )
        is False
    )


def test_runaway_repetition_detection_and_collapse():
    assert tr.has_runaway_repetition("آاااااااه!") is True
    assert tr.collapse_repeated_chars("آاااااااه!", keep=3) == "آاااه!"
    assert tr.has_runaway_repetition("مرحبا") is False


def test_sfx_matching_and_llm_bypass():
    assert tr.match_sfx("쿵!") == "بوم!"
    assert tr.match_sfx("轰...") == "بوووم!"
    assert tr.match_sfx("BOOM!") == "بوووم!"
    assert tr.match_sfx('"ugh"') == "“أوغ...”"
    assert tr.match_sfx("안녕하세요") is None

    res_sfx = tr.translate_one_instrumented(
        pool=None, idx=1, src_text="쿵!", prev_ctx=[], lang="kr", use_context=False, max_ctx_chars=0
    )
    assert res_sfx["ar"] == "بوم!"
    assert res_sfx["bypassed"] is True

    res_punct = tr.translate_one_instrumented(
        pool=None, idx=2, src_text="...?!", prev_ctx=[], lang="kr", use_context=False, max_ctx_chars=0
    )
    assert res_punct["ar"] == "...?!"
    assert res_punct["bypassed"] is True


def test_parse_numbered_batch_validation():
    assert tr.parse_numbered_batch("[1] أول\n2. ثاني\n3) ثالث", 3) == {
        0: "أول",
        1: "ثاني",
        2: "ثالث",
    }

    # Missing #2 leaves a gap instead of shifting #3 into slot 1
    assert tr.parse_numbered_batch("[1] أول\n[3] ثالث", 3) == {0: "أول", 2: "ثالث"}

    # Duplicate #1 invalidates slot 0
    dup = tr.parse_numbered_batch("1. أ\n1. ب\n2. ج", 2)
    assert 0 not in dup
    assert dup[1] == "ج"

    # Out-of-range indices are ignored
    assert tr.parse_numbered_batch("0. صفر\n1. واحد\n3. ثلاثة", 2) == {0: "واحد"}

    # Unnumbered fallback allowed only for single-item batches
    assert tr.parse_numbered_batch("مرحبا", 1) == {0: "مرحبا"}
    assert tr.parse_numbered_batch("أول\nثاني", 2) == {}
    assert tr.parse_numbered_batch("1. واحد", 0) == {}
