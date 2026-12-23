"""Standalone Auto-Collector batch runner writing to an isolated output folder.

Mirrors frontend/src/hooks/useAutoCollector.tsx + routers/dataset.py exactly:
  1. sites.list_chapters_for_url(url)
  2. pick_smart_6_chapters(chapters)  (exact 1:1 port of pickSmart6Chapters)
  3. skip_existing archive check in OUTPUT_DIR
  4. sites.extract_chapter_for_url(chapter_url)  (handles daily_limit / app_exclusive / cloudflare)
  5. Download images with fetch_image_bytes_smart (sem=8, infer_referer)
  6. routers.dataset._auto_collect_ocr_and_compress (auto_stitch=True, webp_quality=80)
  7. No Drive offload; isolated in OUTPUT_DIR with _run.log and _summary.json.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import re
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.http_images import fetch_image_bytes_smart, infer_referer
from core.models import AutoCollectChapterRequest, ImportImageItem
from core.storage import safe_segment
from routers.dataset import (
    _auto_collect_ocr_and_compress,
    _inspect_existing_archive,
    resolve_auto_collector_series_slug,
)
from sites import extract_chapter_for_url, list_chapters_for_url
from sites.utils import CloudflareBlockedError


def parse_chapter_num(ch: object) -> float:
    s = str(ch or "").strip()
    try:
        return float(s)
    except ValueError:
        m = re.search(r"\d+(?:\.\d+)?", s)
        return float(m.group(0)) if m else 0.0


def pick_smart_6_chapters(raw_chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Exact 1:1 port of frontend/src/utils/autoCollector.ts pickSmart6Chapters."""
    valid = [
        c
        for c in raw_chapters
        if (
            parse_chapter_num(c.get("chapter")) > 0
            or not re.fullmatch(r"0(?:\.0+)?", str(c.get("chapter") or "").strip())
        )
    ]
    valid.sort(key=lambda c: parse_chapter_num(c.get("chapter")))

    if len(valid) <= 6:
        return valid

    picked: list[dict[str, Any]] = []
    used_idx: set[int] = set()

    def add_at(idx: int) -> bool:
        i = max(0, min(len(valid) - 1, idx))
        if i not in used_idx:
            used_idx.add(i)
            picked.append(valid[i])
            return True
        return False

    # 1. Always Chapter 1 (not 0)
    idx1 = next((i for i, c in enumerate(valid) if parse_chapter_num(c.get("chapter")) == 1.0), -1)
    add_at(idx1 if idx1 >= 0 else 0)

    # 2. Always Chapter 5
    idx5 = next((i for i, c in enumerate(valid) if parse_chapter_num(c.get("chapter")) == 5.0), -1)
    add_at(idx5 if idx5 >= 0 else min(4, len(valid) - 1))

    # 3. Pick 4 evenly spaced chapters across the series
    n = len(valid)
    targets = [
        round(n * 0.25),
        round(n * 0.5),
        round(n * 0.75),
        n - 1,
    ]
    for t in targets:
        while t in used_idx and t < n - 1:
            t += 1
        while t in used_idx and t > 0:
            t -= 1
        add_at(t)

    return picked[:6]


def extract_host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def parse_series_list(path: Path) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3:
            continue
        category, lang, url = parts[0], parts[1].lower(), parts[2]
        name = parts[3] if len(parts) >= 4 else ""
        if not re.match(r"^https?://", url, re.I):
            continue
        entries.append({"category": category, "lang": lang, "url": url, "name": name})
    return entries


def extract_image_urls(data: dict[str, Any]) -> list[str]:
    raw_list = (
        (data.get("images") if isinstance(data.get("images"), list) and data.get("images") else None)
        or (data.get("dom_images") if isinstance(data.get("dom_images"), list) and data.get("dom_images") else None)
        or (data.get("intercepted_images") if isinstance(data.get("intercepted_images"), list) else None)
        or []
    )
    seen: set[str] = set()
    urls: list[str] = []
    for item in raw_list:
        u = item if isinstance(item, str) else (item.get("url") if isinstance(item, dict) else "")
        u = str(u or "").strip()
        if u and u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


