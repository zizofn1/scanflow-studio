#!/usr/bin/env python3
"""Generate realistic machine-translation / manhwa-translation errors in a new `bad_ar` field.

Preserves `gt_ar` and all existing fields in `hard_8k_for_gt.jsonl`.
Uses a deterministic, rule-based set of Arabic MT corruption transforms:
  1. Gender flip (pronouns, suffixes, verbs, adjectives)
  2. Honorific / genre mistranslation (murim, fantasy, rofan, modern drama)
  3. Robotic / literal MT calques & analytic future / redundant pronouns
  4. Diacritic / orthography / punctuation degradation
  5. Guaranteed deterministic fallback so 100% of rows have `bad_ar != ar`
"""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import random
import re
import shutil
import sys
from typing import Callable, List, Tuple

# Arabic diacritics (tashkeel / tanwin / tatweel)
DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")

# Word-boundary helper for Arabic (since \b can be flaky with diacritics/punctuation)
AR_BOUND_L = r"(?<![\u0600-\u06FF])"
AR_BOUND_R = r"(?![\u0600-\u06FF])"


def _compile_pairs(pairs: List[Tuple[str, str]]) -> List[Tuple[re.Pattern[str], str]]:
    compiled = []
    for src, dst in pairs:
        pat = re.compile(AR_BOUND_L + re.escape(src) + AR_BOUND_R)
        compiled.append((pat, dst))
    return compiled


