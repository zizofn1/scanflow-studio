"""mihumh.com (咪虎漫画) site scraper: Chinese manhua search, browse, chapters & Playwright extract."""

import re
from html.parser import HTMLParser
from typing import Dict, List, Optional
from urllib.parse import quote, urljoin

import httpx

from core.config import AD_RE, DEFAULT_UA
from sites.utils import CloudflareBlockedError, detect_cloudflare, google_translate_text, playwright_extract_images

ORIGIN = "https://mihumh.com"
_HEADERS = {
    "User-Agent": DEFAULT_UA,
    "Referer": f"{ORIGIN}/",
}


def _clean_title(raw: str) -> str:
    t = re.sub(r"\s+", " ", (raw or "")).strip()
    t = re.sub(r"漫画封面$", "", t).strip()
    t = re.sub(r"封面$", "", t).strip()
    return t


class _MihumhCardParser(HTMLParser):
    """Extracts /comic/<id> cards with clean title and cover image."""

    def __init__(self):
        super().__init__()
        self.items: List[Dict[str, str]] = []
        self._href: Optional[str] = None
        self._cover = ""
        self._alt = ""
        self._txt: List[str] = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "a":
            h = (d.get("href") or "").strip()
            if re.match(r"^/comic/\d+/?$", h) or re.match(r"^https?://mihumh\.com/comic/\d+/?$", h):
                self._href = urljoin(ORIGIN, h)
                self._cover = ""
                self._alt = (d.get("title") or "").strip()
                self._txt = []
        elif tag == "img" and self._href is not None:
            src_u = d.get("data-src") or d.get("src") or ""
            if src_u and not self._cover:
                self._cover = urljoin(ORIGIN, src_u)
            if not self._alt and d.get("alt"):
                self._alt = d.get("alt", "").strip()

    def handle_data(self, data):
        if self._href is not None:
            self._txt.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            raw_txt = " ".join("".join(self._txt).split()).strip()
            alt_clean = _clean_title(self._alt)
            title = alt_clean if alt_clean else _clean_title(raw_txt)
            if title:
                self.items.append({
                    "url": self._href.rstrip("/"),
                    "title": title,
                    "cover": self._cover,
                })
            self._href = None


def _parse_cards(html: str, limit: int = 30) -> List[dict]:
    parser = _MihumhCardParser()
    parser.feed(html)
    seen = set()
    out: List[dict] = []
    for it in parser.items:
        u = it["url"]
        if u in seen:
            continue
        seen.add(u)
        out.append({
            "title": it["title"][:120],
            "url": u,
            "cover": it["cover"],
            "source": "custom:mihumh.com",
            "source_label": "mihumh.com",
            "lang": "ch",
            "author": "mihumh.com",
        })
        if len(out) >= limit:
            break
    return out


async def search_mihumh(client: httpx.AsyncClient, src: dict, query: str) -> List[dict]:
    q = (query or "").strip()
    if not q:
        return []
    url = f"{ORIGIN}/search?q={quote(q)}"
    last_err: Optional[Exception] = None
    got_200 = False
    for _ in range(2):
        try:
            r = await client.get(url, headers=_HEADERS, timeout=15.0, follow_redirects=True)
            if detect_cloudflare(response=r):
                raise CloudflareBlockedError(
                    url=str(r.url),
                    status_code=r.status_code,
                    reason=f"cloudflare_http_{r.status_code}",
                )
            if r.status_code != 200:
                last_err = RuntimeError(f"HTTP {r.status_code}")
                continue
            got_200 = True
            items = _parse_cards(r.text, limit=20)
            if items:
                return items
        except CloudflareBlockedError:
            raise
        except Exception as e:
            last_err = e
            continue
    if not got_200 and last_err is not None:
        raise last_err
    return []


async def browse_mihumh(client: httpx.AsyncClient, src: dict, sort: str, page: int) -> List[dict]:
    url = f"{ORIGIN}/" if page <= 1 else f"{ORIGIN}/search?q=&page={page}"
    try:
        r = await client.get(url, headers=_HEADERS, timeout=15.0, follow_redirects=True)
        if r.status_code != 200:
            return []
        return _parse_cards(r.text, limit=30)
    except Exception:
        return []


