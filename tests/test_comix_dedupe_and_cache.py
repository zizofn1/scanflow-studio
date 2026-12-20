"""Offline tests for canonical chapter deduplication, ComixAdapter max_pages, and redirect alias_url cache."""

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.ext_cache as ext_cache
import routers.catalog as catalog_router
from sites import ComixAdapter, comix
from sites.utils import dedupe_chapters, normalize_chapter_number


def test_normalize_chapter_number():
    assert normalize_chapter_number("010") == "10"
    assert normalize_chapter_number("10.0") == "10"
    assert normalize_chapter_number("10.50") == "10.5"
    assert normalize_chapter_number("10.1") == "10.1"
    assert normalize_chapter_number("0") == "0"
    assert normalize_chapter_number("0.5") == "0.5"
    assert normalize_chapter_number("Ch. 042.00") == "42"
    assert normalize_chapter_number("Prologue") is None
    assert normalize_chapter_number("Extra") is None
    assert normalize_chapter_number("") is None
    assert normalize_chapter_number(None) is None


def test_dedupe_chapters_3_groups_and_bonus_preservation():
    items = [
        # Ch 10 from 3 groups (normalized "010", "10", "10.0")
        {
            "url": "https://comix.li/title/abc/1-chapter-010",
            "title": "Ch.010",
            "chapter": "010",
            "group": "Team Alpha",
            "votes": 5,
            "date": "2026-01-01T00:00:00Z",
        },
        {
            "url": "https://comix.li/title/abc/2-chapter-10",
            "title": "Ch.10 — Awakening",
            "chapter": "10",
            "group": "Official",
            "is_official": True,
            "votes": 1,
            "date": "2026-01-02T00:00:00Z",
        },
        {
            "url": "https://comix.li/title/abc/3-chapter-10.0",
            "title": "Ch.10.0",
            "chapter": "10.0",
            "group": "Team Beta",
            "votes": 99,
            "date": "2026-01-03T00:00:00Z",
        },
        # Bonus chapters must remain distinct
        {
            "url": "https://comix.li/title/abc/4-chapter-10.1",
            "title": "Ch.10.1",
            "chapter": "10.1",
            "group": "Team Alpha",
        },
        {
            "url": "https://comix.li/title/abc/5-chapter-10.50",
            "title": "Ch.10.50",
            "chapter": "10.50",
            "group": "Team Alpha",
        },
        # Non-numeric chapters must NOT collapse
        {
            "url": "https://comix.li/title/abc/0-prologue",
            "title": "Prologue",
            "chapter": "Prologue",
            "group": "Team Alpha",
        },
        {
            "url": "https://comix.li/title/abc/99-extra",
            "title": "Extra",
            "chapter": "Extra",
            "group": "Team Alpha",
        },
    ]

    deduped = dedupe_chapters(items)
    assert len(deduped) == 5

    ch10 = next(c for c in deduped if c["chapter"] == "10")
    assert ch10["is_official"] is True
    assert ch10["group"] == "Official"
    assert ch10["url"] == "https://comix.li/title/abc/2-chapter-10"
    assert len(ch10["alternates"]) == 2
    assert {a["group"] for a in ch10["alternates"]} == {"Team Alpha", "Team Beta"}

    assert any(c["chapter"] == "10.1" for c in deduped)
    assert any(c["chapter"] == "10.5" for c in deduped)
    assert any(c["title"] == "Prologue" for c in deduped)
    assert any(c["title"] == "Extra" for c in deduped)


