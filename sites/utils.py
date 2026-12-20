"""Shared utilities for site scrapers: HTML chapter parsing, Google Translate synopsis, Playwright fallback."""

import asyncio
import json
import re
import threading
import time
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from playwright.async_api import Browser, Playwright, async_playwright

from core.config import AD_RE, DEFAULT_UA

CF_FAST_FAIL_TIMEOUT = 5.5
PLAYWRIGHT_CHAPTERS_TIMEOUT = 25.0
PLAYWRIGHT_EXTRACT_TIMEOUT = 30.0
PLAYWRIGHT_ANALYZE_TIMEOUT = 20.0

CF_INTERSTITIAL_MARKERS = (
    "cf-chl",
    "/cdn-cgi/challenge-platform",
    "cf-browser-verification",
    "attention required! | cloudflare",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "__cf_chl_",
    "cf-challenge-running",
    "window._cf_chl_opt",
)

CF_WIDGET_MARKERS = (
    "cf-turnstile",
    "challenges.cloudflare.com/turnstile",
    "challenge-platform",
)

CF_CHALLENGE_MARKERS = CF_INTERSTITIAL_MARKERS + CF_WIDGET_MARKERS

CF_TITLE_MARKERS = (
    "just a moment",
    "attention required",
    "checking your browser",
    "ddos-guard",
)

_ENRICH_CACHE: Dict[str, Tuple[float, Optional[int], str]] = {}
_ENRICH_TTL = 600.0
_ENRICH_MAX_SIZE = 500


class CloudflareBlockedError(Exception):
    """Raised when a site returns a Cloudflare/Turnstile challenge."""

    def __init__(self, url: str = "", status_code: Optional[int] = None, reason: str = "cloudflare_blocked"):
        super().__init__(reason)
        self.url = url
        self.status_code = status_code
        self.reason = reason


def detect_cloudflare(
    status_code: Optional[int] = None,
    body: str = "",
    headers: Optional[Dict[str, str]] = None,
    title: str = "",
    response: Optional[Any] = None,
) -> bool:
    """Detect Cloudflare / Turnstile challenges from status code, headers, HTML body, or title."""
    if response is not None:
        if status_code is None:
            sc = getattr(response, "status_code", None)
            if sc is None:
                sc = getattr(response, "status", None)
            status_code = sc
        if headers is None:
            headers = getattr(response, "headers", None)
        if not body:
            raw_text = getattr(response, "text", None)
            if isinstance(raw_text, str):
                body = raw_text

    hdrs = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    snippet = (body or "")[:8000].lower()
    eff_title = (title or "").lower()
    if not eff_title and snippet:
        m_t = re.search(r"<title[^>]*>(.*?)</title>", snippet, re.S | re.I)
        if m_t:
            eff_title = re.sub(r"<[^>]+>", "", m_t.group(1)).strip().lower()

    has_cf_mitigated = hdrs.get("cf-mitigated", "") == "challenge"
    has_cf_header = (
        "cloudflare" in hdrs.get("server", "")
        or bool(hdrs.get("cf-ray"))
        or has_cf_mitigated
    )
    has_interstitial = any(m in snippet for m in CF_INTERSTITIAL_MARKERS)
    has_widget = any(m in snippet for m in CF_WIDGET_MARKERS)
    has_cf_title = any(m in eff_title for m in CF_TITLE_MARKERS)

    if has_cf_mitigated:
        return True
    if status_code in (403, 503) and (has_cf_header or has_interstitial or has_widget or has_cf_title):
        return True
    if status_code == 429 and has_cf_header and (has_interstitial or has_widget or has_cf_title):
        return True
    if has_interstitial:
        return True
    if has_widget and has_cf_title:
        return True
    if has_cf_title and (
        "cloudflare" in snippet
        or has_cf_header
        or "just a moment" in eff_title
        or "attention required" in eff_title
    ):
        return True
    return False


def _force_close_sync_browser(holder: dict) -> None:
    """Best-effort cleanup of a sync Playwright browser from another thread on timeout."""
    b = holder.get("browser")
    if b is not None:
        try:
            b.close()
        except Exception:
            pass