def parse_chapters_from_html(html: str, url: str) -> List[dict]:
    """Parse ALL chapters from mihumh.com __NUXT_DATA__ SSR payload (with <a> fallback)."""
    seen = set()
    chapters: List[dict] = []

    m_comic_id = re.search(r"/comic/(\d+)", url)
    comic_id = m_comic_id.group(1) if m_comic_id else ""
    m_nuxt = re.search(r'<script[^>]+id="__NUXT_DATA__"[^>]*>([\s\S]*?)</script>', html)
    if comic_id and m_nuxt:
        try:
            import json
            nuxt = json.loads(m_nuxt.group(1))
            if isinstance(nuxt, list):
                for item in nuxt:
                    if not isinstance(item, dict):
                        continue
                    if "episodeId" not in item or "name" not in item:
                        continue
                    ep_idx = item.get("episodeId")
                    nm_idx = item.get("name")
                    allow_idx = item.get("isAllowRead")
                    if not isinstance(ep_idx, int) or not isinstance(nm_idx, int):
                        continue
                    if ep_idx >= len(nuxt) or nm_idx >= len(nuxt):
                        continue
                    is_allowed = nuxt[allow_idx] if isinstance(allow_idx, int) and allow_idx < len(nuxt) else True
                    if is_allowed is False:
                        continue
                    ep_id = str(nuxt[ep_idx] or "").strip()
                    text = re.sub(r"\s+", " ", str(nuxt[nm_idx] or "")).strip()
                    if not ep_id or not text:
                        continue
                    href = f"{ORIGIN}/comic/{comic_id}/chapter/{ep_id}"
                    if href in seen:
                        continue
                    seen.add(href)
                    m_ch = re.search(r"第\s*(\d+(?:\.\d+)?)\s*[话話回]", text) or re.search(r"(\d+(?:\.\d+)?)", text)
                    ch_num = m_ch.group(1) if m_ch else str(len(chapters) + 1)
                    chapters.append({
                        "url": href,
                        "title": text[:120],
                        "chapter": ch_num,
                    })
                chapters.sort(
                    key=lambda c: float(c["chapter"]) if re.match(r"^\d+(?:\.\d+)?$", str(c["chapter"])) else 0.0,
                    reverse=True,
                )
        except Exception:
            chapters = []
            seen.clear()

    if not chapters:
        for m in re.finditer(
            r'<a[^>]+href=["\']((?:https?://mihumh\.com)?/comic/\d+/chapter/\d+)["\'][^>]*>([\s\S]*?)</a>',
            html,
            re.I,
        ):
            href = urljoin(ORIGIN, m.group(1).strip())
            inner = re.sub(r"<[^>]+>", " ", m.group(2))
            text = re.sub(r"\s+", " ", inner).strip()
            if not text or text in ("开始阅读", "继续阅读") or "站内可看" in text:
                continue
            if href in seen:
                continue
            seen.add(href)
            m_ch = re.search(r"第\s*(\d+(?:\.\d+)?)\s*[话話回]", text) or re.search(r"(\d+(?:\.\d+)?)", text)
            ch_num = m_ch.group(1) if m_ch else str(len(chapters) + 1)
            chapters.append({
                "url": href,
                "title": text[:120],
                "chapter": ch_num,
            })
    return chapters


async def list_chapters(url: str) -> Optional[dict]:
    try:
        async with httpx.AsyncClient(headers=_HEADERS, timeout=5.5, follow_redirects=True) as client:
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
            if r.status_code != 200:
                return None
            html = r.text
    except Exception:
        return None

    m_title = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
    page_title = re.sub(r"漫画_.*$|\s*-\s*咪虎漫画.*$", "", m_title.group(1)).strip() if m_title else url
    m_desc = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
    synopsis = m_desc.group(1).strip() if m_desc else ""

    chapters = parse_chapters_from_html(html, url)

    if not chapters:
        return None
    if synopsis:
        async with httpx.AsyncClient(timeout=6.0) as gt_c:
            synopsis = await google_translate_text(gt_c, synopsis, "ar")
    return {
        "ok": True,
        "title": page_title,
        "synopsis": synopsis,
        "series_url": url,
        "pages_scanned": 1,
        "chapters": chapters,
        "total": len(chapters),
    }


def is_cover_image(url: str) -> bool:
    """Return True if URL points to a cover/ad asset rather than a chapter panel."""
    ul = (url or "").strip().lower()
    if not ul:
        return True
    if "/cover/" in ul or "cover.mihumh.top" in ul:
        return True
    return bool(AD_RE.search(ul))


def filter_chapter_images(urls: List[str]) -> List[str]:
    """Deduplicate image URLs and exclude mihumh covers and ad/icon assets."""
    seen = set()
    out: List[str] = []
    for raw in urls or []:
        u = raw.get("url", "") if isinstance(raw, dict) else str(raw or "")
        u = u.strip()
        if not u or u in seen or not u.startswith(("http://", "https://")):
            continue
        if is_cover_image(u):
            continue
        seen.add(u)
        out.append(u)
    return out


def extract_images_from_nuxt_html(html: str) -> List[str]:
    """Extract chapter panel image URLs from mihumh __NUXT_DATA__ or reader <img> tags."""
    candidates: List[str] = []
    img_re = re.compile(r"^https?://[^\s\"'<>\\]+\.(?:jpg|jpeg|png|webp|avif)(?:\?.*)?$", re.I)

    m_nuxt = re.search(r'<script[^>]+id="__NUXT_DATA__"[^>]*>([\s\S]*?)</script>', html or "")
    if m_nuxt:
        try:
            import json
            nuxt = json.loads(m_nuxt.group(1))
            if isinstance(nuxt, list):
                for entry in nuxt:
                    if isinstance(entry, str) and img_re.match(entry.strip()):
                        candidates.append(entry.strip())
        except Exception:
            pass

    if not candidates and html:
        for m in re.finditer(
            r'<img[^>]+(?:data-src|data-lazy-src|data-original|src)=["\'](https?://[^"\']+)["\']',
            html,
            re.I,
        ):
            u = m.group(1).strip()
            if img_re.match(u):
                candidates.append(u)

    return filter_chapter_images(candidates)


async def extract_images(url: str) -> dict:
    res = await playwright_extract_images(url)
    if not isinstance(res, dict):
        return {
            "ok": False,
            "title": "",
            "url": url,
            "html": "",
            "images": [],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": False,
        }
    if res.get("cloudflare_blocked"):
        return res

    filtered = filter_chapter_images(res.get("images") or [])
    if not filtered:
        filtered = filter_chapter_images(res.get("dom_images") or [])
    if not filtered:
        filtered = filter_chapter_images(res.get("intercepted_images") or [])
    if not filtered and res.get("html"):
        filtered = extract_images_from_nuxt_html(res["html"])

    res["images"] = filtered
    res["dom_images"] = [
        x for x in (res.get("dom_images") or [])
        if not is_cover_image(x.get("url", "") if isinstance(x, dict) else str(x or ""))
    ]
    res["intercepted_images"] = filter_chapter_images(res.get("intercepted_images") or [])
    res["ok"] = bool(filtered)
    return res
