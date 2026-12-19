"""comix.li site scraper: Playwright search, browse, and paginated chapter list."""

import asyncio
import re
from typing import List
from urllib.parse import quote_plus

import httpx

from sites.utils import extract_chapters_from_html, google_translate_text


async def search_comix(src: dict, q: str) -> List[dict]:
    origin = src.get("origin", "").rstrip("/")
    host = src.get("host", "comix.li")

    def _sync_comix_search():
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            pg = b.new_page()
            pg.goto(f"{origin}/browse?q={quote_plus(q)}&sort=relevance%3Adesc", wait_until="domcontentloaded", timeout=15000)
            try:
                pg.wait_for_selector('a[href*="/title/"] img', timeout=7000)
            except Exception:
                pg.wait_for_timeout(1500)
            items = pg.evaluate("""() => {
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
            b.close()
            return items

    try:
        items = await asyncio.to_thread(_sync_comix_search)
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
    except Exception:
        return []


async def browse_comix(src: dict, sort: str, page: int) -> List[dict]:
    origin = src.get("origin", "").rstrip("/")
    host = src.get("host", "comix.li")

    def _sync_comix_browse():
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            pg = b.new_page()
            target_u = (
                f"{origin}/browse?sort={'chapter_updated_at%3Adesc' if sort == 'latest' else 'views%3Adesc'}&page={page}"
                if page > 1
                else f"{origin}/"
            )
            pg.goto(target_u, wait_until="domcontentloaded", timeout=15000)
            try:
                pg.wait_for_selector('a[href*="/title/"] img', timeout=7000)
            except Exception:
                pg.wait_for_timeout(1500)
            items = pg.evaluate("""() => {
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
            b.close()
            return items

    try:
        items = await asyncio.to_thread(_sync_comix_browse)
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
    except Exception:
        return []


async def list_chapters(url: str) -> dict:
    def _sync_comix():
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            pg = b.new_page()
            last_page_holder = [1]
            api_url_holder = [""]
            api_items: List[dict] = []
            cf_blocked = [False]

            def _on_resp(resp):
                try:
                    if "/api/v1/manga/" in resp.url and "/chapters" in resp.url:
                        if resp.status == 403:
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
            base_u = url.split("?")[0].rstrip("/")
            pg.goto(base_u, wait_until="domcontentloaded", timeout=15000)
            try:
                pg.wait_for_selector('a[href*="chapter-"]', timeout=8000)
            except Exception:
                pg.wait_for_timeout(2000)
            t = pg.title()
            syn = ""
            try:
                syn = pg.evaluate("""() => {
                    const el = document.querySelector('[class*="synopsis"], [class*="description"], meta[name="description"]');
                    return el ? (el.content || el.innerText || '').trim() : '';
                }""")
            except Exception:
                pass
            html_pages = [pg.content()]
            final_u = pg.url

            # Fast path: fetch remaining pages via in-browser fetch() against the intercepted API
            if api_url_holder[0] and last_page_holder[0] > 1:
                try:
                    extra_items = pg.evaluate(
                        """async ({ apiUrl, lastPage }) => {
                            const u = new URL(apiUrl);
                            const out = [];
                            const pages = [];
                            for (let p = 2; p <= Math.min(lastPage, 25); p++) pages.push(p);
                            const results = await Promise.all(pages.map(async (p) => {
                                u.searchParams.set('page', String(p));
                                const r = await fetch(u.toString());
                                if (!r.ok) return [];
                                const j = await r.json();
                                return (j && j.result && j.result.items) ? j.result.items : [];
                            }));
                            for (const arr of results) out.push(...arr);
                            return out;
                        }""",
                        {"apiUrl": api_url_holder[0], "lastPage": last_page_holder[0]},
                    )
                    if isinstance(extra_items, list):
                        api_items.extend(extra_items)
                except Exception:
                    pass

            b.close()
            return t, syn, html_pages, final_u, api_items, cf_blocked[0]

    title_cx, syn_cx, html_pages_cx, final_cx, api_items_cx, is_cf_blocked = await asyncio.to_thread(_sync_comix)
    all_cx = []
    seen_cx = set()
    if api_items_cx:
        base_series = final_cx.split("?")[0].rstrip("/")
        for it in api_items_cx:
            cid = it.get("chapter_id")
            num = it.get("number")
            if not cid or num is None:
                continue
            num_str = str(int(num)) if isinstance(num, float) and num.is_integer() else str(num)
            cu = f"{base_series}/{cid}-chapter-{num_str}"
            if cu not in seen_cx:
                seen_cx.add(cu)
                name = (it.get("name") or "").strip()
                ch_title = f"Ch.{num_str} — {name}" if name else f"Ch.{num_str}"
                all_cx.append({"url": cu, "title": ch_title, "chapter": num_str})
    else:
        for h_pg in html_pages_cx:
            parsed_cx = extract_chapters_from_html(h_pg, final_cx)
            for ch in parsed_cx.get("chapters") or []:
                cu = ch.get("url")
                if cu and cu not in seen_cx:
                    seen_cx.add(cu)
                    all_cx.append(ch)
    if syn_cx:
        async with httpx.AsyncClient(timeout=6.0) as gt_c:
            syn_cx = await google_translate_text(gt_c, syn_cx, "ar")
    return {
        "ok": True,
        "title": title_cx or url,
        "synopsis": syn_cx,
        "series_url": final_cx,
        "pages_scanned": len(html_pages_cx),
        "chapters": all_cx,
        "total": len(all_cx),
        "cloudflare_blocked": bool(is_cf_blocked and len(all_cx) == 0),
    }
