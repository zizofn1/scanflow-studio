"""Collect diverse long-sentence novel prose (KR, EN, ZH) into data/training_data_2/_novels/.

Output format matches data/training_data_2/<series>/chXX.json 1:1 so it plugs straight
into the exact same translation pipeline:
  [
    {"id": "p001_b01", "page": 1, "lang": "kr|en|zh", "text": "...", "ar": ""}
  ]

Sources (all public / free / no Cloudflare):
  - KR: novel.naver.com/best/ranking (Fantasy, Modern Fantasy, Martial Arts, Mystery, Rofan)
  - EN: www.gutenberg.org (Detective, Sci-Fi, Political/Historical, Horror, Medical/Drama)
  - ZH: zh.wikisource.org (Political/Military, Martial, Detective/Medical, Mystery, Noble, Sci-Fi)
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import DEFAULT_UA

WIKI_UA = "ScanFlowDatasetCollector/1.0 (research@scanflow.local)"
OUT_ROOT = ROOT / "data" / "training_data_2" / "_novels"


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _chunk_long_text(text: str, max_chars: int = 380) -> list[str]:
    """Split overly long paragraphs at sentence boundaries so each unit is 40..max_chars."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return [text]
    parts = re.split(r"(?<=[.!?。！？])\s+", text)
    chunks: list[str] = []
    cur = ""
    for p in parts:
        if not p:
            continue
        if len(cur) + len(p) + 1 <= max_chars:
            cur = f"{cur} {p}".strip() if cur else p
        else:
            if cur:
                chunks.append(cur)
            cur = p[:max_chars] if len(p) > max_chars else p
    if cur:
        chunks.append(cur)
    return chunks