def test_dedupe_chapters_dominant_group_votes_and_alternates_cap():
    items = [
        # DominantGroup appears on ch 1, 2, 3
        {"url": "https://ex/1-dom", "title": "Ch.1", "chapter": "1", "group": "Dominant", "votes": 1},
        {"url": "https://ex/2-dom", "title": "Ch.2", "chapter": "2", "group": "Dominant", "votes": 1},
        {"url": "https://ex/3-dom", "title": "Ch.3", "chapter": "3", "group": "Dominant", "votes": 1},
        # Competing group on ch 1 with more votes loses to dominant group
        {"url": "https://ex/1-oth", "title": "Ch.1", "chapter": "1", "group": "Other", "votes": 50},
        # Ch 4 has no dominant group -> highest votes wins
        {"url": "https://ex/4-low", "title": "Ch.4", "chapter": "4", "group": "LowVotes", "votes": 2},
        {"url": "https://ex/4-high", "title": "Ch.4", "chapter": "4", "group": "HighVotes", "votes": 42},
        # Add 5 more groups to ch 4 to verify alternates cap at 5
        {"url": "https://ex/4-a", "title": "Ch.4", "chapter": "4", "group": "G1", "votes": 1},
        {"url": "https://ex/4-b", "title": "Ch.4", "chapter": "4", "group": "G2", "votes": 1},
        {"url": "https://ex/4-c", "title": "Ch.4", "chapter": "4", "group": "G3", "votes": 1},
        {"url": "https://ex/4-d", "title": "Ch.4", "chapter": "4", "group": "G4", "votes": 1},
        {"url": "https://ex/4-e", "title": "Ch.4", "chapter": "4", "group": "G5", "votes": 1},
    ]

    deduped = dedupe_chapters(items)
    ch1 = next(c for c in deduped if c["chapter"] == "1")
    assert ch1["group"] == "Dominant"

    ch4 = next(c for c in deduped if c["chapter"] == "4")
    assert ch4["group"] == "HighVotes"
    assert ch4["votes"] == 42
    assert len(ch4["alternates"]) == 5


def test_comix_adapter_forwards_max_pages(monkeypatch):
    seen = {}

    async def _fake_list_chapters(url: str, max_pages: int = 30, **kwargs):
        seen["url"] = url
        seen["max_pages"] = max_pages
        return {"ok": True, "chapters": [], "pages_scanned": 1}

    monkeypatch.setattr(comix, "list_chapters", _fake_list_chapters)
    adapter = ComixAdapter()
    asyncio.run(adapter.list_chapters("https://comix.li/title/123-demo", max_pages=45))
    assert seen == {"url": "https://comix.li/title/123-demo", "max_pages": 45}


def test_chapter_cache_write_stores_alias_url(tmp_path, monkeypatch):
    cache_dir = tmp_path / "chapters_cache"
    cache_dir.mkdir(parents=True)

    orig_get = ext_cache.get_cached_chapters
    orig_set = ext_cache.set_cached_chapters

    monkeypatch.setattr(
        catalog_router,
        "get_cached_chapters",
        lambda url, **kw: orig_get(url, cache_dir=cache_dir, **kw),
    )
    monkeypatch.setattr(
        catalog_router,
        "set_cached_chapters",
        lambda url, **kw: orig_set(url, cache_dir=cache_dir, **kw),
    )

    app = FastAPI()
    app.include_router(catalog_router.router)
    client = TestClient(app)

    resolved = "https://comix.li/title/999-canonical-slug"
    alias = "https://comix.li/title/999-old-slug"
    chapters = [{"url": f"{resolved}/1-chapter-1", "title": "Ch.1", "chapter": "1"}]

    r_post = client.post(
        "/api/manga/chapters/cache",
        json={
            "url": resolved,
            "alias_url": alias,
            "title": "Demo Series",
            "chapters": chapters,
            "source": "extension",
            "pages_scanned": 3,
        },
    )
    assert r_post.status_code == 200
    assert r_post.json()["ok"] is True

    r_hit_resolved = client.get("/api/manga/chapters/cache", params={"url": resolved})
    assert r_hit_resolved.status_code == 200
    assert r_hit_resolved.json()["hit"] is True
    assert r_hit_resolved.json()["pages_scanned"] == 3

    r_hit_alias = client.get("/api/manga/chapters/cache", params={"url": alias})
    assert r_hit_alias.status_code == 200
    assert r_hit_alias.json()["hit"] is True
    assert len(r_hit_alias.json()["chapters"]) == 1


def test_comix_cf_check_allows_passive_jsd_beacon():
    passive_html = """
    <html>
      <head><title>Comix - Read Comics online for free</title></head>
      <body>
        <script>
          var u='/cdn-cgi/challenge-platform/scripts/jsd/main.js?ray=a6d14b57a837c611';
        </script>
      </body>
    </html>
    """
    assert comix._is_comix_cf_blocked(
        status_code=200,
        body=passive_html,
        headers={"server": "cloudflare", "cf-ray": "abc123"},
    ) is False

    # Real challenges must still be blocked
    assert comix._is_comix_cf_blocked(
        status_code=403,
        body="<html><title>Just a moment...</title></html>",
        headers={"server": "cloudflare"},
    ) is True
    assert comix._is_comix_cf_blocked(
        status_code=200,
        body="<html><title>Normal</title></html>",
        headers={"cf-mitigated": "challenge"},
    ) is True
    assert comix._is_comix_cf_blocked(
        status_code=200,
        body="<html><title>Just a moment...</title><div>window._cf_chl_opt = {};</div></html>",
        headers={"server": "cloudflare"},
    ) is True


