"""Webtoons (EN / ZH) site scraper: search, browse, chapter list, and image extraction."""

import html as _html
import re
from html.parser import HTMLParser
from typing import List, Optional
from urllib.parse import parse_qs, quote, urlparse

import httpx
from fastapi import HTTPException

from core.config import AD_RE, DEFAULT_UA
from sites.utils import CloudflareBlockedError, detect_cloudflare, google_translate_text


async def search_webtoons(
    client: httpx.AsyncClient, query: str, lang_path: str, source_key: str, ocr_lang: str
) -> List[dict]:
    out: List[dict] = []
    r = await client.get(
        f"https://www.webtoons.com/{lang_path}/search",
        params={"keyword": query},
        headers={"Referer": "https://www.webtoons.com/"},
    )
    if detect_cloudflare(response=r):
        raise CloudflareBlockedError(
            url=str(r.url),
            status_code=r.status_code,
            reason=f"cloudflare_http_{r.status_code}",
        )
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    seen_ids = set()
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\']*title_no=(\d+)[^"\']*)["\'][^>]*>(.*?)</a>', r.text, re.S | re.I):
        href, tid, inner = m.group(1), m.group(2), m.group(3)
        if tid in seen_ids:
            continue
        subj_m = re.search(r'class=["\'][^"\']*\b(?:subj|title)\b[^"\']*["\'][^>]*>(.*?)</', inner, re.S | re.I)
        img_m = re.search(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', inner, re.I)
        title = _html.unescape(re.sub(r"<[^>]+>", "", subj_m.group(1)).strip()) if subj_m else ""
        if not title and img_m:
            alt_m = re.search(r'alt=["\']([^"\']+)["\']', inner, re.I)
            if alt_m:
                title = _html.unescape(alt_m.group(1).strip())
        if not title:
            continue
        seen_ids.add(tid)
        full_url = href if href.startswith("http") else f"https://www.webtoons.com{href}"
        if "/list" not in full_url:
            full_url = f"https://www.webtoons.com/{lang_path}/episodeList?titleNo={tid}"
        raw_cover = img_m.group(1) if img_m else ""
        cover = f"/proxy-img?url={quote(raw_cover, safe='')}&referer={quote('https://www.webtoons.com/', safe='')}" if raw_cover else ""
        out.append({
            "title": title,
            "url": full_url,
            "cover": cover,
            "source": source_key,
            "source_label": "Webtoons EN" if source_key == "webtoons_en" else "Webtoons ZH",
            "lang": ocr_lang,
            "chapters_count": None,
        })
        if len(out) >= 12:
            break
    return out


async def browse_webtoons(
    client: httpx.AsyncClient, lang_path: str, source_id: str, genre: str, sort: str, page: int = 1
) -> List[dict]:
    genre_map = {
        "all": "originals",
        "action": "action",
        "romance": "romance",
        "fantasy": "fantasy",
        "drama": "drama",
        "thriller": "thriller",
        "comedy": "comedy",
        "18+": "romance",
    }
    g = genre_map.get(genre.lower(), "originals")
    if g == "originals":
        url = f"https://www.webtoons.com/{lang_path}/originals?sortOrder={'UPDATE' if sort == 'latest' else 'MANA'}"
    else:
        url = f"https://www.webtoons.com/{lang_path}/genres/{g}?sortOrder={'UPDATE' if sort == 'latest' else 'MANA'}"
    out: List[dict] = []
    try:
        r = await client.get(url, headers={"Referer": "https://www.webtoons.com/"}, timeout=12.0)
        if r.status_code != 200:
            return out

        class _WTParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.items = []
                self._href = None
                self._cover = ""
                self._alt = ""
                self._in_subj = False
                self._subj = []

            def handle_starttag(self, tag, attrs):
                d = dict(attrs)
                if tag == "a":
                    h = d.get("href", "")
                    if "webtoons.com/" in h and "/list?title_no=" in h:
                        self._href = h
                        self._cover = ""
                        self._alt = ""
                        self._subj = []
                elif self._href is not None:
                    if tag == "img" and not self._cover:
                        su = d.get("data-src") or d.get("src") or ""
                        if su.startswith("http"):
                            self._cover = su
                        self._alt = (d.get("alt") or "").strip()
                    elif "subj" in (d.get("class") or ""):
                        self._in_subj = True

            def handle_data(self, data):
                if self._href is not None and self._in_subj:
                    self._subj.append(data)

            def handle_endtag(self, tag):
                if tag in ("p", "span", "strong", "div") and self._in_subj:
                    self._in_subj = False
                if tag == "a" and self._href is not None:
                    t = " ".join("".join(self._subj).split()).strip() or self._alt
                    if not t and self._href:
                        try:
                            t = self._href.rstrip("/").split("/")[-2].replace("-", " ").title()
                        except Exception:
                            t = ""
                    if t and self._cover:
                        self.items.append((self._href, t, self._cover))
                    self._href = None

        p = _WTParser()
        p.feed(r.text)
        seen = set()
        for href, title, cover in p.items:
            if href in seen:
                continue
            seen.add(href)
            out.append({
                "title": title[:120],
                "url": href,
                "cover": cover,
                "source": source_id,
                "lang": "ch" if lang_path != "en" else "en",
                "author": f"Webtoons {lang_path.upper()}",
            })
    except Exception:
        pass
    start = (max(1, page) - 1) * 18
    return out[start : start + 18] if start < len(out) else []


async def list_chapters(url: str) -> Optional[dict]:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    title_no = (qs.get("title_no") or [None])[0]
    if not title_no:
        return None
    headers = {"User-Agent": DEFAULT_UA, "Referer": "https://www.webtoons.com/"}
    base_path = re.sub(r"/list/?$", "", parsed.path.rstrip("/"))
    list_url = f"https://www.webtoons.com{base_path}/list?title_no={title_no}&page=1"
    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
        r = await client.get(list_url)
        if r.status_code != 200:
            return None
        html = r.text
        m_title = re.search(r'<h1[^>]*class="[^"]*subj[^"]*"[^>]*>(.*?)</h1>', html, re.S) or re.search(r"<title>(.*?)</title>", html, re.S)
        series_title = re.sub(r"<[^>]+>", "", m_title.group(1)).strip() if m_title else f"Webtoon {title_no}"
        series_title = re.sub(r"\s*\|\s*WEBTOON.*$", "", series_title).strip()
        m_syn = re.search(r'<p[^>]*class="[^"]*summary[^"]*"[^>]*>(.*?)</p>', html, re.S | re.I)
        synopsis = re.sub(r"<[^>]+>", "", m_syn.group(1)).strip() if m_syn else ""
        if synopsis:
            synopsis = await google_translate_text(client, synopsis, "ar")
        eps = [int(x) for x in re.findall(r"episode_no=(\d+)", html)]
        if not eps:
            return None
        max_ep = max(eps)
        all_chapters = [
            {
                "chapter": str(n),
                "title": f"Episode {n}",
                "url": f"https://www.webtoons.com{base_path}/ep-{n}/viewer?title_no={title_no}&episode_no={n}",
            }
            for n in range(max_ep, 0, -1)
        ]
        return {
            "ok": True,
            "title": series_title,
            "synopsis": synopsis,
            "series_url": list_url,
            "pages_scanned": 1,
            "chapters": all_chapters,
            "total": len(all_chapters),
        }


async def extract_images(url: str) -> dict:
    headers = {"User-Agent": DEFAULT_UA, "Referer": "https://www.webtoons.com/"}
    async with httpx.AsyncClient(headers=headers, timeout=20.0, follow_redirects=True) as client:
        r = await client.get(url)
        if r.status_code != 200:
            raise HTTPException(status_code=r.status_code, detail="Webtoons fetch failed")
        html = r.text
    m_title = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
    page_title = m_title.group(1).strip() if m_title else "Webtoons"
    raw_imgs = re.findall(r"https://webtoon-phinf\.pstatic\.net/[^\s\"'<>\\]+", html, re.I)
    seen_w = set()
    imgs = []
    for u in raw_imgs:
        if u not in seen_w and "type=q90" in u and not u.lower().endswith(".gif"):
            seen_w.add(u)
            imgs.append(u)
    if not imgs:
        for u in raw_imgs:
            if u not in seen_w and not u.lower().endswith(".gif") and not AD_RE.search(u):
                seen_w.add(u)
                imgs.append(u)
    return {
        "title": page_title,
        "url": str(r.url),
        "html": "",
        "images": imgs,
        "dom_images": imgs,
        "intercepted_images": imgs,
    }
