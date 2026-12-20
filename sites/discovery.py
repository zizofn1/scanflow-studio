"""Automatic site discovery for manga/manhwa series and chapter pages."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import List
from urllib.parse import urljoin, urlparse

import httpx

from core.config import DEFAULT_UA
from core.storage import atomic_write_json, record_discover_source
from sites.utils import (
    PLAYWRIGHT_ANALYZE_TIMEOUT,
    _close_playwright_resources,
    detect_cloudflare,
    extract_chapters_from_html,
    get_browser,
)


PROFILE_DIR = Path("data") / "site_profiles"
IMAGE_EXTENSIONS = re.compile(r"\.(?:jpg|jpeg|png|webp|avif)(?:\?|$)", re.I)


def _same_host(url: str, host: str) -> bool:
    try:
        return (urlparse(url).hostname or "").lower() == host
    except Exception:
        return False


def _detect_framework(html: str) -> dict:
    lower = html.lower()
    found: List[str] = []
    checks = (
        ("WordPress", "wp-content", "wp-json"),
        ("Madara/MangaThemesia", "manga tags", "wp-manga", "ts_reader"),
        ("Next.js", "__next_data__", "_next/static"),
        ("Nuxt", "__nuxt", "_nuxt"),
        ("React", "reactroot", "_react"),
        ("Vue", "data-v-", "__vue"),
        ("Angular", "ng-version"),
        ("Cloudflare", "cloudflare", "cf-ray"),
    )
    for name, *markers in checks:
        if any(marker in lower for marker in markers):
            found.append(name)
    return {
        "frameworks": found,
        "wordpress": "WordPress" in found,
        "cloudflare": "Cloudflare" in found,
    }


def _extract_image_urls(html: str, base_url: str) -> List[str]:
    found: List[str] = []
    seen = set()

    for match in re.finditer(
        r"""(?i)(?:src|data-src|data-original|data-lazy-src)=["']([^"']+)["']""",
        html,
    ):
        candidate = urljoin(base_url, match.group(1).strip())
        if not candidate.startswith(("http://", "https://")):
            continue
        if not IMAGE_EXTENSIONS.search(candidate.lower()):
            continue
        if re.search(r"(logo|avatar|icon|banner|emoji|spinner|loading|blank|gravatar)", candidate, re.I):
            continue
        if candidate not in seen:
            seen.add(candidate)
            found.append(candidate)

    for candidate in re.findall(r"""https?://[^"'\\\s<>]+""", html):
        candidate = candidate.rstrip("),.;]")
        if IMAGE_EXTENSIONS.search(candidate.lower()) and not re.search(
            r"(logo|avatar|icon|banner|emoji|spinner|loading|blank|gravatar)", candidate, re.I
        ):
            if candidate not in seen:
                seen.add(candidate)
                found.append(candidate)
    return found[:500]