def test_comix_parse_search_items_api_and_dom():
    src = {"id": "custom:comix.li", "host": "comix.li", "origin": "https://comix.li"}
    api_items = [
        {
            "id": 12412,
            "hid": "6wqz",
            "title": "King of the Octagon",
            "originalLanguage": "ko",
            "poster": {
                "medium": "/images/covers/4d/3e/4d3e897fbb4f9aa4525a2dd2c83dbeb3311f1272@280.jpg",
                "large": "/images/covers/4d/3e/4d3e897fbb4f9aa4525a2dd2c83dbeb3311f1272.jpg",
            },
            "latestChapter": 193,
            "url": "/title/6wqz-king-of-the-octagon",
        },
        # Duplicate URL should be skipped
        {
            "hid": "6wqz",
            "title": "King of the Octagon",
            "url": "/title/6wqz-king-of-the-octagon",
        },
        # Chapter URL should be skipped
        {
            "title": "Ch.1",
            "url": "/title/6wqz-king-of-the-octagon/1-chapter-1",
        },
    ]

    parsed_api = comix.parse_comix_search_items(api_items, src)
    assert len(parsed_api) == 1
    hit = parsed_api[0]
    assert hit["title"] == "King of the Octagon"
    assert hit["url"] == "https://comix.li/title/6wqz-king-of-the-octagon"
    assert hit["cover"].startswith("/proxy-img?url=https%3A%2F%2Fcomix.li%2Fimages%2Fcovers%2F")
    assert "referer=https%3A%2F%2Fcomix.li%2F" in hit["cover"]
    assert hit["latest_chapter"] == "Ch.193"
    assert hit["source"] == "custom:comix.li"
    assert hit["site"] == "comix.li"
    assert hit["lang"] == "ko"

    dom_items = [
        {
            "href": "https://comix.li/title/6wqz-king-of-the-octagon",
            "title": "King of the Octagon",
            "cover": "https://comix.li/images/covers/4d/3e/4d3e897fbb4f9aa4525a2dd2c83dbeb3311f1272@280.jpg",
            "latest": "Ch.193",
        }
    ]
    parsed_dom = comix.parse_comix_search_items(dom_items, src)
    assert len(parsed_dom) == 1
    assert parsed_dom[0]["url"] == "https://comix.li/title/6wqz-king-of-the-octagon"
    assert parsed_dom[0]["cover"].startswith("/proxy-img?url=")


def test_normalize_comix_dom_chapters_and_dedupe_multipage():
    base_series = "https://comix.li/title/6wqz-king-of-the-octagon"
    dom_items = [
        {
            "url": f"{base_series}/11576109-chapter-193",
            "chapter": "193",
            "subtitle": "",
            "title": "Ch.193",
            "group": "Team Alpha",
            "is_official": False,
            "date": "2026-01-10T00:00:00Z",
        },
        {
            "url": f"{base_series}/9303113-chapter-193",
            "chapter": "Ch.193",
            "subtitle": "",
            "title": "Ch.193",
            "group": "Team Beta",
            "is_official": False,
            "date": "2026-01-09T00:00:00Z",
        },
        # Duplicate URL across page boundary should be dropped
        {
            "url": f"{base_series}/11576109-chapter-193#top",
            "chapter": "193",
            "subtitle": "",
            "title": "Ch.193",
            "group": "Team Alpha",
        },
        {
            "url": f"{base_series}/11531291-chapter-192.5",
            "chapter": "192.5",
            "subtitle": "",
            "title": "Ch.192.5",
            "group": "Team Alpha",
        },
        {
            "url": f"{base_series}/11639176-chapter-192.1",
            "chapter": "192.1",
            "subtitle": "Afterword",
            "title": "Ch.192.1 Afterword",
            "group": "Team Alpha",
        },
        {
            "url": f"{base_series}/500-chapter-10",
            "chapter": "",
            "subtitle": "Showdown",
            "title": "Ch.10 Showdown",
            "group": "Official",
            "is_official": False,
        },
        {
            "url": f"{base_series}/501-chapter-10",
            "chapter": "10",
            "subtitle": "",
            "title": "Ch.10",
            "group": "Team Alpha",
        },
        {
            "url": f"{base_series}/1-chapter-1",
            "chapter": "",
            "subtitle": "",
            "title": "Opening",
            "group": "Team Alpha",
        },
    ]

    normalized = comix.normalize_comix_dom_chapters(dom_items, base_series)
    assert len(normalized) == 7  # duplicate #top URL dropped

    deduped = dedupe_chapters(normalized)
    nums = [c["chapter"] for c in deduped]
    assert nums == ["193", "192.5", "192.1", "10", "1"]

    ch192_1 = next(c for c in deduped if c["chapter"] == "192.1")
    assert ch192_1["title"] == "Ch.192.1 — Afterword"

    ch10 = next(c for c in deduped if c["chapter"] == "10")
    assert ch10["group"] == "Official"
    assert ch10["is_official"] is True
    assert ch10["url"] == f"{base_series}/500-chapter-10"
    assert len(ch10["alternates"]) == 1

    ch1 = next(c for c in deduped if c["chapter"] == "1")
    assert ch1["chapter"] == "1"


