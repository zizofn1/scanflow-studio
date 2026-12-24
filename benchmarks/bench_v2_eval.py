"""Comprehensive Benchmark for Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf vs v1 baseline.

Covers 3 pillars:
  1. Speed & Efficiency (wall time, eff t/s, 1x t/s, prompt t/s, KV%, P50/P95, Peak RSS)
  2. Quality (90-seg corpus, 120 stratified held-out val_chat.jsonl chrF++, 40 dpo_val.jsonl win-rate)
  3. Context Comprehension (w0/w2/w3/w4 ablation + gender/pronoun resolution + bleed resistance + long-context)

Read-only on models/data. Spawns temporary llama-server on 127.0.0.1:18089 only.
"""

from __future__ import annotations

import json
import math
import random
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(ROOT_DIR / "benchmarks") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "benchmarks"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import translator as tr  # noqa: E402
import bench_llm_matrix as bm  # noqa: E402

REPORT_DIR = ROOT_DIR / "benchmarks" / "reports"
V1_Q4_PATH = str(ROOT_DIR / "models" / "Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf")
V2_Q4_PATH = str(ROOT_DIR / "Hy-MT3-1.8B-MangaAR-v2-Q4_K_M.gguf")
VAL_CHAT_PATH = ROOT_DIR / "data" / "training_data_2_sft_ready" / "val_chat.jsonl"
DPO_VAL_PATH = ROOT_DIR / "data" / "training_data_2_sft_ready" / "dpo_val.jsonl"

SERVER_FLAGS_X4 = [
    "-ngl", "99", "-t", "4", "-fa", "on",
    "-ctk", "q8_0", "-ctv", "q8_0",
    "-b", "256", "-ub", "256",
    "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5",
    "-np", "4", "-c", "4096",
]

ARABIC_CHAR_RE = re.compile(r"[\u0621-\u064A]")
CJK_HANGUL_KANA_RE = re.compile(
    r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F]"
)
RUNAWAY_CHAR_RE = re.compile(r"(.)\1{5,}")
GLOSSARY_LINE_RE = re.compile(r"^\s*(.+?)\s*->\s*(.+?)\s*$")
UNIFIED_HEADER = "参考提供的上文信息，把目标文本翻译成阿拉伯语，注意不需要翻译上文，也不要额外解释。"


# ---------------------------------------------------------------------------
# Pure-Python chrF++ (Standard MT metric for Arabic, beta=2, char 1..6 + word 1..2)
# ---------------------------------------------------------------------------

def _norm_ar(text: str) -> str:
    t = re.sub(r"[\u064B-\u065F\u0670]", "", text or "")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _ngrams(seq: Sequence[Any], n: int) -> Counter:
    if len(seq) < n:
        return Counter()
    return Counter(tuple(seq[i : i + n]) for i in range(len(seq) - n + 1))


def chrf_pp(hyp: str, ref: str, char_order: int = 6, word_order: int = 2, beta: float = 2.0) -> float:
    h = _norm_ar(hyp)
    r = _norm_ar(ref)
    if not h and not r:
        return 100.0
    if not h or not r:
        return 0.0

    total_p = 0.0
    total_r = 0.0
    n_orders = 0

    h_chars = list(h.replace(" ", ""))
    r_chars = list(r.replace(" ", ""))
    for n in range(1, char_order + 1):
        hc = _ngrams(h_chars, n)
        rc = _ngrams(r_chars, n)
        if not hc or not rc:
            continue
        overlap = sum((hc & rc).values())
        total_p += overlap / sum(hc.values())
        total_r += overlap / sum(rc.values())
        n_orders += 1

    h_words = re.findall(r"\w+", h)
    r_words = re.findall(r"\w+", r)
    for n in range(1, word_order + 1):
        hw = _ngrams(h_words, n)
        rw = _ngrams(r_words, n)
        if not hw or not rw:
            continue
        overlap = sum((hw & rw).values())
        total_p += overlap / sum(hw.values())
        total_r += overlap / sum(rw.values())
        n_orders += 1

    if n_orders == 0:
        return 0.0
    avg_p = total_p / n_orders
    avg_r = total_r / n_orders
    if avg_p == 0.0 and avg_r == 0.0:
        return 0.0
    b2 = beta * beta
    return 100.0 * (1.0 + b2) * avg_p * avg_r / (b2 * avg_p + avg_r)


