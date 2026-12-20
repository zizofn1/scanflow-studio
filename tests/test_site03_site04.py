"""Unit & integration tests for SITE-03 (CF fast-fail, Playwright timeout/cleanup, source_status) and SITE-04 (6h chapter cache)."""

import asyncio
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from core import ext_cache
from sites import CloudflareBlockedError, detect_cloudflare, list_chapters_for_url
from sites import comix, utils, wp_generic


class TestDetectCloudflare(unittest.TestCase):
    def test_403_with_cf_chl(self):
        self.assertTrue(
            detect_cloudflare(
                status_code=403,
                body="<html><script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page'></script><div id='cf-chl-widget'></div></html>",
            )
        )

    def test_503_with_turnstile(self):
        self.assertTrue(
            detect_cloudflare(
                status_code=503,
                body="<html><div class='cf-turnstile'></div></html>",
            )
        )

    def test_403_with_cloudflare_header(self):
        self.assertTrue(
            detect_cloudflare(
                status_code=403,
                headers={"Server": "cloudflare", "CF-RAY": "abc123"},
                body="Forbidden",
            )
        )

    def test_200_with_just_a_moment_challenge(self):
        self.assertTrue(
            detect_cloudflare(
                status_code=200,
                title="Just a moment...",
                body="<html><head><title>Just a moment...</title></head><body>cloudflare</body></html>",
            )
        )

    def test_200_normal_html_with_cloudflare_server_header_is_false(self):
        self.assertFalse(
            detect_cloudflare(
                status_code=200,
                headers={"Server": "cloudflare", "CF-RAY": "abc123"},
                title="My Manga Series",
                body="<html><body><a href='/chapter-1'>Chapter 1</a></body></html>",
            )
        )

    def test_200_turnstile_modal_not_false_positive(self):
        self.assertFalse(
            detect_cloudflare(
                status_code=200,
                title="Chapter 1 - My Manga",
                body="<html><body><div class='cf-turnstile'></div><script src='https://challenges.cloudflare.com/turnstile/v0/api.js'></script></body></html>",
            )
        )

    def test_plain_404_and_403_without_cf_are_false(self):
        self.assertFalse(detect_cloudflare(status_code=404, body="Not found"))
        self.assertFalse(detect_cloudflare(status_code=403, body="Access denied by app"))