async def analyze_site_url(url: str, max_pages: int = 20) -> dict:
    """Analyze a URL and save a reusable site profile."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return {"ok": False, "error": "Invalid URL scheme"}

    host = (parsed.hostname or "").lower()
    headers = {"User-Agent": DEFAULT_UA, "Referer": f"{parsed.scheme}://{parsed.netloc}/"}
    html = ""
    final_url = url
    status_code = 0
    title = ""
    api_requests: List[dict] = []
    dom_links: List[dict] = []
    dom_images: List[str] = []
    scripts: List[str] = []
    fetch_error = ""

    try:
        async with httpx.AsyncClient(
            headers=headers, timeout=20.0, follow_redirects=True
        ) as client:
            response = await client.get(url)
            status_code = response.status_code
            final_url = str(response.url)
            html = response.text
    except Exception as exc:
        html = ""
        fetch_error = str(exc)

    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if title_match:
        title = re.sub(r"<[^>]+>", "", title_match.group(1))
        title = re.sub(r"\s+", " ", title).strip()

    framework = _detect_framework(html)
    cf_blocked = detect_cloudflare(status_code=status_code, body=html, title=title)
    parsed_html = extract_chapters_from_html(html, final_url)
    chapters = parsed_html.get("chapters") or []
    if not title:
        title = parsed_html.get("title") or host

    scripts = re.findall(r"""<script[^>]+src=["']([^"']+)["']""", html, re.I)
    scripts = [urljoin(final_url, src) for src in scripts]

    image_urls = _extract_image_urls(html, final_url)

    # Playwright adds DOM and XHR/Fetch network evidence for JS-rendered sites.
    if not cf_blocked:
        context = None
        page = None

        async def _pw_inspect():
            nonlocal context, page, dom_images, dom_links
            browser = await get_browser()
            context = await browser.new_context(user_agent=DEFAULT_UA, viewport={"width": 1280, "height": 900})
            page = await context.new_page()
            response_urls: List[dict] = []

            async def on_response(response):
                try:
                    content_type = (response.headers.get("content-type") or "").lower()
                    if response.status == 200 and (
                        "json" in content_type or "/api/" in response.url.lower()
                    ):
                        response_urls.append({
                            "method": response.request.method,
                            "url": response.url,
                            "content_type": content_type,
                            "status": response.status,
                        })
                except Exception:
                    pass

            page.on("response", on_response)
            await page.goto(final_url, wait_until="domcontentloaded", timeout=15000)
            await page.wait_for_timeout(1500)
            await page.evaluate(
                """async () => {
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
                }"""
            )
            await page.wait_for_timeout(1000)

            dom_links = await page.evaluate(
                """() => Array.from(document.querySelectorAll("a[href]"))
                    .map(a => ({href: a.href, text: (a.textContent || "").replace(/\\s+/g, " ").trim()}))
                    .filter(x => x.href.startsWith("http") && /chapter|ch[-_/]|episode|ep[-_/]|\\b第\\d|\\d+화/i.test(x.href + " " + x.text))
                    .slice(0, 500)"""
            )
            dom_images = await page.evaluate(
                """() => {
                    const attrs = ["data-url", "data-src", "data-lazy-src", "data-original", "src"];
                    return Array.from(document.querySelectorAll("img"))
                        .map(img => {
                            for (const attr of attrs) {
                                const value = (img.getAttribute(attr) || "").trim();
                                if (/^https?:/.test(value)) return value;
                            }
                            return "";
                        })
                        .filter(Boolean)
                        .filter((value, index, all) => all.indexOf(value) === index);
                }"""
            )
            for info in response_urls:
                if _same_host(info["url"], host) or "api." in (urlparse(info["url"]).hostname or ""):
                    api_requests.append(info)

        try:
            await asyncio.wait_for(_pw_inspect(), timeout=PLAYWRIGHT_ANALYZE_TIMEOUT)
        except Exception:
            pass
        finally:
            await _close_playwright_resources(page, context)

    for item in dom_links:
        href = item.get("href", "")
        text = item.get("text", "")
        if not href or any(ch.get("url") == href for ch in chapters):
            continue
        m_num = re.search(r"(?:chapter|ch|ep|episode)[-_]?(\d+(?:[.-]\d+)?)", href + " " + text, re.I)
        chapters.append({
            "url": href,
            "title": text[:120] or href,
            "chapter": m_num.group(1).replace("-", ".") if m_num else "",
        })

    seen_images = set(image_urls)
    for image_url in dom_images:
        if not isinstance(image_url, str):
            continue
        if IMAGE_EXTENSIONS.search(image_url.lower()) and image_url not in seen_images:
            seen_images.add(image_url)
            image_urls.append(image_url)

    unique_api: List[dict] = []
    seen_api = set()
    for item in api_requests:
        key = (item.get("method"), item.get("url"))
        if key not in seen_api:
            seen_api.add(key)
            unique_api.append(item)

    page_type = "chapter" if re.search(r"(chapter|read|episode|viewer)", parsed.path, re.I) else "series"
    profile = {
        "ok": True,
        "url": final_url,
        "host": host,
        "title": title,
        "page_type": page_type,
        "http_status": status_code,
        "cloudflare_blocked": cf_blocked,
        "framework": framework,
        "scripts": scripts[:100],
        "chapters": chapters[:1000],
        "chapter_count": len(chapters),
        "images": image_urls[:500],
        "image_count": len(image_urls),
        "api_requests": unique_api[:200],
        "api_request_count": len(unique_api),
        "notes": [
            "Use HTTPX/HTML first when HTML contains chapters or images.",
            "Use Playwright when framework detection is JavaScript-heavy or HTTPX finds no chapters.",
            "Verify API pagination and anti-bot/Cloudflare behavior before adding a permanent scraper.",
        ],
    }
    if fetch_error:
        profile["fetch_error"] = fetch_error

    profile_path = PROFILE_DIR / f"{host.replace('.', '_')}.json"
    await asyncio.to_thread(atomic_write_json, profile_path, profile)
    await asyncio.to_thread(record_discover_source, final_url)
    profile["profile_path"] = str(profile_path)
    return profile
