"""Naver Webtoon (KR) site scraper: search, browse, chapter list, and image extraction."""

import re
from typing import List, Optional
from urllib.parse import parse_qs, quote, urlparse

import httpx

from core.config import DEFAULT_UA
from sites.utils import CloudflareBlockedError, detect_cloudflare, google_translate_text


async def search_naver_kr(client: httpx.AsyncClient, query: str) -> List[dict]:
    out: List[dict] = []
    r = await client.get(
        "https://comic.naver.com/api/search/all",
        params={"keyword": query},
        headers={"Referer": "https://comic.naver.com/"},
    )
    if detect_cloudflare(response=r):
        raise CloudflareBlockedError(
            url=str(r.url),
            status_code=r.status_code,
            reason=f"cloudflare_http_{r.status_code}",
        )
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    data = r.json()
    items = (data.get("searchWebtoonResult") or {}).get("searchViewList") or []
    for it in items[:12]:
        tid = it.get("titleId")
        name = (it.get("titleName") or "").strip()
        if not tid or not name:
            continue
        raw_cover = it.get("thumbnailUrl") or ""
        cover = f"/proxy-img?url={quote(raw_cover, safe='')}&referer={quote('https://comic.naver.com/', safe='')}" if raw_cover else ""
        out.append({
            "title": name,
            "url": f"https://comic.naver.com/webtoon/list?titleId={tid}",
            "cover": cover,
            "source": "naver_kr",
            "source_label": "Naver KR",
            "lang": "korean",
            "chapters_count": it.get("articleTotalCount") or it.get("articleCount"),
        })
    return out


async def browse_naver_kr(client: httpx.AsyncClient, genre: str, sort: str, page: int = 1) -> List[dict]:
    out: List[dict] = []
    try:
        order = "UPDATE" if sort == "latest" else "USER"
        weekdays = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        wk = weekdays[(max(1, page) - 1) % len(weekdays)]
        r = await client.get(
            f"https://comic.naver.com/api/webtoon/titlelist/weekday?week={wk}&order={order}",
            headers={"Referer": "https://comic.naver.com/"},
            timeout=12.0,
        )
        if r.status_code != 200:
            return out
        for item in (r.json().get("titleList") or []):
            if item.get("adult"):
                continue
            tid = item.get("titleId")
            title = (item.get("titleName") or "").strip()
            thumb = (item.get("thumbnailUrl") or "").strip()
            if not tid or not title:
                continue
            cover = f"/proxy-img?url={quote(thumb, safe='')}&referer={quote('https://comic.naver.com/', safe='')}" if thumb else ""
            out.append({
                "title": title[:120],
                "url": f"https://comic.naver.com/webtoon/list?titleId={tid}",
                "cover": cover,
                "source": "naver_kr",
                "lang": "korean",
                "author": "Naver KR",
            })
            if len(out) >= 54:
                break
    except Exception:
        pass
    return out


async def list_chapters(url: str, max_pages: int = 30) -> Optional[dict]:
    qs = parse_qs(urlparse(url).query)
    title_id = (qs.get("titleId") or [None])[0]
    if not title_id:
        return None
    headers = {"User-Agent": DEFAULT_UA, "Referer": url}
    all_chapters = []
    seen_nos = set()
    series_title = f"Naver Webtoon {title_id}"
    series_desc = ""
    async with httpx.AsyncClient(headers=headers, timeout=20.0, follow_redirects=True) as client:
        try:
            info_r = await client.get("https://comic.naver.com/api/article/list/info", params={"titleId": title_id})
            if info_r.status_code == 200:
                info_data = info_r.json()
                series_title = info_data.get("titleName") or series_title
                raw_desc = info_data.get("synopsis") or ""
                if raw_desc:
                    series_desc = await google_translate_text(client, raw_desc, "ar")
        except Exception:
            pass

        total_pages = 1
        page_num = 1
        pages_scanned = 0
        while page_num <= min(total_pages, max_pages):
            try:
                r = await client.get("https://comic.naver.com/api/article/list", params={"titleId": title_id, "page": page_num})
                if r.status_code != 200:
                    break
                data = r.json()
            except Exception:
                break
            if not isinstance(data, dict):
                break
            pages_scanned = page_num
            page_info = data.get("pageInfo") or {}
            try:
                total_pages = int(page_info.get("totalPages") or 1)
            except (TypeError, ValueError):
                total_pages = 1
            articles = data.get("articleList") or []
            if not articles:
                break
            for art in articles:
                if art.get("charge"):
                    continue
                no = str(art.get("no", "")).strip()
                if not no or no in seen_nos:
                    continue
                seen_nos.add(no)
                all_chapters.append({
                    "chapter": no,
                    "title": art.get("subtitle") or f"{no}화",
                    "url": f"https://comic.naver.com/webtoon/detail?titleId={title_id}&no={no}",
                })
            page_num += 1

    return {
        "ok": True,
        "title": series_title,
        "description": series_desc,
        "url": url,
        "series_url": url,
        "pages_scanned": pages_scanned,
        "chapters": all_chapters,
        "total": len(all_chapters),
    }


async def extract_images(url: str) -> dict:
    headers = {"User-Agent": DEFAULT_UA, "Referer": "https://comic.naver.com/"}
    try:
        async with httpx.AsyncClient(headers=headers, timeout=20.0, follow_redirects=True) as client:
            r = await client.get(url)
    except Exception as exc:
        return {
            "ok": False,
            "title": "",
            "url": url,
            "html": "",
            "images": [],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": False,
            "error": f"Naver Webtoon fetch error: {exc}",
        }
    if detect_cloudflare(response=r):
        return {
            "ok": False,
            "title": "",
            "url": str(r.url),
            "html": "",
            "images": [],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": True,
        }
    if r.status_code != 200:
        return {
            "ok": False,
            "title": "",
            "url": str(r.url),
            "html": "",
            "images": [],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": False,
            "status_code": r.status_code,
            "error": f"Naver Webtoon fetch failed (HTTP {r.status_code})",
        }
    html = r.text
    m_title = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
    page_title = m_title.group(1).strip() if m_title else "Naver Webtoon"
    raw_imgs = re.findall(
        r"https://image-comic\.pstatic\.net/webtoon/[^\s\"'<>\\]+_IMAG\d+_\d+\.(?:jpg|jpeg|png|webp)",
        html,
        re.I,
    )
    seen_n = set()
    imgs = []
    for u in raw_imgs:
        if u not in seen_n:
            seen_n.add(u)
            imgs.append(u)
    return {
        "ok": True,
        "title": page_title,
        "url": str(r.url),
        "html": "",
        "images": imgs,
        "dom_images": imgs,
        "intercepted_images": imgs,
        "cloudflare_blocked": False,
    }