# 1. Gender flips (bidirectional where appropriate, longest first)
GENDER_PAIRS = _compile_pairs([
    # 2nd-person pronouns & kasra markers
    ("أنتِ", "أنت"),
    ("أنتَ", "أنتِ"),
    ("إليكِ", "إليك"),
    ("عليكِ", "عليك"),
    ("معكِ", "معك"),
    ("منكِ", "منك"),
    ("فيكِ", "فيك"),
    ("عنكِ", "عنك"),
    ("لكِ", "لك"),
    ("بكِ", "بك"),
    # 3rd-person pronouns & particles
    ("إنها", "إنه"),
    ("أنها", "أنه"),
    ("كأنها", "كأنه"),
    ("لأنها", "لأنه"),
    ("إنهم", "إنهن"),
    ("هي", "هو"),
    ("هو", "هي"),
    ("لها", "له"),
    ("بها", "به"),
    ("معها", "معه"),
    ("منها", "منه"),
    ("عليها", "عليه"),
    ("إليها", "إليه"),
    ("فيها", "فيه"),
    ("عنها", "عنه"),
    ("وهي", "وهو"),
    ("وهو", "وهي"),
    # Common 2nd-person fem <-> masc verbs
    ("تريدين", "تريد"),
    ("تعلمين", "تعلم"),
    ("تعرفين", "تعرف"),
    ("تستطيعين", "تستطيع"),
    ("تقولين", "تقول"),
    ("تفعلين", "تفعل"),
    ("تعتقدين", "تعتقد"),
    ("تظنين", "تظن"),
    ("تفهمين", "تفهم"),
    ("تشعرين", "تشعر"),
    ("تبدين", "تبدو"),
    ("تذهبين", "تذهب"),
    ("تأتين", "تأتي"),
    ("تحبين", "تحب"),
    ("تكرهين", "تكره"),
    ("تسمعين", "تسمع"),
    ("ترين", "ترى"),
    ("تملكين", "تملك"),
    ("تعيشين", "تعيش"),
    ("تموتين", "تموت"),
    ("تنظرين", "تنظر"),
    ("تبحثين", "تبحث"),
    ("تنتظرين", "تنتظر"),
    ("تتحدثين", "تتحدث"),
    ("تتكلمين", "تتكلم"),
    ("تحاولين", "تحاول"),
    ("تحتاجين", "تحتاج"),
    ("تتذكرين", "تتذكر"),
    ("تضحكين", "تضحك"),
    ("تبكين", "تبكي"),
    ("تبتسمين", "تبتسم"),
    ("تخافين", "تخاف"),
    ("تخططين", "تخطط"),
    ("تتوقفين", "تتوقف"),
    ("تسيطرين", "تسيطر"),
    ("تستمعين", "تستمع"),
    ("تستعدين", "تستعد"),
    ("تتوقعين", "تتوقع"),
    ("تطالبين", "تطالب"),
    ("تواعدين", "تواعد"),
    ("تساعدين", "تساعد"),
    ("تعانين", "تعاني"),
    ("تبالين", "تبالي"),
    ("تمنيتِ", "تمنيت"),
    ("قلتي", "قلت"),
    ("فعلتي", "فعلت"),
    ("كوني", "كن"),
    ("اذهبي", "اذهب"),
    ("توقفي", "توقف"),
    ("تعالي", "تعال"),
    ("انظري", "انظر"),
    ("اسمعي", "اسمع"),
    ("استمعي", "استمع"),
    ("انتظري", "انتظر"),
    ("اجلسي", "اجلس"),
    ("اهدئي", "اهدأ"),
    ("تحدثي", "تحدث"),
    ("تكلمي", "تكلم"),
    ("أخبريني", "أخبرني"),
    ("اتركيني", "اتركني"),
    ("ساعديني", "ساعدني"),
    ("أعطيني", "أعطني"),
    ("سامحيني", "سامحني"),
    ("تذكريني", "تذكرني"),
    ("لا تقلقي", "لا تقلق"),
    ("لا تخافي", "لا تخف"),
    ("لا تذهبي", "لا تذهب"),
    ("لا تفعلي", "لا تفعل"),
    ("لا تقولي", "لا تقل"),
    ("لا تبكي", "لا تبك"),
    # 3rd-person past/present verbs
    ("كانت", "كان"),
    ("كان", "كانت"),
    ("قالت", "قال"),
    ("قال", "قالت"),
    ("فعلت", "فعل"),
    ("فعل", "فعلت"),
    ("ذهبت", "ذهب"),
    ("ذهب", "ذهبت"),
    ("جاءت", "جاء"),
    ("جاء", "جاءت"),
    ("رأت", "رأى"),
    ("رأى", "رأت"),
    ("علمت", "علم"),
    ("عرفت", "عرف"),
    ("أرادت", "أراد"),
    ("أراد", "أرادت"),
    ("استطاعت", "استطاع"),
    ("استطاع", "استطاعت"),
    ("شعرت", "شعر"),
    ("شعر", "شعرت"),
    ("أصبحت", "أصبح"),
    ("أصبح", "أصبحت"),
    ("صارت", "صار"),
    ("صار", "صارت"),
    ("بدت", "بدا"),
    ("بدا", "بدت"),
    ("تبدو", "يبدو"),
    ("يبدو", "تبدو"),
    ("تحب", "يحب"),
    ("يحب", "تحب"),
    ("تكره", "يكره"),
    ("يكره", "تكره"),
    ("تستطيع", "يستطيع"),
    ("يستطيع", "تستطيع"),
    ("تريد", "يريد"),
    ("يريد", "تريد"),
    ("تعتقد", "يعتقد"),
    ("يعتقد", "تعتقد"),
    ("تقول", "يقول"),
    ("يقول", "تقول"),
    ("تفعل", "يفعل"),
    ("يفعل", "تفعل"),
    ("تعرف", "يعرف"),
    ("يعرف", "تعرف"),
    ("تعلم", "يعلم"),
    ("يعلم", "تعلم"),
    ("تضحك", "يضحك"),
    ("يضحك", "تضحك"),
    ("تبكي", "يبكي"),
    ("يبكي", "تبكي"),
    ("تبتسم", "يبتسم"),
    ("يبتسم", "تبتسم"),
    ("تنتظر", "ينتظر"),
    ("ينتظر", "تنتظر"),
    ("تحاول", "يحاول"),
    ("يحاول", "تحاول"),
    ("تحتاج", "يحتاج"),
    ("يحتاج", "تحتاج"),
    ("تذهب", "يذهب"),
    ("يذهب", "تذهب"),
    ("تأتي", "يأتي"),
    ("يأتي", "تأتي"),
    ("تنظر", "ينظر"),
    ("ينظر", "تنظر"),
    ("تبدو", "يبدو"),
    ("يبدأ", "تبدأ"),
    ("تبدأ", "يبدأ"),
    ("يعود", "تعود"),
    ("تعود", "يعود"),
    ("يظهر", "تظهر"),
    ("تظهر", "يظهر"),
    ("يختفي", "تختفي"),
    ("تختفي", "يختفي"),
    ("يسقط", "تسقط"),
    ("تسقط", "يسقط"),
    ("يموت", "تموت"),
    ("تموت", "يموت"),
    ("يعيش", "تعيش"),
    ("تعيش", "يعيش"),
    ("يحمل", "تحمل"),
    ("تحمل", "يحمل"),
    ("يفكر", "تفكر"),
    ("تفكر", "يفكر"),
    ("يسمع", "تسمع"),
    ("تسمع", "يسمع"),
    ("يشعر", "تشعر"),
    ("تشعر", "يشعر"),
    # Common adjectives
    ("جميلة", "جميل"),
    ("جميل", "جميلة"),
    ("قوية", "قوي"),
    ("قوي", "قوية"),
    ("ضعيفة", "ضعيف"),
    ("ضعيف", "ضعيفة"),
    ("ذكية", "ذكي"),
    ("غبية", "غبي"),
    ("غبي", "غبية"),
    ("رائعة", "رائع"),
    ("رائع", "رائعة"),
    ("مخيفة", "مخيف"),
    ("مخيف", "مخيفة"),
    ("مذهلة", "مذهل"),
    ("لطيفة", "لطيف"),
    ("لطيف", "لطيفة"),
    ("سعيدة", "سعيد"),
    ("سعيد", "سعيدة"),
    ("حزينة", "حزين"),
    ("حزين", "حزينة"),
    ("غاضبة", "غاضب"),
    ("غاضب", "غاضبة"),
    ("خائفة", "خائف"),
    ("خائف", "خائفة"),
    ("متعبة", "متعب"),
    ("متعب", "متعبة"),
    ("ميتة", "ميت"),
    ("ميت", "ميتة"),
    ("وحيدة", "وحيد"),
    ("وحيد", "وحيدة"),
    ("صغيرة", "صغير"),
    ("صغير", "صغيرة"),
    ("كبيرة", "كبير"),
    ("كبير", "كبيرة"),
    ("جديدة", "جديد"),
    ("جديد", "جديدة"),
    ("قديمة", "قديم"),
    ("قديم", "قديمة"),
    ("خطيرة", "خطير"),
    ("خطير", "خطيرة"),
    ("مجنونة", "مجنون"),
    ("مجنون", "مجنونة"),
    ("مضحكة", "مضحك"),
    ("مضحك", "مضحكة"),
    ("حقيقية", "حقيقي"),
    ("حقيقي", "حقيقية"),
    ("غريبة", "غريب"),
    ("غريب", "غريبة"),
    ("سيئة", "سيء"),
    ("سيء", "سيئة"),
    ("جيدة", "جيد"),
    ("جيد", "جيدة"),
    ("مستعدة", "مستعد"),
    ("مستعد", "مستعدة"),
    ("متأكدة", "متأكد"),
    ("متأكد", "متأكدة"),
    ("مخطئة", "مخطئ"),
    ("مخطئ", "مخطئة"),
    ("محقة", "محق"),
    ("محق", "محقة"),
    ("قادرة", "قادر"),
    ("قادر", "قادرة"),
    ("مثيرة", "مثير"),
    ("مهمة", "مهم"),
    ("خاصة", "خاص"),
    ("كاملة", "كامل"),
    ("هادئة", "هادئ"),
    ("هادئ", "هادئة"),
    ("باردة", "بارد"),
    ("بارد", "باردة"),
    ("صادقة", "صادق"),
    ("كاذبة", "كاذب"),
    ("شاردة", "شارد"),
    ("مهذبة", "مهذب"),
    ("بريئة", "بريء"),
    ("نبيلة", "نبيل"),
    ("نبيل", "نبيلة"),
    ("قريبة", "قريب"),
    ("قريب", "قريبة"),
    ("بعيدة", "بعيد"),
    ("بعيد", "بعيدة"),
    ("أنت الوحيد", "أنت الوحيدة"),
    ("أنت الوحيدة", "أنت الوحيد"),
    ("هذه", "هذا"),
    ("هذا", "هذه"),
    ("تلك", "ذلك"),
    ("ذلك", "تلك"),
])

