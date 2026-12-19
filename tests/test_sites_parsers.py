"""Offline HTML/JSON parser tests for site adapters using httpx.MockTransport."""

import json

import httpx
import pytest

import sites
from sites import mangadex, mihumh, naver, utils, webtoons, wp_generic

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _make_patched_client(handler):
    transport = httpx.MockTransport(handler)

    def _factory(*args, **kwargs):
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    return _factory


async def _identity_translate(client, text, target="ar"):
    return text


def test_extract_chapters_from_html_generic():
    html = """
    <html>
      <head><title>Crimson Blade</title></head>
      <body>
        <a href="/manga/crimson-blade/chapter-1/">Chapter 1</a>
        <a href="/manga/crimson-blade/chapter-2/">Chapter 2</a>
        <a href="/manga/crimson-blade/chapter-2/">Chapter 2 Duplicate</a>
        <a href="https://external.example/manga/crimson-blade/chapter-99/">External</a>
      </body>
    </html>
    """
    parsed = utils.extract_chapters_from_html(html, "https://scan.test/manga/crimson-blade/")
    assert parsed["title"] == "Crimson Blade"
    urls = [c["url"] for c in parsed["chapters"]]
    assert "https://scan.test/manga/crimson-blade/chapter-1/" in urls
    assert "https://scan.test/manga/crimson-blade/chapter-2/" in urls
    assert len(urls) == 2
    assert all("external.example" not in u for u in urls)


@pytest.mark.asyncio
async def test_wp_generic_chapters_and_images(monkeypatch):
    monkeypatch.setattr(wp_generic, "google_translate_text", _identity_translate)

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u.endswith("/manga/demo/"):
            return httpx.Response(
                200,
                text="""
                <html><head><title>Demo Manga</title></head>
                <body>
                  <div class="summary__content">A demo synopsis</div>
                  <a href="/manga/demo/chapter-1/">Chapter 1</a>
                  <a href="/manga/demo/chapter-2/">Chapter 2</a>
                </body></html>
                """,
            )
        if u.endswith("/manga/demo/chapter-1/"):
            return httpx.Response(
                200,
                text="""
                <html><head><title>Ch 1</title></head><body>
                <script>
                  ts_reader.run({"sources":[{"images":["https://cdn.scan.test/01.jpg","https://cdn.scan.test/02.webp"]}]});
                </script>
                </body></html>
                """,
            )
        if u.endswith("/manga/demo/chapter-2/"):
            return httpx.Response(
                200,
                text="""
                <html><head><title>Ch 2</title></head><body>
                  <img data-src="https://cdn.scan.test/p1.jpg" />
                  <img src="https://cdn.scan.test/p2.png" />
                  <img src="https://cdn.scan.test/logo.png" />
                  <img src="https://cdn.scan.test/anim.gif" />
                </body></html>
                """,
            )
        if "/?s=crimson" in u:
            return httpx.Response(
                200,
                text="""
                <html><body>
                  <a href="https://scan.test/manga/crimson-blade/" title="Crimson Blade">
                    <img data-src="https://cdn.scan.test/cover.jpg" />
                  </a>
                  <a href="https://scan.test/manga/crimson-blade/chapter-1/">Chapter 1</a>
                </body></html>
                """,
            )
        return httpx.Response(404)

    monkeypatch.setattr(wp_generic.httpx, "AsyncClient", _make_patched_client(handler))

    ch = await wp_generic.list_chapters_httpx("https://scan.test/manga/demo/")
    assert ch is not None and ch["ok"] is True
    assert ch["total"] == 2

    imgs_ts = await wp_generic.extract_images_httpx("https://scan.test/manga/demo/chapter-1/")
    assert imgs_ts is not None
    assert imgs_ts["images"] == ["https://cdn.scan.test/01.jpg", "https://cdn.scan.test/02.webp"]

    imgs_dom = await wp_generic.extract_images_httpx("https://scan.test/manga/demo/chapter-2/")
    assert imgs_dom is not None
    assert imgs_dom["images"] == ["https://cdn.scan.test/p1.jpg", "https://cdn.scan.test/p2.png"]

    async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler)) as client:
        sr = await wp_generic.search_custom_html(
            client, {"id": "custom:scan.test", "host": "scan.test", "origin": "https://scan.test"}, "crimson"
        )
    assert len(sr) == 1
    assert sr[0]["title"] == "Crimson Blade"
    assert sr[0]["url"] == "https://scan.test/manga/crimson-blade/"


