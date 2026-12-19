"""4-stage site health auditor (Browse -> Chapters -> Extract -> Download 1 image)."""

import asyncio
import json
import time
from typing import Dict, List, Optional, Tuple

import httpx

from core.config import DEFAULT_UA, SITE_HEALTH_PATH
from core.http_images import fetch_image_bytes_smart, infer_referer
from core.storage import atomic_write_json
from sites import BUILTIN_ADAPTERS, SiteAdapter, get_adapter_for_source

TARGET_SITES: List[dict] = [
    {"key": "comix.li", "id": "custom:comix.li", "label": "comix.li", "host": "comix.li", "origin": "https://comix.li"},
    {"key": "vortexscans", "id": "custom:vortexscans.org", "label": "vortexscans.org", "host": "vortexscans.org", "origin": "https://vortexscans.org"},
    {"key": "webtoons", "id": "webtoons_en", "label": "Webtoons (EN)", "host": "www.webtoons.com", "origin": "https://www.webtoons.com", "builtin": True},
    {"key": "naver", "id": "naver_kr", "label": "Naver (KR)", "host": "comic.naver.com", "origin": "https://comic.naver.com", "builtin": True},
    {"key": "mangadex", "id": "mangadex", "label": "MangaDex", "host": "mangadex.org", "origin": "https://mangadex.org", "builtin": True},
    {"key": "hentai20", "id": "custom:hentai20.io", "label": "hentai20.io", "host": "hentai20.io", "origin": "https://hentai20.io"},
    {"key": "asurascans", "id": "custom:asurascans.com", "label": "asurascans.com", "host": "asurascans.com", "origin": "https://asurascans.com"},
    {"key": "roliascan", "id": "custom:roliascan.com", "label": "roliascan.com", "host": "roliascan.com", "origin": "https://roliascan.com"},
    {"key": "arabshentai", "id": "custom:arabshentai.com", "label": "arabshentai.com", "host": "arabshentai.com", "origin": "https://arabshentai.com"},
    {"key": "mihumh", "id": "custom:mihumh.com", "label": "mihumh.com", "host": "mihumh.com", "origin": "https://mihumh.com"},
]

_CF_MARKERS = (
    "cf-chl",
    "cf-turnstile",
    "just a moment",
    "attention required! | cloudflare",
    "challenge-platform",
    "cf-browser-verification",
    "ray id",
)

_BUILTIN_BY_ID = {a.id: a for a in BUILTIN_ADAPTERS}
_audit_lock = asyncio.Lock()
_audit_running = False


def _resolve_adapter(site_def: dict) -> SiteAdapter:
    if site_def.get("builtin"):
        adapter = _BUILTIN_BY_ID.get(site_def["id"])
        if adapter is not None:
            return adapter
    return get_adapter_for_source(site_def)


def _skipped_stage(blocked_at: str) -> dict:
    return {
        "status": "skipped",
        "count": 0,
        "latency_ms": 0,
        "reason": f"blocked_at_{blocked_at}",
    }


def _unknown_entry(site_def: dict) -> dict:
    adapter = _resolve_adapter(site_def)
    return {
        "key": site_def["key"],
        "id": site_def["id"],
        "label": site_def["label"],
        "host": site_def["host"],
        "origin": site_def["origin"],
        "needs_browser_session": adapter.needs_browser_session,
        "status": "unknown",
        "count": 0,
        "latency_ms": 0,
        "reason": "not_tested_yet",
        "checked_at": None,
        "stages": {
            "browse": {"status": "unknown", "count": 0, "latency_ms": 0, "reason": "not_tested_yet"},
            "chapters": {"status": "unknown", "count": 0, "latency_ms": 0, "reason": "not_tested_yet"},
            "extract": {"status": "unknown", "count": 0, "latency_ms": 0, "reason": "not_tested_yet"},
            "download": {"status": "unknown", "count": 0, "latency_ms": 0, "reason": "not_tested_yet"},
        },
    }


