"""Catalog, Discover, Search, Tags, Chapter Listing, Image Extraction & Proxy Router."""

import asyncio
import json
import re
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import Response

import vault
from core.captures_cache import invalidate_captures_cache
from core.config import CAPTURES_DIR, CATALOG_TAGS_PATH, DEFAULT_UA, VALID_IMG_EXTS
from core.ext_cache import get_cached_chapters, invalidate_cached_chapters, normalize_series_url, set_cached_chapters
from core.http_images import fetch_image_bytes_smart, get_proxy_client, infer_referer, validate_proxy_url
from core.library_series import cache_series_cover_bytes, upsert_library_series
from core.models import ChapterCacheWriteRequest
from core.storage import (
    atomic_write_json,
    load_custom_discover_sources,
    record_chapter_link,
    record_discover_source,
    resolve_capture_dir,
)
from sites import (
    BUILTIN_ADAPTERS,
    CloudflareBlockedError,
    detect_cloudflare,
    extract_chapter_for_url,
    get_adapters_for_browse,
    get_adapters_for_search,
    list_chapters_for_url,
)
from sites.health import get_sites_health_report, run_sites_health_audit
from sites.utils import (
    derive_series_url_from_chapter,
    enrich_latest_items,
    extract_chapters_from_html,
    sanitize_synopsis,
)
from sites.discovery import analyze_site_url

router = APIRouter()
_catalog_tags_lock = threading.Lock()


@router.get("/api/discover/sources")
def list_discover_sources():
    built_in = [{"id": "all", "label": "All Sources", "builtin": True}] + [
        {"id": a.id, "label": a.label, "builtin": True} for a in BUILTIN_ADAPTERS
    ]
    custom = load_custom_discover_sources()
    return {"ok": True, "builtin": built_in, "custom": custom}


@router.post("/api/manga/analyze")
async def analyze_manga_site(payload: dict):
    """Automatically inspect a series or chapter URL and save a discovery profile."""
    url = (payload.get("url") or "").strip()
    max_pages = payload.get("max_pages", 20)
    if not url:
        raise HTTPException(status_code=400, detail="Missing 'url'")
    if not isinstance(max_pages, int):
        raise HTTPException(status_code=400, detail="Invalid 'max_pages'")
    max_pages = max(1, min(max_pages, 60))
    return await analyze_site_url(url, max_pages=max_pages)


@router.get("/api/manga/search")
async def search_manga(
    q: str = Query(..., min_length=1, description="Manga or Webtoon title"),
    source: str = Query("all", description="all | webtoons_en | webtoons_zh | naver_kr | mangadex | custom:<host>"),
):
    """Search online across Webtoons EN/ZH, Naver KR, MangaDex, and custom discovered sites."""
    query = q.strip()
    headers = {"User-Agent": DEFAULT_UA}
    custom_sources = await asyncio.to_thread(load_custom_discover_sources)
    adapters = get_adapters_for_search(source, custom_sources)

    async def _search_adapter(client: httpx.AsyncClient, adapter):
        t0 = time.perf_counter()
        try:
            items = await asyncio.wait_for(adapter.search(client, query), timeout=15.0)
            dt_ms = int((time.perf_counter() - t0) * 1000)
            safe_items = items if isinstance(items, list) else []
            return safe_items, {
                "id": adapter.id,
                "label": adapter.label,
                "status": "ok",
                "count": len(safe_items),
                "latency_ms": dt_ms,
                "cloudflare_blocked": False,
                "reason": "ok",
            }
        except CloudflareBlockedError as cf_err:
            dt_ms = int((time.perf_counter() - t0) * 1000)
            return [], {
                "id": adapter.id,
                "label": adapter.label,
                "status": "cf",
                "count": 0,
                "latency_ms": dt_ms,
                "cloudflare_blocked": True,
                "reason": cf_err.reason or "cloudflare_blocked",
            }
        except asyncio.TimeoutError:
            dt_ms = int((time.perf_counter() - t0) * 1000)
            return [], {
                "id": adapter.id,
                "label": adapter.label,
                "status": "fail",
                "count": 0,
                "latency_ms": dt_ms,
                "cloudflare_blocked": False,
                "reason": "timeout",
            }
        except Exception as exc:
            dt_ms = int((time.perf_counter() - t0) * 1000)
            return [], {
                "id": adapter.id,
                "label": adapter.label,
                "status": "fail",
                "count": 0,
                "latency_ms": dt_ms,
                "cloudflare_blocked": False,
                "reason": f"{type(exc).__name__}: {str(exc)[:100]}",
            }

    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
        outcomes = await asyncio.gather(*(_search_adapter(client, a) for a in adapters))

    results: List[dict] = []
    source_status: dict = {}
    for items, status in outcomes:
        results.extend(items)
        source_status[status["id"]] = status
    await enrich_latest_items(results, headers, limit=24)
    return {
        "ok": True,
        "query": query,
        "count": len(results),
        "results": results,
        "source_status": source_status,
    }


