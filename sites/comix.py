"""comix.li site scraper: fast Cloudflare pre-check + Playwright search, browse, and chapters."""

import asyncio
import re
import time
from typing import Any, List, Optional
from urllib.parse import quote, quote_plus, urljoin

import httpx

from core.config import DEFAULT_UA
from sites.utils import (
    CF_FAST_FAIL_TIMEOUT,
    CF_INTERSTITIAL_MARKERS,
    CF_TITLE_MARKERS,
    PLAYWRIGHT_CHAPTERS_TIMEOUT,
    CloudflareBlockedError,
    _close_playwright_resources,
    _force_close_sync_browser,
    dedupe_chapters,
    detect_cloudflare,
    extract_chapters_from_html,
    get_browser,
    google_translate_text,
    sanitize_synopsis,
)

# Passive Cloudflare JSD beacon (/cdn-cgi/challenge-platform/scripts/jsd/main.js)
# is injected into normal HTTP 200 HTML pages on comix.li and is NOT a block.
_COMIX_STRICT_CF_MARKERS = tuple(
    m for m in CF_INTERSTITIAL_MARKERS if m != "/cdn-cgi/challenge-platform"
)


def _is_comix_cf_blocked(
    status_code: Optional[int] = None,
    body: str = "",
    headers: Optional[Any] = None,
    title: str = "",
    response: Optional[Any] = None,
) -> bool:
    """Detect real Cloudflare challenges on comix.li without tripping on passive HTTP 200 JSD scripts."""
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
    if hdrs.get("cf-mitigated", "") == "challenge":
        return True
    if status_code in (403, 503, 429):
        return detect_cloudflare(
            status_code=status_code,
            body=body,
            headers=headers,
            title=title,
        )

    snippet = (body or "")[:8000].lower()
    eff_title = (title or "").lower()
    if not eff_title and snippet:
        m_t = re.search(r"<title[^>]*>(.*?)</title>", snippet, re.S | re.I)
        if m_t:
            eff_title = re.sub(r"<[^>]+>", "", m_t.group(1)).strip().lower()

    if any(m in eff_title for m in CF_TITLE_MARKERS):
        return True
    if any(m in snippet for m in _COMIX_STRICT_CF_MARKERS):
        return True
    return False


_COMIX_SPA_PAGINATE_JS = """async ({ maxPages, deadlineMs }) => {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const hasChallengeDom = () => Boolean(
        document.querySelector(
            '#challenge-form, #cf-challenge-running, .cf-turnstile, iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"]'
        )
    );
    const extractCurrentPage = () => {
        const links = Array.from(document.querySelectorAll('a[href*="chapter-"]'));
        const items = [];
        for (const a of links) {
            const href = (a.href || '').split('#')[0];
            if (!href || !/^https?:/i.test(href)) continue;
            const row = a.closest('.mchap-row, li, tr, [class*="row"]');
            const chEl = a.querySelector('.mchap-row__ch');
            const titleEl = a.querySelector('.mchap-row__title');
            const grpEl = row ? row.querySelector('[class*="group"], [class*="scan"], [class*="team"]') : null;
            const dateEl = row ? row.querySelector('time, [class*="date"], [class*="time"], [class*="ago"]') : null;
            const rawCh = chEl ? (chEl.textContent || '').trim() : '';
            const rawSub = titleEl ? (titleEl.textContent || '').trim() : '';
            const rawText = (a.textContent || '').replace(/\\s+/g, ' ').trim();
            const group = grpEl ? (grpEl.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 60) : '';
            const date = dateEl ? (dateEl.getAttribute('datetime') || dateEl.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 60) : '';
            items.push({
                url: href,
                chapter: rawCh.replace(/^ch\\.?\\s*/i, '').trim(),
                subtitle: rawSub,
                title: rawText,
                group,
                is_official: group.toLowerCase() === 'official',
                date,
            });
        }
        return items;
    };
    const isBtnDisabled = (btn) => {
        if (!btn) return true;
        return Boolean(
            btn.disabled ||
            btn.getAttribute('aria-disabled') === 'true' ||
            btn.classList.contains('is-disabled')
        );
    };
    const findNextBtn = () => {
        const direct = document.querySelector(
            '.npager button[aria-label="Next page"], nav[aria-label*="pagination" i] button[aria-label*="next" i], .npager__nav[aria-label*="next" i]'
        );
        if (direct) return isBtnDisabled(direct) ? null : direct;
        const active = document.querySelector('.npager__num.is-active, .npager [aria-current="page"]');
        const activeNum = active ? parseInt((active.textContent || '').trim(), 10) : NaN;
        if (Number.isFinite(activeNum)) {
            const target = String(activeNum + 1);
            const nums = Array.from(document.querySelectorAll('.npager__num'));
            for (const b of nums) {
                if ((b.textContent || '').trim() === target && !isBtnDisabled(b)) {
                    return b;
                }
            }
        }
        return null;
    };

    const allItems = [];
    const seen = new Set();
    let pagesScanned = 0;
    let blocked = false;
    const limitPages = Math.max(1, Number(maxPages) || 60);

    for (let step = 1; step <= limitPages; step++) {
        if (hasChallengeDom()) {
            blocked = true;
            break;
        }
        const curItems = extractCurrentPage();
        let added = 0;
        for (const it of curItems) {
            const key = (it.url || '').split('#')[0].replace(/\\/+$/, '');
            if (!key || seen.has(key)) continue;
            seen.add(key);
            allItems.push(it);
            added += 1;
        }
        if (step > 1 && added === 0) break;
        pagesScanned = step;
        if (step >= limitPages || Date.now() >= deadlineMs) break;
        const nextBtn = findNextBtn();
        if (!nextBtn) break;
        const prevFirst = curItems[0] ? curItems[0].url : '';
        nextBtn.click();

        const pollEnd = Math.min(deadlineMs, Date.now() + 6000);
        let changed = false;
        while (Date.now() < pollEnd) {
            await sleep(70);
            if (hasChallengeDom()) {
                blocked = true;
                break;
            }
            const firstA = document.querySelector('a[href*="chapter-"]');
            const curFirst = firstA && firstA.href ? firstA.href.split('#')[0] : '';
            if (curFirst && curFirst !== prevFirst) {
                changed = true;
                break;
            }
        }
        if (blocked || !changed) break;
        await sleep(120);
    }
    return { items: allItems, pagesScanned: Math.max(pagesScanned, allItems.length ? 1 : 0), blocked };
}"""