async def run_batch(
    list_file: Path,
    out_dir: Path,
    auto_stitch: bool = True,
    webp_quality: int = 80,
    lang_filter: str = "",
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "_run.log"
    summary_name = f"_summary_{lang_filter.strip().lower()}.json" if lang_filter else "_summary.json"
    summary_path = out_dir / summary_name

    def log(msg: str) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        print(line, flush=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    entries = parse_series_list(list_file)
    if lang_filter:
        lf = lang_filter.strip().lower()
        entries = [e for e in entries if e["lang"] == lf]
    log(f"Loaded {len(entries)} series from {list_file} (lang_filter={lang_filter or 'all'}) -> output={out_dir}")

    rate_limited_hosts: set[str] = set()
    summary: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "output_dir": str(out_dir),
        "total_series": len(entries),
        "chapters_ok": 0,
        "chapters_skipped": 0,
        "chapters_app_exclusive": 0,
        "chapters_daily_limit": 0,
        "chapters_empty": 0,
        "chapters_error": 0,
        "series": [],
    }

    def save_summary() -> None:
        summary["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    for s_idx, entry in enumerate(entries, 1):
        category = entry["category"]
        lang = entry["lang"]
        url = entry["url"]
        custom_name = entry["name"]
        series_slug = resolve_auto_collector_series_slug(custom_name, url, custom_name)
        s_rec: dict[str, Any] = {
            "index": s_idx,
            "name": custom_name,
            "slug": series_slug,
            "category": category,
            "lang": lang,
            "url": url,
            "status": "ok",
            "total_chapters_found": 0,
            "picked": [],
            "results": [],
        }

        log(f"=== [{s_idx}/{len(entries)}] {custom_name or series_slug} ({category} | {lang}) ===")
        try:
            ch_data = await list_chapters_for_url(url, max_pages=30, use_cache=True)
            raw_chapters = ch_data.get("chapters") or []
            s_rec["total_chapters_found"] = len(raw_chapters)
            if not raw_chapters:
                log(f"  WARN: 0 chapters found for {custom_name or series_slug}")
                s_rec["status"] = "no_chapters"
                summary["series"].append(s_rec)
                save_summary()
                continue
        except CloudflareBlockedError as cf_err:
            log(f"  BLOCKED (Cloudflare): {cf_err}")
            s_rec["status"] = "cloudflare_blocked"
            summary["series"].append(s_rec)
            save_summary()
            continue
        except Exception as exc:
            log(f"  ERROR listing chapters: {type(exc).__name__}: {exc}")
            s_rec["status"] = f"list_error: {exc}"
            summary["series"].append(s_rec)
            save_summary()
            continue

        picked = pick_smart_6_chapters(raw_chapters)
        s_rec["picked"] = [str(c.get("chapter") or "") for c in picked]
        log(f"  Smart-6 picked {s_rec['picked']} (of {len(raw_chapters)} total)")

        for c_idx, ch_item in enumerate(picked, 1):
            ch_label = str(ch_item.get("chapter") or "").strip()
            ch_tag = f"ch{int(ch_label):02d}" if ch_label.isdigit() else safe_segment(ch_label, "ch01")
            zip_out = out_dir / series_slug / f"{ch_tag}.zip"

            existing = _inspect_existing_archive(zip_out, series_slug, fallback_category=category)
            if existing is not None:
                log(f"  Ch.{ch_label} ({c_idx}/{len(picked)}) SKIP (exists: {zip_out.name})")
                summary["chapters_skipped"] += 1
                s_rec["results"].append({"chapter": ch_label, "status": "skipped", "filename": zip_out.name})
                continue

            ch_url = str(ch_item.get("url") or "").strip()
            host = extract_host(ch_url or url)
            if host and host in rate_limited_hosts:
                log(f"  Ch.{ch_label} ({c_idx}/{len(picked)}) SKIP ({host} daily_limit reached)")
                summary["chapters_daily_limit"] += 1
                s_rec["results"].append({"chapter": ch_label, "status": "daily_limit_skipped"})
                continue

            log(f"  Ch.{ch_label} ({c_idx}/{len(picked)}) Extracting {ch_url} ...")
            try:
                ext_data = await extract_chapter_for_url(ch_url)
            except CloudflareBlockedError as cf_err:
                log(f"  Ch.{ch_label} BLOCKED (Cloudflare): {cf_err}")
                summary["chapters_error"] += 1
                s_rec["results"].append({"chapter": ch_label, "status": "cloudflare_blocked"})
                continue
            except Exception as exc:
                log(f"  Ch.{ch_label} ERROR extracting: {type(exc).__name__}: {exc}")
                summary["chapters_error"] += 1
                s_rec["results"].append({"chapter": ch_label, "status": f"extract_error: {exc}"})
                continue

            if ext_data.get("cloudflare_blocked"):
                log(f"  Ch.{ch_label} BLOCKED (Cloudflare flag)")
                summary["chapters_error"] += 1
                s_rec["results"].append({"chapter": ch_label, "status": "cloudflare_blocked"})
                continue

            img_urls = extract_image_urls(ext_data)
            if not img_urls:
                reason = str(ext_data.get("reason") or "")
                if ext_data.get("app_exclusive") or reason == "app_exclusive":
                    log(f"  Ch.{ch_label} APP-exclusive (skipped)")
                    summary["chapters_app_exclusive"] += 1
                    s_rec["results"].append({"chapter": ch_label, "status": "app_exclusive"})
                elif ext_data.get("daily_limit") or reason == "daily_limit":
                    if host:
                        rate_limited_hosts.add(host)
                    log(f"  Ch.{ch_label} daily_limit reached for {host} (halting host)")
                    summary["chapters_daily_limit"] += 1
                    s_rec["results"].append({"chapter": ch_label, "status": "daily_limit"})
                else:
                    log(f"  Ch.{ch_label} WARN: 0 images found (reason={reason!r})")
                    summary["chapters_empty"] += 1
                    s_rec["results"].append({"chapter": ch_label, "status": "empty", "reason": reason})
                continue

            work_dir = out_dir / series_slug / f"_work_{ch_tag}_{uuid.uuid4().hex[:6]}"
            work_dir.mkdir(parents=True, exist_ok=True)
            eff_ref = infer_referer(img_urls[0], ch_url)
            sem = asyncio.Semaphore(8)

            async def _fetch(client: httpx.AsyncClient, idx: int, img_url: str) -> bool:
                ref = eff_ref or infer_referer(img_url, ch_url)
                async with sem:
                    fetched = await fetch_image_bytes_smart(client, img_url, referer=ref, min_bytes=200)
                    if fetched:
                        img_bytes, _ct, ext = fetched
                        await asyncio.to_thread((work_dir / f"{idx:03d}{ext}").write_bytes, img_bytes)
                        return True
                return False

            try:
                async with httpx.AsyncClient(follow_redirects=True, timeout=25.0) as client:
                    outcomes = await asyncio.gather(*(_fetch(client, i, u) for i, u in enumerate(img_urls, 1)))
                saved_count = sum(1 for ok in outcomes if ok)
                if saved_count == 0:
                    shutil.rmtree(work_dir, ignore_errors=True)
                    log(f"  Ch.{ch_label} ERROR: downloaded 0/{len(img_urls)} images")
                    summary["chapters_error"] += 1
                    s_rec["results"].append({"chapter": ch_label, "status": "download_failed"})
                    continue

                log(f"  Ch.{ch_label}: {saved_count}/{len(img_urls)} imgs -> OCR ({lang.upper()}) + WebP ZIP...")
                req = AutoCollectChapterRequest(
                    title=str(ext_data.get("title") or ch_url),
                    url=ch_url,
                    series=custom_name or series_slug,
                    chapter=ch_label,
                    lang=lang,
                    category=category,
                    auto_stitch=auto_stitch,
                    webp_quality=webp_quality,
                    skip_existing=True,
                    offload_to_drive=False,
                    images=[ImportImageItem(url=u) for u in img_urls],
                )
                res = await asyncio.to_thread(
                    _auto_collect_ocr_and_compress,
                    work_dir,
                    zip_out,
                    req,
                    series_slug,
                    ch_tag,
                )
                mb = res["zip_bytes"] / (1024 * 1024)
                log(
                    f"  Ch.{ch_label} OK: {res['total_pages']} pages, {res['total_bubbles']} bubbles -> "
                    f"{series_slug}/{res['filename']} ({mb:.2f} MB)"
                )
                summary["chapters_ok"] += 1
                s_rec["results"].append({
                    "chapter": ch_label,
                    "status": "ok",
                    "filename": res["filename"],
                    "pages": res["total_pages"],
                    "bubbles": res["total_bubbles"],
                    "mb": round(mb, 2),
                })
            except Exception as exc:
                shutil.rmtree(work_dir, ignore_errors=True)
                log(f"  Ch.{ch_label} ERROR processing: {type(exc).__name__}: {exc}")
                summary["chapters_error"] += 1
                s_rec["results"].append({"chapter": ch_label, "status": f"process_error: {exc}"})
            finally:
                gc.collect()

        summary["series"].append(s_rec)
        save_summary()

    summary["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_summary()
    log(
        f"DONE! ok={summary['chapters_ok']} skipped={summary['chapters_skipped']} "
        f"app_exclusive={summary['chapters_app_exclusive']} daily_limit={summary['chapters_daily_limit']} "
        f"empty={summary['chapters_empty']} error={summary['chapters_error']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--list",
        type=Path,
        default=ROOT / "data" / "auto_dataset_batch_20261222" / "_series_list.txt",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / "data" / "auto_dataset_batch_20261222",
    )
    parser.add_argument("--no-stitch", action="store_true")
    parser.add_argument("--webp-quality", type=int, default=80)
    parser.add_argument("--lang", type=str, default="", help="Optional language filter: en | kr | zh")
    args = parser.parse_args()
    asyncio.run(
        run_batch(
            args.list,
            args.out,
            auto_stitch=not args.no_stitch,
            webp_quality=args.webp_quality,
            lang_filter=args.lang,
        )
    )


if __name__ == "__main__":
    main()