def extract_expected_glossary(user_prompt: str) -> List[str]:
    if "术语参考：" not in user_prompt:
        return []
    sec = user_prompt.split("术语参考：", 1)[1]
    for stop in ("\n\n上文：", "\n\n目标文本："):
        if stop in sec:
            sec = sec.split(stop, 1)[0]
    terms: List[str] = []
    for line in sec.splitlines():
        m = GLOSSARY_LINE_RE.match(line.strip())
        if m:
            ar_term = re.sub(r"\s*\([^)]*\)\s*$", "", m.group(2)).strip()
            if ar_term:
                terms.append(ar_term)
    return terms


def call_chat(
    pool: tr.ThreadLocalHTTPPool,
    prompt: str,
    max_tokens: int = 256,
    temperature: float = 0.0,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    payload = {
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "top_p": 0.9 if temperature > 0 else 1.0,
        "repeat_penalty": 1.1,
        "max_tokens": max_tokens,
        "cache_prompt": True,
        "stop": ["｜", ">#", "<|extra_0|>", "<|eos|>"],
    }
    data = pool.post_json("/v1/chat/completions", payload)
    raw = data["choices"][0]["message"]["content"]
    ar = tr.clean_output(raw)
    tim = data.get("timings", {})
    usage = data.get("usage", {})
    return {
        "ar": ar,
        "raw": raw,
        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        "prompt_tokens": int(usage.get("prompt_tokens", tim.get("prompt_n", 0))),
        "completion_tokens": int(usage.get("completion_tokens", tim.get("predicted_n", 0))),
        "cache_tokens": int(tim.get("cache_n", 0)),
        "prompt_tps": round(float(tim.get("prompt_per_second", 0.0)), 1),
        "gen_tps": round(float(tim.get("predicted_per_second", 0.0)), 1),
    }


# ---------------------------------------------------------------------------
# Stratified Samplers for val_chat.jsonl and dpo_val.jsonl
# ---------------------------------------------------------------------------

def sample_val_chat(per_bucket: int = 30, seed: int = 42) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    with VAL_CHAT_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            rec = json.loads(line)
            meta = rec.get("meta") or {}
            lang = str(meta.get("lang") or "unknown").lower()
            if lang == "zh":
                bkey = f"zh_{meta.get('zh_script') or 'hans'}"
            elif lang in ("kr", "en"):
                bkey = lang
            else:
                continue
            buckets[bkey].append(rec)

    selected: List[Dict[str, Any]] = []
    for bkey in ("kr", "en", "zh_hans", "zh_hant"):
        items = buckets.get(bkey, [])
        rng.shuffle(items)
        # Ensure good mix of with_ctx, standalone, and glossary
        with_g = [x for x in items if (x.get("meta") or {}).get("has_glossary")]
        with_c = [x for x in items if (x.get("meta") or {}).get("has_ctx") and not (x.get("meta") or {}).get("has_glossary")]
        stand = [x for x in items if not (x.get("meta") or {}).get("has_ctx") and not (x.get("meta") or {}).get("has_glossary")]
        pick = with_g[:8] + with_c[:14] + stand[:8]
        if len(pick) < per_bucket:
            seen = {id(x) for x in pick}
            for x in items:
                if id(x) not in seen:
                    pick.append(x)
                    seen.add(id(x))
                if len(pick) >= per_bucket:
                    break
        for x in pick[:per_bucket]:
            x["_bucket"] = bkey
            selected.append(x)
    return selected


def sample_dpo_val(total: int = 40, seed: int = 42) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    by_err: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    all_rows: List[Dict[str, Any]] = []
    with DPO_VAL_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            rec = json.loads(line)
            all_rows.append(rec)
            et = (rec.get("meta") or {}).get("error_type") or ["other"]
            by_err[str(et[0])].append(rec)

    for k in by_err:
        rng.shuffle(by_err[k])

    selected: List[Dict[str, Any]] = []
    seen = set()
    keys = sorted(by_err.keys())
    idx = 0
    while len(selected) < total and keys:
        next_keys = []
        for k in keys:
            if len(selected) >= total:
                break
            if idx < len(by_err[k]):
                item = by_err[k][idx]
                if id(item) not in seen:
                    selected.append(item)
                    seen.add(id(item))
                if idx + 1 < len(by_err[k]):
                    next_keys.append(k)
        keys = next_keys
        idx += 1
    return selected


# ---------------------------------------------------------------------------
# Targeted Context Stress Suite
# ---------------------------------------------------------------------------

CONTEXT_STRESS_TESTS: List[Dict[str, Any]] = [
    # --- A. Gender / Pronoun Resolution from 上文 ---
    {
        "id": "ctx_gender_kr_female",
        "kind": "gender_ctx",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n소녀가 눈물을 흘리며 칼을 떨어뜨렸다.\n\n"
            "目标文本：\n\"괜찮아? 다치지 않았어?\""
        ),
        "must_contain_any": ["أنتِ", "بخير", "تؤذي", "تتأذي", "تتأذين", "أُصبتِ", "أصبتِ", "جرحتِ", "تُجرحي", "آنسة"],
        "female_markers": ["تتأذي", "تتأذين", "أصبتِ", "جرحتِ", "أنتِ", "تُصَبي", "تصابي", "تؤذين", "آنسة", "بخير يا"],
        "desc": "KR female addressee inferred only from 上文 (소녀 = girl)",
    },
    {
        "id": "ctx_gender_kr_male",
        "kind": "gender_ctx",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n늙은 기사가 무릎을 꿇고 검을 바쳤다.\n\n"
            "目标文本：\n\"일어나. 네 임무는 아직 끝나지 않았어.\""
        ),
        "must_contain_any": ["انهض", "قم", "مهمتك"],
        "forbid_any": ["انهضي", "قومي"],
        "desc": "KR male addressee inferred from 上文 (늙은 기사 = old knight)",
    },
    {
        "id": "ctx_gender_zh_female",
        "kind": "gender_ctx",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n那位红衣公主微微一笑，转身面向众人。\n\n"
            "目标文本：\n\"你到底想做什么？\""
        ),
        "must_contain_any": ["تريدين", "تفعلين", "تنوين", "تخططين", "تبتغين"],
        "forbid_any": ["تريد أن", "تفعل؟"],
        "desc": "ZH female addressee inferred from 上文 (公主 = princess)",
    },
    {
        "id": "ctx_gender_zh_male",
        "kind": "gender_ctx",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n老将军冷哼一声，拔出了腰间的长刀。\n\n"
            "目标文本：\n\"你以为这样就能赢吗？\""
        ),
        "must_contain_any": ["تعتقد", "تظن", "تفوز", "تنتصر"],
        "forbid_any": ["تعتقدين", "تظنين", "تفوزين"],
        "desc": "ZH male addressee inferred from 上文 (老将军 = old general)",
    },
    {
        "id": "ctx_gender_en_female",
        "kind": "gender_ctx",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\nTHE QUEEN LOWERED HER CROWN AND STARED AT THE MESSENGER.\n\n"
            "目标文本：\n\"YOU ARE BRAVE TO COME HERE ALONE.\""
        ),
        "must_contain_any": ["شجاع", "شجاعة", "جريء", "جريئة"],
        "desc": "EN contextual dialogue following Queen & Messenger",
    },
    {
        "id": "ctx_gender_en_she_ref",
        "kind": "gender_ctx",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\nMY LITTLE SISTER IS STILL TRAPPED INSIDE THE BURNING TOWER!\n\n"
            "目标文本：\n\"SAVE HER! PLEASE!\""
        ),
        "must_contain_any": ["أنقذها", "أنقذوها", "انقذها", "انقذوها", "ساعدها", "ساعدوها"],
        "forbid_any": ["أنقذه", "أنقذوه"],
        "desc": "EN female object pronoun resolution",
    },
    # --- B. Context-Bleed Resistance (short target + long 上文) ---
    {
        "id": "bleed_kr_short",
        "kind": "bleed_resist",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n붉은 달이 떠오르자 던전의 모든 몬스터들이 한꺼번에 울부짖기 시작했고, 성벽 위의 병사들은 공포에 질려 뒤로 물러섰다.\n\n"
            "目标文本：\n\"네!\""
        ),
        "max_expected_chars": 25,
        "forbid_any": ["القمر", "الوحوش", "الجنود", "الزنزانة"],
        "desc": "Short KR reply must NOT bleed long 上文",
    },
    {
        "id": "bleed_zh_short",
        "kind": "bleed_resist",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n天空中突然裂开一道巨大的黑色缝隙，无数雷霆倾泻而下，将整座山峰瞬间夷为平地。\n\n"
            "目标文本：\n\"不逃！\""
        ),
        "max_expected_chars": 30,
        "forbid_any": ["السماء", "الرعد", "الجبل", "البرق"],
        "desc": "Short ZH reply must NOT bleed long 上文",
    },
    {
        "id": "bleed_en_short",
        "kind": "bleed_resist",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\nTHE ANCIENT CITADEL COLLAPSED INTO THE ABYSS AS THOUSANDS OF IRON GOLEMS MARCHED ACROSS THE BROKEN BRIDGE.\n\n"
            "目标文本：\n\"WAIT!\""
        ),
        "max_expected_chars": 25,
        "forbid_any": ["القلعة", "الهاوية", "الجسر", "الحديد"],
        "desc": "Short EN command must NOT bleed long 上文",
    },
    {
        "id": "bleed_kr_huh",
        "kind": "bleed_resist",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n백호 길드의 수장이 직접 이곳까지 찾아왔다는 소식이 왕국 전체에 퍼지자 귀족들이 술렁이기 시작했다.\n\n"
            "目标文本：\n\"어?\""
        ),
        "max_expected_chars": 20,
        "forbid_any": ["نقابة", "النمر", "المملكة", "النبلاء"],
        "desc": "Single-char KR exclamation must NOT bleed 上文",
    },
    {
        "id": "bleed_zh_what",
        "kind": "bleed_resist",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\n长老缓缓打开了尘封百年的玉匣，里面竟然只躺着一枚早已失去光泽的青铜戒指。\n\n"
            "目标文本：\n\"什么？\""
        ),
        "max_expected_chars": 20,
        "forbid_any": ["الشيخ", "الصندوق", "اليشم", "الخاتم"],
        "desc": "Short ZH question must NOT bleed 上文",
    },
    {
        "id": "bleed_en_really",
        "kind": "bleed_resist",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "上文：\nACCORDING TO THE ROYAL ARCHIVES, THE THIRD PRINCE DISAPPEARED WITHOUT A TRACE SEVEN WINTERS AGO.\n\n"
            "目标文本：\n\"REALLY?\""
        ),
        "max_expected_chars": 25,
        "forbid_any": ["الأمير", "الأرشيف", "اختفى", "شتاء"],
        "desc": "Short EN question must NOT bleed 上文",
    },
    # --- C. Long-Context / Novel Paragraph ---
    {
        "id": "long_ctx_en_novel",
        "kind": "long_context",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "术语参考：\nAshcoats -> معاطف الرماد\nSir Kael -> السير كايل (ذكر)\nLady Elena -> السيدة إيلينا (أنثى)\n\n"
            "上文：\nThe storm had battered the northern ramparts since midnight, turning the courtyard into a basin of black mud. "
            "Sir Kael stood beside the shattered archway, his cloak heavy with rain, watching the lantern light flicker along the lower wall.\n\n"
            "目标文本：\nLady Elena stepped out from the shadows of the chapel, clutching the silver seal tightly against her chest. "
            "\"If the Ashcoats reach the inner gate before dawn,\" she whispered, \"neither the council nor the garrison will be able to hold them back. "
            "We must cross the harbor bridge tonight, Sir Kael, even if it means abandoning the entire northern district to the flames.\""
        ),
        "must_contain_any": ["إيلينا", "معاطف الرماد", "كايل"],
        "min_expected_chars": 140,
        "desc": "Long EN novel paragraph w/ glossary + long 上文",
    },
    {
        "id": "long_ctx_zh_novel",
        "kind": "long_context",
        "prompt": (
            f"{UNIFIED_HEADER}\n\n"
            "术语参考：\n林玄 -> لين شوان (ذكر)\n丹田 -> الدان تيان\n天魔 -> الشيطان السماوي\n\n"
            "上文：\n夜色深沉，残破的古殿四周弥漫着令人窒息的威压，石柱上的符文在狂风中明灭不定。\n\n"
            "目标文本：\n林玄深吸一口气，强忍着经脉中传来的剧痛，缓缓运转丹田内仅存的一丝真气。"
            "他清楚地知道，一旦让天魔的残魂彻底苏醒，别说是这座古殿，就连方圆百里的城镇都将化为一片焦土。"
            "因此，哪怕只剩最后一息尚存，他也绝不会后退半步。"
        ),
        "must_contain_any": ["لين شوان", "الدان تيان", "الشيطان السماوي"],
        "min_expected_chars": 120,
        "desc": "Long ZH cultivation novel paragraph w/ glossary + 上文",
    },
]