def _compute_summary(sites: List[dict]) -> dict:
    counts = {"total": len(sites), "ok": 0, "cf": 0, "fail": 0, "unknown": 0}
    for s in sites:
        st = s.get("status", "unknown")
        if st in counts:
            counts[st] += 1
        else:
            counts["unknown"] += 1
    return counts


async def _probe_cloudflare(client: httpx.AsyncClient, url: str) -> Tuple[bool, str]:
    try:
        r = await client.get(url, timeout=6.0)
        body_snippet = (r.text[:4000] if r.text else "").lower()
        server_hdr = (r.headers.get("server") or "").lower()
        has_cf_marker = any(m in body_snippet for m in _CF_MARKERS)
        if r.status_code in (403, 503, 429) and (has_cf_marker or "cloudflare" in server_hdr or r.headers.get("cf-ray")):
            return True, f"cloudflare_http_{r.status_code}"
        if has_cf_marker and r.status_code in (200, 403, 503):
            return True, f"cloudflare_challenge_{r.status_code}"
        return False, f"http_{r.status_code}"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:80]}"


async def audit_single_site(site_def: dict, timeout_per_stage: float = 25.0) -> dict:
    """Run 4-stage audit: Browse -> Chapters -> Extract -> Download 1 image."""
    adapter = _resolve_adapter(site_def)
    stages: Dict[str, dict] = {}
    t_total_start = time.perf_counter()

    series_url = ""
    chapter_url = ""
    img_url = ""

    async with httpx.AsyncClient(
        headers={"User-Agent": DEFAULT_UA},
        timeout=15.0,
        follow_redirects=True,
    ) as client:
        # Stage 1: Browse
        t0 = time.perf_counter()
        try:
            items = await asyncio.wait_for(
                adapter.browse(client, "all", "popular", 1),
                timeout=timeout_per_stage,
            )
            dt = int((time.perf_counter() - t0) * 1000)
            if isinstance(items, list) and len(items) > 0:
                series_url = str(items[0].get("url") or "")
                stages["browse"] = {
                    "status": "ok",
                    "count": len(items),
                    "latency_ms": dt,
                    "reason": "ok",
                    "sample_url": series_url,
                }
            else:
                is_cf, probe_reason = await _probe_cloudflare(client, site_def["origin"])
                stages["browse"] = {
                    "status": "cf" if is_cf else "fail",
                    "count": 0,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "reason": probe_reason if is_cf else f"empty_browse ({probe_reason})",
                }
        except asyncio.TimeoutError:
            is_cf, probe_reason = await _probe_cloudflare(client, site_def["origin"])
            stages["browse"] = {
                "status": "cf" if is_cf else "fail",
                "count": 0,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "reason": probe_reason if is_cf else f"timeout_{int(timeout_per_stage)}s",
            }
        except Exception as e:
            is_cf, probe_reason = await _probe_cloudflare(client, site_def["origin"])
            stages["browse"] = {
                "status": "cf" if is_cf else "fail",
                "count": 0,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "reason": probe_reason if is_cf else f"{type(e).__name__}: {str(e)[:80]}",
            }

        # Stage 2: Chapters
        if stages["browse"]["status"] == "ok" and series_url:
            t0 = time.perf_counter()
            try:
                res = await asyncio.wait_for(
                    adapter.list_chapters(series_url, max_pages=1),
                    timeout=timeout_per_stage,
                )
                dt = int((time.perf_counter() - t0) * 1000)
                if isinstance(res, dict) and res.get("cloudflare_blocked"):
                    stages["chapters"] = {
                        "status": "cf",
                        "count": 0,
                        "latency_ms": dt,
                        "reason": "cloudflare_blocked",
                    }
                elif isinstance(res, dict) and res.get("chapters"):
                    chapters = res["chapters"]
                    chapter_url = str(chapters[0].get("url") or "")
                    stages["chapters"] = {
                        "status": "ok",
                        "count": len(chapters),
                        "latency_ms": dt,
                        "reason": "ok",
                        "sample_url": chapter_url,
                    }
                else:
                    is_cf, probe_reason = await _probe_cloudflare(client, series_url)
                    stages["chapters"] = {
                        "status": "cf" if is_cf else "fail",
                        "count": 0,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "reason": probe_reason if is_cf else f"no_chapters ({probe_reason})",
                    }
            except asyncio.TimeoutError:
                is_cf, probe_reason = await _probe_cloudflare(client, series_url)
                stages["chapters"] = {
                    "status": "cf" if is_cf else "fail",
                    "count": 0,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "reason": probe_reason if is_cf else f"timeout_{int(timeout_per_stage)}s",
                }
            except Exception as e:
                is_cf, probe_reason = await _probe_cloudflare(client, series_url)
                stages["chapters"] = {
                    "status": "cf" if is_cf else "fail",
                    "count": 0,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "reason": probe_reason if is_cf else f"{type(e).__name__}: {str(e)[:80]}",
                }
        else:
            stages["chapters"] = _skipped_stage("browse")

        # Stage 3: Extract
        if stages["chapters"]["status"] == "ok" and chapter_url:
            t0 = time.perf_counter()
            try:
                res = await asyncio.wait_for(
                    adapter.extract_images(chapter_url),
                    timeout=timeout_per_stage,
                )
                dt = int((time.perf_counter() - t0) * 1000)
                images = res.get("images") if isinstance(res, dict) else None
                if images and isinstance(images, list) and len(images) > 0:
                    img_url = str(images[0])
                    stages["extract"] = {
                        "status": "ok",
                        "count": len(images),
                        "latency_ms": dt,
                        "reason": "ok",
                        "sample_url": img_url,
                    }
                else:
                    is_cf, probe_reason = await _probe_cloudflare(client, chapter_url)
                    stages["extract"] = {
                        "status": "cf" if is_cf else "fail",
                        "count": 0,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "reason": probe_reason if is_cf else f"no_images ({probe_reason})",
                    }
            except asyncio.TimeoutError:
                is_cf, probe_reason = await _probe_cloudflare(client, chapter_url)
                stages["extract"] = {
                    "status": "cf" if is_cf else "fail",
                    "count": 0,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "reason": probe_reason if is_cf else f"timeout_{int(timeout_per_stage)}s",
                }
            except Exception as e:
                is_cf, probe_reason = await _probe_cloudflare(client, chapter_url)
                stages["extract"] = {
                    "status": "cf" if is_cf else "fail",
                    "count": 0,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "reason": probe_reason if is_cf else f"{type(e).__name__}: {str(e)[:80]}",
                }
        else:
            prev = "browse" if stages["browse"]["status"] != "ok" else "chapters"
            stages["extract"] = _skipped_stage(prev)

        # Stage 4: Download 1 image
        if stages["extract"]["status"] == "ok" and img_url:
            t0 = time.perf_counter()
            try:
                referer = infer_referer(img_url, chapter_url)
                fetched = await asyncio.wait_for(
                    fetch_image_bytes_smart(client, img_url, referer=referer, min_bytes=200),
                    timeout=timeout_per_stage,
                )
                dt = int((time.perf_counter() - t0) * 1000)
                if fetched:
                    img_bytes, _ct, _ext = fetched
                    stages["download"] = {
                        "status": "ok",
                        "count": 1,
                        "bytes": len(img_bytes),
                        "latency_ms": dt,
                        "reason": "ok",
                    }
                else:
                    is_cf, probe_reason = await _probe_cloudflare(client, img_url)
                    stages["download"] = {
                        "status": "cf" if is_cf else "fail",
                        "count": 0,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "reason": probe_reason if is_cf else f"image_download_failed ({probe_reason})",
                    }
            except asyncio.TimeoutError:
                stages["download"] = {
                    "status": "fail",
                    "count": 0,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "reason": f"timeout_{int(timeout_per_stage)}s",
                }
            except Exception as e:
                stages["download"] = {
                    "status": "fail",
                    "count": 0,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "reason": f"{type(e).__name__}: {str(e)[:80]}",
                }
        else:
            prev = (
                "browse"
                if stages["browse"]["status"] != "ok"
                else "chapters"
                if stages["chapters"]["status"] != "ok"
                else "extract"
            )
            stages["download"] = _skipped_stage(prev)

    total_latency_ms = int((time.perf_counter() - t_total_start) * 1000)
    stage_order = ("browse", "chapters", "extract", "download")
    failed_stage = next((name for name in stage_order if stages[name]["status"] != "ok"), None)
    if failed_stage is None:
        overall_status = "ok"
        reason = "ok"
    elif any(stages[name]["status"] == "cf" for name in stage_order):
        cf_stage = next(name for name in stage_order if stages[name]["status"] == "cf")
        overall_status = "cf"
        reason = f"{cf_stage}: {stages[cf_stage]['reason']}"
    else:
        overall_status = "fail"
        reason = f"{failed_stage}: {stages[failed_stage]['reason']}"

    return {
        "key": site_def["key"],
        "id": site_def["id"],
        "label": site_def["label"],
        "host": site_def["host"],
        "origin": site_def["origin"],
        "needs_browser_session": adapter.needs_browser_session,
        "status": overall_status,
        "count": stages["browse"]["count"] if stages["browse"]["status"] == "ok" else 0,
        "latency_ms": total_latency_ms,
        "reason": reason,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stages": stages,
    }


