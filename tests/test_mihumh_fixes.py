"""Focused unit tests for mihumh.com QR filtering, APP-exclusive/daily-limit detection, isAllowRead filtering, and health checks."""

import json

import httpx
import pytest

from core.config import AD_RE
from sites import health, mihumh

QR_URL = "https://api.qrserver.com/v1/create-qr-code/?data=https://apk.mihumh.top/mihu.apk"
APK_URL = "https://apk.mihumh.top/qr.png"
PANEL_1 = "https://img.mihumh.top/comic/42/ch1/01.jpg"
PANEL_2 = "https://img.mihumh.top/comic/42/ch1/02.webp"


def test_qr_and_apk_urls_rejected_by_ad_re_and_mihumh_filter():
    assert AD_RE.search(QR_URL)
    assert AD_RE.search(APK_URL)
    assert mihumh.is_cover_image(QR_URL) is True
    assert mihumh.is_cover_image(APK_URL) is True
    assert mihumh.is_cover_image(PANEL_1) is False
    assert mihumh.filter_chapter_images([QR_URL, APK_URL, PANEL_1, PANEL_2]) == [PANEL_1, PANEL_2]


@pytest.mark.asyncio
async def test_mihumh_extract_images_rejects_qr_only(monkeypatch):
    async def _fake_pw(url: str):
        return {
            "ok": True,
            "title": "Locked Ch",
            "url": url,
            "html": "<html><body><img src='" + QR_URL + "'/></body></html>",
            "images": [QR_URL, APK_URL],
            "dom_images": [QR_URL],
            "intercepted_images": [APK_URL],
            "cloudflare_blocked": False,
        }

    monkeypatch.setattr(mihumh, "playwright_extract_images", _fake_pw)
    res = await mihumh.extract_images("https://mihumh.com/comic/42/chapter/999")
    assert res["ok"] is False
    assert res["images"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marker_html",
    [
        "<div>APP 专享</div>",
        "<p>该章节为 APP 专享</p>",
        "<p>该章节请前往 APP 查看</p>",
        '<h2 class="app-exclusive-title">Locked</h2>',
    ],
)
async def test_mihumh_extract_images_detects_app_exclusive(monkeypatch, marker_html):
    async def _fake_pw(url: str):
        return {
            "ok": True,
            "title": "Locked Ch",
            "url": url,
            "html": f"<html><body>{marker_html}<img src='{QR_URL}'/></body></html>",
            "images": [QR_URL, PANEL_1],
            "dom_images": [PANEL_1],
            "intercepted_images": [],
            "cloudflare_blocked": False,
        }

    monkeypatch.setattr(mihumh, "playwright_extract_images", _fake_pw)
    res = await mihumh.extract_images("https://mihumh.com/comic/42/chapter/3870")
    assert res["ok"] is False
    assert res["images"] == []
    assert res["cloudflare_blocked"] is False
    assert res["app_exclusive"] is True
    assert res["reason"] == "app_exclusive"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marker_html",
    [
        '<script>window.__cfg = {"chapterDailyLimit": true};</script>',
        '<div class="block-box">今日阅读次数已达上限，请明天再来</div>',
        '<div class="state-box">Daily limit reached</div>',
    ],
)
async def test_mihumh_extract_images_detects_daily_limit(monkeypatch, marker_html):
    async def _fake_pw(url: str):
        return {
            "ok": True,
            "title": "Limit Ch",
            "url": url,
            "html": f"<html><body>{marker_html}</body></html>",
            "images": [QR_URL],
            "dom_images": [],
            "intercepted_images": [],
            "cloudflare_blocked": False,
        }

    monkeypatch.setattr(mihumh, "playwright_extract_images", _fake_pw)
    res = await mihumh.extract_images("https://mihumh.com/comic/42/chapter/100")
    assert res["ok"] is False
    assert res["images"] == []
    assert res["cloudflare_blocked"] is False
    assert res["daily_limit"] is True
    assert res["reason"] == "daily_limit"