async def _close_playwright_resources(page: Any, context: Any, response_tasks: Optional[set] = None) -> None:
    """Safely cancel pending tasks and close Playwright page/context."""
    if response_tasks:
        for t in list(response_tasks):
            if not t.done():
                t.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(*response_tasks, return_exceptions=True),
                timeout=1.5,
            )
        except Exception:
            pass
    if page is not None:
        try:
            await asyncio.wait_for(page.close(), timeout=2.0)
        except Exception:
            pass
    if context is not None:
        try:
            await asyncio.wait_for(context.close(), timeout=3.0)
        except Exception:
            pass

_pw_instance: Optional[Playwright] = None
_browser_instance: Optional[Browser] = None
_browser_lock = asyncio.Lock()


async def get_browser() -> Browser:
    """Reuse one Chromium instance across Playwright calls."""
    global _pw_instance, _browser_instance
    async with _browser_lock:
        if _browser_instance is not None and _browser_instance.is_connected():
            return _browser_instance
        if _pw_instance is None:
            _pw_instance = await async_playwright().start()
        _browser_instance = await _pw_instance.chromium.launch(headless=True)
        return _browser_instance


async def close_browser() -> None:
    """Close shared Playwright Chromium instance on shutdown."""
    global _pw_instance, _browser_instance
    async with _browser_lock:
        if _browser_instance is not None:
            try:
                await _browser_instance.close()
            except Exception:
                pass
            _browser_instance = None
        if _pw_instance is not None:
            try:
                await _pw_instance.stop()
            except Exception:
                pass
            _pw_instance = None


def is_browser_warm() -> bool:
    return bool(_browser_instance and _browser_instance.is_connected())


async def google_translate_text(client: httpx.AsyncClient, text: str, target: str = "ar") -> str:
    """Translate short synopsis text via Google Translate endpoints with fallback."""
    clean = (text or "").strip()
    if not clean:
        return ""
    if re.search(r"[\u0600-\u06FF]", clean) and not re.search(r"[A-Za-z]{4,}", clean):
        return clean
    snippet = clean[:1200]
    # Primary: clients5 (dict-chrome-ex) — less prone to 429 than gtx
    try:
        r = await client.get(
            "https://clients5.google.com/translate_a/t",
            params={"client": "dict-chrome-ex", "sl": "auto", "tl": target, "q": snippet},
            timeout=5.0,
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and data:
                first = data[0]
                if isinstance(first, list) and first and first[0]:
                    return str(first[0]).strip()
                if isinstance(first, str) and first.strip():
                    return first.strip()
    except Exception:
        pass
    # Fallback: GTX endpoint
    try:
        r = await client.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "q": snippet},
            timeout=5.0,
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and data and isinstance(data[0], list):
                out = "".join(str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0])
                if out.strip():
                    return out.strip()
    except Exception:
        pass
    return clean