@pytest.mark.asyncio
async def test_webtoons_chapters_and_images(monkeypatch):
    monkeypatch.setattr(webtoons, "google_translate_text", _identity_translate)

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "/list?" in u:
            return httpx.Response(
                200,
                text="""
                <html><body>
                  <h1 class="subj">Demo Webtoon</h1>
                  <p class="summary">Hero rises</p>
                  <a href="/en/action/demo/ep-1/viewer?title_no=1234&episode_no=1">Ep 1</a>
                  <a href="/en/action/demo/ep-4/viewer?title_no=1234&episode_no=4">Ep 4</a>
                </body></html>
                """,
            )
        if "/viewer?" in u:
            return httpx.Response(
                200,
                text="""
                <html><head><title>Ep 1</title></head><body>
                  <img src="https://webtoon-phinf.pstatic.net/2025/1.jpg?type=q90" />
                  <img src="https://webtoon-phinf.pstatic.net/2025/2.jpg?type=q90" />
                  <img src="https://webtoon-phinf.pstatic.net/2025/loading.gif" />
                </body></html>
                """,
            )
        return httpx.Response(404)

    monkeypatch.setattr(webtoons.httpx, "AsyncClient", _make_patched_client(handler))

    ch = await webtoons.list_chapters("https://www.webtoons.com/en/action/demo/list?title_no=1234")
    assert ch is not None and ch["ok"] is True
    assert ch["title"] == "Demo Webtoon"
    assert ch["total"] == 4
    assert [c["chapter"] for c in ch["chapters"]] == ["4", "3", "2", "1"]

    imgs = await webtoons.extract_images(
        "https://www.webtoons.com/en/action/demo/ep-1/viewer?title_no=1234&episode_no=1"
    )
    assert imgs["images"] == [
        "https://webtoon-phinf.pstatic.net/2025/1.jpg?type=q90",
        "https://webtoon-phinf.pstatic.net/2025/2.jpg?type=q90",
    ]


@pytest.mark.asyncio
async def test_naver_chapters_and_images(monkeypatch):
    monkeypatch.setattr(naver, "google_translate_text", _identity_translate)

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "/api/article/list/info" in u:
            return httpx.Response(200, json={"titleName": "테스트 웹툰", "synopsis": "줄거리"})
        if "/api/article/list" in u:
            return httpx.Response(
                200,
                json={
                    "pageInfo": {"totalPages": 1},
                    "articleList": [
                        {"no": 3, "subtitle": "유료화", "charge": True},
                        {"no": 2, "subtitle": "2화", "charge": False},
                        {"no": 1, "subtitle": "1화", "charge": False},
                    ],
                },
            )
        if "/webtoon/detail" in u:
            return httpx.Response(
                200,
                text="""
                <html><head><title>1화</title></head><body>
                  <img src="https://image-comic.pstatic.net/webtoon/999/1/2025_IMAG01_1.jpg" />
                  <img src="https://image-comic.pstatic.net/webtoon/999/1/2025_IMAG01_2.jpg" />
                </body></html>
                """,
            )
        return httpx.Response(404)

    monkeypatch.setattr(naver.httpx, "AsyncClient", _make_patched_client(handler))

    ch = await naver.list_chapters("https://comic.naver.com/webtoon/list?titleId=999")
    assert ch is not None and ch["ok"] is True
    assert ch["title"] == "테스트 웹툰"
    assert [c["chapter"] for c in ch["chapters"]] == ["2", "1"]

    imgs = await naver.extract_images("https://comic.naver.com/webtoon/detail?titleId=999&no=1")
    assert imgs["images"] == [
        "https://image-comic.pstatic.net/webtoon/999/1/2025_IMAG01_1.jpg",
        "https://image-comic.pstatic.net/webtoon/999/1/2025_IMAG01_2.jpg",
    ]