# 2. Honorific & genre mistranslations (murim / fantasy / rofan / modern drama)
HONORIFIC_PAIRS = _compile_pairs([
    # Family / senior / social honorifics
    ("أخي الكبير", "أخ"),
    ("أختي الكبرى", "أخت"),
    ("أختي", "شخص أخت"),
    ("أخي", "شخص أخ"),
    ("السيد الكبير", "الكبير"),
    ("الآنسة الكبيرة", "السيدة الكبيرة"),
    ("جلالتك", "أنت"),
    ("سموك", "أنت"),
    ("سيدي الشاب", "السيد الصغير"),
    ("سيدتي الشابة", "الفتاة"),
    ("يا سيدي", "أيها السيد"),
    ("يا سيدتي", "أيتها المرأة"),
    ("يا آنسة", "يا فتاة"),
    ("السيد", "الرجل"),
    ("السيدة", "المرأة"),
    ("العم", "الرجل الكبير"),
    ("الخالة", "المرأة الكبيرة"),
    ("المعلم الكبير", "المدرس الكبير"),
    ("المعلم", "المدرس"),
    ("الأستاذ", "المعلم"),
    ("التلميذ", "الطالب"),
    ("التلميذة", "الطالبة"),
    ("الأخ الأكبر", "الشخص الأكبر"),
    ("الأخت الكبرى", "الفتاة الأكبر"),
    ("الأخ الأصغر", "الولد الصغير"),
    ("الأخت الصغرى", "الفتاة الصغيرة"),
    ("زعيم الطائفة", "رئيس المجموعة"),
    ("قائد الطائفة", "رئيس المجموعة"),
    ("رئيس الطائفة", "مدير المجموعة"),
    ("زعيم التحالف", "رئيس التحالف"),
    ("الشيخ", "الرجل العجوز"),
    ("الشيوخ", "كبار السن"),
    ("الحكيم", "الشخص الذكي"),
    ("الإمبراطور", "الملك"),
    ("الإمبراطورة", "الملكة"),
    ("الدوق", "الرجل النبيل"),
    ("الدوقة", "المرأة النبيلة"),
    ("الكونت", "النبيل"),
    ("الأمير", "ابن الملك"),
    ("الأميرة", "ابنة الملك"),
    ("الفارس", "الجندي"),
    ("أيها الوغد", "هذا الشخص"),
    ("أيها اللعين", "أيها الشخص السيء"),
    ("أيها الأحمق", "يا غبي"),
    ("أيها الغبي", "يا شخص أحمق"),
    ("يا حقير", "يا شخص سيء"),
    ("أيها الحثالة", "يا قمامة"),
    ("أيها النذل", "يا ولد"),
    # Fantasy / system / murim terms
    ("الوحش", "المونستر"),
    ("الوحوش", "المونسترز"),
    ("المهمة", "الكويست"),
    ("المهام", "الكويستات"),
    ("الزنزانة", "الدنجن"),
    ("الزنازين", "الدنجنات"),
    ("النقابة", "الغيلد"),
    ("الطاقة الداخلية", "القوة الداخلية"),
    ("التشي", "الطاقة"),
    ("المانا", "الطاقة السحرية"),
    ("الهالة", "الضوء"),
    ("البرج", "المبنى العالي"),
    ("فن السيف", "طريقة السيف"),
    ("فنون القتال", "طرق القتال"),
    ("فنون السيف", "طرق السيف"),
    ("عالم الفنون القتالية", "عالم القتال"),
    ("الموريم", "القتال"),
    ("الطائفة الشيطانية", "المجموعة الشريرة"),
    ("الطائفة", "المجموعة"),
    ("السحر", "الماجيك"),
    ("الساحر", "الشخص السحري"),
    ("المهارة", "السكيل"),
    ("المهارات", "السكيلات"),
    ("المستوى", "الليفل"),
    ("الدرجة", "الرينك"),
    ("الحالة", "الستاتوس"),
    ("التعويذة", "الكلمة السحرية"),
    ("الإكسير", "الدواء"),
    ("حبة الدواء", "القرص"),
    ("التدريب", "التمارين"),
    ("الانتقام", "أخذ الحق"),
    ("اللورد", "السيد"),
    ("الصياد", "الشخص الذي يصطاد"),
    ("المبارزة", "القتال بالسيف"),
    ("التنانين", "الدراغونات"),
    ("التنين", "الدراغون"),
    ("الشيطان", "الديمون"),
    ("الشياطين", "الديمونز"),
    ("العفاريت", "الغوبلن"),
    ("اللعنة", "الكلام السيء"),
    ("الروح", "النفس"),
    ("القصر", "البيت الكبير"),
    ("القلعة", "المبنى"),
    ("البطل", "الشخصية الرئيسية"),
    ("الشرير", "الشخص السيء"),
    ("العدو", "الشخص المقابل"),
    ("الرفيق", "الصديق"),
    ("الرفاق", "الأصدقاء"),
    ("النبيل", "الشخص الغني"),
    ("النبلاء", "الأشخاص الأغنياء"),
])

