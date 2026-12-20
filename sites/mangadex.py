"""MangaDex API scraper: search, browse, chapter list, and image extraction."""

import re
from typing import List, Optional
from urllib.parse import parse_qs, quote, urlparse

import httpx

from sites.utils import CloudflareBlockedError, detect_cloudflare, google_translate_text

_API_HEADERS = {"User-Agent": "ScanFlowStudio/1.0"}


async def search_mangadex(client: httpx.AsyncClient, query: str) -> List[dict]:
    out: List[dict] = []
    r = await client.get(
        "https://api.mangadex.org/manga",
        params={"title": query, "limit": 12, "includes[]": "cover_art"},
        headers=_API_HEADERS,
    )
    if detect_cloudflare(response=r):
        raise CloudflareBlockedError(
            url=str(r.url),
            status_code=r.status_code,
            reason=f"cloudflare_http_{r.status_code}",
        )
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    try:
        search_payload = r.json()
    except Exception:
        return []
    for m in search_payload.get("data", []):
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
    return out


async def browse_mangadex(
    client: httpx.AsyncClient, genre: str = "all", sort: str = "popular", page: int = 1
) -> List[dict]:
    out: List[dict] = []
    try:
        order_key = "order[latestUploadedChapter]" if sort == "latest" else "order[followedCount]"
        params = {
            "limit": 12,
            "offset": (max(1, page) - 1) * 12,
            "includes[]": "cover_art",
            "availableTranslatedLanguage[]": "en",
            "hasAvailableChapters": "true",
            order_key: "desc",
        }
        r = await client.get("https://api.mangadex.org/manga", params=params, headers=_API_HEADERS)
        if r.status_code != 200:
            return []
        try:
            payload = r.json()
        except Exception:
            return []
        for m in payload.get("data", []):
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
                "author": "MangaDex",
                "chapters_count": None,
            })
        # Ensure the leading browse entry has at least one hosted (non-external, non-empty) EN chapter.
        # On popular sort, top titles are often fully external (e.g. webnovel links with pages=0).
        if out:
            checked = 0
            while checked < min(5, len(out)):
                cand_mid = out[checked]["url"].rstrip("/").split("/")[-1]
                try:
                    fr = await client.get(
                        f"https://api.mangadex.org/manga/{cand_mid}/feed",
                        params={
                            "limit": 1,
                            "translatedLanguage[]": "en",
                            "includeExternalUrl": 0,
                            "includeEmptyPages": 0,
                        },
                        headers=_API_HEADERS,
                    )
                    if fr.status_code == 200:
                        rows = [
                            x
                            for x in (fr.json().get("data") or [])
                            if not (x.get("attributes") or {}).get("externalUrl")
                            and int((x.get("attributes") or {}).get("pages") or 0) > 0
                        ]
                        if rows:
                            if checked > 0:
                                out.insert(0, out.pop(checked))
                            break
                except Exception:
                    break
                checked += 1
    except Exception:
        pass
    return out