def normalize_comix_dom_chapters(dom_items: List[dict], base_series: str) -> List[dict]:
    """Normalize and URL-deduplicate chapter dicts scraped from comix.li SPA DOM rows."""
    out: List[dict] = []
    seen = set()
    clean_base = (base_series or "").split("?")[0].split("#")[0].rstrip("/")

    for it in dom_items or []:
        if not isinstance(it, dict):
            continue
        raw_url = str(it.get("url") or it.get("href") or "").strip().split("#")[0]
        if not raw_url:
            continue
        if clean_base and raw_url.startswith("/"):
            raw_url = urljoin(f"{clean_base}/", raw_url)
        norm_key = raw_url.rstrip("/")
        if norm_key in seen:
            continue
        seen.add(norm_key)

        raw_ch = str(it.get("chapter") or "").strip()
        raw_sub = str(it.get("subtitle") or "").strip()
        raw_title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()

        num_str = re.sub(r"^(?:ch(?:apter)?|chapitre|ep(?:isode)?)\s*\.?\s*", "", raw_ch, flags=re.I).strip()
        if not re.match(r"^\d+(?:\.\d+)?$", num_str):
            m_num = (
                re.search(r"(?:ch(?:apter)?|chapitre|ep(?:isode)?)\s*\.?\s*(\d+(?:\.\d+)?)", raw_title, re.I)
                or re.search(r"chapter[-_/]?(\d+(?:\.\d+)?)", raw_url, re.I)
            )
            num_str = m_num.group(1) if m_num else ""

        if num_str:
            ch_title = f"Ch.{num_str} — {raw_sub}" if raw_sub else f"Ch.{num_str}"
        else:
            ch_title = raw_title or raw_url

        group = re.sub(r"\s+", " ", str(it.get("group") or "")).strip()
        is_official = bool(
            it.get("is_official") or it.get("isOfficial") or group.lower() == "official"
        )
        try:
            votes = int(it.get("votes") or it.get("upvotes") or 0)
        except (TypeError, ValueError):
            votes = 0
        date_val = str(it.get("date") or "").strip()

        out.append({
            "url": raw_url,
            "title": ch_title,
            "chapter": num_str,
            "subtitle": raw_sub,
            "group": group,
            "is_official": is_official,
            "votes": votes,
            "date": date_val,
        })
    return out


def _format_comix_cover(raw_cover: str, origin: str) -> str:
    """Normalize a comix.li cover URL (absolute or relative) and wrap it in /proxy-img."""
    c = (raw_cover or "").strip()
    if not c:
        return ""
    if c.startswith("/proxy-img?"):
        return c
    base_origin = f"{origin.rstrip('/')}/"
    full_cover = urljoin(base_origin, c)
    return f"/proxy-img?url={quote(full_cover, safe='')}&referer={quote(base_origin, safe='')}"


def _slugify_comix_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")


def parse_comix_search_items(items: List[dict], src: dict, limit: int = 12) -> List[dict]:
    """Parse comix.li search results from either /api/v1/manga JSON items or DOM link dicts."""
    origin = (src.get("origin") or "https://comix.li").rstrip("/")
    host = src.get("host") or "comix.li"
    source_id = src.get("id", f"custom:{host}")
    out: List[dict] = []
    seen_urls = set()

    for it in items or []:
        if not isinstance(it, dict):
            continue
        raw_url = (it.get("url") or it.get("href") or "").strip()
        title = (it.get("title") or "").strip()
        if not raw_url:
            hid = str(it.get("hid") or "").strip()
            slug = str(it.get("slug") or _slugify_comix_title(title)).strip()
            if hid and slug:
                raw_url = f"/title/{hid}-{slug}"
            elif hid:
                raw_url = f"/title/{hid}"
        if not raw_url or "chapter-" in raw_url:
            continue
        full_url = urljoin(f"{origin}/", raw_url).split("#")[0]
        if "/title/" not in full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        if not title:
            slug_part = full_url.rstrip("/").split("/")[-1]
            if "-" in slug_part:
                slug_part = slug_part.split("-", 1)[1]
            title = slug_part.replace("-", " ").title()

        poster = it.get("poster")
        raw_cover = ""
        if isinstance(poster, dict):
            raw_cover = str(poster.get("medium") or poster.get("large") or poster.get("small") or "")
        elif isinstance(it.get("cover"), str):
            raw_cover = it["cover"]
        cover = _format_comix_cover(raw_cover, origin)

        latest = it.get("latest")
        if not latest and it.get("latestChapter") is not None:
            lc = it.get("latestChapter")
            latest = f"Ch.{lc}"
        latest_str = str(latest or "").strip()

        out.append({
            "title": title,
            "url": full_url,
            "cover": cover,
            "latest_chapter": latest_str,
            "source": source_id,
            "site": host,
            "lang": str(it.get("originalLanguage") or "en"),
            "author": host,
        })
        if len(out) >= limit:
            break

    return out