# 3. Robotic / literal MT calques
CALQUE_PAIRS = _compile_pairs([
    # Idioms & stiff connectors
    ("لماذا", "ما السبب الذي يجعل"),
    ("فحسب", "فقط لا غير"),
    ("لا تقلق", "لا تشعر بالقلق"),
    ("آسف", "أنا أشعر بالأسف"),
    ("آسفة", "أنا أشعر بالأسف"),
    ("بالطبع", "بالتأكيد نعم"),
    ("ما هذا", "ما هو هذا الشيء"),
    ("لا أعرف", "أنا لا أعلم ذلك"),
    ("لا أعلم", "أنا لا أعرف ذلك"),
    ("انتظر", "توقف وانتظر"),
    ("مستحيل", "غير ممكن"),
    ("حقًا", "في الحقيقة"),
    ("حقا", "في الحقيقة"),
    ("ربما", "من المحتمل أن"),
    ("بالتأكيد", "بشكل أكيد"),
    ("بالفعل", "في الواقع"),
    ("الآن", "في هذا الوقت"),
    ("مجددًا", "مرة أخرى مجدداً"),
    ("مجددا", "مرة أخرى"),
    ("أخيرًا", "في النهاية"),
    ("أخيرا", "في النهاية"),
    ("سرعان", "بعد وقت قصير"),
    ("لكن", "ولكن مع ذلك"),
    ("إذن", "إذن في هذه الحالة"),
    ("لذلك", "لهذا السبب فإن"),
    ("لأن", "بسبب حقيقة أن"),
    ("يبدو أن", "من الظاهر أن"),
    ("على الأقل", "على أقل تقدير"),
    ("بصراحة", "بكل صراحة"),
    ("مهلًا", "توقف للحظة"),
    ("مهلا", "توقف للحظة"),
    ("هيا", "تعال هيا"),
    ("حسنًا", "جيد إذن"),
    ("حسنا", "جيد إذن"),
    ("شكرًا", "أشكرك كثيراً"),
    ("شكرا", "أشكرك كثيراً"),
    ("أرجوك", "من فضلك أطلب منك"),
    ("من فضلك", "لو سمحت أرجو"),
    ("ما الأمر", "ما هو الأمر الحاصل"),
    ("ماذا تفعل", "ما الذي تقوم بفعله"),
    ("ماذا يحدث", "ما الذي يحدث هنا الآن"),
    ("ماذا تعني", "ما هو المعنى الذي تقصده"),
    ("لا يمكنني", "أنا لا أستطيع أن"),
    ("لا أستطيع", "أنا لست قادراً على أن"),
    ("لا أريد", "أنا لا أرغب في"),
    ("لا أفهم", "أنا لا أفهم هذا الأمر"),
    ("أفهم", "أنا أفهم ذلك"),
    ("أعلم", "أنا أعلم هذا"),
    ("أعرف", "أنا أعرف ذلك"),
    ("أعتقد", "أنا أعتقد"),
    ("أظن", "أنا أظن"),
    ("أريد", "أنا أريد"),
    ("أحتاج", "أنا أحتاج"),
    ("كنت", "أنا كنت"),
    ("سأفعل", "سوف أقوم بفعل"),
    ("كفى", "هذا يكفي الآن"),
    ("توقف", "قم بالتوقف"),
    ("ابتعد", "تحرك بعيداً"),
    ("احذر", "كن حذراً للغاية"),
    ("تعال إلى هنا", "قم بالمجيء إلى هذا المكان"),
    ("إلى أين", "إلى أي مكان"),
    ("كيف يمكن", "بأي طريقة يمكن"),
    ("هل تمزح", "هل تقوم بالمزاح"),
    ("يا إلهي", "يا الله"),
    ("لعنة", "اللعنة على هذا"),
    ("سحقًا", "تباً لهذا الشيء"),
    ("سحقا", "تباً لهذا الشيء"),
    ("رائع", "شيء رائع جداً"),
    ("مذهل", "شيء مدهش حقاً"),
    ("مخيف", "شيء يدعو للخوف"),
    ("مرعب", "شيء مرعب جداً"),
    ("مثير للسخرية", "شيء سخيف جداً"),
    ("مضحك", "شيء مضحك للغاية"),
    ("لا بأس", "ليس هناك مشكلة"),
    ("على أي حال", "في جميع الأحوال"),
    ("مع ذلك", "بالرغم من هذا"),
    ("من أجل", "بسبب الهدف من"),
    ("مثل هذا", "مشابه لهذا"),
    ("بعض الوقت", "لفترة زمنية"),
    ("طوال الوقت", "في كل الأوقات"),
    ("منذ وقت طويل", "قبل فترة طويلة جداً"),
    ("مرة واحدة", "لعدد مرة واحدة"),
    ("قبل قليل", "منذ لحظة قصيرة"),
    ("بعد قليل", "بعد فترة قصيرة"),
    ("فجأة", "بشكل مفاجئ"),
    ("بسرعة", "بطريقة سريعة"),
    ("بهدوء", "بطريقة هادئة"),
    ("بصوت عالٍ", "بصوت مرتفع"),
    ("ليس كذلك", "أليس هذا صحيحاً"),
    ("أليس كذلك", "هل ليس الأمر كذلك"),
    ("أمر", "شيء ما"),
    ("شيء", "أمر ما"),
    ("شخص", "إنسان"),
    ("مكان", "موقع"),
    ("وقت", "زمن"),
    ("طريقة", "أسلوب"),
    ("حياة", "العيش"),
    ("عالم", "الدنيا"),
    ("قلب", "الفؤاد"),
    ("عيون", "الأعين"),
    ("صوت", "النبرة"),
    ("وجه", "المظهر"),
    ("يد", "الأيدي"),
    ("حلم", "المنام"),
    ("قوة", "الطاقة"),
    ("سر", "المعلومة المخفية"),
    ("حقيقة", "الواقع الفعلي"),
    ("مشكلة", "أزمة"),
    ("خطر", "تهديد"),
    ("سؤال", "استفسار"),
    ("جواب", "إجابة"),
    ("قرار", "اختيار"),
    ("خطة", "تخطيط"),
    ("وعد", "عهد"),
    ("فرصة", "إمكانية"),
    ("سبب", "عامل"),
    ("نتيجة", "مخرج"),
    ("بداية", "انطلاقة"),
    ("نهاية", "ختام"),
    ("اليوم", "في هذا اليوم"),
    ("غدًا", "في اليوم القادم"),
    ("أمس", "في اليوم السابق"),
    ("هنا", "في هذا المكان"),
    ("هناك", "في ذلك المكان"),
    ("كل", "جميع"),
    ("بعض", "قليل من"),
    ("كثيرًا", "بشكل كبير"),
    ("كثيرا", "بشكل كبير"),
    ("قليلًا", "بشكل قليل"),
    ("قليلا", "بشكل قليل"),
    ("جدًا", "للغاية"),
    ("جدا", "للغاية"),
    ("أيضًا", "كذلك أيضاً"),
    ("أيضا", "كذلك أيضاً"),
    ("فقط", "ليس سوى"),
    ("حتى", "لدرجة أن"),
    ("منذ", "بداية من"),
    ("عندما", "في اللحظة التي"),
    ("بينما", "في الوقت نفسه الذي"),
    ("إذا", "في حال كان"),
    ("لو", "في حالة لو"),
    ("رغم", "على الرغم من"),
    ("دون", "بدون وجود"),
    ("مع", "برفقة"),
    ("حول", "بخصوص"),
    ("بعد", "عقب"),
    ("قبل", "سابقاً لـ"),
    ("داخل", "في جوف"),
    ("خارج", "في خارج"),
    ("فوق", "في أعلى"),
    ("تحت", "في أسفل"),
    ("أمام", "في مقابل"),
    ("خلف", "في وراء"),
])