def _apply_cover_to_folders_sync(folders: list, img_bytes: bytes, ext: str = ".jpg") -> tuple[int, str]:
    norm_ext = (ext or ".jpg").lower()
    if not norm_ext.startswith("."):
        norm_ext = f".{norm_ext}"
    updated = 0
    first_url = ""
    for f in folders:
        try:
            d = resolve_capture_dir(str(f))
            vault.unpack_chapter_vault(d)
            for old_c in ("cover.jpg", "cover.jpeg", "cover.png", "cover.webp", "cover.avif"):
                p = d / old_c
                if p.exists():
                    p.unlink()
            (d / f"cover{norm_ext}").write_bytes(img_bytes)
            vault.pack_chapter_vault(d, VALID_IMG_EXTS)
            invalidate_captures_cache(d.name, CAPTURES_DIR)
            if not first_url:
                first_url = f"/captures/{d.name}/cover{norm_ext}"
            updated += 1
        except Exception:
            continue
    return updated, first_url


@router.post("/api/series/fetch-cover")
async def fetch_series_cover(payload: dict):
    """Search online for a series cover and save it directly into the chapter vault(s) and series cover cache."""
    series_name = (payload.get("series") or "").strip()
    folders = payload.get("folders") or []
    if not series_name:
        raise HTTPException(status_code=400, detail="Missing 'series'")

    search_res = await search_manga(q=series_name, source="all")
    candidates = [r for r in (search_res.get("results") or []) if r.get("cover")]
    if not candidates:
        raise HTTPException(status_code=404, detail=f"No cover found online for '{series_name}'")

    best = candidates[0]
    cover_url = best["cover"]
    ref = ""
    if cover_url.startswith("/proxy-img?"):
        qs = parse_qs(urlparse(cover_url).query)
        cover_url = (qs.get("url") or [""])[0]
        ref = (qs.get("referer") or [""])[0]
    if not ref:
        ref = infer_referer(cover_url, best.get("url", ""))

    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        fetched = await fetch_image_bytes_smart(client, cover_url, referer=ref, min_bytes=500)
        if not fetched:
            raise HTTPException(status_code=502, detail="Failed to download cover image")
        img_bytes, _ct, ext = fetched

    updated = 0
    first_url = ""
    if folders:
        updated, first_url = await asyncio.to_thread(_apply_cover_to_folders_sync, folders, img_bytes, ext)

    cached_fname = await asyncio.to_thread(
        cache_series_cover_bytes, series_name, img_bytes, ext, True
    )
    cached_url = f"/api/library/series-cover/{cached_fname}" if cached_fname else ""
    await asyncio.to_thread(
        lambda: upsert_library_series(
            series_name,
            local_cover_file=cached_fname or "",
            cover_url=cached_url,
            source_url=best.get("url") or "",
        )
    )
    invalidate_captures_cache(None, CAPTURES_DIR)
    from core.events import publish_event
    publish_event("library_changed", {"action": "updated"})
    publish_event("captures_changed", {"action": "bulk"})
    return {
        "ok": True,
        "series": series_name,
        "matched_title": best.get("title"),
        "updated": updated,
        "cover_url": first_url or cached_url,
    }