def load_sites_health() -> dict:
    """Load persisted site health report, merged with TARGET_SITES order."""
    saved_map: Dict[str, dict] = {}
    updated_at: Optional[str] = None
    if SITE_HEALTH_PATH.exists():
        try:
            raw = json.loads(SITE_HEALTH_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                updated_at = raw.get("updated_at")
                for entry in raw.get("sites") or []:
                    if isinstance(entry, dict) and entry.get("key"):
                        saved_map[entry["key"]] = entry
        except Exception:
            pass

    sites = [saved_map.get(sd["key"]) or _unknown_entry(sd) for sd in TARGET_SITES]
    return {
        "updated_at": updated_at,
        "summary": _compute_summary(sites),
        "sites": sites,
    }


def get_sites_health_report() -> dict:
    return {
        "ok": True,
        "running": _audit_running,
        **load_sites_health(),
    }


def _match_target_sites(site_keys: Optional[List[str]]) -> List[dict]:
    if not site_keys:
        return list(TARGET_SITES)
    wanted = {str(k).strip().lower() for k in site_keys if str(k).strip()}
    if not wanted:
        return list(TARGET_SITES)
    matched = []
    for sd in TARGET_SITES:
        candidates = {
            sd["key"].lower(),
            sd["id"].lower(),
            sd["host"].lower(),
            sd["label"].lower(),
        }
        if wanted & candidates:
            matched.append(sd)
    return matched


async def run_sites_health_audit(
    site_keys: Optional[List[str]] = None,
    concurrency: int = 3,
    timeout_per_stage: float = 25.0,
) -> dict:
    """Run health checks on selected (or all 10) target sites and persist to data/site_health.json."""
    global _audit_running
    targets = _match_target_sites(site_keys)
    async with _audit_lock:
        _audit_running = True
        try:
            existing = load_sites_health()
            merged_by_key = {entry["key"]: entry for entry in existing.get("sites") or []}
            sem = asyncio.Semaphore(max(1, concurrency))

            async def _run_one(sd: dict) -> dict:
                async with sem:
                    return await audit_single_site(sd, timeout_per_stage=timeout_per_stage)

            results = await asyncio.gather(*(_run_one(sd) for sd in targets), return_exceptions=True)
            for sd, res in zip(targets, results):
                if isinstance(res, dict):
                    merged_by_key[sd["key"]] = res
                else:
                    entry = _unknown_entry(sd)
                    entry["status"] = "fail"
                    entry["reason"] = f"audit_error: {type(res).__name__}: {str(res)[:80]}"
                    entry["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    merged_by_key[sd["key"]] = entry

            sites = [merged_by_key.get(sd["key"]) or _unknown_entry(sd) for sd in TARGET_SITES]
            payload = {
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "summary": _compute_summary(sites),
                "sites": sites,
            }
            atomic_write_json(SITE_HEALTH_PATH, payload)
            return {"ok": True, "running": False, **payload}
        finally:
            _audit_running = False