# Analytic future regexes (e.g. سأفعل -> سوف أفعل)
ANALYTIC_FUTURE_RE = [
    (re.compile(AR_BOUND_L + r"سأ([\u0600-\u06FF]{2,})"), r"سوف أ\1"),
    (re.compile(AR_BOUND_L + r"ست([\u0600-\u06FF]{2,})"), r"سوف ت\1"),
    (re.compile(AR_BOUND_L + r"سي([\u0600-\u06FF]{2,})"), r"سوف ي\1"),
    (re.compile(AR_BOUND_L + r"سن([\u0600-\u06FF]{2,})"), r"سوف ن\1"),
    (re.compile(AR_BOUND_L + r"وسأ([\u0600-\u06FF]{2,})"), r"وسوف أ\1"),
    (re.compile(AR_BOUND_L + r"وست([\u0600-\u06FF]{2,})"), r"وسوف ت\1"),
    (re.compile(AR_BOUND_L + r"وسي([\u0600-\u06FF]{2,})"), r"وسوف ي\1"),
    (re.compile(AR_BOUND_L + r"وسن([\u0600-\u06FF]{2,})"), r"وسوف ن\1"),
]

# Redundant leading pronouns before common verbs
REDUNDANT_PRONOUN_RE = [
    (re.compile(AR_BOUND_L + r"(أ[نتي]?[أإآ]?[\u0600-\u06FF]{2,})"), None),  # placeholder not used directly
]

