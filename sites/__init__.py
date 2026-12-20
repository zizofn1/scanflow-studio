"""Unified site adapter interface, registry, and dispatcher for all manga/manhwa sources."""

import asyncio
from typing import List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from core.ext_cache import get_cached_chapters, normalize_series_url, set_cached_chapters
from sites import comix, mangadex, mihumh, naver, webtoons, wp_generic
from sites.discovery import analyze_site_url
from sites.utils import (
    CloudflareBlockedError,
    detect_cloudflare,
    playwright_extract_images,
    playwright_list_chapters,
)


class SiteAdapter:
    """Base interface implemented by every manga/manhwa site adapter."""

    id: str = ""
    label: str = ""
    hosts: Tuple[str, ...] = ()
    host: str = ""
    origin: str = ""
    builtin: bool = False
    supports_browse: bool = True
    is_adult: bool = False
    needs_browser_session: bool = False

    def matches_host(self, host: str) -> bool:
        h_lower = (host or "").lower()
        return any(h in h_lower for h in self.hosts)

    async def search(self, client: httpx.AsyncClient, query: str) -> List[dict]:
        raise NotImplementedError

    async def browse(self, client: httpx.AsyncClient, genre: str, sort: str, page: int) -> List[dict]:
        raise NotImplementedError

    async def list_chapters(self, url: str, max_pages: int = 30) -> Optional[dict]:
        raise NotImplementedError

    async def extract_images(self, url: str) -> Optional[dict]:
        raise NotImplementedError

    def to_source_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "builtin": self.builtin,
            "host": self.host,
            "origin": self.origin,
            "needs_browser_session": self.needs_browser_session,
        }


class WebtoonsAdapter(SiteAdapter):
    hosts = ("webtoons.com",)
    host = "www.webtoons.com"
    origin = "https://www.webtoons.com"
    builtin = True
    needs_browser_session = False

    def __init__(self, lang_path: str, source_id: str, label: str, ocr_lang: str):
        self.lang_path = lang_path
        self.id = source_id
        self.label = label
        self.ocr_lang = ocr_lang

    async def search(self, client: httpx.AsyncClient, query: str) -> List[dict]:
        return await webtoons.search_webtoons(client, query, self.lang_path, self.id, self.ocr_lang)

    async def browse(self, client: httpx.AsyncClient, genre: str, sort: str, page: int) -> List[dict]:
        return await webtoons.browse_webtoons(client, self.lang_path, self.id, genre, sort, page)

    async def list_chapters(self, url: str, max_pages: int = 30) -> Optional[dict]:
        return await webtoons.list_chapters(url, max_pages=max_pages)

    async def extract_images(self, url: str) -> Optional[dict]:
        return await webtoons.extract_images(url)


class NaverAdapter(SiteAdapter):
    id = "naver_kr"
    label = "Naver (KR)"
    hosts = ("comic.naver.com",)
    host = "comic.naver.com"
    origin = "https://comic.naver.com"
    builtin = True
    needs_browser_session = False

    async def search(self, client: httpx.AsyncClient, query: str) -> List[dict]:
        return await naver.search_naver_kr(client, query)

    async def browse(self, client: httpx.AsyncClient, genre: str, sort: str, page: int) -> List[dict]:
        return await naver.browse_naver_kr(client, genre, sort, page)

    async def list_chapters(self, url: str, max_pages: int = 30) -> Optional[dict]:
        return await naver.list_chapters(url, max_pages=max_pages)

    async def extract_images(self, url: str) -> Optional[dict]:
        return await naver.extract_images(url)


class MangaDexAdapter(SiteAdapter):
    id = "mangadex"
    label = "MangaDex"
    hosts = ("mangadex.org",)
    host = "mangadex.org"
    origin = "https://mangadex.org"
    builtin = True
    supports_browse = True
    needs_browser_session = False

    async def search(self, client: httpx.AsyncClient, query: str) -> List[dict]:
        return await mangadex.search_mangadex(client, query)

    async def browse(self, client: httpx.AsyncClient, genre: str, sort: str, page: int) -> List[dict]:
        return await mangadex.browse_mangadex(client, genre, sort, page)

    async def list_chapters(self, url: str, max_pages: int = 30) -> Optional[dict]:
        return await mangadex.list_chapters(url, max_pages=max_pages)

    async def extract_images(self, url: str) -> Optional[dict]:
        return await mangadex.extract_images(url)