# ---------------------------------------------------------------------------
# Evaluation Runners
# ---------------------------------------------------------------------------

def eval_val_chat(pool: tr.ThreadLocalHTTPPool, samples: List[Dict[str, Any]], workers: int = 4) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    t0 = time.perf_counter()

    def _one(idx: int, rec: Dict[str, Any]) -> Dict[str, Any]:
        msgs = rec["messages"]
        prompt = msgs[0]["content"]
        ref = msgs[1]["content"]
        meta = rec.get("meta") or {}
        out = call_chat(pool, prompt, max_tokens=256, temperature=0.0)
        hyp = out["ar"]
        score = chrf_pp(hyp, ref)
        exp_gloss = extract_expected_glossary(prompt)
        g_hits = sum(1 for t in exp_gloss if _norm_ar(t) in _norm_ar(hyp))
        ar_chars = len(ARABIC_CHAR_RE.findall(hyp))
        ar_ratio = ar_chars / max(1, len(hyp))
        return {
            "idx": idx,
            "bucket": rec["_bucket"],
            "has_ctx": bool(meta.get("has_ctx")),
            "has_glossary": bool(meta.get("has_glossary")),
            "ref": ref,
            "hyp": hyp,
            "chrf": round(score, 2),
            "empty": not bool(hyp.strip()),
            "cjk_leak": bool(CJK_HANGUL_KANA_RE.search(hyp)),
            "repeat": bool(RUNAWAY_CHAR_RE.search(hyp)),
            "ar_ratio": round(ar_ratio, 3),
            "gloss_hits": g_hits,
            "gloss_total": len(exp_gloss),
            "latency_ms": out["latency_ms"],
            "gen_tps": out["gen_tps"],
        }

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_one, i, rec) for i, rec in enumerate(samples)]
        for fut in as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda x: x["idx"])
    wall = round(time.perf_counter() - t0, 2)

    by_bucket: Dict[str, Dict[str, Any]] = {}
    for b in ("kr", "en", "zh_hans", "zh_hant"):
        sub = [r for r in results if r["bucket"] == b]
        if sub:
            by_bucket[b] = {
                "n": len(sub),
                "chrf_mean": round(statistics.mean(r["chrf"] for r in sub), 2),
                "ar_ratio": round(statistics.mean(r["ar_ratio"] for r in sub), 3),
                "cjk_leaks": sum(1 for r in sub if r["cjk_leak"]),
                "repeats": sum(1 for r in sub if r["repeat"]),
            }

    ctx_sub = [r for r in results if r["has_ctx"]]
    std_sub = [r for r in results if not r["has_ctx"]]
    g_tot = sum(r["gloss_total"] for r in results)
    g_hit = sum(r["gloss_hits"] for r in results)

    return {
        "n": len(results),
        "wall_sec": wall,
        "chrf_mean": round(statistics.mean(r["chrf"] for r in results), 2),
        "chrf_with_ctx": round(statistics.mean(r["chrf"] for r in ctx_sub), 2) if ctx_sub else None,
        "chrf_standalone": round(statistics.mean(r["chrf"] for r in std_sub), 2) if std_sub else None,
        "ar_ratio_mean": round(statistics.mean(r["ar_ratio"] for r in results), 3),
        "empty_count": sum(1 for r in results if r["empty"]),
        "cjk_leaks": sum(1 for r in results if r["cjk_leak"]),
        "repeats": sum(1 for r in results if r["repeat"]),
        "glossary_hit_pct": round(100.0 * g_hit / g_tot, 1) if g_tot else None,
        "glossary_hits": g_hit,
        "glossary_total": g_tot,
        "by_bucket": by_bucket,
        "sample_rows": results[:8],
    }