# MT awkward fillers for fallback
FALLBACK_FILLERS = [
    "في الواقع، ",
    "إنه ",
    "بشكل أساسي، ",
    "على ما يبدو، ",
    "في الحقيقة، ",
]


def _apply_pair_list(
    text: str,
    pairs: List[Tuple[re.Pattern[str], str]],
    rng: random.Random,
    max_subs: int = 2,
) -> Tuple[str, bool]:
    # Collect all matching pairs first so selection is fair and deterministic
    matches = [p for p in pairs if p[0].search(text)]
    if not matches:
        return text, False
    rng.shuffle(matches)
    changed = False
    subs = 0
    for pat, repl in matches:
        new_text, n = pat.subn(repl, text, count=1)
        if n > 0 and new_text != text:
            text = new_text
            changed = True
            subs += 1
            if subs >= max_subs:
                break
    return text, changed


def transform_gender(text: str, rng: random.Random) -> Tuple[str, bool]:
    return _apply_pair_list(text, GENDER_PAIRS, rng, max_subs=2)


def transform_honorific(text: str, rng: random.Random) -> Tuple[str, bool]:
    return _apply_pair_list(text, HONORIFIC_PAIRS, rng, max_subs=2)


def transform_calque(text: str, rng: random.Random) -> Tuple[str, bool]:
    out, changed = _apply_pair_list(text, CALQUE_PAIRS, rng, max_subs=2)
    # Also try analytic future if applicable
    if not changed or rng.random() < 0.45:
        for pat, repl in ANALYTIC_FUTURE_RE:
            new_out, n = pat.subn(repl, out, count=1)
            if n > 0 and new_out != out:
                out = new_out
                changed = True
                break
    return out, changed