class ComixAdapter(SiteAdapter):
    hosts = ("comix.li",)
    needs_browser_session = True

    def __init__(self, src: Optional[dict] = None):
        self._src = dict(src or {})
        self.host = self._src.get("host") or "comix.li"
        self.origin = (self._src.get("origin") or "https://comix.li").rstrip("/")
        self.id = self._src.get("id") or f"custom:{self.host}"
        self.label = self._src.get("label") or self.host
        self._src.setdefault("host", self.host)
        self._src.setdefault("origin", self.origin)
        self._src.setdefault("id", self.id)

    async def search(self, client: httpx.AsyncClient, query: str) -> List[dict]:
        return await comix.search_comix(self._src, query)

    async def browse(self, client: httpx.AsyncClient, genre: str, sort: str, page: int) -> List[dict]:
        return await comix.browse_comix(self._src, sort, page)

    async def list_chapters(self, url: str, max_pages: int = 30) -> Optional[dict]:
        return await comix.list_chapters(url, max_pages=max_pages)

    async def extract_images(self, url: str) -> Optional[dict]:
        res = await wp_generic.extract_images_httpx(url)
        if isinstance(res, dict) and res.get("images") and not res.get("cloudflare_blocked"):
            return res
        return await playwright_extract_images(url)


class MihumhAdapter(SiteAdapter):
    hosts = ("mihumh.com",)
    needs_browser_session = False

    def __init__(self, src: Optional[dict] = None):
        self._src = dict(src or {})
        self.host = self._src.get("host") or "mihumh.com"
        self.origin = (self._src.get("origin") or "https://mihumh.com").rstrip("/")
        self.id = self._src.get("id") or f"custom:{self.host}"
        self.label = self._src.get("label") or self.host
        self._src.setdefault("host", self.host)
        self._src.setdefault("origin", self.origin)
        self._src.setdefault("id", self.id)

    async def search(self, client: httpx.AsyncClient, query: str) -> List[dict]:
        return await mihumh.search_mihumh(client, self._src, query)

    async def browse(self, client: httpx.AsyncClient, genre: str, sort: str, page: int) -> List[dict]:
        return await mihumh.browse_mihumh(client, self._src, sort, page)

    async def list_chapters(self, url: str, max_pages: int = 30) -> Optional[dict]:
        res = await mihumh.list_chapters(url)
        if res:
            return res
        res = await wp_generic.list_chapters_httpx(url)
        if res:
            return res
        return await playwright_list_chapters(url, max_pages=max_pages)

    async def extract_images(self, url: str) -> Optional[dict]:
        return await mihumh.extract_images(url)


class WpGenericAdapter(SiteAdapter):
    needs_browser_session = False

    def __init__(self, src: Optional[dict] = None):
        self._src = dict(src or {})
        self.host = self._src.get("host") or ""
        self.origin = (self._src.get("origin") or "").rstrip("/")
        self.id = self._src.get("id") or (f"custom:{self.host}" if self.host else "custom:generic")
        self.label = self._src.get("label") or self.host or "Custom"
        self.is_adult = any(k in self.host.lower() for k in ("hentai", "18", "nsfw", "adult"))

    async def search(self, client: httpx.AsyncClient, query: str) -> List[dict]:
        return await wp_generic.search_custom_html(client, self._src, query)

    async def browse(self, client: httpx.AsyncClient, genre: str, sort: str, page: int) -> List[dict]:
        return await wp_generic.browse_custom_html(client, self._src, genre, sort, page)

    async def list_chapters(self, url: str, max_pages: int = 30) -> Optional[dict]:
        res = await wp_generic.list_chapters_httpx(url)
        if res:
            return res
        return await playwright_list_chapters(url, max_pages=max_pages)

    async def extract_images(self, url: str) -> Optional[dict]:
        res = await wp_generic.extract_images_httpx(url)
        if isinstance(res, dict) and res.get("images") and not res.get("cloudflare_blocked"):
            return res
        return await playwright_extract_images(url)


BUILTIN_ADAPTERS: List[SiteAdapter] = [
    WebtoonsAdapter("en", "webtoons_en", "Webtoons (EN)", "en"),
    WebtoonsAdapter("zh-hant", "webtoons_zh", "Webtoons (ZH)", "ch"),
    NaverAdapter(),
    MangaDexAdapter(),
]

_BUILTIN_BY_ID = {a.id: a for a in BUILTIN_ADAPTERS}


def get_adapter_for_source(src: dict) -> SiteAdapter:
    host = (src.get("host") or "").lower()
    if "comix.li" in host:
        return ComixAdapter(src)
    if "mihumh.com" in host:
        return MihumhAdapter(src)
    return WpGenericAdapter(src)