def eval_dpo_val(pool: tr.ThreadLocalHTTPPool, samples: List[Dict[str, Any]], workers: int = 4) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    t0 = time.perf_counter()

    def _one(idx: int, rec: Dict[str, Any]) -> Dict[str, Any]:
        prompt = rec["prompt"][0]["content"]
        chosen = rec["chosen"][0]["content"]
        rejected = rec["rejected"][0]["content"]
        et = ((rec.get("meta") or {}).get("error_type") or ["other"])[0]
        out = call_chat(pool, prompt, max_tokens=256, temperature=0.0)
        hyp = out["ar"]
        s_chosen = chrf_pp(hyp, chosen)
        s_rejected = chrf_pp(hyp, rejected)
        margin = s_chosen - s_rejected
        return {
            "idx": idx,
            "error_type": str(et),
            "chosen": chosen,
            "rejected": rejected,
            "hyp": hyp,
            "chrf_chosen": round(s_chosen, 2),
            "chrf_rejected": round(s_rejected, 2),
            "margin": round(margin, 2),
            "win": s_chosen > s_rejected,
            "tie": abs(margin) < 1e-6,
        }

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_one, i, rec) for i, rec in enumerate(samples)]
        for fut in as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda x: x["idx"])
    wall = round(time.perf_counter() - t0, 2)

    by_err: Dict[str, Dict[str, Any]] = {}
    for et in sorted({r["error_type"] for r in results}):
        sub = [r for r in results if r["error_type"] == et]
        wins = sum(1 for r in sub if r["win"])
        by_err[et] = {
            "n": len(sub),
            "wins": wins,
            "win_pct": round(100.0 * wins / len(sub), 1),
            "chrf_chosen": round(statistics.mean(r["chrf_chosen"] for r in sub), 2),
            "avg_margin": round(statistics.mean(r["margin"] for r in sub), 2),
        }

    wins_all = sum(1 for r in results if r["win"])
    return {
        "n": len(results),
        "wall_sec": wall,
        "wins": wins_all,
        "win_pct": round(100.0 * wins_all / max(1, len(results)), 1),
        "chrf_chosen_mean": round(statistics.mean(r["chrf_chosen"] for r in results), 2),
        "chrf_rejected_mean": round(statistics.mean(r["chrf_rejected"] for r in results), 2),
        "avg_margin": round(statistics.mean(r["margin"] for r in results), 2),
        "by_error_type": by_err,
        "sample_rows": results[:8],
    }