def test_comix_list_chapters_and_browse_ignore_passive_jsd(monkeypatch):
    class _FakeResp:
        def __init__(self):
            self.status_code = 200
            self.url = "https://comix.li/title/6wqz-king-of-the-octagon"
            self.headers = {"server": "cloudflare", "cf-ray": "ray123"}
            self.text = (
                "<html><head><title>King of the Octagon</title></head>"
                "<body><script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script></body></html>"
            )

    async def _fake_precheck(url, timeout=2.5):
        return _FakeResp()

    browser_called = {"browse": False, "chapters": False}

    async def _fake_get_browser_browse():
        browser_called["browse"] = True
        raise RuntimeError("stop_after_precheck")

    async def _fake_get_browser_chapters():
        browser_called["chapters"] = True
        raise RuntimeError("stop_after_precheck")

    monkeypatch.setattr(comix, "_httpx_cf_precheck", _fake_precheck)

    # browse_comix must proceed past HTTPX precheck (not short-circuit on passive JSD)
    monkeypatch.setattr(comix, "get_browser", _fake_get_browser_browse)
    res_b = asyncio.run(comix.browse_comix({"origin": "https://comix.li", "host": "comix.li"}, "latest", 1))
    assert browser_called["browse"] is True
    assert res_b == []

    # list_chapters must proceed past HTTPX precheck (not short-circuit as cloudflare_blocked)
    monkeypatch.setattr(comix, "get_browser", _fake_get_browser_chapters)
    try:
        asyncio.run(comix.list_chapters("https://comix.li/title/6wqz-king-of-the-octagon"))
    except RuntimeError as exc:
        assert str(exc) == "stop_after_precheck"
    assert browser_called["chapters"] is True


def test_detect_cloudflare_ignores_passive_jsd_beacon_on_200():
    from sites.utils import detect_cloudflare

    passive_html = (
        "<html><head><title>Comix - Chapter 1</title></head>"
        "<body><script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js?ray=abc'></script></body></html>"
    )
    assert detect_cloudflare(
        status_code=200,
        body=passive_html,
        headers={"server": "cloudflare", "cf-ray": "abc123"},
    ) is False

    # Real CF challenge on 200 or 403 must still trigger
    assert detect_cloudflare(
        status_code=403,
        body=passive_html,
        headers={"server": "cloudflare", "cf-ray": "abc123"},
    ) is True
    assert detect_cloudflare(
        status_code=200,
        body="<html><script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page'></script></html>",
    ) is True