def _to_units(paragraphs: list[str], lang: str, min_chars: int = 35, max_units: int = 80) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    idx = 0
    for para in paragraphs:
        for chunk in _chunk_long_text(para):
            if len(chunk) < min_chars:
                continue
            idx += 1
            page = ((idx - 1) // 10) + 1
            b_in_page = ((idx - 1) % 10) + 1
            units.append({
                "id": f"p{page:03d}_b{b_in_page:02d}",
                "page": page,
                "lang": lang,
                "text": chunk,
                "ar": "",
            })
            if len(units) >= max_units:
                return units
    return units


# =====================================================================
# 1. KOREAN WEB NOVELS (novel.naver.com/best/ranking by genre)
# =====================================================================
NAVER_GENRES = [
    ("102", "fantasy"),
    ("104", "modern_fantasy"),
    ("103", "murim_martial"),
    ("106", "mystery_thriller"),
    ("109", "romance_rofan"),
]


async def collect_kr_novels(client: httpx.AsyncClient, per_genre: int = 3, eps_per_novel: int = 3) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for genre_code, genre_name in NAVER_GENRES:
        url = f"https://novel.naver.com/best/ranking?genre={genre_code}&periodType=DAILY"
        try:
            r = await client.get(url)
            if r.status_code != 200:
                continue
        except Exception as e:
            print(f"  [KR] genre {genre_name} err: {e}", flush=True)
            continue

        nids = [n for n in dict.fromkeys(re.findall(r"novelId=(\d+)", r.text)) if n not in seen_ids]
        picked_for_genre = 0
        for nid in nids:
            if picked_for_genre >= per_genre:
                break
            seen_ids.add(nid)
            try:
                lr = await client.get(f"https://novel.naver.com/best/list?novelId={nid}")
                if lr.status_code != 200:
                    continue
                tm = re.search(r"<h2[^>]*class=\"book_title\"[^>]*>(.*?)</h2>", lr.text, re.S) or re.search(r"<title>(.*?)</title>", lr.text, re.S)
                raw_title = html.unescape(re.sub(r"<[^>]+>", "", tm.group(1))).strip() if tm else f"naver_novel_{nid}"
                raw_title = re.sub(r"\s*[-:|]\s*네이버\s*웹소설.*$", "", raw_title).strip()
                vols = list(dict.fromkeys(re.findall(r"volumeNo=(\d+)", lr.text)))
                vols_sorted = sorted({int(v) for v in vols if v.isdigit()})
                if not vols_sorted:
                    continue
                sample_vols = vols_sorted[:eps_per_novel]
                slug = f"kr_novel_{genre_name}_{nid}"
                ch_records = []
                total_units = 0
                for vno in sample_vols:
                    er = await client.get(f"https://novel.naver.com/best/detail?novelId={nid}&volumeNo={vno}")
                    if er.status_code != 200:
                        continue
                    bm = re.search(r'<div[^>]*class="[^"]*detail_view_content[^"]*"[^>]*>(.*?)</div>', er.text, re.S)
                    if not bm:
                        continue
                    raw_body = html.unescape(re.sub(r"<br\s*/?>", "\n", bm.group(1), flags=re.I))
                    raw_body = re.sub(r"</p>", "\n\n", raw_body, flags=re.I)
                    raw_body = re.sub(r"<[^>]+>", "", raw_body)
                    paras = [p.strip() for p in re.split(r"\r?\n\s*\r?\n|\r?\n", raw_body) if p.strip()]
                    units = _to_units(paras, "kr", min_chars=35, max_units=70)
                    if len(units) < 10:
                        continue
                    ch_id = f"ch{vno:02d}"
                    _save_json(OUT_ROOT / slug / f"{ch_id}.json", units)
                    ch_records.append({"chapter_id": ch_id, "file": f"{ch_id}.json", "bubbles": len(units)})
                    total_units += len(units)

                if ch_records:
                    picked_for_genre += 1
                    info = {
                        "series_folder": slug,
                        "series_name": raw_title,
                        "source": "naver_webnovel",
                        "lang": "kr",
                        "category": genre_name,
                        "url": f"https://novel.naver.com/best/list?novelId={nid}",
                        "chapters": ch_records,
                        "total_chapters": len(ch_records),
                        "total_bubbles": total_units,
                    }
                    _save_json(OUT_ROOT / slug / "_info.json", info)
                    results.append(info)
                    print(f"  [KR] OK {slug} ({raw_title[:30]}) -> {len(ch_records)} ch, {total_units} units", flush=True)
            except Exception as e:
                print(f"  [KR] novel {nid} err: {e}", flush=True)
    return results


# =====================================================================
# 2. ENGLISH NOVELS (Project Gutenberg — diverse hard-prose domains)
# =====================================================================
GUTENBERG_NOVELS = [
    ("1661", "en_novel_detective_sherlock_holmes", "The Adventures of Sherlock Holmes", "thriller_scifi"),
    ("2852", "en_novel_detective_baskervilles", "The Hound of the Baskervilles", "thriller_scifi"),
    ("36", "en_novel_scifi_war_of_the_worlds", "The War of the Worlds", "thriller_scifi"),
    ("164", "en_novel_scifi_20000_leagues", "Twenty Thousand Leagues Under the Sea", "thriller_scifi"),
    ("35", "en_novel_scifi_time_machine", "The Time Machine", "thriller_scifi"),
    ("1184", "en_novel_political_monte_cristo", "The Count of Monte Cristo", "modern_drama"),
    ("1257", "en_novel_historical_three_musketeers", "The Three Musketeers", "murim_cultivation"),
    ("345", "en_novel_horror_dracula", "Dracula", "thriller_scifi"),
    ("84", "en_novel_scifi_frankenstein", "Frankenstein", "thriller_scifi"),
    ("145", "en_novel_medical_drama_middlemarch", "Middlemarch", "modern_drama"),
]


async def collect_en_novels(client: httpx.AsyncClient, chapters_per_book: int = 4) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for gid, slug, title, cat in GUTENBERG_NOVELS:
        url = f"https://www.gutenberg.org/cache/epub/{gid}/pg{gid}.txt"
        try:
            r = await client.get(url)
            if r.status_code != 200:
                print(f"  [EN] {slug} HTTP {r.status_code}", flush=True)
                continue
            text = r.text
            # Strip Gutenberg header/footer
            start_m = re.search(r"\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG.*?\*\*\*", text, re.I)
            end_m = re.search(r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG", text, re.I)
            body = text[start_m.end() if start_m else 0 : end_m.start() if end_m else len(text)]
            raw_paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\r?\n\s*\r?\n", body)]
            good_paras = [p for p in raw_paras if len(p) >= 70 and not p.isupper() and "CHAPTER" not in p[:20].upper()]
            if len(good_paras) < 40:
                continue
            # Sample evenly across the novel into chapters_per_book chunks of ~55 units each
            ch_records = []
            total_units = 0
            step = max(1, (len(good_paras) - 60) // max(1, chapters_per_book))
            for i in range(chapters_per_book):
                offset = min(len(good_paras) - 1, 10 + i * step)
                slice_paras = good_paras[offset : offset + 65]
                units = _to_units(slice_paras, "en", min_chars=55, max_units=60)
                if len(units) < 15:
                    continue
                ch_id = f"ch{i + 1:02d}"
                _save_json(OUT_ROOT / slug / f"{ch_id}.json", units)
                ch_records.append({"chapter_id": ch_id, "file": f"{ch_id}.json", "bubbles": len(units)})
                total_units += len(units)

            if ch_records:
                info = {
                    "series_folder": slug,
                    "series_name": title,
                    "source": "gutenberg",
                    "lang": "en",
                    "category": cat,
                    "url": url,
                    "chapters": ch_records,
                    "total_chapters": len(ch_records),
                    "total_bubbles": total_units,
                }
                _save_json(OUT_ROOT / slug / "_info.json", info)
                results.append(info)
                print(f"  [EN] OK {slug} -> {len(ch_records)} ch, {total_units} units", flush=True)
        except Exception as e:
            print(f"  [EN] {slug} err: {e}", flush=True)
    return results


# =====================================================================
# 3. CHINESE NOVELS (zh.wikisource.org — Political, Martial, Detective, Sci-Fi, Noble)
# =====================================================================
ZH_WIKISOURCE_NOVELS = [
    ("zh_novel_political_sanguo", "三國演義", "murim_cultivation", [
        "三國演義/第001回", "三國演義/第020回", "三國演義/第046回", "三國演義/第080回"
    ]),
    ("zh_novel_martial_shuihu", "水滸傳", "murim_cultivation", [
        "水滸傳/第01回", "水滸傳/第03回", "水滸傳/第23回", "水滸傳/第40回"
    ]),
    ("zh_novel_detective_laocan", "老殘遊記", "thriller_scifi", [
        "老殘遊記/第一回", "老殘遊記/第二回", "老殘遊記/第十五回", "老殘遊記/第十八回"
    ]),
    ("zh_novel_noble_hongloumeng", "紅樓夢", "romance_rofan", [
        "紅樓夢/第001回", "紅樓夢/第003回", "紅樓夢/第027回", "紅樓夢/第040回"
    ]),
    ("zh_novel_cultivation_fengshen", "封神演義", "action_fantasy", [
        "封神演義/第001回", "封神演義/第012回", "封神演義/第035回", "封神演義/第070回"
    ]),
    ("zh_novel_scifi_lunar_colony", "月球殖民地小說", "thriller_scifi", [
        "月球殖民地小說/第一回", "月球殖民地小說/第二回", "月球殖民地小說/第五回", "月球殖民地小說/第十回"
    ]),
    ("zh_novel_mystery_liaozhai", "聊齋誌異", "thriller_scifi", [
        "聊齋誌異/第01卷/畫皮", "聊齋誌異/第02卷/聶小倩", "聊齋誌異/第01卷/勞山道士", "聊齋誌異/第02卷/嬰寧"
    ]),
]


async def collect_zh_novels(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    hdrs = {"User-Agent": WIKI_UA}
    for slug, title, cat, pages in ZH_WIKISOURCE_NOVELS:
        ch_records = []
        total_units = 0
        for idx, page_title in enumerate(pages, 1):
            api_url = (
                "https://zh.wikisource.org/w/api.php?action=parse&prop=text&format=json&redirects=1"
                f"&page={quote(page_title)}"
            )
            try:
                r = await client.get(api_url, headers=hdrs)
                if r.status_code != 200:
                    continue
                data = r.json()
                raw_html = data.get("parse", {}).get("text", {}).get("*", "")
                if not raw_html:
                    continue
                # Extract <p> text
                paras = []
                for pm in re.findall(r"<p[^>]*>(.*?)</p>", raw_html, re.S):
                    clean = html.unescape(re.sub(r"<[^>]+>", "", pm)).strip()
                    clean = re.sub(r"\s+", "", clean)
                    if len(clean) >= 35:
                        paras.append(clean)
                units = _to_units(paras, "zh", min_chars=35, max_units=65)
                if len(units) < 5:
                    continue
                ch_id = f"ch{idx:02d}"
                _save_json(OUT_ROOT / slug / f"{ch_id}.json", units)
                ch_records.append({"chapter_id": ch_id, "file": f"{ch_id}.json", "source_page": page_title, "bubbles": len(units)})
                total_units += len(units)
            except Exception as e:
                print(f"  [ZH] {page_title} err: {e}", flush=True)

        if ch_records:
            info = {
                "series_folder": slug,
                "series_name": title,
                "source": "zh_wikisource",
                "lang": "zh",
                "category": cat,
                "chapters": ch_records,
                "total_chapters": len(ch_records),
                "total_bubbles": total_units,
            }
            _save_json(OUT_ROOT / slug / "_info.json", info)
            results.append(info)
            print(f"  [ZH] OK {slug} ({title}) -> {len(ch_records)} ch, {total_units} units", flush=True)
    return results


async def main() -> None:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(headers={"User-Agent": DEFAULT_UA}, timeout=25.0, follow_redirects=True) as client:
        print("=== Collecting KR Novels (Naver WebNovel) ===", flush=True)
        kr = await collect_kr_novels(client, per_genre=3, eps_per_novel=3)
        print("\n=== Collecting EN Novels (Project Gutenberg) ===", flush=True)
        en = await collect_en_novels(client, chapters_per_book=4)
        print("\n=== Collecting ZH Novels (Chinese Wikisource) ===", flush=True)
        zh = await collect_zh_novels(client)

    all_novels = kr + en + zh
    manifest = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "output_dir": str(OUT_ROOT),
        "total_novels": len(all_novels),
        "total_chapters": sum(n["total_chapters"] for n in all_novels),
        "total_units": sum(n["total_bubbles"] for n in all_novels),
        "by_lang_novels": {"kr": len(kr), "en": len(en), "zh": len(zh)},
        "by_lang_units": {
            "kr": sum(n["total_bubbles"] for n in kr),
            "en": sum(n["total_bubbles"] for n in en),
            "zh": sum(n["total_bubbles"] for n in zh),
        },
        "novels": all_novels,
    }
    _save_json(OUT_ROOT / "_manifest.json", manifest)
    print(
        f"\n=== DONE NOVELS: {manifest['total_novels']} novels | {manifest['total_chapters']} chapters | "
        f"{manifest['total_units']:,} long-prose units ===",
        flush=True,
    )
    print("By lang units:", manifest["by_lang_units"], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