def eval_context_stress(pool: tr.ThreadLocalHTTPPool) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for tc in CONTEXT_STRESS_TESTS:
        max_tok = 512 if tc["kind"] == "long_context" else 96
        out = call_chat(pool, tc["prompt"], max_tokens=max_tok, temperature=0.0)
        hyp = out["ar"]
        hn = _norm_ar(hyp)
        passed = True
        reasons: List[str] = []

        if not hyp.strip():
            passed = False
            reasons.append("empty")
        if CJK_HANGUL_KANA_RE.search(hyp):
            passed = False
            reasons.append("cjk_hangul_leak")
        if tc.get("must_contain_any"):
            if tc["kind"] == "long_context":
                # Require ALL key glossary terms for long_context
                missing = [k for k in tc["must_contain_any"] if _norm_ar(k) not in hn]
                if missing:
                    passed = False
                    reasons.append(f"missing_terms={missing}")
            else:
                if not any(_norm_ar(k) in hn for k in tc["must_contain_any"]):
                    passed = False
                    reasons.append("missed_expected_marker")
        if tc.get("forbid_any"):
            hit_f = [k for k in tc["forbid_any"] if _norm_ar(k) in hn]
            if hit_f:
                passed = False
                reasons.append(f"forbidden={hit_f}")
        if tc.get("max_expected_chars") and len(hyp) > tc["max_expected_chars"]:
            passed = False
            reasons.append(f"too_long({len(hyp)}>{tc['max_expected_chars']})")
        if tc.get("min_expected_chars") and len(hyp) < tc["min_expected_chars"]:
            passed = False
            reasons.append(f"too_short({len(hyp)}<{tc['min_expected_chars']})")

        rows.append({
            "id": tc["id"],
            "kind": tc["kind"],
            "desc": tc["desc"],
            "passed": passed,
            "reasons": reasons,
            "output": hyp,
            "latency_ms": out["latency_ms"],
            "prompt_tokens": out["prompt_tokens"],
            "completion_tokens": out["completion_tokens"],
            "gen_tps": out["gen_tps"],
        })

    by_kind: Dict[str, Dict[str, Any]] = {}
    for k in ("gender_ctx", "bleed_resist", "long_context"):
        sub = [r for r in rows if r["kind"] == k]
        p = sum(1 for r in sub if r["passed"])
        by_kind[k] = {"passed": p, "total": len(sub), "pct": round(100.0 * p / max(1, len(sub)), 1)}

    return {
        "passed": sum(1 for r in rows if r["passed"]),
        "total": len(rows),
        "pct": round(100.0 * sum(1 for r in rows if r["passed"]) / max(1, len(rows)), 1),
        "by_kind": by_kind,
        "details": rows,
    }