class TestCloudflareFastFailAndPlaywrightCleanup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scanflow_site03_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_wp_generic_list_chapters_cf_fast_fail(self):
        cf_resp = httpx.Response(
            403,
            headers={"server": "cloudflare", "cf-ray": "12345"},
            text="<html><title>Just a moment...</title></html>",
            request=httpx.Request("GET", "https://blocked-example.com/manga/test"),
        )
        t0 = time.perf_counter()
        with patch.object(httpx.AsyncClient, "get", new=AsyncMock(return_value=cf_resp)):
            res = await wp_generic.list_chapters_httpx("https://blocked-example.com/manga/test")
        elapsed = time.perf_counter() - t0
        self.assertIsNotNone(res)
        self.assertTrue(res["cloudflare_blocked"])
        self.assertEqual(res["chapters"], [])
        self.assertLess(elapsed, 6.0)

    async def test_comix_list_chapters_cf_fast_fail_skips_playwright(self):
        cf_resp = httpx.Response(
            503,
            headers={"server": "cloudflare"},
            text="<html><div class='cf-turnstile'></div></html>",
            request=httpx.Request("GET", "https://comix.li/title/123-demo"),
        )
        t0 = time.perf_counter()
        with (
            patch.object(comix, "_httpx_cf_precheck", new=AsyncMock(return_value=cf_resp)),
            patch.object(comix, "get_browser", new=AsyncMock(side_effect=AssertionError("Playwright must not run on CF block"))),
        ):
            res = await comix.list_chapters("https://comix.li/title/123-demo")
        elapsed = time.perf_counter() - t0
        self.assertTrue(res["cloudflare_blocked"])
        self.assertEqual(res["chapters"], [])
        self.assertLess(elapsed, 6.0)

    async def test_playwright_list_chapters_cf_fast_fail_and_cleanup(self):
        mock_resp = MagicMock()
        mock_resp.status = 403
        mock_resp.headers = {"server": "cloudflare"}

        mock_page = MagicMock()
        mock_page.url = "https://cf-site.example/series/1"
        mock_page.on = MagicMock()
        mock_page.goto = AsyncMock(return_value=mock_resp)
        mock_page.title = AsyncMock(return_value="Just a moment...")
        mock_page.content = AsyncMock(return_value="<html><div id='cf-chl-widget'></div></html>")
        mock_page.wait_for_timeout = AsyncMock(side_effect=AssertionError("Should fast-fail before waiting"))
        mock_page.close = AsyncMock()

        mock_ctx = MagicMock()
        mock_ctx.new_page = AsyncMock(return_value=mock_page)
        mock_ctx.close = AsyncMock()

        mock_browser = MagicMock()
        mock_browser.new_context = AsyncMock(return_value=mock_ctx)

        t0 = time.perf_counter()
        with patch.object(utils, "get_browser", new=AsyncMock(return_value=mock_browser)):
            res = await utils.playwright_list_chapters("https://cf-site.example/series/1", overall_timeout=10.0)
        elapsed = time.perf_counter() - t0
        self.assertTrue(res["cloudflare_blocked"])
        self.assertEqual(res["chapters"], [])
        self.assertLess(elapsed, 6.0)
        mock_page.close.assert_awaited()
        mock_ctx.close.assert_awaited()

    async def test_playwright_list_chapters_timeout_closes_resources(self):
        async def slow_goto(*args, **kwargs):
            await asyncio.sleep(5.0)

        mock_page = MagicMock()
        mock_page.url = "https://slow-site.example/series/1"
        mock_page.on = MagicMock()
        mock_page.goto = AsyncMock(side_effect=slow_goto)
        mock_page.title = AsyncMock(return_value="")
        mock_page.content = AsyncMock(return_value="")
        mock_page.close = AsyncMock()

        mock_ctx = MagicMock()
        mock_ctx.new_page = AsyncMock(return_value=mock_page)
        mock_ctx.close = AsyncMock()

        mock_browser = MagicMock()
        mock_browser.new_context = AsyncMock(return_value=mock_ctx)

        with patch.object(utils, "get_browser", new=AsyncMock(return_value=mock_browser)):
            res = await utils.playwright_list_chapters("https://slow-site.example/series/1", overall_timeout=0.15)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status_code"], 504)
        self.assertEqual(res["chapters"], [])
        mock_page.close.assert_awaited()
        mock_ctx.close.assert_awaited()

    async def test_playwright_extract_images_error_closes_resources(self):
        mock_page = MagicMock()
        mock_page.on = MagicMock()
        mock_page.goto = AsyncMock(side_effect=RuntimeError("boom"))
        mock_page.close = AsyncMock()

        mock_ctx = MagicMock()
        mock_ctx.new_page = AsyncMock(return_value=mock_page)
        mock_ctx.close = AsyncMock()

        mock_browser = MagicMock()
        mock_browser.new_context = AsyncMock(return_value=mock_ctx)

        with patch.object(utils, "get_browser", new=AsyncMock(return_value=mock_browser)):
            res = await utils.playwright_extract_images("https://err-site.example/ch/1", overall_timeout=5.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status_code"], 500)
        self.assertEqual(res["images"], [])
        mock_page.close.assert_awaited()
        mock_ctx.close.assert_awaited()

    async def test_list_chapters_for_url_uses_cf_fast_fail_without_playwright(self):
        cf_result = {
            "ok": False,
            "title": "",
            "series_url": "https://cf-only.example/manga/demo",
            "chapters": [],
            "total": 0,
            "cloudflare_blocked": True,
        }
        mock_adapter = MagicMock()
        mock_adapter.list_chapters = AsyncMock(return_value=cf_result)
        with (
            patch("sites.get_cached_chapters", return_value=None),
            patch("sites.get_adapter_for_url", return_value=mock_adapter),
            patch("sites.playwright_list_chapters", new=AsyncMock(side_effect=AssertionError("No Playwright fallback on CF"))),
        ):
            res = await list_chapters_for_url("https://cf-only.example/manga/demo", use_cache=True)
        self.assertTrue(res["cloudflare_blocked"])


class TestExtCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scanflow_ext_cache_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_url_normalization_ignores_page_and_trailing_slash(self):
        u1 = "https://comix.li/title/123-demo/?page=2"
        u2 = "https://comix.li/title/123-demo"
        self.assertEqual(ext_cache.normalize_series_url(u1), ext_cache.normalize_series_url(u2))
        self.assertEqual(ext_cache.cache_key_for_url(u1), ext_cache.cache_key_for_url(u2))

    def test_cache_hit_and_ttl_expiry(self):
        url = "https://comix.li/title/456-test"
        chapters = [{"chapter": "1", "title": "Ch.1", "url": f"{url}/1-chapter-1"}]
        t0 = 1_700_000_000.0
        ext_cache.set_cached_chapters(url, chapters, title="Test Series", source="extension", cache_dir=self.tmp, now=t0)

        cache_path = ext_cache.get_cache_path(url, cache_dir=self.tmp)
        self.assertTrue(cache_path.exists())

        hit = ext_cache.get_cached_chapters(url, cache_dir=self.tmp, now=t0 + 3600)
        self.assertIsNotNone(hit)
        self.assertTrue(hit["cached"])
        self.assertEqual(hit["total"], 1)
        self.assertEqual(hit["cache_source"], "extension")
        self.assertFalse(hit["cloudflare_blocked"])

        miss = ext_cache.get_cached_chapters(url, cache_dir=self.tmp, now=t0 + 6 * 3600 + 1)
        self.assertIsNone(miss)
        self.assertFalse(cache_path.exists())

    def test_empty_chapters_are_not_cached(self):
        res = ext_cache.set_cached_chapters("https://comix.li/title/empty", [], cache_dir=self.tmp)
        self.assertIsNone(res)


class TestCatalogRouterEndpoints(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scanflow_api_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_search_returns_source_status_per_site(self):
        import scraper_bridge

        ok_adapter = MagicMock(id="site_ok", label="Site OK")
        ok_adapter.search = AsyncMock(return_value=[{"title": "Hero", "url": "https://ok.example/hero", "cover": "", "source": "site_ok"}])

        cf_adapter = MagicMock(id="site_cf", label="Site CF")
        cf_adapter.search = AsyncMock(side_effect=CloudflareBlockedError(url="https://cf.example", status_code=403, reason="cloudflare_http_403"))

        fail_adapter = MagicMock(id="site_fail", label="Site Fail")
        fail_adapter.search = AsyncMock(side_effect=RuntimeError("HTTP 500"))

        with (
            patch("routers.catalog.get_adapters_for_search", return_value=[ok_adapter, cf_adapter, fail_adapter]),
            patch("routers.catalog.enrich_latest_items", new=AsyncMock()),
        ):
            client = TestClient(scraper_bridge.app)
            resp = client.get("/api/manga/search", params={"q": "hero", "source": "all"})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["count"], 1)
        st = data["source_status"]
        self.assertEqual(st["site_ok"]["status"], "ok")
        self.assertEqual(st["site_ok"]["count"], 1)
        self.assertEqual(st["site_cf"]["status"], "cf")
        self.assertTrue(st["site_cf"]["cloudflare_blocked"])
        self.assertEqual(st["site_fail"]["status"], "fail")

    def test_chapter_cache_endpoint_and_refresh_bypass(self):
        import scraper_bridge

        url = "https://comix.li/title/999-cached"
        chapters = [{"chapter": "1", "title": "Ch.1", "url": f"{url}/1-chapter-1"}]
        fresh_result = {
            "ok": True,
            "title": "Fresh Title",
            "series_url": url,
            "chapters": [{"chapter": "2", "title": "Ch.2", "url": f"{url}/2-chapter-2"}],
            "total": 1,
            "cloudflare_blocked": False,
        }

        def _get_cached(u, **kw):
            return ext_cache.get_cached_chapters(u, cache_dir=self.tmp, **kw)

        def _set_cached(u, chapters, **kw):
            return ext_cache.set_cached_chapters(u, chapters, cache_dir=self.tmp, **kw)

        mock_adapter = MagicMock()
        mock_adapter.list_chapters = AsyncMock(return_value=fresh_result)

        with (
            patch("routers.catalog.get_cached_chapters", side_effect=_get_cached),
            patch("routers.catalog.set_cached_chapters", side_effect=_set_cached),
            patch("sites.get_cached_chapters", side_effect=_get_cached),
            patch("sites.set_cached_chapters", side_effect=_set_cached),
            patch("sites.get_adapter_for_url", return_value=mock_adapter),
        ):
            client = TestClient(scraper_bridge.app)
            post_r = client.post(
                "/api/manga/chapters/cache",
                json={"url": url, "title": "Cached Title", "chapters": chapters, "source": "extension"},
            )
            self.assertEqual(post_r.status_code, 200)
            self.assertTrue(post_r.json()["cached"])

            get_hit = client.get("/api/manga/chapters", params={"url": url})
            self.assertEqual(get_hit.status_code, 200)
            hit_data = get_hit.json()
            self.assertTrue(hit_data["cached"])
            self.assertEqual(hit_data["title"], "Cached Title")
            mock_adapter.list_chapters.assert_not_awaited()

            get_refresh = client.get("/api/manga/chapters", params={"url": url, "refresh": "true"})
            self.assertEqual(get_refresh.status_code, 200)
            refresh_data = get_refresh.json()
            self.assertEqual(refresh_data["title"], "Fresh Title")
            mock_adapter.list_chapters.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