def extract_chapters_from_html(html: str, base_url: str) -> dict:
    """Parse chapter links and numbers from standard HTML series pages."""

    class _ChapterLinkParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.in_title = False
            self.title_parts: List[str] = []
            self.cur_href: Optional[str] = None
            self.cur_text: List[str] = []
            self.links: List[Tuple[str, str]] = []

        def handle_starttag(self, tag, attrs):
            t = tag.lower()
            if t == "title":
                self.in_title = True
            elif t == "a":
                attr_map = dict(attrs)
                href = (attr_map.get("href") or "").strip()
                if href and not href.startswith(("#", "javascript:")):
                    self.cur_href = href
                    self.cur_text = []

        def handle_endtag(self, tag):
            t = tag.lower()
            if t == "title":
                self.in_title = False
            elif t == "a" and self.cur_href is not None:
                txt = " ".join(" ".join(self.cur_text).split())
                self.links.append((self.cur_href, txt))
                self.cur_href = None
                self.cur_text = []

        def handle_data(self, data):
            if self.in_title:
                self.title_parts.append(data)
            if self.cur_href is not None:
                self.cur_text.append(data)

    parser = _ChapterLinkParser()
    parser.feed(html)
    page_title = " ".join("".join(parser.title_parts).split())

    found = []
    seen_urls = set()
    base_parsed = urlparse(base_url)

    for href, txt in parser.links:
        full_url = urljoin(base_url, href)
        p = urlparse(full_url)
        if p.scheme not in ("http", "https") or p.netloc != base_parsed.netloc:
            continue
        norm_url = full_url.rstrip("/")
        if norm_url in seen_urls:
            continue
        if not re.search(
            r"(?:episode_no=\d+|[-_/]chapter[-_/]?\d+|[-_/]ch[-_/]?\d+|[-_/]ep[-_/]?\d+|/manga/[^/]+/\d+|第\d+話|\d+화)",
            full_url + " " + txt,
            re.I,
        ):
            continue
        if re.search(r"(/list\?|#comment|facebook|twitter|discord)", full_url, re.I) and "episode_no=" not in full_url:
            continue
        label = re.sub(r"^(?:Read\s+(?:Comic|Novel)\s*)", "", txt, flags=re.I).strip() or full_url.rstrip("/").split("/")[-1]
        label = re.sub(r"\s*(?:\bNew\b|\b\d+\s*(?:days?|hours?|mins?|weeks?|months?)(?:\s+ago)?)\s*$", "", label, flags=re.I).strip()
        m_num = (
            re.search(r"episode_no=(\d+(?:\.\d+)?)", full_url, re.I)
            or re.search(r"/(?:chapter|ch|ep)[-_]?(\d+(?:[.-]\d+)?)", full_url, re.I)
            or re.search(r"/(\d+(?:\.\d+)?)/?$", p.path)
            or re.search(r"(?:ch(?:apter)?|ep(?:isode)?|第|화|الفصل)\s*[-_./]?\s*(\d+(?:[.-]\d+)?)", label, re.I)
        )
        ch_num = m_num.group(1).replace("-", ".") if m_num else ""
        if ch_num and not re.search(r"\d", label):
            label = f"Chapter {ch_num}"
        seen_urls.add(norm_url)
        found.append({"url": full_url, "title": label[:120], "chapter": ch_num})

    # VortexScans renders only ~25 latest chapters in HTML; expand sequential range max_ch..1
    if "vortexscans.org" in base_parsed.netloc.lower() and found:
        nums = []
        sample_prefix = ""
        for item in found:
            m_v = re.match(r"^(https?://[^/]+/series/[^/]+/chapter-)(\d+)$", item["url"], re.I)
            if m_v:
                sample_prefix = m_v.group(1)
                nums.append(int(m_v.group(2)))
        if sample_prefix and nums:
            max_ch = max(nums)
            if max_ch > len(found) and max_ch <= 1500:
                existing_by_num = {int(it["chapter"]): it for it in found if str(it.get("chapter", "")).isdigit()}
                expanded = []
                for n in range(max_ch, 0, -1):
                    if n in existing_by_num:
                        expanded.append(existing_by_num[n])
                    else:
                        expanded.append({
                            "url": f"{sample_prefix}{n}",
                            "title": f"Chapter {n}",
                            "chapter": str(n),
                        })
                found = expanded

    return {"title": page_title, "chapters": found}


def derive_series_url_from_chapter(chapter_url: str) -> str:
    """Derive a series home/list URL from a single chapter URL."""
    if not chapter_url or not chapter_url.startswith("http"):
        return ""
    p = urlparse(chapter_url)
    host = (p.hostname or "").lower()
    qs = parse_qs(p.query)
    if "webtoons.com" in host:
        title_no = (qs.get("title_no") or [None])[0]
        if title_no:
            parts = [seg for seg in p.path.split("/") if seg]
            if len(parts) >= 3:
                return f"https://www.webtoons.com/{parts[0]}/{parts[1]}/{parts[2]}/list?title_no={title_no}"
    if "comic.naver.com" in host:
        title_id = (qs.get("titleId") or [None])[0]
        if title_id:
            return f"https://comic.naver.com/webtoon/list?titleId={title_id}"
    m_ch = re.match(r"^/([a-z0-9-]+?)-(?:chapter|ch|ep)-\d+/?$", p.path, re.I)
    if m_ch:
        return f"{p.scheme}://{p.netloc}/manga/{m_ch.group(1)}/"
    m_madara = re.match(r"^(/manga/[^/]+/)", p.path, re.I)
    if m_madara:
        return f"{p.scheme}://{p.netloc}{m_madara.group(1)}"
    return ""


def _store_enrich_cache(url: str, count: Optional[int], latest: str) -> None:
    if len(_ENRICH_CACHE) >= _ENRICH_MAX_SIZE:
        oldest_key = min(_ENRICH_CACHE, key=lambda k: _ENRICH_CACHE[k][0])
        _ENRICH_CACHE.pop(oldest_key, None)
    _ENRICH_CACHE[url] = (time.monotonic(), count, latest)


