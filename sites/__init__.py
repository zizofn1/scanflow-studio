"""Unified site registry & dispatcher for all supported manga/manhwa sources."""

from typing import List
from urllib.parse import urlparse

import httpx

from sites import comix, mangadex, mihumh, naver, webtoons, wp_generic
from sites.utils import playwright_extract_images, playwright_list_chapters
from sites.discovery import analyze_site_url


async def search_custom_site(client: httpx.AsyncClient, src: dict, query: str) -> List[dict]:
    host = src.get("host", "")
    if "comix.li" in host:
        return await comix.search_comix(src, query)
    if "mihumh.com" in host:
        return await mihumh.search_mihumh(client, src, query)
    return await wp_generic.search_custom_html(client, src, query)


async def browse_custom_site(client: httpx.AsyncClient, src: dict, genre: str, sort: str, page: int) -> List[dict]:
    host = src.get("host", "")
    if "comix.li" in host:
        return await comix.browse_comix(src, sort, page)
    if "mihumh.com" in host:
        return await mihumh.browse_mihumh(client, src, sort, page)
    return await wp_generic.browse_custom_html(client, src, genre, sort, page)


async def list_chapters_for_url(url: str, max_pages: int = 30) -> dict:
    host_lower = (urlparse(url).hostname or "").lower()
    if "mangadex.org" in host_lower:
        res = await mangadex.list_chapters(url)
        if res:
            return res
    if "comic.naver.com" in host_lower:
        res = await naver.list_chapters(url, max_pages=max_pages)
        if res:
            return res
    if "webtoons.com" in host_lower:
        res = await webtoons.list_chapters(url)
        if res:
            return res
    if "comix.li" in host_lower:
        return await comix.list_chapters(url)
    if "mihumh.com" in host_lower:
        res = await mihumh.list_chapters(url)
        if res:
            return res

    res = await wp_generic.list_chapters_httpx(url)
    if res:
        return res
    return await playwright_list_chapters(url, max_pages=max_pages)


async def extract_chapter_for_url(url: str) -> dict:
    host_lower = (urlparse(url).hostname or "").lower()
    if "comic.naver.com" in host_lower:
        return await naver.extract_images(url)
    if "webtoons.com" in host_lower:
        return await webtoons.extract_images(url)
    if "mihumh.com" in host_lower:
        return await mihumh.extract_images(url)
    res = await wp_generic.extract_images_httpx(url)
    if res:
        return res
    return await playwright_extract_images(url)