def test_receive_capture_returns_folder_and_saves_series_chapter(tmp_path, monkeypatch):
    import base64
    import json
    import routers.captures as captures_router

    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True)

    monkeypatch.setattr(captures_router, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(captures_router, "record_discover_source", lambda _url: None)
    monkeypatch.setattr(captures_router, "upsert_series_from_chapter_dir", lambda *_a, **_kw: None)
    monkeypatch.setattr(captures_router, "invalidate_captures_cache", lambda *_a, **_kw: None)

    app = FastAPI()
    app.include_router(captures_router.router)
    client = TestClient(app)

    tiny_png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
    resp = client.post(
        "/api/capture",
        json={
            "chapter_folder": "Comix Demo Ch 1",
            "title": "Demo Series — Ch.1",
            "url": "https://comix.li/title/abc/1-chapter-1",
            "series": "Demo Series",
            "chapter": "1",
            "lang": "en",
            "slice_index": 1,
            "filename": "001.png",
            "image_data_url": f"data:image/png;base64,{tiny_png}",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["folder"] == "Comix_Demo_Ch_1"

    meta_path = captures_dir / body["folder"] / "chapter_info.json"
    assert meta_path.exists()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["series"] == "Demo Series"
    assert meta["chapter"] == "1"
    assert meta["title"] == "Demo Series — Ch.1"


def test_canonical_comix_series_url_derivation_and_cache_hit(tmp_path, monkeypatch):
    from sites.utils import derive_series_url_from_chapter

    chapter_url = "https://comix.li/title/6wqz-king-of-the-octagon/12345-chapter-86"
    canonical = "https://comix.li/title/6wqz-king-of-the-octagon"
    assert derive_series_url_from_chapter(chapter_url) == canonical
    assert derive_series_url_from_chapter(canonical + "/") == canonical
    assert derive_series_url_from_chapter("https://asura.example/series/solo-leveling/chapter-10") == "https://asura.example/series/solo-leveling"

    cache_dir = tmp_path / "chapters_cache"
    cache_dir.mkdir(parents=True)

    monkeypatch.setattr(
        catalog_router,
        "get_cached_chapters",
        lambda url, **kw: ext_cache.get_cached_chapters(url, cache_dir=cache_dir, **kw),
    )
    monkeypatch.setattr(
        catalog_router,
        "set_cached_chapters",
        lambda url, **kw: ext_cache.set_cached_chapters(url, cache_dir=cache_dir, **kw),
    )

    app = FastAPI()
    app.include_router(catalog_router.router)
    client = TestClient(app)

    # Populate cache via canonical series URL (as SeriesChaptersModal does)
    r_save = client.post(
        "/api/manga/chapters/cache",
        json={
            "url": canonical,
            "title": "King of the Octagon",
            "synopsis": "Comix is the best site to read manga online for free.",
            "chapters": [{"url": chapter_url, "title": "Ch.86", "chapter": "86"}],
            "source": "extension",
            "pages_scanned": 2,
        },
    )
    assert r_save.status_code == 200
    assert r_save.json()["series_url"] == canonical

    # Querying cache with a chapter URL MUST hit the canonical series cache AND strip boilerplate synopsis
    r_hit = client.get("/api/manga/chapters/cache", params={"url": chapter_url})
    assert r_hit.status_code == 200
    hit_body = r_hit.json()
    assert hit_body["hit"] is True
    assert len(hit_body["chapters"]) == 1
    assert hit_body["synopsis"] == ""

    # Querying /api/series/remote-chapters with the chapter URL resolves canonically & hits cache
    called_urls = []

    async def fake_list_chapters_for_url(url, max_pages=30, use_cache=True):
        called_urls.append((url, use_cache))
        cached = ext_cache.get_cached_chapters(url, cache_dir=cache_dir)
        assert cached is not None
        return cached

    monkeypatch.setattr(catalog_router, "list_chapters_for_url", fake_list_chapters_for_url)
    r_remote = client.get(
        "/api/series/remote-chapters",
        params={"series": "King of the Octagon", "chapter_url": chapter_url},
    )
    assert r_remote.status_code == 200
    assert r_remote.json()["cached"] is True
    assert r_remote.json()["synopsis"] == ""
    assert called_urls == [(canonical, True)]


def test_generic_site_synopsis_filtered_en_and_ar():
    from sites.utils import is_generic_site_synopsis, sanitize_synopsis

    assert is_generic_site_synopsis("Comix is the best site to read manga online for free.") is True
    assert is_generic_site_synopsis("The best website to read manhwa and webtoons!") is True
    assert is_generic_site_synopsis("كوميكس هو أفضل موقع لقراءة مانغا أون لاين مجانًا") is True
    assert is_generic_site_synopsis("أفضل موقع لقراءة المانهوا") is True
    assert sanitize_synopsis("Comix is the best site to read manga.") == ""
    assert sanitize_synopsis("أفضل موقع لقراءة مانغا") == ""

    real = "A retired MMA champion returns to the octagon to protect his younger brother."
    assert is_generic_site_synopsis(real) is False
    assert sanitize_synopsis(real) == real