async def enrich_latest_items(items: List[dict], headers: dict, limit: int = 24) -> None:
    """Enrich catalog/search cards with latest_chapter and chapters_count concurrently (cached, 2.5s timeout)."""
    if not items:
        return
    now = time.monotonic()
    targets: List[dict] = []
    for it in items[:limit]:
        if it.get("latest_chapter"):
            continue
        u = it.get("url") or ""
        if not u.startswith("http"):
            continue
        cached = _ENRICH_CACHE.get(u)
        if cached is not None and (now - cached[0]) < _ENRICH_TTL:
            if cached[1] is not None:
                it["chapters_count"] = cached[1]
            if cached[2]:
                it["latest_chapter"] = cached[2]
            continue
        targets.append(it)

    if not targets:
        return

    sem = asyncio.Semaphore(6)

    async def _one(client: httpx.AsyncClient, item: dict):
        u = item.get("url") or ""
        if not u.startswith("http"):
            return
        async with sem:
            try:
                if "comic.naver.com" in u:
                    qs = parse_qs(urlparse(u).query)
                    tid = (qs.get("titleId") or [None])[0]
                    if tid:
                        r = await client.get("https://comic.naver.com/api/article/list", params={"titleId": tid, "page": 1})
                        if r.status_code == 200:
                            data = r.json()
                            total_cnt = (data.get("pageInfo") or {}).get("totalRows") or data.get("totalCount")
                            arts = data.get("articleList") or data.get("chargeList") or []
                            if arts:
                                no = arts[0].get("no")
                                cnt = int(total_cnt or no or len(arts))
                                latest = f"{no}화" if no else arts[0].get("subtitle", "")[:16]
                                item["chapters_count"] = cnt
                                item["latest_chapter"] = latest
                                _store_enrich_cache(u, cnt, latest)
                            elif total_cnt:
                                cnt = int(total_cnt)
                                latest = f"{total_cnt}화"
                                item["chapters_count"] = cnt
                                item["latest_chapter"] = latest
                                _store_enrich_cache(u, cnt, latest)
                    return
                r = await client.get(u)
                if r.status_code != 200:
                    return
                if "webtoons.com" in u:
                    eps = [int(x) for x in re.findall(r"episode_no=(\d+)", r.text)]
                    if eps:
                        m_ep = max(eps)
                        latest = f"Ep. {m_ep}"
                        item["chapters_count"] = m_ep
                        item["latest_chapter"] = latest
                        _store_enrich_cache(u, m_ep, latest)
                elif "mihumh.com" in u:
                    from sites.mihumh import parse_chapters_from_html
                    ch_list = parse_chapters_from_html(r.text, str(r.url))
                    if ch_list:
                        cnt = len(ch_list)
                        first_ch = ch_list[0].get("chapter") or ""
                        latest = f"Ch. {first_ch}" if first_ch else (ch_list[0].get("title") or "")[:18]
                        item["chapters_count"] = cnt
                        item["latest_chapter"] = latest
                        _store_enrich_cache(u, cnt, latest)
                else:
                    parsed_c = extract_chapters_from_html(r.text, str(r.url))
                    ch_list = parsed_c.get("chapters") or []
                    if ch_list:
                        cnt = len(ch_list)
                        first_ch = ch_list[0].get("chapter") or ""
                        latest = f"Ch. {first_ch}" if first_ch else (ch_list[0].get("title") or "")[:18]
                        item["chapters_count"] = cnt
                        item["latest_chapter"] = latest
                        _store_enrich_cache(u, cnt, latest)
            except Exception:
                pass

    try:
        async with httpx.AsyncClient(headers=headers, timeout=2.5, follow_redirects=True) as client:
            await asyncio.wait_for(
                asyncio.gather(*(_one(client, it) for it in targets), return_exceptions=True),
                timeout=3.0,
            )
    except Exception:
        pass