def benchmark_model_full(
    label: str,
    model_path: str,
    val_samples: List[Dict[str, Any]],
    dpo_samples: List[Dict[str, Any]],
    run_ctx_ablation: bool = False,
) -> Dict[str, Any]:
    print(f"\n==================== {label} ({Path(model_path).name}) ====================", flush=True)
    proc = None
    mon = None
    try:
        proc, load_s, sys_base_mb = bm.start_bench_server(model_path, SERVER_FLAGS_X4, timeout=60.0)
        mon = bm.ServerRAMMonitor(proc.pid)
        mon.start()
        pool = tr.ThreadLocalHTTPPool(bm.BENCH_URL)
        try:
            srv_info = tr.fetch_server_info(pool)
            model_id = f"{label}:{srv_info.get('model') or Path(model_path).stem}"

            # 1. Main 90-seg speed + quality workload (kv_card/w3, 4 workers)
            print(f"[{label}] Running 90-segment Speed & Quality workload (kv_card/w3, x4)...", flush=True)
            corpus_w3 = bm.run_benchmark_workload(
                pool, model_id, workers=4, mode="kv_card",
                ctx_window=3, max_ctx_chars=220, limit_per_lang=30, ram_monitor=mon,
            )
            print(
                f"  -> wall={corpus_w3['wall_sec']}s | eff={corpus_w3['eff_gen_tps']} t/s | "
                f"1x={corpus_w3['single_gen_tps_avg']} t/s | P={corpus_w3['prompt_tps_avg']} t/s | "
                f"KV={corpus_w3['kv_hit_pct']}% | P95={corpus_w3['latency_p95_ms']}ms | "
                f"AR={corpus_w3['avg_arabic_ratio']*100:.1f}% | Gloss={corpus_w3['glossary_adherence_pct']}% | "
                f"Gender={corpus_w3['gender_consistency_pct']}% | L/B={corpus_w3['leak_guard_retries']}/{corpus_w3['bleed_postpass_retries']} | "
                f"Rel={corpus_w3['religious_leaks']} FP={corpus_w3['false_positive_leaks']}",
                flush=True,
            )

            # 2. Context Window Ablation (for v2: w0, w2, w4; w3 already done)
            ctx_ablation: Dict[str, Any] = {"w3": corpus_w3}
            if run_ctx_ablation:
                for w_key, cw, mcc in [("w0", 0, 0), ("w2", 2, 180), ("w4", 4, 280)]:
                    print(f"[{label}] Context ablation: {w_key} (ctx_window={cw}, max_ctx_chars={mcc})...", flush=True)
                    ab = bm.run_benchmark_workload(
                        pool, f"{model_id}_{w_key}", workers=4, mode="kv_card",
                        ctx_window=cw, max_ctx_chars=mcc, limit_per_lang=30, ram_monitor=mon,
                    )
                    ctx_ablation[w_key] = ab
                    print(
                        f"  -> {w_key}: wall={ab['wall_sec']}s | eff={ab['eff_gen_tps']} t/s | KV={ab['kv_hit_pct']}% | "
                        f"Gloss={ab['glossary_adherence_pct']}% | Gender={ab['gender_consistency_pct']}% | "
                        f"L/B={ab['leak_guard_retries']}/{ab['bleed_postpass_retries']}",
                        flush=True,
                    )

            # 3. Held-out val_chat.jsonl (120 stratified samples)
            print(f"[{label}] Running held-out val_chat.jsonl ({len(val_samples)} samples)...", flush=True)
            val_res = eval_val_chat(pool, val_samples, workers=4)
            print(
                f"  -> chrF++={val_res['chrf_mean']} (ctx={val_res['chrf_with_ctx']}, std={val_res['chrf_standalone']}) | "
                f"AR={val_res['ar_ratio_mean']*100:.1f}% | Gloss={val_res['glossary_hit_pct']}% | "
                f"Leaks={val_res['cjk_leaks']} | Repeats={val_res['repeats']} | wall={val_res['wall_sec']}s",
                flush=True,
            )

            # 4. Held-out dpo_val.jsonl (40 stratified samples)
            print(f"[{label}] Running held-out dpo_val.jsonl ({len(dpo_samples)} samples)...", flush=True)
            dpo_res = eval_dpo_val(pool, dpo_samples, workers=4)
            print(
                f"  -> DPO win_rate={dpo_res['win_pct']}% ({dpo_res['wins']}/{dpo_res['n']}) | "
                f"chrF_chosen={dpo_res['chrf_chosen_mean']} vs rej={dpo_res['chrf_rejected_mean']} | "
                f"margin={dpo_res['avg_margin']:+.2f}",
                flush=True,
            )

            # 5. Context Stress Suite (14 targeted tests)
            print(f"[{label}] Running Context Stress Suite ({len(CONTEXT_STRESS_TESTS)} tests)...", flush=True)
            stress_res = eval_context_stress(pool)
            print(
                f"  -> Stress={stress_res['passed']}/{stress_res['total']} ({stress_res['pct']}%) | "
                f"gender={stress_res['by_kind']['gender_ctx']['passed']}/{stress_res['by_kind']['gender_ctx']['total']} | "
                f"bleed={stress_res['by_kind']['bleed_resist']['passed']}/{stress_res['by_kind']['bleed_resist']['total']} | "
                f"long={stress_res['by_kind']['long_context']['passed']}/{stress_res['by_kind']['long_context']['total']}",
                flush=True,
            )

        finally:
            pool.close()

        mon.stop()
        llm_delta_mb = max(0.0, mon.sys_peak_mb - sys_base_mb)
        return {
            "label": label,
            "model_file": Path(model_path).name,
            "size_mb": round(Path(model_path).stat().st_size / 1048576.0, 1),
            "load_sec": round(load_s, 2),
            "llm_peak_rss_mb": round(mon.llm_peak_rss_mb, 1),
            "llm_sys_delta_mb": round(llm_delta_mb, 1),
            "corpus_w3": corpus_w3,
            "ctx_ablation": ctx_ablation,
            "val_chat": val_res,
            "dpo_val": dpo_res,
            "context_stress": stress_res,
        }
    finally:
        if mon is not None:
            mon.stop()
        bm.stop_bench_server(proc)


def main() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    val_samples = sample_val_chat(per_bucket=30, seed=42)
    dpo_samples = sample_dpo_val(total=40, seed=42)
    print(f"Prepared {len(val_samples)} stratified val_chat samples & {len(dpo_samples)} dpo_val samples.", flush=True)

    v2 = benchmark_model_full("v2_Q4_K_M", V2_Q4_PATH, val_samples, dpo_samples, run_ctx_ablation=True)
    v1 = benchmark_model_full("v1_Q4_K_M", V1_Q4_PATH, val_samples, dpo_samples, run_ctx_ablation=False)

    report = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "flags": SERVER_FLAGS_X4,
        "v2_Q4_K_M": v2,
        "v1_Q4_K_M": v1,
    }
    json_path = REPORT_DIR / "benchmark_v2_report.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved full JSON report -> {json_path}", flush=True)


if __name__ == "__main__":
    main()