@pytest.mark.asyncio
async def test_mangadex_chapters_and_images(monkeypatch):
    monkeypatch.setattr(mangadex, "google_translate_text", _identity_translate)
    mid = "11111111-2222-3333-4444-555555555555"
    cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u.endswith(f"/manga/{mid}"):
            return httpx.Response(
                200,
                json={"data": {"attributes": {"title": {"en": "MD Test"}, "description": {"en": "Desc"}}}},
            )
        if f"/manga/{mid}/feed" in u:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": cid,
                            "attributes": {"chapter": "5", "title": "Start", "pages": 12, "externalUrl": None},
                        },
                        {
                            "id": "ext-id",
                            "attributes": {"chapter": "6", "title": "External", "pages": 10, "externalUrl": "https://ext.test"},
                        },
                        {
                            "id": "empty-id",
                            "attributes": {"chapter": "7", "title": "Empty", "pages": 0, "externalUrl": None},
                        },
                    ]
                },
            )
        if u.endswith(f"/at-home/server/{cid}"):
            return httpx.Response(
                200,
                json={
                    "baseUrl": "https://uploads.md.test",
                    "chapter": {"hash": "abc123", "data": ["01.png", "02.png"]},
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(mangadex.httpx, "AsyncClient", _make_patched_client(handler))

    ch = await mangadex.list_chapters(f"https://mangadex.org/title/{mid}")
    assert ch is not None and ch["ok"] is True
    assert ch["title"] == "MD Test"
    assert ch["total"] == 1
    assert ch["chapters"][0]["url"] == f"https://mangadex.org/chapter/{cid}"

    imgs = await mangadex.extract_images(f"https://mangadex.org/chapter/{cid}")
    assert imgs is not None
    assert imgs["images"] == [
        "https://uploads.md.test/data/abc123/01.png",
        "https://uploads.md.test/data/abc123/02.png",
    ]


def test_mihumh_nuxt_and_anchor_parsers():
    nuxt_payload = [
        {"episodeId": 3, "name": 4, "isAllowRead": 5},
        {"episodeId": 6, "name": 7, "isAllowRead": 5},
        {"episodeId": 8, "name": 9, "isAllowRead": 10},
        "101",
        "第1话 开始",
        True,
        "102",
        "第2话 继续",
        "103",
        "第3话 锁定",
        False,
    ]
    nuxt_html = f'<script id="__NUXT_DATA__">{json.dumps(nuxt_payload, ensure_ascii=False)}</script>'
    chs = mihumh.parse_chapters_from_html(nuxt_html, "https://mihumh.com/comic/42")
    assert [c["chapter"] for c in chs] == ["2", "1"]
    assert chs[0]["url"] == "https://mihumh.com/comic/42/chapter/102"

    anchor_html = '<a href="/comic/42/chapter/101">第1话</a>'
    chs_fallback = mihumh.parse_chapters_from_html(anchor_html, "https://mihumh.com/comic/42")
    assert len(chs_fallback) == 1
    assert chs_fallback[0]["chapter"] == "1"

    cards_html = '<a href="/comic/42"><img src="/img/c.jpg" alt="测试漫画封面"/></a>'
    cards = mihumh._parse_cards(cards_html)
    assert len(cards) == 1
    assert cards[0]["title"] == "测试"


def test_get_adapter_for_url_routing():
    assert isinstance(sites.get_adapter_for_url("https://www.webtoons.com/en/action/x/list?title_no=1"), sites.WebtoonsAdapter)
    assert isinstance(sites.get_adapter_for_url("https://comic.naver.com/webtoon/list?titleId=1"), sites.NaverAdapter)
    assert isinstance(sites.get_adapter_for_url("https://mangadex.org/title/11111111-2222-3333-4444-555555555555"), sites.MangaDexAdapter)
    assert isinstance(sites.get_adapter_for_url("https://comix.li/title/abc"), sites.ComixAdapter)
    assert isinstance(sites.get_adapter_for_url("https://mihumh.com/comic/42"), sites.MihumhAdapter)
    assert isinstance(sites.get_adapter_for_url("https://some-wp-site.test/manga/x/"), sites.WpGenericAdapter)