async def playwright_list_chapters(
    url: str,
    max_pages: int = 30,
    overall_timeout: float = PLAYWRIGHT_CHAPTERS_TIMEOUT,
    cf_timeout: float = CF_FAST_FAIL_TIMEOUT,
) -> dict:
    """Fallback Playwright chapter-list scraper with CF fast-fail and strict timeout/cleanup."""
    context = None
    page = None
    goto_timeout_ms = int(min(cf_timeout, overall_timeout) * 1000)

    def _cf_result(title: str = "", final_url: str = "") -> dict:
        eff_url = final_url or url
        return {
            "ok": False,
            "title": title,
            "url": eff_url,
            "series_url": eff_url,
            "chapters": [],
            "total": 0,
            "cloudflare_blocked": True,
        }

    async def _run() -> dict:
        nonlocal context, page
        browser = await get_browser()
        context = await browser.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        cf_event = asyncio.Event()

        def _on_resp(resp):
            try:
                req = getattr(resp, "request", None)
                if req is None or getattr(req, "resource_type", "") == "document":
                    if detect_cloudflare(status_code=resp.status, headers=resp.headers):
                        cf_event.set()
            except Exception:
                pass

        page.on("response", _on_resp)
        extract_js = """() => {
            const selectors = [
                "li.wp-manga-chapter a", "#chapterlist li a", ".eplister li a", "#_listUl li a",
                "a[href*='chapter']", "a[href*='episode_no=']", "a[href*='/ch-']", "a[href*='/ep-']"
            ];
            let links = [];
            for (const sel of selectors) {
                const found = Array.from(document.querySelectorAll(sel));
                if (found.length >= 2) { links = found; break; }
            }
            const out = [];
            const seenLocal = new Set();
            for (const a of links) {
                const href = a.href;
                if (!href || !/^https?:/i.test(href) || seenLocal.has(href)) continue;
                seenLocal.add(href);
                const text = (a.textContent || "").replace(/\\s+/g, " ").trim();
                const mExplicit =
                    text.match(/(?:第|제)\\s*(\\d+(?:\\.\\d+)?)\\s*[話话回화회]?/i) ||
                    text.match(/(\\d+(?:\\.\\d+)?)\\s*[話话回화회]/i) ||
                    text.match(/(?:ch(?:apter)?|chapitre|ep(?:isode)?|#)\\s*\\.?\\s*(\\d+(?:\\.\\d+)?)/i) ||
                    href.match(/(?:chapter|chapitre|ch|ep|episode|episode_no=)[-_\\/]?(\\d+(?:\\.\\d+)?)/i);
                let chNum = mExplicit ? mExplicit[1] : null;
                if (!chNum) {
                    const mAny = text.match(/\\b(\\d{1,3}(?:\\.\\d+)?)\\b/);
                    if (mAny) chNum = mAny[1];
                }
                out.push({ chapter: chNum || String(out.length + 1), title: text || href, url: href });
            }
            return out;
        }"""
        all_chapters = []
        seen_urls = set()
        series_title = ""
        final_url = url
        parsed = urlparse(url)
        is_webtoons = "webtoons.com" in (parsed.hostname or "").lower()
        has_page_param = bool(re.search(r"([?&]page=)\d+", url, re.I))

        for page_num in range(1, max_pages + 1):
            if page_num == 1:
                cur_url = url
            elif has_page_param:
                cur_url = re.sub(r"([?&]page=)\d+", rf"\g<1>{page_num}", url, flags=re.I)
            elif is_webtoons and "/list" in parsed.path:
                cur_url = f"{url}{'&' if '?' in url else '?'}page={page_num}"
            else:
                break
            try:
                resp = await page.goto(cur_url, wait_until="domcontentloaded", timeout=goto_timeout_ms)
            except Exception as goto_exc:
                if page_num == 1:
                    try:
                        p_title = await page.title()
                        p_html = (await page.content())[:8000]
                        if cf_event.is_set() or detect_cloudflare(body=p_html, title=p_title):
                            return _cf_result(p_title, page.url)
                    except Exception:
                        pass
                    raise asyncio.TimeoutError(str(goto_exc)) from goto_exc
                break

            resp_status = resp.status if resp is not None else None
            resp_headers = resp.headers if resp is not None else None
            try:
                page_title = await page.title()
            except Exception:
                page_title = ""
            try:
                page_html = (await page.content())[:8000]
            except Exception:
                page_html = ""
            if cf_event.is_set() or detect_cloudflare(
                status_code=resp_status,
                body=page_html,
                headers=resp_headers,
                title=page_title,
            ):
                return _cf_result(page_title, page.url)

            await page.wait_for_timeout(1200)
            if page_num == 1:
                series_title = page_title or await page.title()
                final_url = page.url
            batch = await page.evaluate(extract_js)
            added_here = 0
            for ch in batch:
                if ch["url"] not in seen_urls:
                    seen_urls.add(ch["url"])
                    all_chapters.append(ch)
                    added_here += 1
            if added_here == 0:
                break
        return {
            "ok": True,
            "title": series_title,
            "url": final_url,
            "series_url": final_url,
            "chapters": all_chapters,
            "total": len(all_chapters),
            "cloudflare_blocked": False,
        }

    try:
        return await asyncio.wait_for(_run(), timeout=overall_timeout)
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "title": "",
            "url": url,
            "series_url": url,
            "chapters": [],
            "total": 0,
            "cloudflare_blocked": False,
            "status_code": 504,
            "error": f"Playwright chapters timed out after {overall_timeout:.1f}s",
        }
    except NotImplementedError:
        holder: dict = {}
        cancel_ev = threading.Event()

        def _sync_chapters():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True)
                holder["browser"] = b
                ctx = None
                pg = None
                try:
                    if cancel_ev.is_set():
                        return _cf_result("", url)
                    ctx = b.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
                    ctx.set_default_timeout(int(overall_timeout * 1000))
                    pg = ctx.new_page()
                    resp = pg.goto(url, wait_until="domcontentloaded", timeout=goto_timeout_ms)
                    t = pg.title()
                    html_snip = (pg.content() or "")[:8000]
                    if detect_cloudflare(
                        status_code=resp.status if resp is not None else None,
                        body=html_snip,
                        headers=resp.headers if resp is not None else None,
                        title=t,
                    ):
                        return _cf_result(t, pg.url)
                    if cancel_ev.is_set():
                        return {
                            "ok": False,
                            "title": t,
                            "url": pg.url,
                            "series_url": pg.url,
                            "chapters": [],
                            "total": 0,
                            "cloudflare_blocked": False,
                            "status_code": 504,
                            "error": f"Playwright chapters timed out after {overall_timeout:.1f}s",
                        }
                    pg.wait_for_timeout(1200)
                    res = extract_chapters_from_html(pg.content(), pg.url)
                    u_f = pg.url
                    chapters = res.get("chapters") or []
                    return {
                        "ok": True,
                        "title": t or res.get("title") or url,
                        "url": u_f,
                        "series_url": u_f,
                        "chapters": chapters,
                        "total": len(chapters),
                        "cloudflare_blocked": False,
                    }
                finally:
                    for obj in (pg, ctx, b):
                        if obj is not None:
                            try:
                                obj.close()
                            except Exception:
                                pass

        try:
            return await asyncio.wait_for(asyncio.to_thread(_sync_chapters), timeout=overall_timeout)
        except asyncio.TimeoutError:
            cancel_ev.set()
            _force_close_sync_browser(holder)
            return {
                "ok": False,
                "title": "",
                "url": url,
                "series_url": url,
                "chapters": [],
                "total": 0,
                "cloudflare_blocked": False,
                "status_code": 504,
                "error": f"Playwright chapters timed out after {overall_timeout:.1f}s",
            }
    finally:
        await _close_playwright_resources(page, context)