def transform_orthography(text: str, rng: random.Random) -> Tuple[str, bool]:
    orig = text
    ops: List[Callable[[str], str]] = []

    def strip_diacritics(s: str) -> str:
        return DIACRITICS_RE.sub("", s)

    def normalize_hamza(s: str) -> str:
        return s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")

    def ta_marbuta(s: str) -> str:
        return re.sub(r"ة(?![\u0600-\u06FF])", "ه", s)

    def latin_punct(s: str) -> str:
        return s.replace("؟", "?").replace("،", ",").replace("...", "..").replace("…", "..")

    ops = [strip_diacritics, normalize_hamza, ta_marbuta, latin_punct]
    rng.shuffle(ops)
    for fn in ops[: rng.randint(1, 2)]:
        text = fn(text)
    return text, (text != orig)


def transform_fallback(text: str, rng: random.Random) -> Tuple[str, bool]:
    # 1. Try swapping two adjacent non-punctuation words of length >= 3
    tokens = text.split(" ")
    candidates = [
        i
        for i in range(len(tokens) - 1)
        if len(re.sub(r"[^\u0600-\u06FF]", "", tokens[i])) >= 3
        and len(re.sub(r"[^\u0600-\u06FF]", "", tokens[i + 1])) >= 3
    ]
    if candidates:
        idx = rng.choice(candidates)
        tokens[idx], tokens[idx + 1] = tokens[idx + 1], tokens[idx]
        swapped = " ".join(tokens)
        if swapped != text:
            return swapped, True

    # 2. Replace "لا " with "ليس "
    if "لا " in text:
        return text.replace("لا ", "ليس ", 1), True

    # 3. Prepend a stiff MT filler
    filler = rng.choice(FALLBACK_FILLERS)
    if text.startswith("[") and text.endswith("]"):
        return f"[{filler}{text[1:-1]}]", True
    return filler + text, True