async def _httpx_cf_precheck(url: str, timeout: float = 2.5) -> Optional[httpx.Response]:
    """Fast HTTPX probe to detect Cloudflare blocks before launching Playwright."""
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": DEFAULT_UA},
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            return await client.get(url)
    except Exception:
        return None


async def _wait_selector_or_cf(page, selector: str, cf_event: asyncio.Event, timeout_ms: int) -> bool:
    """Wait for a selector while aborting immediately if Cloudflare triggers."""
    if cf_event.is_set():
        return False
    sel_task = asyncio.create_task(page.wait_for_selector(selector, timeout=max(200, timeout_ms)))
    cf_task = asyncio.create_task(cf_event.wait())
    try:
        done, pending = await asyncio.wait(
            {sel_task, cf_task},
            timeout=max(0.2, timeout_ms / 1000.0 + 0.1),
            return_when=asyncio.FIRST_COMPLETED,
        )
    except asyncio.CancelledError:
        for t in (sel_task, cf_task):
            if not t.done():
                t.cancel()
        await asyncio.gather(sel_task, cf_task, return_exceptions=True)
        return False
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    if cf_event.is_set():
        return False
    if sel_task in done:
        try:
            sel_task.result()
            return True
        except Exception:
            return False
    return False


async def search_comix(src: dict, q: str, cf_timeout: float = CF_FAST_FAIL_TIMEOUT) -> List[dict]:
    origin = (src.get("origin") or "https://comix.li").rstrip("/")
    search_url = f"{origin}/browse?q={quote_plus(q)}&sort=relevance%3Adesc"
    cf_deadline = time.monotonic() + max(cf_timeout, 8.0)

    pre = await _httpx_cf_precheck(search_url, timeout=min(2.5, cf_timeout))
    if pre is not None and _is_comix_cf_blocked(response=pre):
        raise CloudflareBlockedError(
            url=str(pre.url),
            status_code=pre.status_code,
            reason=f"cloudflare_http_{pre.status_code}",
        )

    context = None
    page = None

    async def _run() -> List[dict]:
        nonlocal context, page
        browser = await get_browser()
        context = await browser.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        cf_event = asyncio.Event()
        api_event = asyncio.Event()
        api_items: List[dict] = []
        response_tasks = set()

        async def _handle_search_api(resp):
            try:
                j = await resp.json()
                res_obj = j.get("result") if isinstance(j, dict) else None
                items = res_obj.get("items") if isinstance(res_obj, dict) else None
                if isinstance(items, list) and not api_items:
                    api_items.extend(items)
                    api_event.set()
            except Exception:
                pass

        def _on_resp(resp):
            try:
                req = getattr(resp, "request", None)
                if req is None or getattr(req, "resource_type", "") == "document":
                    if _is_comix_cf_blocked(status_code=resp.status, headers=resp.headers):
                        cf_event.set()
                        return
                rurl = resp.url or ""
                if "/api/v1/manga" in rurl and ("keyword=" in rurl or "order" in rurl) and resp.status == 200:
                    t_task = asyncio.create_task(_handle_search_api(resp))
                    response_tasks.add(t_task)
                    t_task.add_done_callback(response_tasks.discard)
            except Exception:
                pass

        page.on("response", _on_resp)
        try:
            rem_ms = int(max(1000.0, (cf_deadline - time.monotonic()) * 1000))
            resp = await page.goto(search_url, wait_until="domcontentloaded", timeout=rem_ms)
            title = await page.title()
            html_snip = (await page.content())[:8000]
            if cf_event.is_set() or _is_comix_cf_blocked(
                status_code=resp.status if resp else None,
                body=html_snip,
                headers=resp.headers if resp else None,
                title=title,
            ):
                raise CloudflareBlockedError(
                    url=page.url,
                    status_code=resp.status if resp else None,
                    reason="cloudflare_blocked",
                )

            wait_s = max(1.0, min(6.0, cf_deadline - time.monotonic()))
            api_wait = asyncio.create_task(api_event.wait())
            dom_wait = asyncio.create_task(_wait_selector_or_cf(page, 'a[href*="/title/"] img', cf_event, int(wait_s * 1000)))
            cf_wait = asyncio.create_task(cf_event.wait())
            done, pending = await asyncio.wait(
                {api_wait, dom_wait, cf_wait},
                timeout=wait_s + 0.2,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            if response_tasks:
                try:
                    await asyncio.wait_for(asyncio.gather(*response_tasks, return_exceptions=True), timeout=1.5)
                except Exception:
                    pass

            if api_items:
                return api_items

            if cf_event.is_set() or _is_comix_cf_blocked(body=(await page.content())[:8000], title=await page.title()):
                raise CloudflareBlockedError(url=page.url, reason="cloudflare_blocked")

            return await page.evaluate("""() => {
                const byHref = {};
                for (const a of document.querySelectorAll('a[href*="/title/"]')) {
                    const href = a.href.split('#')[0];
                    if (href.includes('chapter-')) continue;
                    const entry = byHref[href] || (byHref[href] = {href, title: '', cover: '', latest: ''});
                    const img = a.querySelector('img');
                    if (img && !entry.cover) entry.cover = img.currentSrc || img.src || '';
                    const txt = (a.getAttribute('title') || a.innerText || img?.alt || '').trim().split('\\n')[0];
                    if (/^Ch\\.\\d+/i.test(txt)) entry.latest = txt;
                    else if (txt && txt.length >= 2 && !entry.title) entry.title = txt;
                }
                return Object.values(byHref).filter(x => x.cover || x.title).slice(0, 12);
            }""")
        finally:
            await _close_playwright_resources(None, None, response_tasks)

    try:
        items = await asyncio.wait_for(_run(), timeout=15.0)
    except NotImplementedError:
        holder: dict = {}

        def _sync_comix_search():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True)
                holder["browser"] = b
                ctx = None
                pg = None
                try:
                    ctx = b.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
                    ctx.set_default_timeout(15000)
                    pg = ctx.new_page()
                    api_items: List[dict] = []

                    def _on_resp(resp):
                        try:
                            rurl = resp.url or ""
                            if "/api/v1/manga" in rurl and ("keyword=" in rurl or "order" in rurl) and resp.status == 200:
                                j = resp.json()
                                res_obj = j.get("result") if isinstance(j, dict) else None
                                got = res_obj.get("items") if isinstance(res_obj, dict) else None
                                if isinstance(got, list) and not api_items:
                                    api_items.extend(got)
                        except Exception:
                            pass

                    pg.on("response", _on_resp)
                    rem_ms = int(max(1000.0, (cf_deadline - time.monotonic()) * 1000))
                    resp = pg.goto(search_url, wait_until="domcontentloaded", timeout=rem_ms)
                    if _is_comix_cf_blocked(
                        status_code=resp.status if resp else None,
                        body=(pg.content() or "")[:8000],
                        headers=resp.headers if resp else None,
                        title=pg.title(),
                    ):
                        raise CloudflareBlockedError(url=pg.url, status_code=resp.status if resp else None)
                    try:
                        pg.wait_for_selector('a[href*="/title/"] img', timeout=min(6000, max(1000, rem_ms)))
                    except Exception:
                        if _is_comix_cf_blocked(body=(pg.content() or "")[:8000], title=pg.title()):
                            raise CloudflareBlockedError(url=pg.url)
                    if api_items:
                        return api_items
                    return pg.evaluate("""() => {
                        const byHref = {};
                        for (const a of document.querySelectorAll('a[href*="/title/"]')) {
                            const href = a.href.split('#')[0];
                            if (href.includes('chapter-')) continue;
                            const entry = byHref[href] || (byHref[href] = {href, title: '', cover: '', latest: ''});
                            const img = a.querySelector('img');
                            if (img && !entry.cover) entry.cover = img.currentSrc || img.src || '';
                            const txt = (a.getAttribute('title') || a.innerText || img?.alt || '').trim().split('\\n')[0];
                            if (/^Ch\\.\\d+/i.test(txt)) entry.latest = txt;
                            else if (txt && txt.length >= 2 && !entry.title) entry.title = txt;
                        }
                        return Object.values(byHref).filter(x => x.cover || x.title).slice(0, 12);
                    }""")
                finally:
                    for obj in (pg, ctx, b):
                        if obj is not None:
                            try:
                                obj.close()
                            except Exception:
                                pass

        try:
            items = await asyncio.wait_for(asyncio.to_thread(_sync_comix_search), timeout=15.0)
        except asyncio.TimeoutError:
            _force_close_sync_browser(holder)
            raise
    finally:
        await _close_playwright_resources(page, context)

    return parse_comix_search_items(items, src, limit=12)