def get_adapter_for_url(url: str) -> SiteAdapter:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    for adapter in BUILTIN_ADAPTERS:
        if adapter.matches_host(host):
            return adapter
    if "comix.li" in host:
        return ComixAdapter({"host": host, "origin": origin})
    if "mihumh.com" in host:
        return MihumhAdapter({"host": host, "origin": origin})
    return WpGenericAdapter({"host": host, "origin": origin})


def get_adapters_for_search(source: str, custom_sources: List[dict]) -> List[SiteAdapter]:
    if source == "all":
        return list(BUILTIN_ADAPTERS) + [get_adapter_for_source(cs) for cs in custom_sources]
    if source in _BUILTIN_BY_ID:
        return [_BUILTIN_BY_ID[source]]
    if source.startswith("custom:"):
        target_host = source.removeprefix("custom:")
        return [
            get_adapter_for_source(cs)
            for cs in custom_sources
            if cs.get("id") == source or cs.get("host") == target_host
        ]
    return []


def get_adapters_for_browse(sites_csv: str, custom_sources: List[dict], genre: str = "all") -> List[SiteAdapter]:
    selected = {s.strip() for s in (sites_csv or "").split(",") if s.strip()}
    use_all = not selected or "all" in selected
    is_18_genre = (genre or "").lower() == "18+"
    adapters: List[SiteAdapter] = []

    if not is_18_genre:
        for adapter in BUILTIN_ADAPTERS:
            if not adapter.supports_browse:
                continue
            if use_all or adapter.id in selected:
                adapters.append(adapter)

    for cs in custom_sources:
        adapter = get_adapter_for_source(cs)
        if is_18_genre and use_all and not adapter.is_adult:
            continue
        if use_all or adapter.id in selected or adapter.host in selected:
            adapters.append(adapter)

    return adapters


async def search_custom_site(client: httpx.AsyncClient, src: dict, query: str) -> List[dict]:
    return await get_adapter_for_source(src).search(client, query)


async def browse_custom_site(client: httpx.AsyncClient, src: dict, genre: str, sort: str, page: int) -> List[dict]:
    return await get_adapter_for_source(src).browse(client, genre, sort, page)


async def list_chapters_for_url(url: str, max_pages: int = 30, use_cache: bool = True) -> dict:
    if use_cache:
        cached = await asyncio.to_thread(get_cached_chapters, url)
        if cached is not None:
            return cached

    adapter = get_adapter_for_url(url)
    res = await adapter.list_chapters(url, max_pages=max_pages)
    if not res:
        # Fallback for specialized adapters returning None (e.g. non-matching URL pattern)
        res = await wp_generic.list_chapters_httpx(url)
    if not res:
        res = await playwright_list_chapters(url, max_pages=max_pages)

    if isinstance(res, dict):
        res.setdefault("cached", False)
        res.setdefault("cloudflare_blocked", False)
        if not res.get("cloudflare_blocked") and res.get("chapters"):
            pages_scanned = int(res.get("pages_scanned") or 1)
            await asyncio.to_thread(
                set_cached_chapters,
                url,
                chapters=res["chapters"],
                title=res.get("title") or "",
                synopsis=res.get("synopsis") or "",
                description=res.get("description") or "",
                source="backend",
                pages_scanned=pages_scanned,
            )
            series_url = res.get("series_url") or ""
            if series_url and normalize_series_url(series_url) != normalize_series_url(url):
                await asyncio.to_thread(
                    set_cached_chapters,
                    series_url,
                    chapters=res["chapters"],
                    title=res.get("title") or "",
                    synopsis=res.get("synopsis") or "",
                    description=res.get("description") or "",
                    source="backend",
                    pages_scanned=pages_scanned,
                )
    return res


async def extract_chapter_for_url(url: str) -> dict:
    adapter = get_adapter_for_url(url)
    res = await adapter.extract_images(url)
    if res:
        return res
    res = await wp_generic.extract_images_httpx(url)
    if res:
        return res
    return await playwright_extract_images(url)


__all__ = [
    "BUILTIN_ADAPTERS",
    "CloudflareBlockedError",
    "ComixAdapter",
    "MangaDexAdapter",
    "MihumhAdapter",
    "NaverAdapter",
    "SiteAdapter",
    "WebtoonsAdapter",
    "WpGenericAdapter",
    "analyze_site_url",
    "browse_custom_site",
    "detect_cloudflare",
    "extract_chapter_for_url",
    "get_adapter_for_source",
    "get_adapter_for_url",
    "get_adapters_for_browse",
    "get_adapters_for_search",
    "list_chapters_for_url",
    "search_custom_site",
]