async def list_chapters(
    url: str,
    languages: Optional[List[str]] = None,
    max_pages: int = 30,
) -> Optional[dict]:
    parsed = urlparse(url)
    m_id = re.search(r"/title/([0-9a-fA-F-]{36})", parsed.path)
    if not m_id:
        return None
    mid = m_id.group(1)

    if languages is not None:
        eff_langs = [l.strip() for l in languages if l and l.strip() and l.strip().lower() != "all"]
    else:
        qs = parse_qs(parsed.query)
        raw_langs = qs.get("lang") or qs.get("translatedLanguage") or qs.get("translatedLanguage[]") or []
        parsed_langs: List[str] = []
        for rl in raw_langs:
            for part in str(rl).split(","):
                p = part.strip()
                if p:
                    parsed_langs.append(p)
        if parsed_langs:
            eff_langs = [] if any(p.lower() == "all" for p in parsed_langs) else parsed_langs
        else:
            eff_langs = ["en"]

    multi_lang = len(eff_langs) != 1
    chapters_out = []
    seen_ch = set()
    series_title = "MangaDex"
    series_desc = ""
    pages_scanned = 0
    limit = 100
    offset = 0
    page_cap = max(1, min(max_pages, 20))

    async with httpx.AsyncClient(headers=_API_HEADERS, timeout=20.0, follow_redirects=True) as client:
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

        for page_idx in range(1, page_cap + 1):
            params: dict = {
                "limit": limit,
                "offset": offset,
                "order[chapter]": "desc",
                "includeExternalUrl": 0,
                "includeEmptyPages": 0,
            }
            if eff_langs:
                params["translatedLanguage[]"] = eff_langs if len(eff_langs) > 1 else eff_langs[0]

            try:
                fr = await client.get(f"https://api.mangadex.org/manga/{mid}/feed", params=params)
                if fr.status_code != 200:
                    if page_idx == 1:
                        return {
                            "ok": False,
                            "title": series_title,
                            "description": series_desc,
                            "series_url": url,
                            "pages_scanned": 0,
                            "chapters": [],
                            "total": 0,
                            "error": f"MangaDex feed fetch failed (HTTP {fr.status_code})",
                        }
                    break
                payload = fr.json()
            except Exception as exc:
                if page_idx == 1:
                    return {
                        "ok": False,
                        "title": series_title,
                        "description": series_desc,
                        "series_url": url,
                        "pages_scanned": 0,
                        "chapters": [],
                        "total": 0,
                        "error": f"MangaDex feed error: {exc}",
                    }
                break

            batch = payload.get("data") or []
            pages_scanned = page_idx
            if not batch:
                break

            for item in batch:
                cid = item.get("id")
                a = item.get("attributes") or {}
                if a.get("externalUrl") or int(a.get("pages") or 0) <= 0:
                    continue
                ch_num = str(a.get("chapter") or "").strip()
                ch_lang = str(a.get("translatedLanguage") or "").strip()
                ch_title = (a.get("title") or "").strip()
                dedup_key = (ch_num, ch_lang) if multi_lang else ch_num
                if ch_num and dedup_key in seen_ch:
                    continue
                if ch_num:
                    seen_ch.add(dedup_key)
                label = f"Ch. {ch_num}" + (f" — {ch_title}" if ch_title else "") if ch_num else (ch_title or cid[:8])
                chapters_out.append({
                    "title": label,
                    "chapter": ch_num,
                    "url": f"https://mangadex.org/chapter/{cid}",
                })

            offset += len(batch)
            total_avail = int(payload.get("total") or 0)
            if len(batch) < limit or (total_avail > 0 and offset >= total_avail):
                break

        return {
            "ok": True,
            "title": series_title,
            "description": series_desc,
            "series_url": url,
            "pages_scanned": pages_scanned,
            "chapters": chapters_out,
            "total": len(chapters_out),
        }


async def extract_images(url: str) -> Optional[dict]:
    m_id = re.search(r"/chapter/([0-9a-fA-F-]{36})", urlparse(url).path)
    if not m_id:
        return None
    cid = m_id.group(1)
    try:
        async with httpx.AsyncClient(headers=_API_HEADERS, timeout=20.0, follow_redirects=True) as client:
            r = await client.get(f"https://api.mangadex.org/at-home/server/{cid}")
            if r.status_code != 200:
                return None
            data = r.json()
    except Exception:
        return None
    base_url = (data.get("baseUrl") or "").rstrip("/")
    ch = data.get("chapter") or {}
    ch_hash = (ch.get("hash") or "").strip()
    files = ch.get("data") or []
    mode = "data"
    if not files:
        files = ch.get("dataSaver") or []
        mode = "data-saver"
    if not base_url or not ch_hash or not files:
        return None
    imgs = [f"{base_url}/{mode}/{ch_hash}/{fn}" for fn in files if fn]
    if not imgs:
        return None
    return {
        "title": f"MangaDex Chapter {cid[:8]}",
        "url": url,
        "html": "",
        "images": imgs,
        "dom_images": imgs,
        "intercepted_images": imgs,
    }