def test_mihumh_list_chapters_filters_is_allow_read_zero_and_notice_titles():
    nuxt_payload = [
        {"episodeId": 5, "name": 6, "isAllowRead": 7},    # allowed (1)
        {"episodeId": 8, "name": 9, "isAllowRead": 10},   # locked (0)
        {"episodeId": 11, "name": 12, "isAllowRead": 13}, # locked ("0")
        {"episodeId": 14, "name": 15, "isAllowRead": 16}, # locked (False)
        {"episodeId": 17, "name": 18, "isAllowRead": 7},  # notice with year
        "101",
        "第101话 正常章节",
        1,
        "3868",
        "第3868话 APP专享",
        0,
        "3869",
        "第3869话 字符串锁定",
        "0",
        "3870",
        "第3870话 布尔锁定",
        False,
        "102",
        "2024年春节停更通知",
    ]
    html = (
        f'<script id="__NUXT_DATA__">{json.dumps(nuxt_payload, ensure_ascii=False)}</script>'
        '<a href="/comic/42/chapter/3868">第3868话 APP专享</a>'
    )
    chapters = mihumh.parse_chapters_from_html(html, "https://mihumh.com/comic/42")
    assert [c["url"].split("/")[-1] for c in chapters] == ["101", "102"]
    assert chapters[0]["chapter"] == "101"
    assert chapters[1]["chapter"] == ""


def test_mihumh_all_locked_nuxt_does_not_fallback_to_anchor():
    nuxt_payload = [
        {"episodeId": 1, "name": 2, "isAllowRead": 3},
        "3868",
        "第3868话 APP专享",
        0,
    ]
    html = (
        f'<script id="__NUXT_DATA__">{json.dumps(nuxt_payload, ensure_ascii=False)}</script>'
        '<a href="/comic/42/chapter/3868">第3868话 APP专享</a>'
    )
    assert mihumh.parse_chapters_from_html(html, "https://mihumh.com/comic/42") == []


@pytest.mark.asyncio
async def test_health_stage3_rejects_single_qr_image(monkeypatch):
    class _FakeAdapter:
        needs_browser_session = False

        async def browse(self, client, genre, sort, page):
            return [{"url": "https://mihumh.com/comic/42"}]

        async def list_chapters(self, url, max_pages=1):
            return {"ok": True, "chapters": [{"url": "https://mihumh.com/comic/42/chapter/3870"}]}

        async def extract_images(self, url):
            return {"ok": True, "images": [QR_URL], "cloudflare_blocked": False}

    async def _no_cf(client, url, referer=""):
        return False, "http_200"

    monkeypatch.setattr(health, "_resolve_adapter", lambda sd: _FakeAdapter())
    monkeypatch.setattr(health, "_probe_cloudflare", _no_cf)

    site_def = {"key": "mihumh", "id": "custom:mihumh.com", "label": "mihumh.com", "host": "mihumh.com", "origin": "https://mihumh.com"}
    report = await health.audit_single_site(site_def, timeout_per_stage=5.0)
    assert report["stages"]["extract"]["status"] == "fail"
    assert report["stages"]["extract"]["count"] == 0
    assert report["stages"]["download"]["status"] == "skipped"


@pytest.mark.asyncio
async def test_health_stage3_prefers_readable_chapter_over_locked_latest(monkeypatch):
    calls = []

    class _FakeAdapter:
        needs_browser_session = False

        async def browse(self, client, genre, sort, page):
            return [{"url": "https://mihumh.com/comic/42"}]

        async def list_chapters(self, url, max_pages=1):
            return {
                "ok": True,
                "chapters": [
                    {"url": "https://mihumh.com/comic/42/chapter/3870"},
                    {"url": "https://mihumh.com/comic/42/chapter/101"},
                ],
            }

        async def extract_images(self, url):
            calls.append(url)
            if url.endswith("/3870"):
                return {
                    "ok": False,
                    "images": [],
                    "cloudflare_blocked": False,
                    "app_exclusive": True,
                    "reason": "app_exclusive",
                }
            return {
                "ok": True,
                "images": [QR_URL, PANEL_1, PANEL_2],
                "cloudflare_blocked": False,
            }

    async def _fake_fetch(client, url, referer="", min_bytes=200):
        return b"x" * 512, "image/jpeg", ".jpg"

    monkeypatch.setattr(health, "_resolve_adapter", lambda sd: _FakeAdapter())
    monkeypatch.setattr(health, "fetch_image_bytes_smart", _fake_fetch)

    site_def = {"key": "mihumh", "id": "custom:mihumh.com", "label": "mihumh.com", "host": "mihumh.com", "origin": "https://mihumh.com"}
    report = await health.audit_single_site(site_def, timeout_per_stage=5.0)
    assert calls == [
        "https://mihumh.com/comic/42/chapter/3870",
        "https://mihumh.com/comic/42/chapter/101",
    ]
    assert report["status"] == "ok"
    assert report["stages"]["extract"]["status"] == "ok"
    assert report["stages"]["extract"]["count"] == 2
    assert report["stages"]["extract"]["sample_url"] == PANEL_1
    assert report["stages"]["download"]["status"] == "ok"
