"""Generic WordPress / MangaThemesia / Madara / VortexScans / hentai20.io scrapers."""

import json
import re
from html.parser import HTMLParser
from typing import Dict, List, Optional
from urllib.parse import quote_plus, urljoin, urlparse

import httpx

from core.config import AD_RE, DEFAULT_UA
from sites.utils import (
    CloudflareBlockedError,
    detect_cloudflare,
    extract_chapters_from_html,
    google_translate_text,
)


async def search_custom_html(client: httpx.AsyncClient, src: dict, q: str) -> List[dict]:
    origin = src.get("origin", "").rstrip("/")
    host = src.get("host", "custom")
    if not origin:
        return []
    results = []
    cf_err: Optional[CloudflareBlockedError] = None
    last_err: Optional[Exception] = None
    got_200 = False
    for search_url in (
        f"{origin}/?s={quote_plus(q)}",
        f"{origin}/?s={quote_plus(q)}&post_type=wp-manga",
    ):
        try:
            r = await client.get(search_url, timeout=12.0)
            if detect_cloudflare(response=r):
                cf_err = CloudflareBlockedError(
                    url=str(r.url),
                    status_code=r.status_code,
                    reason=f"cloudflare_http_{r.status_code}",
                )
                break
            if r.status_code != 200:
                last_err = RuntimeError(f"HTTP {r.status_code}")
                continue
            got_200 = True

            class _SearchParser(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.items = []
                    self._href = None
                    self._title_attr = ""
                    self._cover = ""
                    self._txt = []

                def handle_starttag(self, tag, attrs):
                    d = dict(attrs)
                    if tag == "a":
                        h = d.get("href", "")
                        if h and ("/manga/" in h or "/comic/" in h or "/series/" in h or "/webtoon/" in h):
                            self._href = urljoin(origin, h)
                            self._title_attr = (d.get("title") or "").strip()
                            self._cover = ""
                            self._txt = []
                    elif tag == "img" and self._href is not None and not self._cover:
                        src_u = d.get("data-src") or d.get("src") or ""
                        if src_u and src_u.startswith("http"):
                            self._cover = src_u

                def handle_data(self, data):
                    if self._href is not None:
                        self._txt.append(data)

                def handle_endtag(self, tag):
                    if tag == "a" and self._href is not None:
                        t = self._title_attr or " ".join("".join(self._txt).split()).strip()
                        if t and len(t) >= 2:
                            self.items.append((self._href, t, self._cover))
                        self._href = None

            p = _SearchParser()
            p.feed(r.text)
            seen = set()
            for href, title, cover in p.items:
                if href in seen or "?" in href or href.rstrip("/").endswith(("/manga", "/comic", "/series", "/webtoon")):
                    continue
                if any(x in href for x in ("/chapter", "/ch-", "/ep-", "/search/", "/genre/")):
                    continue
                seen.add(href)
                results.append({
                    "title": title[:120],
                    "url": href,
                    "cover": cover,
                    "source": src.get("id", f"custom:{host}"),
                    "lang": "en",
                    "author": host,
                })
                if len(results) >= 12:
                    break
            if results:
                break
        except CloudflareBlockedError as e:
            cf_err = e
            break
        except Exception as e:
            last_err = e
            continue
    if results:
        return results
    if cf_err is not None:
        raise cf_err
    if not got_200 and last_err is not None:
        raise last_err
    return results


async def browse_custom_html(client: httpx.AsyncClient, src: dict, genre: str, sort: str, page: int) -> List[dict]:
    origin = src.get("origin", "").rstrip("/")
    host = src.get("host", "custom")
    if not origin:
        return []
    order = "update" if sort == "latest" else "popular"
    has_genre_filter = genre.lower() not in ("all", "18+")
    g_param = f"&genre={genre.lower()}" if has_genre_filter else ""
    p_param = f"&page={page}" if page > 1 else ""
    if has_genre_filter:
        urls_to_try = (
            [
                f"{origin}/manga/?page={page}&status=&type=&order={order}{g_param}",
                f"{origin}/manga/page/{page}/?status=&type=&order={order}{g_param}",
            ]
            if page > 1
            else [
                f"{origin}/manga/?status=&type=&order={order}{g_param}",
            ]
        )
    else:
        urls_to_try = (
            [
                f"{origin}/manga/?page={page}&status=&type=&order={order}",
                f"{origin}/manga/page/{page}/?status=&type=&order={order}",
                f"{origin}/series?page={page}",
            ]
            if page > 1
            else [
                f"{origin}/manga/?status=&type=&order={order}{p_param}",
                f"{origin}/series?page={page}",
                f"{origin}/",
            ]
        )
    out: List[dict] = []
    seen = set()
    for u in urls_to_try:
        if len(out) > 0:
            break
        try:
            r = await client.get(u, timeout=8.0)
            if r.status_code != 200:
                continue

            class _BrowseParser(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.by_href: Dict[str, dict] = {}
                    self._href = None
                    self._title_attr = ""
                    self._cover = ""
                    self._img_alt = ""
                    self._txt = []

                def handle_starttag(self, tag, attrs):
                    d = dict(attrs)
                    if tag == "a":
                        h = d.get("href", "")
                        if h and any(p in h for p in ("/manga/", "/comic/", "/comics/", "/series/", "/manhwa/", "/title/", "/webtoon/")):
                            self._href = urljoin(origin, h).split("#")[0]
                            self._title_attr = (d.get("title") or "").strip()
                            self._cover = ""
                            self._img_alt = ""
                            self._txt = []
                    elif tag == "img" and self._href is not None and not self._cover:
                        su = d.get("data-src") or d.get("data-lazy-src") or d.get("src") or ""
                        if su and not su.startswith("data:"):
                            self._cover = urljoin(origin, su)
                        if not self._img_alt and d.get("alt"):
                            self._img_alt = d.get("alt", "").strip()

                def handle_data(self, data):
                    if self._href is not None:
                        self._txt.append(data)

                def handle_endtag(self, tag):
                    if tag == "a" and self._href is not None:
                        t = self._title_attr or " ".join("".join(self._txt).split()).strip() or self._img_alt
                        entry = self.by_href.setdefault(self._href, {"title": "", "cover": ""})
                        if self._cover and not entry["cover"]:
                            entry["cover"] = self._cover
                        if t and len(t) >= 2 and (not entry["title"] or re.fullmatch(r"[\d.\s/★⭐]+", entry["title"])):
                            entry["title"] = t
                        self._href = None

            p = _BrowseParser()
            p.feed(r.text)
            if not p.by_href:
                m_rest = re.search(r'"rest_url"\s*:\s*"([^"]+wp-json/manga[^"]+)"', r.text)
                if m_rest:
                    rest_url = m_rest.group(1).replace("\\/", "/")
                    try:
                        rr = await client.post(rest_url, json={"page": page}, timeout=8.0)
                        if rr.status_code == 200:
                            arr = rr.json()
                            if isinstance(arr, list):
                                for it in arr:
                                    if not isinstance(it, dict):
                                        continue
                                    iu = (it.get("url") or "").strip()
                                    ititle = (it.get("title") or "").strip()
                                    icov = (it.get("cover") or "").strip()
                                    if iu and ititle and iu not in seen:
                                        seen.add(iu)
                                        out.append({
                                            "title": ititle[:120],
                                            "url": iu,
                                            "cover": icov,
                                            "source": src.get("id", f"custom:{host}"),
                                            "lang": "en",
                                            "author": host,
                                        })
                                        if len(out) >= 54:
                                            break
                    except Exception:
                        pass
            for href, info in p.by_href.items():
                title = info["title"]
                cover = info["cover"]
                if not cover or href in seen or "?" in href or href.rstrip("/").endswith(("/manga", "/comic", "/comics", "/series", "/manhwa", "/title", "/webtoon", "/list-mode")):
                    continue
                if any(x in href for x in ("/chapter", "/ch-", "/ep-", "/genre/")):
                    continue
                if not title or re.fullmatch(r"[\d.\s/★⭐]+", title) or len(title) < 3:
                    slug = href.rstrip("/").split("/")[-1]
                    slug = re.sub(r"-[a-f0-9]{6,}$", "", slug)
                    title = slug.replace("-", " ").replace("_", " ").strip().title() or title
                seen.add(href)
                out.append({
                    "title": title[:120],
                    "url": href,
                    "cover": cover,
                    "source": src.get("id", f"custom:{host}"),
                    "lang": "en",
                    "author": host,
                })
                if len(out) >= 54:
                    break
        except Exception:
            continue
    return out


async def list_chapters_httpx(url: str) -> Optional[dict]:
    parsed_init = urlparse(url)
    try:
        headers = {"User-Agent": DEFAULT_UA, "Referer": f"{parsed_init.scheme}://{parsed_init.netloc}/"}
        async with httpx.AsyncClient(headers=headers, timeout=5.0, follow_redirects=True) as client:
            r = await client.get(url)
            if detect_cloudflare(response=r):
                return {
                    "ok": False,
                    "title": "",
                    "synopsis": "",
                    "series_url": str(r.url),
                    "pages_scanned": 0,
                    "chapters": [],
                    "total": 0,
                    "cloudflare_blocked": True,
                }
            if r.status_code == 200 and r.text:
                # Roliascan (mangapeak theme) loads full chapter lists via /auth/manga-chapters?manga_id=...
                if "roliascan." in parsed_init.netloc.lower():
                    m_mid = (
                        re.search(r'data-manga-id=["\'](\d+)["\']', r.text, re.I)
                        or re.search(r'"post_id"\s*:\s*"(\d+)"', r.text, re.I)
                    )
                    if m_mid:
                        origin = f"{parsed_init.scheme}://{parsed_init.netloc}"
                        rc = await client.get(
                            f"{origin}/auth/manga-chapters",
                            params={"manga_id": m_mid.group(1)},
                            headers={**headers, "Accept": "application/json", "Referer": str(r.url)},
                        )
                        if rc.status_code == 200:
                            payload = rc.json()
                            chapters_out = []
                            seen_ch_urls = set()
                            for it in (payload.get("chapters") or []):
                                ch_url = str(it.get("url") or "").strip()
                                if not ch_url or ch_url in seen_ch_urls:
                                    continue
                                seen_ch_urls.add(ch_url)
                                ch_num = str(it.get("chapter") or "").strip()
                                raw_title = str(it.get("title") or "").strip()
                                if not raw_title or raw_title.upper() == "N/A":
                                    raw_title = f"Chapter {ch_num}" if ch_num else ch_url.rstrip("/").split("/")[-1]
                                chapters_out.append({
                                    "url": ch_url,
                                    "title": raw_title[:120],
                                    "chapter": ch_num,
                                })
                            if chapters_out:
                                m_title = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.S | re.I)
                                page_title = re.sub(r"\s+", " ", m_title.group(1)).strip() if m_title else url
                                m_syn = (
                                    re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', r.text, re.I)
                                )
                                synopsis = re.sub(r"\s+", " ", m_syn.group(1)).strip()[:600] if m_syn else ""
                                if synopsis:
                                    synopsis = await google_translate_text(client, synopsis, "ar")
                                return {
                                    "ok": True,
                                    "title": page_title,
                                    "synopsis": synopsis,
                                    "series_url": str(r.url),
                                    "pages_scanned": 1,
                                    "chapters": chapters_out,
                                    "total": len(chapters_out),
                                    "cloudflare_blocked": False,
                                }

                parsed_html = extract_chapters_from_html(r.text, str(r.url))
                if len(parsed_html.get("chapters", [])) == 1 and "/read/" in parsed_html["chapters"][0].get("url", ""):
                    try:
                        r2 = await client.get(parsed_html["chapters"][0]["url"])
                        if r2.status_code == 200 and r2.text:
                            p2 = extract_chapters_from_html(r2.text, str(r2.url))
                            if len(p2.get("chapters", [])) > 1:
                                parsed_html["chapters"] = p2["chapters"]
                    except Exception:
                        pass
                if parsed_html.get("chapters"):
                    m_syn = (
                        re.search(r'<div[^>]*class="[^"]*summary__content[^"]*"[^>]*>(.*?)</div>', r.text, re.S | re.I)
                        or re.search(r'<div[^>]*class="[^"]*entry-content[^"]*"[^>]*>(.*?)</div>', r.text, re.S | re.I)
                        or re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', r.text, re.I)
                    )
                    synopsis = re.sub(r"<[^>]+>", " ", m_syn.group(1)).strip() if m_syn else ""
                    synopsis = re.sub(r"\s+", " ", synopsis)[:600]
                    if synopsis:
                        synopsis = await google_translate_text(client, synopsis, "ar")
                    return {
                        "ok": True,
                        "title": parsed_html.get("title") or url,
                        "synopsis": synopsis,
                        "series_url": str(r.url),
                        "pages_scanned": 1,
                        "chapters": parsed_html["chapters"],
                        "total": len(parsed_html["chapters"]),
                        "cloudflare_blocked": False,
                    }
    except Exception:
        pass
    return None


async def extract_images_httpx(url: str) -> Optional[dict]:
    parsed_u = urlparse(url)
    try:
        gen_headers = {"User-Agent": DEFAULT_UA, "Referer": f"{parsed_u.scheme}://{parsed_u.netloc}/"}
        async with httpx.AsyncClient(headers=gen_headers, timeout=20.0, follow_redirects=True) as client:
            r = await client.get(url)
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
            if r.status_code == 200 and r.text:
                html = r.text
                m_title = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
                page_title = re.sub(r"\s+", " ", m_title.group(1)).strip() if m_title else url
                imgs: List[str] = []
                seen_g = set()

                # Roliascan (mangapeak theme) serves chapter images via /auth/chapter-content?chapter_id=...
                if "roliascan." in parsed_u.netloc.lower():
                    m_cid = (
                        re.search(r"-(\d+)/?$", urlparse(str(r.url)).path)
                        or re.search(r'data-chapter-id=["\'](\d+)["\']', html, re.I)
                    )
                    if m_cid:
                        origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
                        ri = await client.get(
                            f"{origin}/auth/chapter-content",
                            params={"chapter_id": m_cid.group(1)},
                            headers={**gen_headers, "Accept": "application/json", "Referer": str(r.url)},
                        )
                        if ri.status_code == 200:
                            payload = ri.json()
                            for u in (payload.get("images") or []):
                                u_clean = str(u).replace("\\/", "/").strip()
                                if u_clean.startswith("http") and u_clean not in seen_g:
                                    seen_g.add(u_clean)
                                    imgs.append(u_clean)
                            if imgs:
                                return {
                                    "title": page_title,
                                    "url": str(r.url),
                                    "html": "",
                                    "images": imgs,
                                    "dom_images": imgs,
                                    "intercepted_images": imgs,
                                }

                m_ts = re.search(r"ts_reader\.run\(\s*(\{.*?\})\s*\)\s*;?", html, re.S)
                if m_ts:
                    try:
                        ts_data = json.loads(m_ts.group(1))
                        for src_obj in ts_data.get("sources") or []:
                            for u in src_obj.get("images") or []:
                                u_clean = str(u).replace("\\/", "/").strip()
                                if u_clean.startswith("http") and u_clean not in seen_g:
                                    seen_g.add(u_clean)
                                    imgs.append(u_clean)
                    except Exception:
                        pass

                if len(imgs) < 2:
                    for m_img in re.finditer(r'<img[^>]+(?:data-lazy-src|data-src|src)=["\'](https?://[^"\']+)["\']', html, re.I):
                        u_clean = m_img.group(1).strip()
                        ul = u_clean.lower()
                        if u_clean in seen_g or ul.endswith((".gif", ".svg", ".ico")):
                            continue
                        if AD_RE.search(ul) or any(
                            k in ul
                            for k in (
                                "logo", "avatar", "banner", "icon", "gravatar", "emoji",
                                "cover", "thumb", "thumbnail", "/covers/",
                                "150x150", "193x278", "214x306", "300x400",
                            )
                        ):
                            continue
                        if re.search(r"\.(?:jpg|jpeg|png|webp|avif)(?:\?|$)", ul):
                            seen_g.add(u_clean)
                            imgs.append(u_clean)

                if len(imgs) >= 2:
                    return {
                        "title": page_title,
                        "url": str(r.url),
                        "html": "",
                        "images": imgs,
                        "dom_images": imgs,
                        "intercepted_images": imgs,
                    }
    except Exception:
        pass
    return None
