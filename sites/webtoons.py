"""Webtoons (EN / ZH) site scraper: search, browse, chapter list, and image extraction."""

import html as _html
import re
from html.parser import HTMLParser
from typing import List, Optional
from urllib.parse import parse_qs, quote, urljoin, urlparse

import httpx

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


def _extract_webtoon_episodes_from_html(html: str, base_url: str) -> List[dict]:
    """Extract real Webtoons episodes (no fabricated gaps) from a list page."""
    out: List[dict] = []
    seen_eps = set()
    for m in re.finditer(
        r'<a\b[^>]*href=["\']([^"\']*episode_no=(\d+)[^"\']*)["\'][^>]*>(.*?)</a>',
        html or "",
        re.S | re.I,
    ):
        href_raw, ep_no, inner = m.group(1), m.group(2), m.group(3)
        if ep_no in seen_eps:
            continue
        seen_eps.add(ep_no)
        full_href = urljoin(base_url, _html.unescape(href_raw.strip()))
        subj_m = re.search(r'class=["\'][^"\']*\bsubj\b[^"\']*["\'][^>]*>(.*?)</', inner, re.S | re.I)
        raw_title = subj_m.group(1) if subj_m else inner
        clean_title = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", raw_title))).strip()
        if not clean_title:
            clean_title = f"Episode {ep_no}"
        out.append({
            "chapter": str(int(ep_no)),
            "title": clean_title[:120],
            "url": full_href,
        })
    return out


async def list_chapters(url: str, max_pages: int = 30) -> Optional[dict]:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    title_no = (qs.get("title_no") or qs.get("titleNo") or [None])[0]
    if not title_no:
        return None
    headers = {"User-Agent": DEFAULT_UA, "Referer": "https://www.webtoons.com/"}
    if "/episodeList" in parsed.path:
        list_url = f"https://www.webtoons.com{parsed.path}?title_no={title_no}&page=1"
    else:
        base_path = re.sub(r"/list/?$", "", parsed.path.rstrip("/"))
        list_url = f"https://www.webtoons.com{base_path}/list?title_no={title_no}&page=1"

    series_title = f"Webtoon {title_no}"
    synopsis = ""
    canonical_list_url = list_url
    all_by_no = {}
    pages_scanned = 0

    try:
        async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
            for page_num in range(1, max(1, max_pages) + 1):
                if page_num == 1:
                    page_url = list_url
                elif re.search(r"([?&]page=)\d+", canonical_list_url, re.I):
                    page_url = re.sub(r"([?&]page=)\d+", rf"\g<1>{page_num}", canonical_list_url, flags=re.I)
                else:
                    sep = "&" if "?" in canonical_list_url else "?"
                    page_url = f"{canonical_list_url}{sep}page={page_num}"

                r = await client.get(page_url)
                if detect_cloudflare(response=r):
                    return {
                        "ok": False,
                        "title": "",
                        "synopsis": "",
                        "series_url": str(r.url),
                        "pages_scanned": pages_scanned,
                        "chapters": [],
                        "total": 0,
                        "cloudflare_blocked": True,
                    }
                if r.status_code != 200:
                    if page_num == 1:
                        return {
                            "ok": False,
                            "title": "",
                            "synopsis": "",
                            "series_url": str(r.url),
                            "pages_scanned": 0,
                            "chapters": [],
                            "total": 0,
                            "cloudflare_blocked": False,
                            "status_code": r.status_code,
                            "error": f"Webtoons list fetch failed (HTTP {r.status_code})",
                        }
                    break

                html = r.text
                pages_scanned = page_num
                if page_num == 1:
                    canonical_list_url = str(r.url)
                    m_title = re.search(r'<h1[^>]*class="[^"]*subj[^"]*"[^>]*>(.*?)</h1>', html, re.S) or re.search(r"<title>(.*?)</title>", html, re.S)
                    series_title = re.sub(r"<[^>]+>", "", m_title.group(1)).strip() if m_title else series_title
                    series_title = re.sub(r"\s*\|\s*WEBTOON.*$", "", series_title).strip()
                    m_syn = re.search(r'<p[^>]*class="[^"]*summary[^"]*"[^>]*>(.*?)</p>', html, re.S | re.I)
                    synopsis = re.sub(r"<[^>]+>", "", m_syn.group(1)).strip() if m_syn else ""
                    if synopsis:
                        synopsis = await google_translate_text(client, synopsis, "ar")

                batch = _extract_webtoon_episodes_from_html(html, str(r.url))
                added_here = 0
                for ep in batch:
                    if ep["chapter"] not in all_by_no:
                        all_by_no[ep["chapter"]] = ep
                        added_here += 1
                if added_here == 0:
                    break
                if not re.search(rf"[?&]page={page_num + 1}\b", html, re.I):
                    break
    except Exception as exc:
        if not all_by_no:
            return {
                "ok": False,
                "title": "",
                "synopsis": "",
                "series_url": canonical_list_url,
                "pages_scanned": pages_scanned,
                "chapters": [],
                "total": 0,
                "cloudflare_blocked": False,
                "error": f"Webtoons list error: {exc}",
            }

    if not all_by_no:
        return None
    all_chapters = sorted(all_by_no.values(), key=lambda c: int(c["chapter"]), reverse=True)
    return {
        "ok": True,
        "title": series_title,
        "synopsis": synopsis,
        "series_url": canonical_list_url,
        "pages_scanned": pages_scanned,
        "chapters": all_chapters,
        "total": len(all_chapters),
        "cloudflare_blocked": False,
    }


async def extract_images(url: str) -> dict:
    headers = {"User-Agent": DEFAULT_UA, "Referer": "https://www.webtoons.com/"}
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
            "error": f"Webtoons fetch error: {exc}",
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
            "error": f"Webtoons fetch failed (HTTP {r.status_code})",
        }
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
        "ok": True,
        "title": page_title,
        "url": str(r.url),
        "html": "",
        "images": imgs,
        "dom_images": imgs,
        "intercepted_images": imgs,
        "cloudflare_blocked": False,
    }