@router.post("/api/series/check-updates")
async def check_series_updates(payload: dict):
    """Check online for newer chapters on hearted/followed series."""
    items = payload.get("items") or []
    if not items:
        return {"ok": True, "updates": {}}
    headers = {"User-Agent": DEFAULT_UA}

    async def _check_one(client: httpx.AsyncClient, it: dict):
        sid = str(it.get("series_id") or "")
        name = str(it.get("series_name") or "").strip()
        raw_url = str(it.get("url") or "").strip()
        local_max = float(it.get("local_max_ch") or 0)
        series_url = derive_series_url_from_chapter(raw_url) or raw_url
        if "webtoons.com" in raw_url and "/viewer" in raw_url:
            qs = parse_qs(urlparse(raw_url).query)
            tno = (qs.get("title_no") or [None])[0]
            base_p = re.sub(r"/ep-\d+/viewer.*$", "", urlparse(raw_url).path)
            if tno:
                series_url = f"https://www.webtoons.com{base_p}/list?title_no={tno}&page=1"
        elif "hentai20.io" in raw_url and "/manga/" not in raw_url:
            m_slug = re.search(r"hentai20\.io/([^/]+?)-chapter-\d+", raw_url, re.I)
            if m_slug:
                series_url = f"https://hentai20.io/manga/{m_slug.group(1)}/"

        online_max = 0.0
        try:
            if series_url.startswith("http"):
                r = await client.get(series_url)
                if r.status_code == 200:
                    if "webtoons.com" in series_url:
                        eps = [int(x) for x in re.findall(r"episode_no=(\d+)", r.text)]
                        if eps:
                            online_max = float(max(eps))
                    elif "comic.naver.com" in series_url:
                        qs = parse_qs(urlparse(series_url).query)
                        tid = (qs.get("titleId") or [None])[0]
                        if tid:
                            nr = await client.get("https://comic.naver.com/api/article/list", params={"titleId": tid, "page": 1})
                            if nr.status_code == 200:
                                nd = nr.json()
                                arts = nd.get("articleList") or nd.get("chargeList") or []
                                if arts:
                                    online_max = float(arts[0].get("no") or 0)
                    else:
                        parsed_c = extract_chapters_from_html(r.text, str(r.url))
                        nums = []
                        for c in parsed_c.get("chapters") or []:
                            try:
                                nums.append(float(c.get("chapter") or 0))
                            except Exception:
                                pass
                        if nums:
                            online_max = max(nums)
        except Exception:
            pass

        return sid, {
            "online_latest_ch": online_max,
            "local_max_ch": local_max,
            "has_new": bool(online_max > local_max and online_max > 0),
        }

    async with httpx.AsyncClient(headers=headers, timeout=6.0, follow_redirects=True) as client:
        pairs = await asyncio.gather(*(_check_one(client, it) for it in items), return_exceptions=True)

    updates = {}
    for res in pairs:
        if isinstance(res, tuple) and res[0]:
            updates[res[0]] = res[1]
    return {"ok": True, "updates": updates}


@router.get("/api/series/remote-chapters")
async def get_series_remote_chapters(
    series: str = Query(..., description="Series name"),
    sample_url: str = Query("", description="Any known chapter/series URL"),
    chapter_url: str = Query("", description="Alias for sample_url"),
    refresh: bool = Query(False, description="Bypass 6h chapter cache"),
):
    """Find the series on its original source site (or via search) and return all remote chapters."""
    eff_url = (chapter_url or sample_url or "").strip()
    target_url = derive_series_url_from_chapter(eff_url)
    if not target_url and eff_url.startswith("http"):
        if any(seg in eff_url for seg in ("/manga/", "/title/", "/series/", "/list?")):
            target_url = eff_url
    if not target_url:
        sr = await search_manga(q=series, source="all")
        results = sr.get("results") or []
        if results:
            target_url = results[0].get("url") or ""
    if not target_url:
        raise HTTPException(status_code=404, detail=f"Impossible de trouver '{series}' sur les sites sources.")
    res = await list_manga_chapters(url=target_url, max_pages=10, refresh=refresh)
    if isinstance(res, dict):
        if "synopsis" in res:
            res["synopsis"] = sanitize_synopsis(res.get("synopsis"))
        if "description" in res:
            res["description"] = sanitize_synopsis(res.get("description"))
    return res


@router.get("/api/catalog/tags")
def get_catalog_tags():
    with _catalog_tags_lock:
        if not CATALOG_TAGS_PATH.exists():
            return {"ok": True, "tags": {}}
        try:
            data = json.loads(CATALOG_TAGS_PATH.read_text(encoding="utf-8"))
            return {"ok": True, "tags": data if isinstance(data, dict) else {}}
        except Exception:
            return {"ok": True, "tags": {}}


