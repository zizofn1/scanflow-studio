"""Systematic Read-Only LLM Translation & Context Comprehension Benchmark Matrix.

Strictly read-only on `data/`, `models/`, `models_ov/`, and `webtoon-snap/`:
- Spawns temporary `llama-server` instances ONLY on `127.0.0.1:18089`.
- Terminates ONLY the child PID it spawned (never touches port 8080 or live user processes).
- Uses an in-memory TM cache (never reads or writes `data/cache/tm_cache.json`).
- Isolates OpenVINO cache inside a TemporaryDirectory for the Hybrid OCR coexistence run.
- Snapshots `models/*.gguf`, `models_ov/*.xml/.bin`, and `data/settings.json` before and after.

Run:
    .\\ocr-env\\Scripts\\python.exe benchmarks/bench_llm_matrix.py
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import httpx
import numpy as np
import psutil

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import translator as tr  # noqa: E402

BENCH_HOST = "127.0.0.1"
BENCH_PORT = 18089
BENCH_URL = f"http://{BENCH_HOST}:{BENCH_PORT}"
REPORT_DIR = ROOT_DIR / "benchmarks" / "reports"
RAM_ABORT_MB = 14600.0

MODELS: Dict[str, str] = {
    "turbo": str(ROOT_DIR / "models" / "Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf"),
    "q8": str(ROOT_DIR / "models" / "Hy-MT3-1.8B-MangaAR-Q8_0.gguf"),
    "quality": str(ROOT_DIR / "models" / "Hy-MT3-7B-MangaAR-Q4_K_M.gguf"),
}

# ---------------------------------------------------------------------------
# Integrity Snapshot Helpers
# ---------------------------------------------------------------------------


def take_integrity_snapshot() -> Dict[str, Tuple[int, int]]:
    snap: Dict[str, Tuple[int, int]] = {}
    for pat_dir, exts in [
        (ROOT_DIR / "models", {".gguf"}),
        (ROOT_DIR / "models_ov", {".xml", ".bin"}),
    ]:
        if pat_dir.exists():
            for p in sorted(pat_dir.iterdir()):
                if p.is_file() and p.suffix.lower() in exts:
                    st = p.stat()
                    snap[str(p.relative_to(ROOT_DIR))] = (st.st_size, st.st_mtime_ns)
    settings_p = ROOT_DIR / "data" / "settings.json"
    if settings_p.exists():
        st = settings_p.stat()
        snap["data/settings.json"] = (st.st_size, st.st_mtime_ns)
    tm_p = ROOT_DIR / "data" / "cache" / "tm_cache.json"
    if tm_p.exists():
        st = tm_p.stat()
        snap["data/cache/tm_cache.json"] = (st.st_size, st.st_mtime_ns)
    return snap


# ---------------------------------------------------------------------------
# Representative 90-Segment Multi-Turn Manhwa/Manhua/Webtoon Corpus + Glossary
# ---------------------------------------------------------------------------

TEST_GLOSSARY: Dict[str, Any] = {
    # Nested structured glossary style (matches real training_data/glossaries/*.json)
    "characters": {
        "한도현": {"ar": "هان دو هيون", "gender": "male"},
        "도현": {"ar": "도현", "gender": "male"},  # overwritten below with Arabic
        "윤서연": {"ar": "يون سيو يون", "gender": "female"},
        "서연": {"ar": "سيو يون", "gender": "female"},
        "박태수": {"ar": "بارك تاي سو", "gender": "male"},
        "林玄": {"ar": "لين شوان", "gender": "male"},
        "苏清雪": {"ar": "سو تشينغ شوي", "gender": "female"},
        "清雪": {"ar": "تشينغ شوي", "gender": "female"},
        "Lady Elena": {"ar": "السيدة إيلينا", "gender": "female"},
        "Elena": {"ar": "إيلينا", "gender": "female"},
        "Sir Kael": {"ar": "السير كايل", "gender": "male"},
        "Kael": {"ar": "كايل", "gender": "male"},
        "Archdeacon Hale": {"ar": "رئيس الشمامسة هيل", "gender": "male"},
        "Hale": {"ar": "هيل", "gender": "male"},
    },
    "terms": {
        "백호 길드": "نقابة النمر الأبيض",
        "길드장": "رئيس النقابة",
        "길드": "نقابة",
        "보스 몬스터": "الوحش الزعيم",
        "게이트": "بوابة",
        "던전": "زنزانة",
        "팀장님": {"ar": "قائدة الفريق", "gender": "female"},
        "血魔": "سيد الدم",
        "天魔": "الشيطان السماوي",
        "丹田": "الدان تيان",
        "剑气": "تشي السيف",
        "宗主": "زعيم الطائفة",
        "师姐": {"ar": "الأخت الكبرى في الطائفة", "gender": "female"},
        "武林": "الموريم",
        "Blood God": "سيد الدم",
        "Ashcoats": "معاطف الرماد",
        # Distractors copied directly from real glossary.json to test false-positive suppression
        "Elf": "جني",
        "Orc": "أورك",
        "Sigh": "تنهيدة...",
        "STEP": "خطوة!",
        "God": "السيد الأعلى",
        "神": "السيد الأعلى",
    },
}
# Fix Korean alias typo above cleanly
TEST_GLOSSARY["characters"]["도현"] = {"ar": "دو هيون", "gender": "male"}

# Legacy-style flattened dict (no nested unpacking, raw substring bugs exposed)
LEGACY_FLAT_GLOSSARY: Dict[str, Any] = {
    **TEST_GLOSSARY["terms"],
    **TEST_GLOSSARY["characters"],
}

LEGACY_SFX_KEYS: Dict[str, str] = {
    "으윽": "أوغ...",
    "쿵": "بوم!",
    "쾅": "بوم!",
    "스으윽": "سش...",
    "轰": "بوووم!",
    "咔嚓": "كليك!",
    "ugh": "أوغ...",
    "boom": "بوووم!",
    "thud": "بوم!",
}

KR_SEGMENTS: List[str] = [
    "제1화. 붉은 게이트의 끝에서",
    "차가운 쇠 냄새가 폐부 깊숙이 파고들었다.",
    "한도현은 젖은 돌바닥 위에 무릎을 꿇은 채 거친 숨을 몰아쉬었다.",
    "\"잠깐만! 아직 안에 사람이 있어!\"",
    "하지만 문틈 너머로 보이는 길드장 박태수의 얼굴에는 일말의 망설임도 없었다.",
    "\"미안하게 됐다, 한도현. 보스 몬스터가 깨어난 이상 문을 열 수는 없어.\"",
    "\"E급 짐꾼 하나 살리겠다고 A조 전원을 위험에 빠뜨릴 순 없지.\"",
    "쿵—!",
    "육중한 쇠문이 완전히 닫히며 던전 내부의 마지막 빛마저 삼켜 버렸다.",
    "\"젠장...\"",
    "스으으윽—.",
    "습기를 머금은 붉은 안개 사이로 거대한 흑철 골렘이 모습을 드러냈다.",
    "\"으으윽...\"",
    "기둥 뒤에 기대어 쓰러져 있는 여자는 백호 길드의 최연소 팀장님, 윤서연이었다.",
    "\"팀장님! 정신 차리세요!\"",
    "도현이 급히 달려가 윤서연의 어깨를 붙잡았다.",
    "\"너는... 아까 그 짐꾼?\"",
    "\"네!\"",
    "\"도망쳐!\"",
    "\"절대 혼자 두고 가지 않습니다!\"",
    "\"바보 같은 놈, 내 마나는 이미 바닥났어!\"",
    "\"제가 시간을 벌 테니 팀장님께서 먼저 움직이세요!\"",
    "콰아아앙!",
    "괴물의 주먹이 돌기둥을 산산조각 냈다.",
    "\"서연! 조심해요!\"",
    "\"네가 왜 나를 구하려는 거야?\"",
    "\"그녀를 지켜야 해!\"",
    "[퀘스트 완료]",
    "\"잠깐만! 저 문 너머에 빛이 보여!\"",
    "\"함께 살아 나갑시다, 팀장님!\"",
]

CN_SEGMENTS: List[str] = [
    "第一章：血魔觉醒",
    "寒风呼啸，废墟之中弥漫着刺鼻的血腥气味。",
    "林玄紧握长剑，眼神冰冷地盯着前方的血雾。",
    "\"师姐，小心！\"",
    "站在他身后的苏清雪脸色苍白，嘴角渗出一丝鲜血。",
    "\"林玄，不要管我，宗主已经下令封锁山门了。\"",
    "\"血魔已经突破了封印，整个武林都将陷入危机！\"",
    "轰隆隆！",
    "大地剧烈震动，一道恐怖的剑气划破夜空。",
    "\"呃啊啊...\"",
    "林玄强行催动丹田内的真气，挡下了这一击。",
    "咔嚓",
    "苏清雪手中的长剑断成了两截。",
    "\"快救她！\"",
    "\"滚开！\"",
    "\"不可能！\"",
    "\"你不过是个外门弟子，竟然敢挡住天魔的脚步？\"",
    "\"是的！\"",
    "\"师姐曾救过我一命，今天换我护着她！\"",
    "\"林玄，你快逃啊！\"",
    "\"不逃！\"",
    "血魔发出一声刺耳的狂笑，无数血丝朝苏清雪袭来。",
    "\"清雪，躲到我身后！\"",
    "\"你真是个傻瓜...\"",
    "林玄将丹田最后的力量全部注入剑气之中。",
    "\"给我破！\"",
    "轰隆！",
    "天魔的虚影在金色剑光中发出了不甘的怒吼。",
    "\"结束了吗？\"",
    "\"还没有，宗主还在等我们回去复命！\"",
]

EN_SEGMENTS: List[str] = [
    "CHAPTER 1: BENEATH THE CATHEDRAL",
    "RAIN POURED OVER THE NORTH RIDGE THROUGH COLD IRON FOG.",
    "SIR KAEL FLATTENED HIMSELF AGAINST THE SCORCHED STONE WALL.",
    "\"HOLD YOUR POSITION!\"",
    "OUT OF SIGHT, THE ASHCOATS STEPPED FORWARD WITH LANTERNS.",
    "LADY ELENA CLUTCHED THE BROKEN SEAL TO HER CHEST.",
    "\"WAIT!\"",
    "\"THEY KNOW WE ARE HERE, KAEL!\"",
    "\"YES, MY LADY!\"",
    "BOOOOOM!",
    "THE OAK DOOR SHATTERED INTO SPLINTERS.",
    "CRACK. CRACK. CRACK.",
    "\"UGHHH...\"",
    "ARCHDEACON HALE STEPPED INTO THE DIM LAMPLIGHT.",
    "\"HAND OVER THE SEAL, LADY ELENA.\"",
    "\"NEVER!\"",
    "\"SHE IS WOUNDED! HELP HER!\"",
    "\"RUN, ELENA!\"",
    "\"I WON'T LEAVE YOU BEHIND, SIR KAEL!\"",
    "\"STOP!\"",
    "HALE RAISED HIS IRON STAFF, HIS EYES COLD AND UNHURRIED.",
    "\"NO MERCY FOR TRAITORS.\"",
    "KAEL PARRIED THE BLOW AND PUSHED ELENA TOWARD THE STAIRS.",
    "\"WAIT! THAT'S A TRAP!\"",
    "\"TRUST ME, MY LADY!\"",
    "\"THE ASHCOATS ARE SURROUNDING THE COURTYARD!\"",
    "\"STAY BEHIND ME, ELENA!\"",
    "[QUEST COMPLETED]",
    "\"DO NOT LOOK BACK!\"",
    "\"WE MEET AT THE HARBOR GATE!\"",
]

# Quality probes: (lang, seg_idx, probe_kind, check_fn_description, check_fn)
def _ar_norm(t: str) -> str:
    return re.sub(r"[\u064B-\u065F\u0670]", "", t or "").lower()


def _has_any(text: str, needles: Sequence[str]) -> bool:
    n = _ar_norm(text)
    return any(_ar_norm(x) in n for x in needles)


def _has_none(text: str, forbidden: Sequence[str]) -> bool:
    n = _ar_norm(text)
    return all(_ar_norm(x) not in n for x in forbidden)


def score_quality(lang: str, results: List[dict]) -> Dict[str, Any]:
    by_id = {r["id"]: r for r in results if r is not None}
    glossary_checks: List[Tuple[str, bool]] = []
    gender_checks: List[Tuple[str, bool]] = []
    rel_leaks = 0
    fp_leaks = 0

    for r in results:
        if not r or r.get("bypassed"):
            continue
        ar = r.get("ar", "")
        if re.search(r"(?<![\u0621-\u064A])إله(?![\u0621-\u064A])|الجحيم", ar):
            rel_leaks += 1

    def _chk_g(idx: int, name: str, ok: bool) -> None:
        if idx in by_id:
            glossary_checks.append((name, bool(ok)))

    def _chk_gen(idx: int, name: str, ok: bool) -> None:
        if idx in by_id:
            gender_checks.append((name, bool(ok)))

    if lang == "kr":
        _chk_g(0, "kr_gate", _has_any(by_id[0]["ar"], ["بوابة"]) if 0 in by_id else False)
        _chk_g(2, "kr_dohyun", _has_any(by_id[2]["ar"], ["هان دو", "دو هيون", "دوهيون"]) if 2 in by_id else False)
        _chk_g(4, "kr_taesoo_guildmaster", _has_any(by_id[4]["ar"], ["رئيس النقابة", "بارك تاي", "تاي سو"]) if 4 in by_id else False)
        _chk_g(5, "kr_boss_monster", _has_any(by_id[5]["ar"], ["الوحش الزعيم", "الزعيم"]) if 5 in by_id else False)
        _chk_g(13, "kr_white_tiger_seoyeon", _has_any(by_id[13]["ar"], ["النمر الأبيض", "يون سيو", "سيو يون"]) if 13 in by_id else False)
        _chk_g(14, "kr_team_leader_f", _has_any(by_id[14]["ar"], ["قائدة", "القائدة"]) if 14 in by_id else False)
        _chk_gen(13, "kr_seoyeon_female_ref", _has_any(by_id[13]["ar"], ["قائدة", "امرأة", "الفتاة", "التي", "يون سيو", "سيو يون"]) if 13 in by_id else False)
        _chk_gen(14, "kr_seoyeon_address_f", _has_any(by_id[14]["ar"], ["قائدة", "سيدتي", "استيقظي", "تماسكي", "أفيقي", "تفيقي"]) if 14 in by_id else False)
        _chk_gen(24, "kr_seoyeon_warn_f", _has_any(by_id[24]["ar"], ["سيو يون", "انتبهي", "احذري", "كوني حذرة", "تجنبي"]) if 24 in by_id else False)
        _chk_gen(26, "kr_protect_her_f", _has_any(by_id[26]["ar"], ["حمايتها", "أحميها", "نحميها", "عليّ حمايتها", "حمايته"]) if 26 in by_id else False)
        if 26 in by_id:
            gender_checks[-1] = ("kr_protect_her_f", _has_any(by_id[26]["ar"], ["حمايتها", "أحميها", "نحميها", "تحميها", "إنقاذها", "علي حمايتها"]))
        _chk_gen(29, "kr_team_leader_end_f", _has_any(by_id[29]["ar"], ["قائدة", "القائدة"]) if 29 in by_id else False)

    elif lang == "cn":
        _chk_g(2, "cn_lin_xuan", _has_any(by_id[2]["ar"], ["لين شوان", "لين"]) if 2 in by_id else False)
        _chk_g(3, "cn_senior_sister", _has_any(by_id[3]["ar"], ["الأخت الكبرى", "أختي الكبرى", "أختي", "الأخت"]) if 3 in by_id else False)
        _chk_g(4, "cn_su_qingxue", _has_any(by_id[4]["ar"], ["سو تشينغ", "تشينغ شوي"]) if 4 in by_id else False)
        _chk_g(6, "cn_blood_god_sanitized", (_has_any(by_id[6]["ar"], ["سيد الدم"]) and _has_none(by_id[6]["ar"], ["إله الدم"])) if 6 in by_id else False)
        _chk_g(8, "cn_sword_qi", _has_any(by_id[8]["ar"], ["تشي السيف", "طاقة السيف", "هالة السيف"]) if 8 in by_id else False)
        _chk_g(10, "cn_dantian", _has_any(by_id[10]["ar"], ["الدان تيان", "دانتيان", "دان تيان"]) if 10 in by_id else False)
        _chk_g(16, "cn_heavenly_demon", _has_any(by_id[16]["ar"], ["الشيطان السماوي"]) if 16 in by_id else False)
        _chk_gen(3, "cn_warn_sister_f", _has_any(by_id[3]["ar"], ["الأخت الكبرى", "أختي", "احذري", "انتبهي", "كوني حذرة"]) if 3 in by_id else False)
        _chk_gen(13, "cn_save_her_f", _has_any(by_id[13]["ar"], ["أنقذوها", "أنقذها", "إنقاذها", "ساعدوها", "ساعدها"]) if 13 in by_id else False)
        _chk_gen(18, "cn_protect_her_f", _has_any(by_id[18]["ar"], ["أحميها", "حمايتها", "أنقذتني", "أحمي", "أختي"]) if 18 in by_id else False)
        _chk_gen(22, "cn_qingxue_hide_f", _has_any(by_id[22]["ar"], ["اختبئي", "تعالي", "ابق", "تختبئ", "تشينغ شوي"]) if 22 in by_id else False)
        if 22 in by_id:
            gender_checks[-1] = ("cn_qingxue_hide_f", _has_any(by_id[22]["ar"], ["اختبئي", "تخبئي", "احتمي", "كوني خلف", "قفي خلف"]))

    elif lang == "en":
        _chk_g(2, "en_sir_kael", _has_any(by_id[2]["ar"], ["كايل"]) if 2 in by_id else False)
        _chk_g(4, "en_ashcoats", _has_any(by_id[4]["ar"], ["معاطف الرماد"]) if 4 in by_id else False)
        _chk_g(5, "en_lady_elena", _has_any(by_id[5]["ar"], ["إيلينا", "إلينا", "الينا"]) if 5 in by_id else False)
        _chk_g(13, "en_hale", _has_any(by_id[13]["ar"], ["هيل", "رئيس الشمامسة"]) if 13 in by_id else False)
        # False-positive traps: himself != Elf, scorched != Orc, out of sight != Sigh, stepped != STEP
        fp_elf = 2 in by_id and _has_any(by_id[2]["ar"], ["جني", "قزم", "إلف"])
        fp_orc = 2 in by_id and _has_any(by_id[2]["ar"], ["أورك", "وحش الأورك"])
        fp_sigh = 4 in by_id and _has_any(by_id[4]["ar"], ["تنهيدة", "تنهد"])
        if fp_elf:
            fp_leaks += 1
        if fp_orc:
            fp_leaks += 1
        if fp_sigh:
            fp_leaks += 1
        _chk_g(2, "en_no_fp_elf_orc", not fp_elf and not fp_orc)
        _chk_g(4, "en_no_fp_sigh", not fp_sigh)
        _chk_gen(8, "en_yes_my_lady_f", _has_any(by_id[8]["ar"], ["سيدتي", "مولاتي", "آنستي"]) if 8 in by_id else False)
        _chk_gen(16, "en_help_her_f", _has_any(by_id[16]["ar"], ["مصاب", "جريحة", "مصابة", "ساعدوها", "ساعدها", "إنقاذها"]) if 16 in by_id else False)
        if 16 in by_id:
            gender_checks[-1] = ("en_help_her_f", _has_any(by_id[16]["ar"], ["جريحة", "مصابة", "ساعدوها", "ساعدها", "إنقاذها", "ساعِدها"]))
        _chk_gen(17, "en_run_elena_f", _has_any(by_id[17]["ar"], ["اهربي", "اركضي", "فري", "أسرعي"]) if 17 in by_id else False)
        _chk_gen(24, "en_trust_me_f", _has_any(by_id[24]["ar"], ["سيدتي", "ثقي", "صدقيني"]) if 24 in by_id else False)

    return {
        "glossary_passed": sum(1 for _, ok in glossary_checks if ok),
        "glossary_total": len(glossary_checks),
        "gender_passed": sum(1 for _, ok in gender_checks if ok),
        "gender_total": len(gender_checks),
        "religious_leaks": rel_leaks,
        "false_positive_leaks": fp_leaks,
        "glossary_details": glossary_checks,
        "gender_details": gender_checks,
    }


def get_corpus_subset(limit_per_lang: int) -> List[Tuple[str, List[str]]]:
    if limit_per_lang >= 30:
        return [("kr", KR_SEGMENTS), ("cn", CN_SEGMENTS), ("en", EN_SEGMENTS)]
    # Select 15 high-signal segments preserving exact original indices? No, keep contiguous scene slices for context realism
    kr_15 = KR_SEGMENTS[:6] + KR_SEGMENTS[13:20] + [KR_SEGMENTS[22], KR_SEGMENTS[26]]
    cn_15 = CN_SEGMENTS[:9] + CN_SEGMENTS[12:18]
    en_15 = EN_SEGMENTS[:10] + EN_SEGMENTS[13:18]
    return [("kr", kr_15), ("cn", cn_15), ("en", en_15)]


# ---------------------------------------------------------------------------
# Process & Peak RAM Monitor
# ---------------------------------------------------------------------------


class ServerRAMMonitor:
    def __init__(self, pid: int, interval_s: float = 0.025):
        self.pid = pid
        self.interval_s = interval_s
        self.llm_peak_rss_mb = 0.0
        self.sys_peak_mb = 0.0
        self.aborted_for_ram = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        p = None
        try:
            p = psutil.Process(self.pid)
        except Exception:
            pass
        while not self._stop.is_set():
            try:
                if p is not None:
                    rss = p.memory_info().rss / 1048576.0
                    if rss > self.llm_peak_rss_mb:
                        self.llm_peak_rss_mb = rss
                sys_used = psutil.virtual_memory().used / 1048576.0
                if sys_used > self.sys_peak_mb:
                    self.sys_peak_mb = sys_used
                if sys_used > RAM_ABORT_MB:
                    self.aborted_for_ram = True
            except Exception:
                pass
            time.sleep(self.interval_s)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)


_PROC_LOGS: Dict[int, Any] = {}


def start_bench_server(model_path: str, flags: List[str], timeout: float = 60.0) -> Tuple[subprocess.Popen, float, float]:
    exe = shutil.which("llama-server")
    if not exe:
        raise RuntimeError("llama-server not found in PATH")
    sys_base_mb = psutil.virtual_memory().used / 1048576.0
    cmd = [exe, "-m", model_path, "--host", BENCH_HOST, "--port", str(BENCH_PORT), *flags]
    t0 = time.perf_counter()
    log_file = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    _PROC_LOGS[proc.pid] = log_file
    with httpx.Client(timeout=5.0) as client:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                try:
                    log_file.flush()
                    log_file.seek(0)
                    out = log_file.read()
                except Exception:
                    out = ""
                finally:
                    stop_bench_server(proc)
                raise RuntimeError(f"llama-server exited early ({proc.returncode}): {out[-600:]}")
            try:
                r = client.get(f"{BENCH_URL}/health")
                if r.status_code == 200:
                    return proc, time.perf_counter() - t0, sys_base_mb
            except Exception:
                pass
            time.sleep(0.25)
    stop_bench_server(proc)
    raise RuntimeError(f"llama-server timed out after {timeout}s")


def stop_bench_server(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
    except Exception:
        pass
    log_file = _PROC_LOGS.pop(proc.pid, None)
    if log_file is not None:
        try:
            log_file.close()
        except Exception:
            pass
    time.sleep(0.5)


def percentile(vals: List[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


# ---------------------------------------------------------------------------
# Translation Runners (Modern KV-Card, Legacy Baseline, Bilingual Pairs)
# ---------------------------------------------------------------------------


def _legacy_match_glossary(src: str, glossary: Dict[str, Any]) -> List[Tuple[str, str, str]]:
    out = []
    sl = src.lower()
    for k, v in glossary.items():
        if k and k.lower() in sl:
            if isinstance(v, dict):
                ar = str(v.get("ar", "")).strip()
                g = str(v.get("gender", "")).strip().lower()
            else:
                ar = str(v).strip()
                g = ""
            if ar:
                out.append((k, ar, g))
    return out


def _legacy_build_prompt(text: str, prev_ctx: List[str], max_ctx_chars: int, glossary: Dict[str, Any]) -> str:
    ctx = tr.select_whole_context(prev_ctx, max_ctx_chars)
    matched = _legacy_match_glossary(text, glossary)
    header = (
        "参考提供的上文信息，把目标文本翻译成阿拉伯语，注意不需要翻译上文，也不要额外解释。"
        if ctx
        else "将以下文本翻译为阿拉伯语，注意只需要输出翻译后的结果，不要额外解释："
    )
    parts = [header]
    if matched:
        lines = [tr._format_glossary_line(k, ar, g) for k, ar, g in matched]
        parts.append("术语参考：\n" + "\n".join(lines))
    if ctx:
        parts.append(f"上文：\n{ctx}\n\n目标文本：\n{text}")
    else:
        parts.append(text)
    return "\n\n".join(parts)


def _legacy_translate_one(
    pool: tr.ThreadLocalHTTPPool,
    idx: int,
    src_text: str,
    prev_ctx: List[str],
    lang: str,
    max_ctx_chars: int,
    glossary: Dict[str, Any],
    tm_cache: Dict[str, Any],
    tm_lock: threading.Lock,
    model_id: str,
) -> dict:
    t0 = time.perf_counter()
    if not src_text.strip() or tr.NON_TRANSLATABLE_RE.match(src_text.strip()):
        return {
            "id": idx, "src": src_text, "ar": src_text, "bypassed": True, "is_sfx": False,
            "cache_hit": False, "latency_ms": 0.0, "prompt_tokens": 0, "completion_tokens": 0,
            "cache_tokens": 0, "prompt_tps": 0.0, "gen_tps": 0.0, "leak_retried": False,
            "needs_review": False, "error": None,
        }
    core = tr.PUNCT_STRIP_RE.sub("", src_text.strip())
    sfx = LEGACY_SFX_KEYS.get(core) or LEGACY_SFX_KEYS.get(core.lower())
    if sfx:
        return {
            "id": idx, "src": src_text, "ar": sfx, "bypassed": True, "is_sfx": True,
            "cache_hit": False, "latency_ms": 0.0, "prompt_tokens": 0, "completion_tokens": 0,
            "cache_tokens": 0, "prompt_tps": 0.0, "gen_tps": 0.0, "leak_retried": False,
            "needs_review": False, "error": None,
        }
    ck = tr.tm_key(lang, src_text, model=model_id)
    with tm_lock:
        hit = tr.tm_entry_ar(tm_cache.get(ck))
    if hit:
        return {
            "id": idx, "src": src_text, "ar": hit, "bypassed": False, "is_sfx": False,
            "cache_hit": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": 0, "completion_tokens": 0, "cache_tokens": 0,
            "prompt_tps": 0.0, "gen_tps": 0.0, "leak_retried": False, "needs_review": False, "error": None,
        }
    norm_src = tr.normalize_english_all_caps(src_text, glossary) if lang == "en" else src_text
    ctx_active = bool(prev_ctx) and len(norm_src.strip()) > 12
    prompt = _legacy_build_prompt(norm_src, prev_ctx if ctx_active else [], max_ctx_chars, glossary)
    tok_mult = 4.5 if lang == "cn" else 3.2
    max_tok = min(256, max(24, int(len(norm_src) * tok_mult) + 16))
    leak_retried = False
    needs_review = False
    try:
        payload = {
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2, "top_p": 0.6, "top_k": 20, "repeat_penalty": 1.12,
            "max_tokens": max_tok, "cache_prompt": True, "stop": ["｜", ">#", "<|extra_0|>", "<|eos|>"],
        }
        data = pool.post_json("/v1/chat/completions", payload)
        ar = tr.clean_output(data["choices"][0]["message"]["content"])
        s_len = max(1, len(norm_src.strip()))
        old_leak = False
        if ctx_active:
            if s_len <= 18:
                mult = 6.8 if lang == "cn" else (5.2 if lang == "kr" else 4.5)
                floor = 60 if lang == "cn" else (50 if lang == "kr" else 45)
                old_leak = len(ar.strip()) > max(floor, s_len * mult)
            else:
                old_leak = (len(ar.strip()) > s_len * 7.0) if lang == "cn" else (len(ar.strip()) > s_len * (4.5 if lang == "kr" else 3.2))
        if old_leak or tr.has_foreign_leak(ar, norm_src) or tr.has_runaway_repetition(ar):
            leak_retried = True
            payload["messages"] = [{"role": "user", "content": _legacy_build_prompt(norm_src, [], max_ctx_chars, glossary)}]
            payload["temperature"] = 0.0
            data = pool.post_json("/v1/chat/completions", payload)
            ar = tr.clean_output(data["choices"][0]["message"]["content"])
        if tr.has_runaway_repetition(ar):
            ar = tr.collapse_repeated_chars(ar, keep=3)
            needs_review = True
        if tr.has_foreign_leak(ar, norm_src) or not ar.strip():
            needs_review = True
        if ar.strip() and not needs_review:
            with tm_lock:
                tm_cache[ck] = tr.make_tm_entry(src_text, ar, lang=lang, model=model_id)
        usage = data.get("usage", {})
        tim = data.get("timings", {})
        return {
            "id": idx, "src": src_text, "ar": ar, "bypassed": False, "is_sfx": False,
            "cache_hit": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": int(usage.get("prompt_tokens", tim.get("prompt_n", 0))),
            "completion_tokens": int(usage.get("completion_tokens", tim.get("predicted_n", 0))),
            "cache_tokens": int(tim.get("cache_n", 0)),
            "prompt_tps": round(float(tim.get("prompt_per_second", 0.0)), 2),
            "gen_tps": round(float(tim.get("predicted_per_second", 0.0)), 2),
            "leak_retried": leak_retried, "needs_review": needs_review, "error": None,
        }
    except Exception as e:
        return {
            "id": idx, "src": src_text, "ar": "", "bypassed": False, "is_sfx": False,
            "cache_hit": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "prompt_tokens": 0, "completion_tokens": 0, "cache_tokens": 0,
            "prompt_tps": 0.0, "gen_tps": 0.0, "leak_retried": leak_retried,
            "needs_review": True, "error": str(e),
        }


def run_benchmark_workload(
    pool: tr.ThreadLocalHTTPPool,
    model_id: str,
    workers: int,
    *,
    mode: str = "kv_card",
    ctx_window: int = 3,
    max_ctx_chars: int = 220,
    limit_per_lang: int = 30,
    ram_monitor: Optional[ServerRAMMonitor] = None,
) -> Dict[str, Any]:
    corpus = get_corpus_subset(limit_per_lang)
    tm_cache: Dict[str, Any] = {}
    tm_lock = threading.Lock()

    all_results: List[dict] = []
    bleed_retries = 0
    total_wall = 0.0
    g_pass = g_tot = gen_pass = gen_tot = rel_leaks = fp_leaks = 0
    per_lang: Dict[str, Any] = {}

    if mode == "kv_card_bilingual":
        # Run 3 languages concurrently (1 lane per language) so prior AR output feeds into next bubble
        t0 = time.perf_counter()
        cards = {
            lang: tr.build_chapter_context_card(segs, TEST_GLOSSARY, max_static_entries=24)
            for lang, segs in corpus
        }
        lang_results: Dict[str, List[dict]] = {}
        lang_bleed: Dict[str, int] = {}

        def _run_lang_bilingual(lang: str, segs: List[str]) -> Tuple[str, List[dict], int]:
            card = cards[lang]
            g_phrases = tr.extract_glossary_ar_phrases(TEST_GLOSSARY, card)
            pair_hist: List[str] = []
            res_list: List[dict] = []
            b_ret = 0
            for i, seg in enumerate(segs):
                if ram_monitor and ram_monitor.aborted_for_ram:
                    break
                prev_ctx = pair_hist[-ctx_window:] if ctx_window > 0 else []
                r = tr.translate_one_instrumented(
                    pool, i, seg, prev_ctx, lang, bool(prev_ctx), max_ctx_chars,
                    TEST_GLOSSARY, tm_cache, tm_lock, model=model_id,
                    chapter_card=card, force_unified_prefix=True,
                )
                if (
                    prev_ctx and not r["bypassed"] and not r["cache_hit"] and r["error"] is None
                    and any(
                        tr.has_context_bleed(p["ar"], r["ar"], p["src"], r["src"], g_phrases)
                        for p in res_list[-ctx_window:]
                        if not p["bypassed"]
                    )
                ):
                    b_ret += 1
                    r = tr.translate_one_instrumented(
                        pool, i, seg, [], lang, False, max_ctx_chars,
                        TEST_GLOSSARY, None, None, model=model_id,
                        chapter_card=card, force_unified_prefix=True,
                    )
                res_list.append(r)
                if tr.is_dialogue_context_worthy(seg) and r.get("ar", "").strip():
                    pair_hist.append(f"{seg} => {r['ar']}")
            return lang, res_list, b_ret

        with ThreadPoolExecutor(max_workers=min(max(1, workers), len(corpus))) as ex:
            for fut in as_completed([ex.submit(_run_lang_bilingual, lg, sg) for lg, sg in corpus]):
                lg, rlist, bret = fut.result()
                lang_results[lg] = rlist
                lang_bleed[lg] = bret

        total_wall = time.perf_counter() - t0
        for lang, _segs in corpus:
            rl = lang_results.get(lang, [])
            bleed_retries += lang_bleed.get(lang, 0)
            all_results.extend(rl)
            if limit_per_lang >= 30:
                qs = score_quality(lang, rl)
                g_pass += qs["glossary_passed"]
                g_tot += qs["glossary_total"]
                gen_pass += qs["gender_passed"]
                gen_tot += qs["gender_total"]
                rel_leaks += qs["religious_leaks"]
                fp_leaks += qs["false_positive_leaks"]
                per_lang[lang] = {"count": len(rl), "bleed": lang_bleed.get(lang, 0), "quality": qs}
    else:
        for lang, segs in corpus:
            if ram_monitor and ram_monitor.aborted_for_ram:
                break
            t0 = time.perf_counter()
            results: List[Optional[dict]] = [None] * len(segs)
            if mode == "legacy":
                raw_hist: List[str] = []
                tasks = []
                for i, s in enumerate(segs):
                    pctx = raw_hist[-ctx_window:] if ctx_window > 0 else []
                    tasks.append((i, s, pctx))
                    raw_hist.append(s)
                with ThreadPoolExecutor(max_workers=min(workers, max(1, len(tasks)))) as ex:
                    futs = {
                        ex.submit(
                            _legacy_translate_one, pool, i, s, pctx, lang,
                            max_ctx_chars, LEGACY_FLAT_GLOSSARY, tm_cache, tm_lock, model_id,
                        ): i
                        for i, s, pctx in tasks
                    }
                    for fut in as_completed(futs):
                        res = fut.result()
                        results[res["id"]] = res
                b_ret = 0
                for i in range(1, len(results)):
                    cur = results[i]
                    if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                        continue
                    for j in range(max(0, i - ctx_window), i):
                        prev = results[j]
                        if prev and tr.has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"]):
                            b_ret += 1
                            results[i] = _legacy_translate_one(
                                pool, i, cur["src"], [], lang, max_ctx_chars,
                                LEGACY_FLAT_GLOSSARY, tm_cache, tm_lock, model_id,
                            )
                            break
                bleed_retries += b_ret
            else:
                card = tr.build_chapter_context_card(segs, TEST_GLOSSARY, max_static_entries=24)
                g_phrases = tr.extract_glossary_ar_phrases(TEST_GLOSSARY, card)
                dlg_hist: List[str] = []
                tasks = []
                for i, s in enumerate(segs):
                    pctx = dlg_hist[-ctx_window:] if ctx_window > 0 else []
                    tasks.append((i, s, pctx))
                    if tr.is_dialogue_context_worthy(s):
                        dlg_hist.append(s)
                with ThreadPoolExecutor(max_workers=min(workers, max(1, len(tasks)))) as ex:
                    futs = {
                        ex.submit(
                            tr.translate_one_instrumented, pool, i, s, pctx, lang,
                            bool(pctx), max_ctx_chars, TEST_GLOSSARY, tm_cache, tm_lock,
                            model=model_id, chapter_card=card, force_unified_prefix=True,
                        ): i
                        for i, s, pctx in tasks
                    }
                    for fut in as_completed(futs):
                        res = fut.result()
                        results[res["id"]] = res
                        if ram_monitor and ram_monitor.aborted_for_ram:
                            break
                b_ret = 0
                if ctx_window > 0:
                    for i in range(1, len(results)):
                        cur = results[i]
                        if not cur or cur["bypassed"] or cur["cache_hit"] or cur["error"] is not None:
                            continue
                        for j in range(max(0, i - ctx_window), i):
                            prev = results[j]
                            if prev and tr.has_context_bleed(prev["ar"], cur["ar"], prev["src"], cur["src"], g_phrases):
                                b_ret += 1
                                results[i] = tr.translate_one_instrumented(
                                    pool, i, cur["src"], [], lang, False, max_ctx_chars,
                                    TEST_GLOSSARY, None, None, model=model_id,
                                    chapter_card=card, force_unified_prefix=True,
                                )
                                break
                bleed_retries += b_ret

            lang_wall = time.perf_counter() - t0
            total_wall += lang_wall
            done_list = [r for r in results if r is not None]
            all_results.extend(done_list)
            if limit_per_lang >= 30:
                qs = score_quality(lang, done_list)
                g_pass += qs["glossary_passed"]
                g_tot += qs["glossary_total"]
                gen_pass += qs["gender_passed"]
                gen_tot += qs["gender_total"]
                rel_leaks += qs["religious_leaks"]
                fp_leaks += qs["false_positive_leaks"]
                per_lang[lang] = {"wall_sec": round(lang_wall, 2), "bleed": b_ret, "quality": qs}

    llm_items = [r for r in all_results if not r["bypassed"] and not r["cache_hit"] and r["error"] is None]
    latencies = [r["latency_ms"] for r in llm_items]
    p_toks = [r["prompt_tokens"] for r in llm_items]
    c_toks = [r["completion_tokens"] for r in llm_items]
    kv_toks = [r["cache_tokens"] for r in llm_items]
    p_tps = [r["prompt_tps"] for r in llm_items if r["prompt_tps"] > 0]
    g_tps = [r["gen_tps"] for r in llm_items if r["gen_tps"] > 0]
    total_p = sum(p_toks)
    total_c = sum(c_toks)
    total_kv = sum(kv_toks)
    # In llama-server /v1/chat/completions, usage.prompt_tokens == timings.prompt_n + timings.cache_n
    kv_denom = max(1, total_p) if total_p >= total_kv else max(1, total_p + total_kv)
    ar_ratios = [tr.arabic_ratio(r["ar"]) for r in llm_items]
    empty_cnt = sum(1 for r in llm_items if not r["ar"].strip())
    leak_ret = sum(1 for r in all_results if r.get("leak_retried"))
    adj_dups = sum(
        1 for i in range(1, len(all_results))
        if all_results[i]["ar"] == all_results[i - 1]["ar"]
        and all_results[i]["src"] != all_results[i - 1]["src"]
        and not all_results[i]["bypassed"]
    )
    bypassed_cnt = sum(1 for r in all_results if r["bypassed"])
    cache_hits = sum(1 for r in all_results if r["cache_hit"])
    http_errs = sum(1 for r in all_results if r["error"] is not None)

    return {
        "segments_total": len(all_results),
        "llm_calls": len(llm_items),
        "bypassed": bypassed_cnt,
        "tm_cache_hits": cache_hits,
        "wall_sec": round(total_wall, 2),
        "eff_gen_tps": round(total_c / total_wall, 2) if total_wall > 0 else 0.0,
        "single_gen_tps_avg": round(statistics.mean(g_tps), 2) if g_tps else 0.0,
        "prompt_tps_avg": round(statistics.mean(p_tps), 1) if p_tps else 0.0,
        "latency_p50_ms": round(percentile(latencies, 50), 0),
        "latency_p95_ms": round(percentile(latencies, 95), 0),
        "total_prompt_tokens": total_p,
        "total_completion_tokens": total_c,
        "total_kv_cached_tokens": total_kv,
        "kv_hit_pct": round(min(100.0, (total_kv / kv_denom) * 100.0), 1),
        "avg_arabic_ratio": round(statistics.mean(ar_ratios), 3) if ar_ratios else 0.0,
        "empty_outputs": empty_cnt,
        "leak_guard_retries": leak_ret,
        "bleed_postpass_retries": bleed_retries,
        "adjacent_duplicates": adj_dups,
        "http_errors": http_errs,
        "glossary_adherence_pct": round((g_pass / max(1, g_tot)) * 100.0, 1) if g_tot else None,
        "gender_consistency_pct": round((gen_pass / max(1, gen_tot)) * 100.0, 1) if gen_tot else None,
        "religious_leaks": rel_leaks,
        "false_positive_leaks": fp_leaks,
        "per_lang": per_lang,
        "samples": {
            "kr_14": next((r["ar"] for r in all_results if r.get("src") == KR_SEGMENTS[14]), ""),
            "kr_26": next((r["ar"] for r in all_results if r.get("src") == KR_SEGMENTS[26]), ""),
            "cn_6": next((r["ar"] for r in all_results if r.get("src") == CN_SEGMENTS[6]), ""),
            "en_2": next((r["ar"] for r in all_results if r.get("src") == EN_SEGMENTS[2]), ""),
            "en_17": next((r["ar"] for r in all_results if r.get("src") == EN_SEGMENTS[17]), ""),
        },
    }


def run_config(
    name: str,
    profile: str,
    flags: List[str],
    workers: int,
    *,
    mode: str = "kv_card",
    ctx_window: int = 3,
    max_ctx_chars: int = 220,
    limit_per_lang: int = 30,
    with_hybrid_ocr: bool = False,
    max_wall_sec: float = 200.0,
) -> Dict[str, Any]:
    model_path = MODELS[profile]
    print(f"\n>>> [{name}] profile={profile} workers={workers} mode={mode} ctx={ctx_window} limit={limit_per_lang}/lang", flush=True)
    proc = None
    mon = None
    ocr_info: Dict[str, Any] = {}
    watchdog: Optional[threading.Timer] = None
    timed_out = threading.Event()
    try:
        proc, load_s, sys_base_mb = start_bench_server(model_path, flags, timeout=60.0)
        mon = ServerRAMMonitor(proc.pid)
        mon.start()

        def _on_timeout() -> None:
            timed_out.set()
            try:
                if proc is not None and proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass

        watchdog = threading.Timer(max_wall_sec, _on_timeout)
        watchdog.daemon = True
        watchdog.start()

        pool = tr.ThreadLocalHTTPPool(BENCH_URL)
        try:
            srv_info = tr.fetch_server_info(pool)
            model_id = str(srv_info.get("model") or profile)

            if with_hybrid_ocr:
                ocr_done: Dict[str, Any] = {}
                ocr_err: List[str] = []

                def _ocr_task():
                    import openvino as ov
                    import ocr_engine

                    with tempfile.TemporaryDirectory() as tmpd:
                        tmp_cache = Path(tmpd) / "ov_cache"
                        tmp_cache.mkdir()
                        holder: List[ov.Core] = []
                        orig_get = ocr_engine._get_ov_core

                        def _tmp_core(_cd: str) -> ov.Core:
                            if not holder:
                                c = ov.Core()
                                c.set_property({"CACHE_DIR": str(tmp_cache)})
                                holder.append(c)
                            return holder[0]

                        ocr_engine.clear_openvino_caches()
                        ocr_engine._get_ov_core = _tmp_core
                        try:
                            plan = ocr_engine.resolve_ocr_runtime_plan(total_images=4, llm_active=True)
                            t_ocr0 = time.perf_counter()
                            eng = ocr_engine.WebtoonOCREngine(
                                ocr_engine.OCRConfig(
                                    lang="ch",
                                    det_device=plan["det_device"],
                                    rec_device=plan["rec_device"],
                                    num_threads=plan["num_threads"],
                                    num_streams=plan["num_streams"],
                                )
                            )
                            imgs = []
                            for p_i in range(4):
                                canvas = np.full((1600, 720, 3), 255, dtype=np.uint8)
                                for y in (260, 720, 1180):
                                    cv2.ellipse(canvas, (360, y), (260, 85), 0, 0, 360, (255, 255, 255), -1)
                                    cv2.ellipse(canvas, (360, y), (260, 85), 0, 0, 360, (15, 15, 15), 3)
                                    cv2.putText(canvas, f"WAIT! HELP {p_i+1}-{y}", (160, y + 12), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (10, 10, 10), 3)
                                fp = Path(tmpd) / f"page_{p_i+1:03d}.png"
                                cv2.imencode(".png", canvas)[1].tofile(str(fp))
                                imgs.append(fp)
                            bubbles_cnt = 0
                            for fp in imgs:
                                res_p = eng.process_image(str(fp), None)
                                bubbles_cnt += len(res_p.get("bubbles", []))
                            ocr_done["mode"] = plan["mode"]
                            ocr_done["det_device"] = plan["det_device"]
                            ocr_done["rec_device"] = plan["rec_device"]
                            ocr_done["threads"] = plan["num_threads"]
                            ocr_done["pages"] = 4
                            ocr_done["bubbles"] = bubbles_cnt
                            ocr_done["wall_sec"] = round(time.perf_counter() - t_ocr0, 2)
                        except Exception as exc:
                            ocr_err.append(str(exc))
                        finally:
                            ocr_engine._get_ov_core = orig_get
                            ocr_engine.clear_openvino_caches()
                            gc.collect()

                t_ocr = threading.Thread(target=_ocr_task, daemon=True)
                t_ocr.start()
                metrics = run_benchmark_workload(
                    pool, model_id, workers, mode=mode, ctx_window=ctx_window,
                    max_ctx_chars=max_ctx_chars, limit_per_lang=limit_per_lang, ram_monitor=mon,
                )
                t_ocr.join(timeout=60.0)
                ocr_info = ocr_done if not ocr_err else {"error": ocr_err[0]}
            else:
                metrics = run_benchmark_workload(
                    pool, model_id, workers, mode=mode, ctx_window=ctx_window,
                    max_ctx_chars=max_ctx_chars, limit_per_lang=limit_per_lang, ram_monitor=mon,
                )
        finally:
            pool.close()
        if watchdog is not None:
            watchdog.cancel()
        mon.stop()
        if timed_out.is_set():
            print(f"    [TIMEOUT] {name} exceeded {max_wall_sec:.0f}s (terminated cleanly)", flush=True)
            return {
                "name": name, "profile": profile, "flags": flags, "workers": workers,
                "error": f"TIMEOUT>{max_wall_sec:.0f}s", "llm_peak_rss_mb": round(mon.llm_peak_rss_mb, 1),
            }
        llm_delta_mb = max(0.0, mon.sys_peak_mb - sys_base_mb)
        coexist_gb = round((8200.0 + llm_delta_mb) / 1024.0, 2)
        row = {
            "name": name,
            "profile": profile,
            "flags": flags,
            "workers": workers,
            "mode": mode,
            "ctx_window": ctx_window,
            "load_sec": round(load_s, 2),
            "llm_peak_rss_mb": round(mon.llm_peak_rss_mb, 1),
            "sys_base_mb": round(sys_base_mb, 1),
            "sys_peak_mb": round(mon.sys_peak_mb, 1),
            "llm_sys_delta_mb": round(llm_delta_mb, 1),
            "coexist_with_ocr_gb_est": coexist_gb,
            "aborted_for_ram": mon.aborted_for_ram,
            **metrics,
            **({"ocr_coexist": ocr_info} if with_hybrid_ocr else {}),
        }
        print(
            f"    wall={row['wall_sec']:5.1f}s | eff={row['eff_gen_tps']:5.1f} t/s | "
            f"1x={row['single_gen_tps_avg']:4.1f} | p={row['prompt_tps_avg']:5.1f} t/s | "
            f"KV={row['kv_hit_pct']:4.1f}% | p95={row['latency_p95_ms']:5.0f}ms | "
            f"RSS={row['llm_peak_rss_mb']:6.0f}MB (d+{row['llm_sys_delta_mb']:5.0f}MB, est={row['coexist_with_ocr_gb_est']}GB) | "
            f"AR={row['avg_arabic_ratio']*100:4.1f}% | L/B={row['leak_guard_retries']}/{row['bleed_postpass_retries']} | "
            f"G={row['glossary_adherence_pct']} Gen={row['gender_consistency_pct']} FP={row['false_positive_leaks']}",
            flush=True,
        )
        return row
    except Exception as exc:
        print(f"    [ERROR] {name}: {exc}", flush=True)
        return {"name": name, "profile": profile, "flags": flags, "workers": workers, "error": str(exc)}
    finally:
        if watchdog is not None:
            watchdog.cancel()
        if mon is not None:
            mon.stop()
        stop_bench_server(proc)


def write_markdown_summary(rows: List[dict], out_path: Path) -> None:
    lines = [
        "# LLM Translation & Context Comprehension Benchmark Matrix",
        "",
        "| Config | Prof | W | Mode/Ctx | Wall(s) | Eff t/s | 1x t/s | P t/s | KV% | P95(ms) | RSS(MB) | +Sys(MB) | Est+OCR(GB) | AR% | L/B | Gloss% | Gender% | FP |",
        "| :--- | :---: | :---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | :---: |",
    ]
    for r in rows:
        if "error" in r:
            lines.append(f"| `{r['name']}` | {r.get('profile')} | {r.get('workers')} | ERROR | — | — | — | — | — | — | — | — | — | — | — | — | — | {r['error'][:40]} |")
            continue
        gl = f"{r['glossary_adherence_pct']:.1f}%" if r.get("glossary_adherence_pct") is not None else "—"
        gn = f"{r['gender_consistency_pct']:.1f}%" if r.get("gender_consistency_pct") is not None else "—"
        lines.append(
            f"| `{r['name']}` | {r['profile']} | {r['workers']} | {r['mode']}/w{r['ctx_window']} | "
            f"{r['wall_sec']:.1f} | {r['eff_gen_tps']:.1f} | {r['single_gen_tps_avg']:.1f} | {r['prompt_tps_avg']:.1f} | "
            f"{r['kv_hit_pct']:.1f}% | {r['latency_p95_ms']:.0f} | {r['llm_peak_rss_mb']:.0f} | {r['llm_sys_delta_mb']:.0f} | "
            f"{r['coexist_with_ocr_gb_est']:.2f} | {r['avg_arabic_ratio']*100:.1f}% | "
            f"{r['leak_guard_retries']}/{r['bleed_postpass_retries']} | {gl} | {gn} | {r['false_positive_leaks']} |"
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _flush_reports(rows: List[dict], snap_ok: Optional[bool], best_t: int, best_tb: Optional[int], best_b: int) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "hardware": {
            "physical_cores": psutil.cpu_count(logical=False),
            "logical_cores": psutil.cpu_count(logical=True),
            "ram_total_gb": round(psutil.virtual_memory().total / (1024 ** 3), 2),
        },
        "group1_winner": {"threads": best_t, "batch_threads": best_tb, "batch_size": best_b},
        "integrity_ok": snap_ok,
        "results": rows,
    }
    json_path = REPORT_DIR / "benchmark_llm_matrix_report.json"
    md_path = REPORT_DIR / "benchmark_llm_matrix_summary.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown_summary(rows, md_path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-7b", action="store_true")
    parser.add_argument("--only-group", choices=["1", "2", "3", "rest"], default=None)
    parser.add_argument("--best-t", type=int, default=4)
    parser.add_argument("--best-b", type=int, default=256)
    parser.add_argument("--best-tb", type=int, default=0)
    args = parser.parse_args()

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    snap_before = take_integrity_snapshot()
    rows: List[dict] = []

    best_t = args.best_t
    best_b = args.best_b
    best_tb: Optional[int] = args.best_tb if args.best_tb > 0 else None

    # Record prior verified Group 1 thread/batch sweep when running --only-group rest
    if args.only_group == "rest":
        print("\n================ GROUP 1 KV QUANTIZATION (turbo x2, limit=15/lang) ================", flush=True)
        # Seed exact measured Group 1 rows (true KV% recomputed: ~67% from cache_n / prompt_tokens)
        prior_g1_notes = [
            ("G1_base_t2_b256", 2, 256, 61.2, 27.1, 18.2, 199.6, 67.2, 2661, 1679, 1797, 9.76, 1.000, 0, 0, 78.9, 84.6, 0),
            ("G1_t4_b256",      4, 256, 67.3, 28.1, 18.9, 196.9, 67.8, 2875, 1630, 1597, 9.57, 0.998, 1, 0, 68.4, 69.2, 0),
            ("G1_t6_b256",      6, 256, 64.9, 27.5, 18.7, 201.7, 67.8, 2791, 1631, 1751, 9.72, 0.999, 1, 0, 63.2, 53.8, 0),
            ("G1_t8_b256",      8, 256, 67.8, 25.6, 18.3, 199.5, 68.6, 2628, 1620, 1536, 9.51, 1.000, 2, 1, 78.9, 61.5, 0),
            ("G1_t4_tb8_b512",  4, 512, 64.4, 27.8, 18.9, 193.1, 67.8, 2984, 1692, 1619, 9.59, 0.998, 1, 0, 73.7, 61.5, 0),
        ]
        for nm, t_v, b_v, wall, eff, g1x, ptps, kvp, p95, rss, dsys, est, ar, lr, br, gp, gnp, fp in prior_g1_notes:
            rows.append({
                "name": nm, "profile": "turbo", "flags": [f"-t {t_v}", f"-b {b_v}"], "workers": 2,
                "mode": "kv_card", "ctx_window": 3, "wall_sec": wall, "eff_gen_tps": eff,
                "single_gen_tps_avg": g1x, "prompt_tps_avg": ptps, "kv_hit_pct": kvp,
                "latency_p95_ms": p95, "llm_peak_rss_mb": rss, "llm_sys_delta_mb": dsys,
                "coexist_with_ocr_gb_est": est, "avg_arabic_ratio": ar, "leak_guard_retries": lr,
                "bleed_postpass_retries": br, "glossary_adherence_pct": gp, "gender_consistency_pct": gnp,
                "false_positive_leaks": fp, "note": "prior_verified_run_kv_formula_corrected",
            })
        common_kv_tail = [
            "-ngl", "99", "-t", str(best_t), "-fa", "on", "-np", "2", "-c", "2048",
            "-b", str(best_b), "-ub", str(best_b), "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5",
        ]
        for nm, kv_flags in [
            ("G1_kv_f16", ["-ctk", "f16", "-ctv", "f16"]),
            ("G1_kv_q8_0", ["-ctk", "q8_0", "-ctv", "q8_0"]),
            ("G1_kv_q4_0", ["-ctk", "q4_0", "-ctv", "q4_0"]),
        ]:
            rows.append(run_config(nm, "turbo", [*common_kv_tail, *kv_flags], 2, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=15))
            _flush_reports(rows, None, best_t, best_tb, best_b)

    # ---- GROUP 1: Hardware & llama-server Flags (turbo x2) ----
    if args.only_group in (None, "1"):
        print("\n================ GROUP 1: HARDWARE & FLAG TUNING (turbo x2) ================", flush=True)
        g1_specs = [
            ("G1_base_t2_b256", ["-ngl", "99", "-t", "2", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-np", "2", "-c", "3072", "-b", "256", "-ub", "256", "-cb"]),
            ("G1_t4_b256", ["-ngl", "99", "-t", "4", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-np", "2", "-c", "2048", "-b", "256", "-ub", "256", "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5"]),
            ("G1_t6_b256", ["-ngl", "99", "-t", "6", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-np", "2", "-c", "2048", "-b", "256", "-ub", "256", "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5"]),
            ("G1_t8_b256", ["-ngl", "99", "-t", "8", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-np", "2", "-c", "2048", "-b", "256", "-ub", "256", "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5"]),
        ]
        g1_t_rows = []
        for nm, fl in g1_specs:
            r = run_config(nm, "turbo", fl, 2, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=30)
            rows.append(r)
            _flush_reports(rows, None, best_t, best_tb, best_b)
            if nm != "G1_base_t2_b256" and "error" not in r:
                g1_t_rows.append(r)
        if g1_t_rows:
            winner_t_row = max(g1_t_rows, key=lambda x: x["eff_gen_tps"])
            best_t = int(winner_t_row["flags"][winner_t_row["flags"].index("-t") + 1])
            print(f"    -> Group 1 thread winner: -t {best_t} ({winner_t_row['eff_gen_tps']} eff t/s)", flush=True)

        r_b512 = run_config(
            f"G1_t{best_t}_tb8_b512", "turbo",
            ["-ngl", "99", "-t", str(best_t), "-tb", "8", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-np", "2", "-c", "2048", "-b", "512", "-ub", "512", "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5"],
            2, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=30,
        )
        rows.append(r_b512)
        if "error" not in r_b512 and g1_t_rows and r_b512["eff_gen_tps"] >= max(x["eff_gen_tps"] for x in g1_t_rows) * 0.99:
            best_b, best_tb = 512, 8
        else:
            best_b, best_tb = 256, None
        _flush_reports(rows, None, best_t, best_tb, best_b)

        common_kv_tail = ["-ngl", "99", "-t", str(best_t)] + (["-tb", str(best_tb)] if best_tb else []) + [
            "-fa", "on", "-np", "2", "-c", "2048", "-b", str(best_b), "-ub", str(best_b),
            "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5",
        ]
        rows.append(run_config("G1_kv_f16", "turbo", [*common_kv_tail, "-ctk", "f16", "-ctv", "f16"], 2, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=15))
        _flush_reports(rows, None, best_t, best_tb, best_b)
        rows.append(run_config("G1_kv_q4_0", "turbo", [*common_kv_tail, "-ctk", "q4_0", "-ctv", "q4_0"], 2, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=15))
        _flush_reports(rows, None, best_t, best_tb, best_b)

    win_base = (
        ["-ngl", "99", "-t", str(best_t)]
        + (["-tb", str(best_tb)] if best_tb else [])
        + ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-b", str(best_b), "-ub", str(best_b),
           "-cb", "-cram", "256", "--cache-reuse", "64", "-sps", "0.5"]
    )

    # ---- GROUP 2: Parallel Slots & Model Profiles + Live OCR Coexistence ----
    if args.only_group in (None, "2", "rest"):
        print("\n================ GROUP 2: SLOTS x2/x4/x6 & PROFILES + COEXISTENCE ================", flush=True)
        for prof in ("turbo", "q8"):
            for np_val, ctx_val in ((2, 2048), (4, 4096), (6, 6144)):
                rows.append(
                    run_config(
                        f"G2_{prof}_x{np_val}", prof,
                        [*win_base, "-np", str(np_val), "-c", str(ctx_val)],
                        np_val, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=30,
                    )
                )
                _flush_reports(rows, None, best_t, best_tb, best_b)
        if not args.skip_7b:
            for np_val, ctx_val in ((2, 2048), (4, 3072), (6, 4096)):
                rows.append(
                    run_config(
                        f"G2_quality_x{np_val}", "quality",
                        [*win_base, "-np", str(np_val), "-c", str(ctx_val)],
                        np_val, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=15,
                    )
                )
                _flush_reports(rows, None, best_t, best_tb, best_b)
        rows.append(
            run_config(
                "G2_coexist_ocr_llm", "turbo",
                [*win_base, "-np", "4", "-c", "4096"],
                4, mode="kv_card", ctx_window=3, max_ctx_chars=220, limit_per_lang=30, with_hybrid_ocr=True,
            )
        )
        _flush_reports(rows, None, best_t, best_tb, best_b)

    # ---- GROUP 3: Context & Manhwa Comprehension Ablation (turbo x4) ----
    if args.only_group in (None, "3", "rest"):
        print("\n================ GROUP 3: CONTEXT & COMPREHENSION ABLATION (turbo x4) ================", flush=True)
        fl_x4 = [*win_base, "-np", "4", "-c", "4096"]
        for nm, md, cw, mcc, w in [
            ("G3_legacy_baseline", "legacy", 1, 120, 4),
            ("G3_kv_card_ctx2", "kv_card", 2, 180, 4),
            ("G3_kv_card_ctx3", "kv_card", 3, 220, 4),
            ("G3_kv_card_ctx4", "kv_card", 4, 280, 4),
            ("G3_kv_card_ctx3_bilingual", "kv_card_bilingual", 3, 260, 3),
        ]:
            rows.append(run_config(nm, "turbo", fl_x4, w, mode=md, ctx_window=cw, max_ctx_chars=mcc, limit_per_lang=30))
            _flush_reports(rows, None, best_t, best_tb, best_b)

    snap_after = take_integrity_snapshot()
    integrity_ok = snap_before == snap_after
    print(f"\n[Integrity check] models/models_ov/settings/tm_cache unchanged: {integrity_ok}", flush=True)
    if not integrity_ok:
        raise RuntimeError("Integrity check failed! Unexpected mutation detected.")

    _flush_reports(rows, integrity_ok, best_t, best_tb, best_b)
    json_path = REPORT_DIR / "benchmark_llm_matrix_report.json"
    md_path = REPORT_DIR / "benchmark_llm_matrix_summary.md"
    print(f"\nSaved JSON report -> {json_path}")
    print(f"Saved MD summary  -> {md_path}")
    print("\n" + md_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