def corrupt_row(row: dict, rng: random.Random, hit_counts: collections.Counter) -> str:
    ar = (row.get("ar") or "").strip()
    if not ar:
        hit_counts["empty_ar"] += 1
        return ""

    lang = row.get("lang", "")
    category = row.get("category", "")

    # Semantic/MT transforms first (preferred over purely orthographic ones)
    semantic_transforms = [
        ("gender", transform_gender),
        ("honorific", transform_honorific),
        ("calque", transform_calque),
    ]
    # Weight slightly by category/lang via order shuffle
    if category in ("murim_cultivation", "action_fantasy", "romance_rofan"):
        semantic_order = [
            ("honorific", transform_honorific),
            ("gender", transform_gender),
            ("calque", transform_calque),
        ]
        if rng.random() < 0.5:
            rng.shuffle(semantic_order)
    else:
        semantic_order = list(semantic_transforms)
        rng.shuffle(semantic_order)

    target_k = rng.randint(1, 3)
    text = ar
    applied_names: List[str] = []

    for name, fn in semantic_order:
        if len(applied_names) >= target_k:
            break
        new_text, changed = fn(text, rng)
        if changed and new_text.strip() and new_text != text:
            text = new_text
            applied_names.append(name)

    # Optionally apply orthography degradation (more likely if < 2 semantic hits or 30% chance)
    if len(applied_names) < target_k and (not applied_names or rng.random() < 0.30):
        new_text, changed = transform_orthography(text, rng)
        if changed and new_text.strip() and new_text != text:
            text = new_text
            applied_names.append("orthography")

    # Guarantee bad_ar != ar
    if text == ar:
        text, _ = transform_fallback(text, rng)
        applied_names.append("fallback")

    # Final safety guard
    if not text.strip():
        text = "في الواقع، " + ar
        applied_names.append("fallback")

    for name in set(applied_names):
        hit_counts[name] += 1
    if not any(n in ("gender", "honorific", "calque") for n in applied_names):
        hit_counts["no_semantic_hit"] += 1

    return text


def save_rows(path: pathlib.Path, rows: List[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Add rule-based MT-error `bad_ar` field to JSONL dataset.")
    parser.add_argument("--file", default="data/training_data_2_final/hard_8k_for_gt.jsonl")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-backup", action="store_true", help="Skip creating .bak backup file.")
    args = parser.parse_args()

    path = pathlib.Path(args.file)
    if not path.exists():
        print(f"ERROR: File not found: {path}", file=sys.stderr)
        return 1

    if not args.no_backup:
        bak = path.with_suffix(path.suffix + ".bak")
        if not bak.exists():
            shutil.copy2(path, bak)
            print(f"Backup created: {bak}")
        else:
            print(f"Backup already exists: {bak}")

    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rng = random.Random(args.seed)
    hit_counts: collections.Counter = collections.Counter()

    diff_count = 0
    empty_count = 0
    samples_by_lang = collections.defaultdict(list)

    for r in rows:
        bad = corrupt_row(r, rng, hit_counts)
        r["bad_ar"] = bad
        if not bad.strip():
            empty_count += 1
        elif bad != (r.get("ar") or "").strip():
            diff_count += 1
        lang = r.get("lang", "other")
        if len(samples_by_lang[lang]) < 3:
            samples_by_lang[lang].append((r.get("ar", ""), bad))

    save_rows(path, rows)

    total = len(rows)
    print(f"\nProcessed: {total:,} rows")
    print(f"bad_ar != ar: {diff_count:,} / {total:,}")
    print(f"empty bad_ar: {empty_count:,}")
    print("Transform hit counts:")
    for k, v in hit_counts.most_common():
        print(f"  {k}: {v:,} ({v / max(total, 1) * 100:.1f}%)")

    print("\nSample pairs (ar -> bad_ar):")
    for lang in ("en", "kr", "zh"):
        for idx, (ar, bad) in enumerate(samples_by_lang.get(lang, []), 1):
            print(f"  [{lang} #{idx}] AR : {ar}")
            print(f"  [{lang} #{idx}] BAD: {bad}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