async def browse_comix(src: dict, sort: str, page_num: int, cf_timeout: float = CF_FAST_FAIL_TIMEOUT) -> List[dict]:
    origin = src.get("origin", "").rstrip("/")
    host = src.get("host", "comix.li")
    target_u = (
        f"{origin}/browse?sort={'chapter_updated_at%3Adesc' if sort == 'latest' else 'views%3Adesc'}&page={page_num}"
        if page_num > 1
        else f"{origin}/"
    )
    cf_deadline = time.monotonic() + cf_timeout

    pre = await _httpx_cf_precheck(target_u, timeout=min(2.5, cf_timeout))
    if pre is not None and _is_comix_cf_blocked(response=pre):
        return []

    context = None
    page = None

    async def _run() -> List[dict]:
        nonlocal context, page
        browser = await get_browser()
        context = await browser.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        cf_event = asyncio.Event()

        def _on_resp(resp):
            try:
                req = getattr(resp, "request", None)
                if req is None or getattr(req, "resource_type", "") == "document":
                    if _is_comix_cf_blocked(status_code=resp.status, headers=resp.headers):
                        cf_event.set()
            except Exception:
                pass

        page.on("response", _on_resp)
        rem_ms = int(max(500.0, (cf_deadline - time.monotonic()) * 1000))
        resp = await page.goto(target_u, wait_until="domcontentloaded", timeout=rem_ms)
        if cf_event.is_set() or _is_comix_cf_blocked(
            status_code=resp.status if resp else None,
            body=(await page.content())[:8000],
            headers=resp.headers if resp else None,
            title=await page.title(),
        ):
            return []
        wait_ms = int(max(300.0, min(5000.0, (cf_deadline - time.monotonic()) * 1000)))
        found = await _wait_selector_or_cf(page, 'a[href*="/title/"] img', cf_event, wait_ms)
        if not found and (cf_event.is_set() or _is_comix_cf_blocked(body=(await page.content())[:8000], title=await page.title())):
            return []
        return await page.evaluate("""() => {
            const byHref = {};
            for (const a of document.querySelectorAll('a[href*="/title/"]')) {
                const href = a.href.split('#')[0];
                if (href.includes('chapter-')) continue;
                const entry = byHref[href] || (byHref[href] = {href, title: '', cover: '', latest: ''});
                const img = a.querySelector('img');
                if (img && !entry.cover) entry.cover = img.currentSrc || img.src || '';
                const txt = (a.getAttribute('title') || a.innerText || img?.alt || '').trim().split('\\n')[0];
                if (/^Ch\\.\\d+/i.test(txt)) entry.latest = txt;
                else if (txt && txt.length >= 2 && !entry.title) entry.title = txt;
            }
            return Object.values(byHref).filter(x => x.cover).slice(0, 18);
        }""")

    try:
        items = await asyncio.wait_for(_run(), timeout=15.0)
    except NotImplementedError:
        holder_b: dict = {}

        def _sync_comix_browse():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True)
                holder_b["browser"] = b
                ctx = None
                pg = None
                try:
                    ctx = b.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
                    ctx.set_default_timeout(15000)
                    pg = ctx.new_page()
                    rem_ms = int(max(500.0, (cf_deadline - time.monotonic()) * 1000))
                    resp = pg.goto(target_u, wait_until="domcontentloaded", timeout=rem_ms)
                    if _is_comix_cf_blocked(
                        status_code=resp.status if resp else None,
                        body=(pg.content() or "")[:8000],
                        headers=resp.headers if resp else None,
                        title=pg.title(),
                    ):
                        return []
                    try:
                        pg.wait_for_selector('a[href*="/title/"] img', timeout=min(4000, max(500, rem_ms)))
                    except Exception:
                        if _is_comix_cf_blocked(body=(pg.content() or "")[:8000], title=pg.title()):
                            return []
                    return pg.evaluate("""() => {
                        const byHref = {};
                        for (const a of document.querySelectorAll('a[href*="/title/"]')) {
                            const href = a.href.split('#')[0];
                            if (href.includes('chapter-')) continue;
                            const entry = byHref[href] || (byHref[href] = {href, title: '', cover: '', latest: ''});
                            const img = a.querySelector('img');
                            if (img && !entry.cover) entry.cover = img.currentSrc || img.src || '';
                            const txt = (a.getAttribute('title') || a.innerText || img?.alt || '').trim().split('\\n')[0];
                            if (/^Ch\\.\\d+/i.test(txt)) entry.latest = txt;
                            else if (txt && txt.length >= 2 && !entry.title) entry.title = txt;
                        }
                        return Object.values(byHref).filter(x => x.cover).slice(0, 18);
                    }""")
                finally:
                    for obj in (pg, ctx, b):
                        if obj is not None:
                            try:
                                obj.close()
                            except Exception:
                                pass

        try:
            items = await asyncio.wait_for(asyncio.to_thread(_sync_comix_browse), timeout=15.0)
        except asyncio.TimeoutError:
            _force_close_sync_browser(holder_b)
            return []
        except Exception:
            return []
    except Exception:
        return []
    finally:
        await _close_playwright_resources(page, context)

    out = []
    for it in items:
        slug_t = it["href"].rstrip("/").split("/")[-1].split("-", 1)[-1].replace("-", " ").title()
        out.append({
            "title": it.get("title") or slug_t,
            "url": it["href"],
            "cover": it.get("cover") or "",
            "latest_chapter": it.get("latest") or "",
            "source": src.get("id", f"custom:{host}"),
            "lang": "en",
            "author": host,
        })
    return out