@router.put("/api/catalog/tags")
def set_catalog_tag(payload: dict):
    key = (payload.get("key") or "").strip()
    tag = (payload.get("tag") or "").strip().lower()
    if not key:
        raise HTTPException(status_code=400, detail="Missing 'key'")
    with _catalog_tags_lock:
        tags = {}
        if CATALOG_TAGS_PATH.exists():
            try:
                tags = json.loads(CATALOG_TAGS_PATH.read_text(encoding="utf-8"))
            except Exception:
                tags = {}
        if not isinstance(tags, dict):
            tags = {}
        if not tag or tag == "none":
            tags.pop(key, None)
        else:
            prev = tags.get(key) if isinstance(tags.get(key), dict) else {}
            tags[key] = {
                "tag": tag,
                "title": (payload.get("title") or prev.get("title") or "").strip(),
                "url": (payload.get("url") or prev.get("url") or "").strip(),
                "cover": (payload.get("cover") or prev.get("cover") or "").strip(),
                "source": (payload.get("source") or prev.get("source") or "").strip(),
                "author": (payload.get("author") or prev.get("author") or "").strip(),
                "lang": (payload.get("lang") or prev.get("lang") or "").strip(),
                "chapters_count": payload.get("chapters_count") if payload.get("chapters_count") is not None else prev.get("chapters_count"),
                "latest_chapter": (payload.get("latest_chapter") or prev.get("latest_chapter") or "").strip(),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        atomic_write_json(CATALOG_TAGS_PATH, tags)
    from core.events import publish_event
    publish_event("library_changed", {"action": "updated"})
    return {"ok": True, "key": key, "tag": tag, "tags": tags}


def _read_catalog_tags_sync() -> dict:
    with _catalog_tags_lock:
        if not CATALOG_TAGS_PATH.exists():
            return {}
        try:
            data = json.loads(CATALOG_TAGS_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _merge_catalog_tag_updates_sync(pending_updates: Dict[str, Dict[str, Any]]) -> dict:
    with _catalog_tags_lock:
        tags = {}
        if CATALOG_TAGS_PATH.exists():
            try:
                data = json.loads(CATALOG_TAGS_PATH.read_text(encoding="utf-8"))
                tags = data if isinstance(data, dict) else {}
            except Exception:
                tags = {}
        changed = False
        for k, fields in pending_updates.items():
            entry = tags.get(k)
            if not isinstance(entry, dict) or entry.get("tag") == "hidden":
                continue
            for fk, fv in fields.items():
                if entry.get(fk) != fv:
                    entry[fk] = fv
                    changed = True
        if changed:
            atomic_write_json(CATALOG_TAGS_PATH, tags)
        return tags


@router.post("/api/catalog/tags/refresh")
async def refresh_catalog_tags_metadata():
    """Auto-fetches missing covers, latest_chapter, and chapters_count for all tagged series."""
    tags = await asyncio.to_thread(_read_catalog_tags_sync)
    if not tags:
        return {"ok": True, "tags": {}, "updated": 0}

    headers = {"User-Agent": DEFAULT_UA}
    updated_count = 0
    pending_updates: Dict[str, Dict[str, Any]] = {}
    sem = asyncio.Semaphore(8)

    async def _refresh_one(client: httpx.AsyncClient, k: str, entry: dict):
        nonlocal updated_count
        if not isinstance(entry, dict) or entry.get("tag") == "hidden":
            return
        u = (entry.get("url") or k).strip()
        if not u.startswith("http"):
            return
        updates: Dict[str, Any] = {}
        async with sem:
            try:
                r = await client.get(u, headers=headers)
                if r.status_code == 200:
                    html_txt = r.text
                    if not entry.get("cover"):
                        m_og = re.search(
                            r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                            html_txt,
                            re.I,
                        ) or re.search(
                            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:image["\']',
                            html_txt,
                            re.I,
                        )
                        if m_og and m_og.group(1).strip().startswith("http"):
                            updates["cover"] = m_og.group(1).strip()
                    if "webtoons.com" in u:
                        eps = [int(x) for x in re.findall(r"episode_no=(\d+)", html_txt)]
                        if eps:
                            m_ep = max(eps)
                            updates["chapters_count"] = m_ep
                            updates["latest_chapter"] = f"Ep. {m_ep}"
                    else:
                        parsed_c = extract_chapters_from_html(html_txt, str(r.url))
                        ch_list = parsed_c.get("chapters") or []
                        if ch_list:
                            updates["chapters_count"] = len(ch_list)
                            first_ch = ch_list[0].get("chapter") or ""
                            updates["latest_chapter"] = f"Ch. {first_ch}" if first_ch else (ch_list[0].get("title") or "")[:18]
            except Exception:
                pass
        if not entry.get("cover") and not updates.get("cover") and entry.get("title"):
            try:
                sr = await search_manga(q=entry["title"], source="all")
                hit = next((x for x in (sr.get("results") or []) if x.get("cover")), None)
                if hit and hit.get("cover"):
                    cov = str(hit["cover"])
                    if cov.startswith("/proxy-img?"):
                        qs = parse_qs(urlparse(cov).query)
                        cov = (qs.get("url") or [cov])[0]
                    updates["cover"] = cov
            except Exception:
                pass
        if updates:
            pending_updates[k] = updates
            updated_count += 1

    async with httpx.AsyncClient(follow_redirects=True, timeout=8.0) as client:
        await asyncio.gather(*(_refresh_one(client, k, v) for k, v in tags.items() if isinstance(v, dict)))

    if pending_updates:
        tags = await asyncio.to_thread(_merge_catalog_tag_updates_sync, pending_updates)
    return {"ok": True, "tags": tags, "updated": updated_count}


@router.get("/api/catalog/browse")
async def browse_catalog(
    sites: str = Query("all", description="Comma-separated site IDs or 'all'"),
    genre: str = Query("all", description="all | action | romance | fantasy | drama | thriller | comedy | 18+"),
    sort: str = Query("popular", description="popular | latest"),
    page: int = Query(1, ge=1, le=20),
):
    """Aggregate front-page / popular / genre listings across selected manga sites."""
    headers = {"User-Agent": DEFAULT_UA}
    custom_sources = await asyncio.to_thread(load_custom_discover_sources)
    adapters = get_adapters_for_browse(sites, custom_sources, genre=genre)
    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
        chunks = await asyncio.gather(
            *(a.browse(client, genre, sort, page) for a in adapters),
            return_exceptions=True,
        )

    results: List[dict] = []
    seen = set()
    for ch in chunks:
        if isinstance(ch, list):
            for it in ch:
                u = it.get("url")
                if u and u not in seen:
                    seen.add(u)
                    results.append(it)
    await enrich_latest_items(results, headers, limit=24)
    return {"ok": True, "page": page, "count": len(results), "results": results}


@router.get("/api/sites/health")
def get_sites_health():
    """Return persisted 4-stage site health report (Browse -> Chapters -> Extract -> Download)."""
    return get_sites_health_report()


@router.post("/api/sites/health/check")
async def trigger_sites_health_check(payload: Optional[dict] = Body(default=None)):
    """Re-run the 4-stage health audit for all sites or a selected subset."""
    sites_filter = None
    if isinstance(payload, dict) and isinstance(payload.get("sites"), list):
        sites_filter = [str(s) for s in payload["sites"] if str(s).strip()]
    return await run_sites_health_audit(site_keys=sites_filter)


@router.get("/api/manga/chapters")
async def list_manga_chapters(
    url: str = Query(..., description="URL de la page série du manga"),
    max_pages: int = Query(30, ge=1, le=60, description="Nombre max de pages à parcourir"),
    refresh: bool = Query(False, description="Bypass 6h chapter cache"),
):
    """Scrapes ALL chapter links across paginated manga series pages (with 6h cache)."""
    eff_url = derive_series_url_from_chapter(url) or url
    res = await list_chapters_for_url(eff_url, max_pages=max_pages, use_cache=not refresh)
    if isinstance(res, dict):
        if "synopsis" in res:
            res["synopsis"] = sanitize_synopsis(res.get("synopsis"))
        if "description" in res:
            res["description"] = sanitize_synopsis(res.get("description"))
    return res


@router.get("/api/manga/chapters/cache")
def get_manga_chapters_cache(url: str = Query(..., description="Series URL")):
    """Return cached chapter list if present and within the 6-hour TTL."""
    canonical = derive_series_url_from_chapter(url)
    cached = get_cached_chapters(canonical) if canonical else None
    if cached is None and canonical != url:
        cached = get_cached_chapters(url)
    if cached is None:
        return {"ok": True, "hit": False, "chapters": []}
    if "synopsis" in cached:
        cached["synopsis"] = sanitize_synopsis(cached.get("synopsis"))
    if "description" in cached:
        cached["description"] = sanitize_synopsis(cached.get("description"))
    return {"ok": True, "hit": True, **cached}


@router.post("/api/manga/chapters/cache")
def save_manga_chapters_cache(payload: ChapterCacheWriteRequest):
    """Persist extension-fetched chapter lists to disk with a 6-hour TTL."""
    raw_url = (payload.url or "").strip()
    if not raw_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Invalid URL scheme")
    if not payload.chapters:
        raise HTTPException(status_code=400, detail="Chapters list cannot be empty")
    clean_syn = sanitize_synopsis(payload.synopsis)
    clean_desc = sanitize_synopsis(payload.description)
    canonical = derive_series_url_from_chapter(raw_url) or raw_url
    entry = set_cached_chapters(
        canonical,
        chapters=payload.chapters,
        title=payload.title,
        synopsis=clean_syn,
        description=clean_desc,
        source=payload.source or "extension",
        pages_scanned=max(1, int(payload.pages_scanned or 1)),
    )
    if entry is None:
        raise HTTPException(status_code=400, detail="Unable to cache chapter list")
    if normalize_series_url(raw_url) != normalize_series_url(canonical):
        set_cached_chapters(
            raw_url,
            chapters=payload.chapters,
            title=payload.title,
            synopsis=clean_syn,
            description=clean_desc,
            source=payload.source or "extension",
            pages_scanned=max(1, int(payload.pages_scanned or 1)),
        )
    alias_url = (payload.alias_url or "").strip()
    if (
        alias_url.startswith(("http://", "https://"))
        and normalize_series_url(alias_url) != normalize_series_url(canonical)
        and normalize_series_url(alias_url) != normalize_series_url(raw_url)
    ):
        set_cached_chapters(
            alias_url,
            chapters=payload.chapters,
            title=payload.title,
            synopsis=clean_syn,
            description=clean_desc,
            source=payload.source or "extension",
            pages_scanned=max(1, int(payload.pages_scanned or 1)),
        )
    return {
        "ok": True,
        "cached": True,
        "series_url": canonical,
        "total": len(payload.chapters),
        "expires_at": entry["expires_at"],
    }


@router.delete("/api/manga/chapters/cache")
def delete_manga_chapters_cache(url: str = Query(..., description="Series URL")):
    """Invalidate the cached chapter list for a series URL."""
    deleted = invalidate_cached_chapters(url)
    return {"ok": True, "deleted": deleted}


@router.get("/api/chapters/list")
async def list_series_chapters(
    url: str = Query(..., description="Series / Manga main page URL"),
    refresh: bool = Query(False, description="Bypass 6h chapter cache"),
):
    """Lightweight HTML parser that discovers all chapter links on a series/manga main page."""
    parsed_u = urlparse(url)
    if parsed_u.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Invalid URL scheme")
    if not refresh:
        cached = await asyncio.to_thread(get_cached_chapters, url)
        if cached is not None:
            return cached
    headers = {"User-Agent": DEFAULT_UA, "Referer": f"{parsed_u.scheme}://{parsed_u.netloc}/"}
    try:
        async with httpx.AsyncClient(timeout=5.5, follow_redirects=True, headers=headers) as client:
            r = await client.get(url)
            if detect_cloudflare(response=r):
                return {"ok": False, "cloudflare_blocked": True, "chapters": [], "title": ""}
            if r.status_code != 200:
                raise HTTPException(status_code=r.status_code, detail=f"Upstream HTTP {r.status_code}")
            res = extract_chapters_from_html(r.text, str(r.url))
            chapters = res.get("chapters") or []
            if chapters:
                await asyncio.to_thread(
                    set_cached_chapters,
                    url,
                    chapters=chapters,
                    title=res.get("title") or "",
                    source="backend",
                )
            return {"ok": True, "cloudflare_blocked": False, "cached": False, "url": str(r.url), **res}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to fetch series page: {e}")


@router.get("/extract")
async def extract_chapter(url: str = Query(..., description="URL du chapitre")):
    await asyncio.to_thread(record_discover_source, url)
    await asyncio.to_thread(record_chapter_link, url)
    return await extract_chapter_for_url(url)


@router.get("/proxy-img")
async def proxy_image(url: str = Query(...), referer: str = Query("")):
    """Downloads hotlink-protected images with smart Referer fallback & browser caching."""
    try:
        await asyncio.to_thread(validate_proxy_url, url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    eff_referer = infer_referer(url, referer)
    try:
        client = get_proxy_client()
        fetched = await fetch_image_bytes_smart(client, url, referer=eff_referer, min_bytes=100)
        if not fetched:
            raise HTTPException(status_code=502, detail="Upstream image error")
        img_bytes, ct, _ext = fetched
        return Response(
            content=img_bytes,
            media_type=ct,
            headers={"Cache-Control": "public, max-age=86400"},
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))
