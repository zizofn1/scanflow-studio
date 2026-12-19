"""MangaDex API scraper: search and chapter list."""

import re
from typing import List, Optional
from urllib.parse import quote, urlparse

import httpx

from sites.utils import google_translate_text


async def search_mangadex(client: httpx.AsyncClient, query: str) -> List[dict]:
    out: List[dict] = []
    try:
        r = await client.get(
            "https://api.mangadex.org/manga",
            params={"title": query, "limit": 12, "includes[]": "cover_art"},
        )
        if r.status_code != 200:
            return []
        for m in r.json().get("data", []):
            mid = m.get("id")
            attrs = m.get("attributes") or {}
            titles = attrs.get("title") or {}
            title = titles.get("en") or next(iter(titles.values()), "")
            if not mid or not title:
                continue
            cover_fn = ""
            for rel in m.get("relationships", []):
                if rel.get("type") == "cover_art":
                    cover_fn = (rel.get("attributes") or {}).get("fileName", "")
                    break
            raw_cover = f"https://uploads.mangadex.org/covers/{mid}/{cover_fn}.256.jpg" if cover_fn else ""
            cover = f"/proxy-img?url={quote(raw_cover, safe='')}&referer={quote('https://mangadex.org/', safe='')}" if raw_cover else ""
            orig_lang = attrs.get("originalLanguage", "en")
            ocr_lang = "korean" if orig_lang == "ko" else "ch"
            out.append({
                "title": title,
                "url": f"https://mangadex.org/title/{mid}",
                "cover": cover,
                "source": "mangadex",
                "source_label": "MangaDex",
                "lang": ocr_lang,
                "chapters_count": None,
            })
    except Exception:
        pass
    return out


async def list_chapters(url: str) -> Optional[dict]:
    m_id = re.search(r"/title/([0-9a-fA-F-]{36})", urlparse(url).path)
    if not m_id:
        return None
    mid = m_id.group(1)
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        series_title = "MangaDex"
        series_desc = ""
        try:
            mr = await client.get(f"https://api.mangadex.org/manga/{mid}")
            if mr.status_code == 200:
                attrs = mr.json().get("data", {}).get("attributes", {}) or {}
                t_map = attrs.get("title") or {}
                series_title = t_map.get("en") or next(iter(t_map.values()), series_title)
                d_map = attrs.get("description") or {}
                series_desc = d_map.get("en") or next(iter(d_map.values()), "")
        except Exception:
            series_desc = ""
        series_desc = await google_translate_text(client, series_desc, "ar")
        fr = await client.get(
            f"https://api.mangadex.org/manga/{mid}/feed",
            params={"limit": 100, "order[chapter]": "desc", "translatedLanguage[]": "en"},
        )
        chapters_out = []
        if fr.status_code == 200:
            seen_ch = set()
            for item in fr.json().get("data", []):
                cid = item.get("id")
                a = item.get("attributes") or {}
                ch_num = a.get("chapter") or ""
                ch_title = (a.get("title") or "").strip()
                if ch_num and ch_num in seen_ch:
                    continue
                if ch_num:
                    seen_ch.add(ch_num)
                label = f"Ch. {ch_num}" + (f" — {ch_title}" if ch_title else "") if ch_num else (ch_title or cid[:8])
                chapters_out.append({
                    "title": label,
                    "chapter": ch_num,
                    "url": f"https://mangadex.org/chapter/{cid}",
                })
        return {
            "ok": True,
            "title": series_title,
            "description": series_desc,
            "series_url": url,
            "pages_scanned": 1,
            "chapters": chapters_out,
            "total": len(chapters_out),
        }