async def list_chapters(
    url: str,
    max_pages: int = 30,
    overall_timeout: float = max(PLAYWRIGHT_CHAPTERS_TIMEOUT, 45.0),
    cf_timeout: float = CF_FAST_FAIL_TIMEOUT,
) -> dict:
    base_u = url.split("?")[0].rstrip("/")
    raw_max = int(max_pages or 30)
    eff_max_pages = min(max(raw_max, 60), 80) if raw_max >= 30 else max(1, raw_max)
    cf_deadline = time.monotonic() + cf_timeout
    overall_deadline = time.monotonic() + overall_timeout

    # Fast HTTPX pre-check: fails fast in <= 2.5s without launching Playwright on CF blocks
    pre = await _httpx_cf_precheck(base_u, timeout=min(2.5, cf_timeout))
    if pre is not None and _is_comix_cf_blocked(response=pre):
        return {
            "ok": False,
            "title": "",
            "synopsis": "",
            "series_url": str(pre.url),
            "pages_scanned": 0,
            "chapters": [],
            "total": 0,
            "cloudflare_blocked": True,
        }

    context = None
    page = None

    async def _run():
        nonlocal context, page
        browser = await get_browser()
        context = await browser.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        last_page_holder = [1]
        api_url_holder = [""]
        api_items: List[dict] = []
        cf_event = asyncio.Event()
        response_tasks = set()

        async def _handle_api_resp(resp):
            try:
                if "/api/v1/manga/" in resp.url and "/chapters" in resp.url:
                    if resp.status in (403, 503):
                        cf_event.set()
                        return
                    if resp.status == 200:
                        j = await resp.json()
                        res_obj = j.get("result") or {}
                        items = res_obj.get("items") or []
                        if items and not api_items:
                            api_items.extend(items)
                            api_url_holder[0] = resp.url
                        lp = (res_obj.get("pagination") or {}).get("last_page")
                        if lp and int(lp) > last_page_holder[0]:
                            last_page_holder[0] = int(lp)
            except Exception:
                pass

        def _on_resp(resp):
            try:
                req = getattr(resp, "request", None)
                if req is None or getattr(req, "resource_type", "") == "document":
                    if _is_comix_cf_blocked(status_code=resp.status, headers=resp.headers):
                        cf_event.set()
                        return
                if "/api/v1/manga/" in resp.url and "/chapters" in resp.url:
                    if resp.status in (403, 503):
                        cf_event.set()
                        return
                    t_task = asyncio.create_task(_handle_api_resp(resp))
                    response_tasks.add(t_task)
                    t_task.add_done_callback(response_tasks.discard)
            except Exception:
                pass

        page.on("response", _on_resp)
        try:
            rem_ms = int(max(500.0, (cf_deadline - time.monotonic()) * 1000))
            resp = await page.goto(base_u, wait_until="domcontentloaded", timeout=rem_ms)
            t = await page.title()
            html_snip = (await page.content())[:8000]
            if cf_event.is_set() or _is_comix_cf_blocked(
                status_code=resp.status if resp else None,
                body=html_snip,
                headers=resp.headers if resp else None,
                title=t,
            ):
                return t, "", [html_snip], page.url, [], 0, True

            wait_ms = int(max(300.0, min(5000.0, (cf_deadline - time.monotonic()) * 1000)))
            await _wait_selector_or_cf(page, 'a[href*="chapter-"]', cf_event, wait_ms)
            if cf_event.is_set():
                return t, "", [], page.url, [], 0, True

            html_first = await page.content()
            if _is_comix_cf_blocked(body=html_first[:8000], title=t):
                return t, "", [html_first], page.url, [], 0, True

            syn = ""
            try:
                syn = await page.evaluate("""() => {
                    const el = document.querySelector('[class*="synopsis"], [class*="description"]');
                    if (el && (el.innerText || '').trim()) return (el.innerText || '').trim();
                    const meta = document.querySelector('meta[name="description"]');
                    return meta ? (meta.content || '').trim() : '';
                }""")
            except Exception:
                pass
            html_pages = [html_first]
            final_u = page.url

            if response_tasks:
                try:
                    await asyncio.wait_for(asyncio.gather(*response_tasks, return_exceptions=True), timeout=2.0)
                except Exception:
                    pass

            api_pages_scanned = 1
            if api_items and api_url_holder[0] and last_page_holder[0] > 1:
                try:
                    batch_res = await page.evaluate(
                        """async ({ apiUrl, lastPage, maxPages }) => {
                            const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
                            const u = new URL(apiUrl);
                            const targetLast = Math.min(lastPage, maxPages);
                            const out = [];
                            let pagesScanned = 1;
                            let blocked = false;
                            for (let p = 2; p <= targetLast; p += 2) {
                                if (blocked) break;
                                const batch = [p];
                                if (p + 1 <= targetLast) batch.push(p + 1);
                                const results = await Promise.all(batch.map(async (pageNum, idx) => {
                                    if (idx > 0) await sleep(150);
                                    const pu = new URL(u.toString());
                                    pu.searchParams.set('page', String(pageNum));
                                    try {
                                        const r = await fetch(pu.toString());
                                        if (r.status === 403 || r.status === 429 || r.status === 503) {
                                            return { ok: false, blocked: true, items: [] };
                                        }
                                        if (!r.ok) return { ok: false, blocked: false, items: [] };
                                        const j = await r.json();
                                        const items = (j && j.result && j.result.items) ? j.result.items : [];
                                        return { ok: true, blocked: false, items };
                                    } catch {
                                        return { ok: false, blocked: false, items: [] };
                                    }
                                }));
                                for (const res of results) {
                                    if (res.blocked) {
                                        blocked = true;
                                        break;
                                    }
                                    if (res.ok) {
                                        pagesScanned += 1;
                                        out.push(...res.items);
                                    }
                                }
                                if (!blocked && p + 2 <= targetLast) await sleep(150);
                            }
                            return { items: out, pagesScanned, blocked };
                        }""",
                        {"apiUrl": api_url_holder[0], "lastPage": last_page_holder[0], "maxPages": eff_max_pages},
                    )
                    if isinstance(batch_res, dict):
                        extra_items = batch_res.get("items") or []
                        if isinstance(extra_items, list):
                            api_items.extend(extra_items)
                        api_pages_scanned = max(1, int(batch_res.get("pagesScanned") or 1))
                        if batch_res.get("blocked"):
                            cf_event.set()
                except Exception:
                    pass

            if not api_items or (last_page_holder[0] > 1 and api_pages_scanned <= 1):
                try:
                    rem_ms_dom = max(2000, int((overall_deadline - time.monotonic() - 3.0) * 1000))
                    deadline_ms = int(time.time() * 1000) + rem_ms_dom
                    spa_res = await page.evaluate(
                        _COMIX_SPA_PAGINATE_JS,
                        {"maxPages": eff_max_pages, "deadlineMs": deadline_ms},
                    )
                    if isinstance(spa_res, dict):
                        dom_items = spa_res.get("items") or []
                        if dom_items:
                            api_items = normalize_comix_dom_chapters(dom_items, final_u)
                            api_pages_scanned = max(1, int(spa_res.get("pagesScanned") or 1))
                        if spa_res.get("blocked"):
                            cf_event.set()
                except Exception:
                    pass

            return t, syn, html_pages, final_u, api_items, api_pages_scanned, cf_event.is_set()
        finally:
            await _close_playwright_resources(None, None, response_tasks)

    try:
        title_cx, syn_cx, html_pages_cx, final_cx, api_items_cx, api_pages_scanned_cx, is_cf_blocked = await asyncio.wait_for(
            _run(), timeout=overall_timeout
        )
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "title": "",
            "synopsis": "",
            "series_url": base_u,
            "pages_scanned": 0,
            "chapters": [],
            "total": 0,
            "cloudflare_blocked": False,
            "error": f"Comix chapters timed out after {overall_timeout:.1f}s",
        }
    except NotImplementedError:
        holder_c: dict = {}

        def _sync_comix():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True)
                holder_c["browser"] = b
                ctx = None
                pg = None
                try:
                    ctx = b.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
                    ctx.set_default_timeout(int(overall_timeout * 1000))
                    pg = ctx.new_page()
                    last_page_holder = [1]
                    api_url_holder = [""]
                    api_items: List[dict] = []
                    cf_blocked = [False]

                    def _on_resp(resp):
                        try:
                            if "/api/v1/manga/" in resp.url and "/chapters" in resp.url:
                                if resp.status in (403, 503):
                                    cf_blocked[0] = True
                                    return
                                if resp.status == 200:
                                    j = resp.json()
                                    res_obj = j.get("result") or {}
                                    items = res_obj.get("items") or []
                                    if items and not api_items:
                                        api_items.extend(items)
                                        api_url_holder[0] = resp.url
                                    lp = (res_obj.get("pagination") or {}).get("last_page")
                                    if lp and int(lp) > last_page_holder[0]:
                                        last_page_holder[0] = int(lp)
                        except Exception:
                            pass

                    pg.on("response", _on_resp)
                    rem_ms = int(max(500.0, (cf_deadline - time.monotonic()) * 1000))
                    resp = pg.goto(base_u, wait_until="domcontentloaded", timeout=rem_ms)
                    t = pg.title()
                    html_snip = (pg.content() or "")[:8000]
                    if cf_blocked[0] or _is_comix_cf_blocked(
                        status_code=resp.status if resp else None,
                        body=html_snip,
                        headers=resp.headers if resp else None,
                        title=t,
                    ):
                        return t, "", [html_snip], pg.url, [], 0, True

                    try:
                        pg.wait_for_selector('a[href*="chapter-"]', timeout=min(4000, max(500, rem_ms)))
                    except Exception:
                        pass
                    if cf_blocked[0] or _is_comix_cf_blocked(body=(pg.content() or "")[:8000], title=pg.title()):
                        return t, "", [], pg.url, [], 0, True
                    syn = ""
                    try:
                        syn = pg.evaluate("""() => {
                            const el = document.querySelector('[class*="synopsis"], [class*="description"]');
                            if (el && (el.innerText || '').trim()) return (el.innerText || '').trim();
                            const meta = document.querySelector('meta[name="description"]');
                            return meta ? (meta.content || '').trim() : '';
                        }""")
                    except Exception:
                        pass
                    html_pages = [pg.content()]
                    final_u = pg.url

                    api_pages_scanned = 1
                    if api_items and api_url_holder[0] and last_page_holder[0] > 1:
                        try:
                            batch_res = pg.evaluate(
                                """async ({ apiUrl, lastPage, maxPages }) => {
                                    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
                                    const u = new URL(apiUrl);
                                    const targetLast = Math.min(lastPage, maxPages);
                                    const out = [];
                                    let pagesScanned = 1;
                                    let blocked = false;
                                    for (let p = 2; p <= targetLast; p += 2) {
                                        if (blocked) break;
                                        const batch = [p];
                                        if (p + 1 <= targetLast) batch.push(p + 1);
                                        const results = await Promise.all(batch.map(async (pageNum, idx) => {
                                            if (idx > 0) await sleep(150);
                                            const pu = new URL(u.toString());
                                            pu.searchParams.set('page', String(pageNum));
                                            try {
                                                const r = await fetch(pu.toString());
                                                if (r.status === 403 || r.status === 429 || r.status === 503) {
                                                    return { ok: false, blocked: true, items: [] };
                                                }
                                                if (!r.ok) return { ok: false, blocked: false, items: [] };
                                                const j = await r.json();
                                                const items = (j && j.result && j.result.items) ? j.result.items : [];
                                                return { ok: true, blocked: false, items };
                                            } catch {
                                                return { ok: false, blocked: false, items: [] };
                                            }
                                        }));
                                        for (const res of results) {
                                            if (res.blocked) {
                                                blocked = true;
                                                break;
                                            }
                                            if (res.ok) {
                                                pagesScanned += 1;
                                                out.push(...res.items);
                                            }
                                        }
                                        if (!blocked && p + 2 <= targetLast) await sleep(150);
                                    }
                                    return { items: out, pagesScanned, blocked };
                                }""",
                                {"apiUrl": api_url_holder[0], "lastPage": last_page_holder[0], "maxPages": eff_max_pages},
                            )
                            if isinstance(batch_res, dict):
                                extra_items = batch_res.get("items") or []
                                if isinstance(extra_items, list):
                                    api_items.extend(extra_items)
                                api_pages_scanned = max(1, int(batch_res.get("pagesScanned") or 1))
                                if batch_res.get("blocked"):
                                    cf_blocked[0] = True
                        except Exception:
                            pass

                    if not api_items or (last_page_holder[0] > 1 and api_pages_scanned <= 1):
                        try:
                            rem_ms_dom = max(2000, int((overall_deadline - time.monotonic() - 3.0) * 1000))
                            deadline_ms = int(time.time() * 1000) + rem_ms_dom
                            spa_res = pg.evaluate(
                                _COMIX_SPA_PAGINATE_JS,
                                {"maxPages": eff_max_pages, "deadlineMs": deadline_ms},
                            )
                            if isinstance(spa_res, dict):
                                dom_items = spa_res.get("items") or []
                                if dom_items:
                                    api_items = normalize_comix_dom_chapters(dom_items, final_u)
                                    api_pages_scanned = max(1, int(spa_res.get("pagesScanned") or 1))
                                if spa_res.get("blocked"):
                                    cf_blocked[0] = True
                        except Exception:
                            pass

                    return t, syn, html_pages, final_u, api_items, api_pages_scanned, cf_blocked[0]
                finally:
                    for obj in (pg, ctx, b):
                        if obj is not None:
                            try:
                                obj.close()
                            except Exception:
                                pass

        try:
            title_cx, syn_cx, html_pages_cx, final_cx, api_items_cx, api_pages_scanned_cx, is_cf_blocked = await asyncio.wait_for(
                asyncio.to_thread(_sync_comix), timeout=overall_timeout
            )
        except asyncio.TimeoutError:
            _force_close_sync_browser(holder_c)
            return {
                "ok": False,
                "title": "",
                "synopsis": "",
                "series_url": base_u,
                "pages_scanned": 0,
                "chapters": [],
                "total": 0,
                "cloudflare_blocked": False,
                "error": f"Comix chapters timed out after {overall_timeout:.1f}s",
            }
    finally:
        await _close_playwright_resources(page, context)

    all_cx = []
    seen_cx = set()
    if api_items_cx:
        base_series = final_cx.split("?")[0].rstrip("/")
        for it in api_items_cx:
            cid = it.get("chapter_id")
            num = it.get("number")
            if cid and num is not None:
                num_str = str(int(num)) if isinstance(num, float) and num.is_integer() else str(num)
                cu = f"{base_series}/{cid}-chapter-{num_str}"
                if cu not in seen_cx:
                    seen_cx.add(cu)
                    name = (it.get("name") or "").strip()
                    ch_title = f"Ch.{num_str} — {name}" if name else f"Ch.{num_str}"
                    sg = it.get("scanlation_group")
                    group = (sg.get("name") if isinstance(sg, dict) else None) or it.get("group") or ""
                    group = str(group).strip()
                    is_official = bool(
                        it.get("is_official") or it.get("isOfficial") or group.lower() == "official"
                    )
                    try:
                        votes = int(it.get("votes") or it.get("upvotes") or 0)
                    except (TypeError, ValueError):
                        votes = 0
                    date_val = str(
                        it.get("created_at") or it.get("updated_at") or it.get("date") or ""
                    ).strip()
                    all_cx.append({
                        "url": cu,
                        "title": ch_title,
                        "chapter": num_str,
                        "subtitle": name,
                        "group": group,
                        "is_official": is_official,
                        "votes": votes,
                        "date": date_val,
                    })
            elif it.get("url"):
                cu = str(it.get("url")).strip()
                if cu and cu not in seen_cx:
                    seen_cx.add(cu)
                    all_cx.append(it)
        pages_scanned_out = api_pages_scanned_cx
    else:
        for h_pg in html_pages_cx:
            parsed_cx = extract_chapters_from_html(h_pg, final_cx)
            for ch in parsed_cx.get("chapters") or []:
                cu = ch.get("url")
                if cu and cu not in seen_cx:
                    seen_cx.add(cu)
                    all_cx.append(ch)
        pages_scanned_out = len(html_pages_cx)
    all_cx = dedupe_chapters(all_cx)
    syn_cx = sanitize_synopsis(syn_cx)
    if syn_cx and not is_cf_blocked:
        async with httpx.AsyncClient(timeout=6.0) as gt_c:
            syn_cx = sanitize_synopsis(await google_translate_text(gt_c, syn_cx, "ar"))
    return {
        "ok": not (is_cf_blocked and len(all_cx) == 0),
        "title": title_cx or url,
        "synopsis": syn_cx,
        "series_url": final_cx,
        "pages_scanned": pages_scanned_out,
        "chapters": all_cx,
        "total": len(all_cx),
        "cloudflare_blocked": bool(is_cf_blocked and len(all_cx) == 0),
    }