async def playwright_extract_images(
    url: str,
    overall_timeout: float = PLAYWRIGHT_EXTRACT_TIMEOUT,
    cf_timeout: float = CF_FAST_FAIL_TIMEOUT,
) -> dict:
    """Fallback Playwright chapter image extractor with CF fast-fail and strict timeout/cleanup."""
    intercepted_images: List[str] = []
    seen = set()
    context = None
    page = None
    response_tasks = set()
    goto_timeout_ms = int(min(cf_timeout, overall_timeout) * 1000)

    def _cf_result(title: str = "", final_url: str = "") -> dict:
        return {
            "ok": False,
            "title": title,
            "url": final_url or url,
            "html": "",
            "images": [],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": True,
        }

    async def _run() -> dict:
        nonlocal context, page
        browser = await get_browser()
        context = await browser.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        cf_event = asyncio.Event()

        async def on_response(resp):
            try:
                ct = (resp.headers.get("content-type") or "").lower()
                if resp.status == 200 and ct.startswith("image/") and "svg" not in ct:
                    u = resp.url
                    cl = int(resp.headers.get("content-length") or 0)
                    if u not in seen and not AD_RE.search(u) and (cl == 0 or cl > 12000):
                        seen.add(u)
                        intercepted_images.append(u)
            except Exception:
                pass

        def _handle_resp(r):
            try:
                req = getattr(r, "request", None)
                if req is None or getattr(req, "resource_type", "") == "document":
                    if detect_cloudflare(status_code=r.status, headers=r.headers):
                        cf_event.set()
            except Exception:
                pass
            t = asyncio.create_task(on_response(r))
            response_tasks.add(t)
            t.add_done_callback(response_tasks.discard)

        page.on("response", _handle_resp)
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=goto_timeout_ms)
        try:
            init_title = await page.title()
        except Exception:
            init_title = ""
        try:
            init_html = (await page.content())[:8000]
        except Exception:
            init_html = ""
        if cf_event.is_set() or detect_cloudflare(
            status_code=resp.status if resp is not None else None,
            body=init_html,
            headers=resp.headers if resp is not None else None,
            title=init_title,
        ):
            return _cf_result(init_title, page.url)

        await page.wait_for_timeout(1500)
        await page.evaluate("""async () => {
            const maxSteps = 40;
            const maxMs = 6000;
            const started = Date.now();
            const totalH = Math.max(document.body?.scrollHeight || 0, document.documentElement?.scrollHeight || 0);
            const step = Math.max(1200, Math.ceil((totalH + 1200) / maxSteps));
            for (let i = 0, y = 0; i < maxSteps && y < totalH + step; i++, y += step) {
                if (Date.now() - started > maxMs) break;
                window.scrollTo(0, y);
                await new Promise(r => setTimeout(r, 90));
            }
            window.scrollTo(0, document.body?.scrollHeight || totalH);
        }""")
        await page.wait_for_timeout(1000)
        title = await page.title()
        final_url = page.url
        html = await page.content()
        dom_images = await page.evaluate("""() => {
            const selectors = [
                ".reading-content img", "img.wp-manga-chapter-img", "#_imageList img",
                "#readerarea img", ".container-chapter-reader img", ".chapter-content img", ".viewer_lst img",
                ".comic-page img", "#__nuxt main img", "#__nuxt [class*='chapter'] img",
                "[class*='chapter-content'] img", "[class*='comic-content'] img", "[class*='reader'] img"
            ];
            const attrs = ["data-url", "data-src", "data-lazy-src", "data-original", "data-cfsrc"];
            const junkRe = /bg_transparency|spinner|loading|blank|pixel|\/cover\/|cover\.mihumh\.top/i;
            const getUrl = (i) => {
                for (const a of attrs) {
                    const v = (i.getAttribute(a) || "").trim();
                    if (v && /^https?:/i.test(v) && !junkRe.test(v)) return v;
                }
                const s = (i.currentSrc || i.getAttribute("src") || "").trim();
                if (s && /^https?:/i.test(s) && !junkRe.test(s)) return s;
                return "";
            };
            for (const sel of selectors) {
                const nodes = Array.from(document.querySelectorAll(sel));
                if (nodes.length >= 2) {
                    const mapped = nodes
                        .map(i => ({ url: getUrl(i), w: i.naturalWidth || Number(i.getAttribute("width")) || 0, h: i.naturalHeight || Number(i.getAttribute("height")) || 0 }))
                        .filter(x => x.url);
                    if (mapped.length >= 2) return mapped;
                }
            }
            return Array.from(document.querySelectorAll("img"))
                .filter(i => (i.naturalWidth || i.width) >= 250 && (i.naturalHeight || i.height) >= 180)
                .map(i => ({ url: getUrl(i), w: i.naturalWidth || i.width, h: i.naturalHeight || i.height }))
                .filter(x => x.url);
        }""")
        clean_dom = [x for x in dom_images if isinstance(x, dict) and x.get("url") and not AD_RE.search(x["url"])]
        clean_int = [u for u in intercepted_images if isinstance(u, str) and not AD_RE.search(u)]
        flat_imgs = [
            x["url"] if isinstance(x, dict) and x.get("url") else x
            for x in (clean_dom if len(clean_dom) >= len(clean_int) else clean_int)
            if (isinstance(x, dict) and x.get("url")) or isinstance(x, str)
        ]
        return {
            "ok": True,
            "title": title,
            "url": final_url,
            "html": html,
            "images": flat_imgs,
            "dom_images": clean_dom,
            "intercepted_images": clean_int,
            "cloudflare_blocked": False,
        }

    try:
        return await asyncio.wait_for(_run(), timeout=overall_timeout)
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "title": "",
            "url": url,
            "html": "",
            "images": [],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": False,
            "status_code": 504,
            "error": f"Playwright extract timed out after {overall_timeout:.1f}s",
        }
    except NotImplementedError:
        holder: dict = {}
        cancel_ev = threading.Event()

        def _sync_extract():
            from playwright.sync_api import sync_playwright
            img_urls = []
            seen_u = set()
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True)
                holder["browser"] = b
                ctx = None
                pg = None
                try:
                    ctx = b.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
                    ctx.set_default_timeout(int(overall_timeout * 1000))
                    pg = ctx.new_page()

                    def _on_r(resp):
                        try:
                            ct = (resp.headers.get("content-type") or "").lower()
                            if resp.status == 200 and ct.startswith("image/") and "svg" not in ct:
                                u = resp.url
                                if u not in seen_u and not AD_RE.search(u):
                                    seen_u.add(u)
                                    img_urls.append(u)
                        except Exception:
                            pass

                    pg.on("response", _on_r)
                    resp = pg.goto(url, wait_until="domcontentloaded", timeout=goto_timeout_ms)
                    t = pg.title()
                    html_snip = (pg.content() or "")[:8000]
                    if detect_cloudflare(
                        status_code=resp.status if resp is not None else None,
                        body=html_snip,
                        headers=resp.headers if resp is not None else None,
                        title=t,
                    ):
                        return _cf_result(t, pg.url)
                    if cancel_ev.is_set():
                        return {
                            "ok": False,
                            "title": t,
                            "url": pg.url,
                            "html": "",
                            "images": [],
                            "dom_images": [],
                            "intercepted_images": [],
                            "cloudflare_blocked": False,
                            "status_code": 504,
                            "error": f"Playwright extract timed out after {overall_timeout:.1f}s",
                        }
                    pg.wait_for_timeout(1500)
                    pg.evaluate("""async () => {
                        const maxSteps = 40;
                        const maxMs = 6000;
                        const started = Date.now();
                        const totalH = Math.max(document.body?.scrollHeight || 0, document.documentElement?.scrollHeight || 0);
                        const step = Math.max(1200, Math.ceil((totalH + 1200) / maxSteps));
                        for (let i = 0, y = 0; i < maxSteps && y < totalH + step; i++, y += step) {
                            if (Date.now() - started > maxMs) break;
                            window.scrollTo(0, y);
                            await new Promise(r => setTimeout(r, 90));
                        }
                        window.scrollTo(0, document.body?.scrollHeight || totalH);
                    }""")
                    pg.wait_for_timeout(1000)
                    t = pg.title()
                    u_final = pg.url
                    dom_imgs = pg.evaluate("""() => {
                        return Array.from(document.querySelectorAll('img'))
                            .filter(i => (i.naturalWidth || 0) >= 280 || (i.clientWidth || 0) >= 280)
                            .map(i => i.getAttribute('data-src') || i.getAttribute('data-lazy-src') || i.src || '')
                            .filter(Boolean);
                    }""")
                    merged = list(dict.fromkeys([x for x in (dom_imgs + img_urls) if x.startswith("http") and not AD_RE.search(x)]))
                    return {
                        "ok": True,
                        "title": t or url,
                        "url": u_final,
                        "html": "",
                        "images": merged,
                        "dom_images": merged,
                        "intercepted_images": merged,
                        "cloudflare_blocked": False,
                    }
                finally:
                    for obj in (pg, ctx, b):
                        if obj is not None:
                            try:
                                obj.close()
                            except Exception:
                                pass

        try:
            return await asyncio.wait_for(asyncio.to_thread(_sync_extract), timeout=overall_timeout)
        except asyncio.TimeoutError:
            cancel_ev.set()
            _force_close_sync_browser(holder)
            return {
                "ok": False,
                "title": "",
                "url": url,
                "html": "",
                "images": [],
                "dom_images": [],
                "intercepted_images": [],
                "cloudflare_blocked": False,
                "status_code": 504,
                "error": f"Playwright extract timed out after {overall_timeout:.1f}s",
            }
        except Exception as e2:
            return {
                "ok": False,
                "title": "",
                "url": url,
                "html": "",
                "images": [],
                "dom_images": [],
                "intercepted_images": [],
                "cloudflare_blocked": False,
                "status_code": 502,
                "error": f"Playwright extract error: {e2 or type(e2).__name__}",
            }
    except Exception as e:
        return {
            "ok": False,
            "title": "",
            "url": url,
            "html": "",
            "images": [],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": False,
            "status_code": 500,
            "error": str(e) or type(e).__name__,
        }
    finally:
        await _close_playwright_resources(page, context, response_tasks)
