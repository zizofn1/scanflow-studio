"""Offline FastAPI TestClient & unit tests for persistent library series registry, cover cache, and last-chapter purge."""

import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.library_series as core_library_series
import core.pipeline.typeset_stage as typeset_stage
import core.reading_state as core_reading_state
import core.storage as core_storage
import dataset_manager as dm
import gdrive_sync
import routers.captures as captures_router
import routers.library as library_router
import vault


@pytest.fixture
def lib_env(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    archived_dir = tmp_path / "archived"
    covers_dir = tmp_path / "series_covers"
    captures_dir.mkdir(parents=True)
    archived_dir.mkdir(parents=True)
    covers_dir.mkdir(parents=True)
    library_series_path = tmp_path / "library_series.json"
    reading_state_path = tmp_path / "reading_state.json"
    vault_key_path = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, typeset_stage, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(core_config, "ARCHIVED_JSON_DIR", archived_dir)
    monkeypatch.setattr(typeset_stage, "ARCHIVED_JSON_DIR", archived_dir)
    monkeypatch.setattr(core_config, "LIBRARY_SERIES_PATH", library_series_path)
    monkeypatch.setattr(core_config, "SERIES_COVERS_DIR", covers_dir)
    monkeypatch.setattr(core_config, "READING_STATE_PATH", reading_state_path)
    monkeypatch.setattr(core_reading_state, "READING_STATE_PATH", reading_state_path)
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )
    monkeypatch.setattr(dm, "get_dataset_folders_set", lambda: set())
    monkeypatch.setattr(gdrive_sync, "is_authorized", lambda: False)
    monkeypatch.setattr(
        typeset_stage,
        "load_settings",
        lambda: {"auto_purge_enabled": True, "purge_after_days": 3},
    )
    core_library_series._seeded_roots.clear()

    app = FastAPI()
    app.include_router(library_router.router)
    app.include_router(captures_router.router)
    client = TestClient(app)
    return {
        "client": client,
        "captures_dir": captures_dir,
        "covers_dir": covers_dir,
        "library_series_path": library_series_path,
    }


def _create_chapter(captures_dir, folder, series, chapter="1", url="", cover_bytes=None):
    ch_dir = captures_dir / folder
    ch_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "title": f"{series} - Ch. {chapter}",
        "series": series,
        "chapter": str(chapter),
        "url": url,
        "lang": "korean",
    }
    (ch_dir / "chapter_info.json").write_text(json.dumps(meta), encoding="utf-8")
    if cover_bytes is not None:
        (ch_dir / "cover.jpg").write_bytes(cover_bytes)
    (ch_dir / "001.png").write_bytes(b"fake-page-image-bytes")
    return ch_dir


def test_seed_library_series_and_preserve_after_last_chapter_deleted(lib_env):
    client = lib_env["client"]
    captures_dir = lib_env["captures_dir"]
    covers_dir = lib_env["covers_dir"]

    fake_cover = b"\xff\xd8\xff\xe0fake-jpeg-cover-bytes"
    _create_chapter(
        captures_dir,
        "solo_ch1",
        series="Solo Leveling",
        chapter="1",
        url="https://www.webtoons.com/en/fantasy/solo/ep-1/viewer?title_no=123",
        cover_bytes=fake_cover,
    )

    # First GET seeds from captures and caches cover
    r_list = client.get("/api/library/series")
    assert r_list.status_code == 200
    series = r_list.json()["series"]
    assert len(series) == 1
    entry = series[0]
    assert entry["name"] == "Solo Leveling"
    assert entry["local_cover_file"]
    assert entry["cover_url"] == f"/api/library/series-cover/{entry['local_cover_file']}"
    assert (covers_dir / entry["local_cover_file"]).is_file()

    # Delete the only (last) chapter of the series
    r_del = client.delete("/api/captures/solo_ch1")
    assert r_del.status_code == 200
    assert not (captures_dir / "solo_ch1").exists()

    # Series MUST remain in GET /api/library/series with cached cover still served
    r_after = client.get("/api/library/series")
    assert r_after.status_code == 200
    after_list = r_after.json()["series"]
    assert len(after_list) == 1
    assert after_list[0]["name"] == "Solo Leveling"

    r_cov = client.get(after_list[0]["cover_url"])
    assert r_cov.status_code == 200
    assert r_cov.content == fake_cover


def test_explicit_delete_library_series(lib_env):
    client = lib_env["client"]
    captures_dir = lib_env["captures_dir"]

    _create_chapter(
        captures_dir,
        "blade_ch1",
        series="Crimson Blade",
        chapter="1",
        cover_bytes=b"\xff\xd8\xff\xe0blade-cover",
    )
    r_seed = client.get("/api/library/series")
    assert r_seed.status_code == 200
    cover_file = r_seed.json()["series"][0]["local_cover_file"]

    r_del = client.delete("/api/library/series/Crimson Blade")
    assert r_del.status_code == 200
    assert r_del.json()["ok"] is True

    r_empty = client.get("/api/library/series")
    assert r_empty.status_code == 200
    assert r_empty.json()["series"] == []
    assert not (lib_env["covers_dir"] / cover_file).exists()

    # Second delete returns 404
    r_404 = client.delete("/api/library/series/Crimson Blade")
    assert r_404.status_code == 404


def test_last_chapter_purge_countdown_and_execution(lib_env):
    captures_dir = lib_env["captures_dir"]

    ch_dir = _create_chapter(
        captures_dir,
        "last_ch",
        series="Final Chapter Series",
        chapter="10",
        cover_bytes=b"\xff\xd8\xff\xe0cover",
    )
    # Mark chapter as just confirmed read (within 3-day retention window)
    meta_path = ch_dir / "chapter_info.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["read_confirmed_at"] = time.time() - 3600  # 1 hour ago
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    preview_recent = typeset_stage.preview_purge_local_images_sync(purge_after_days=3)
    assert preview_recent["to_purge_count"] == 0
    assert preview_recent["to_keep_count"] == 1
    assert preview_recent["to_keep"][0]["reason"] == "within_retention_window"
    assert preview_recent["to_keep"][0]["days_remaining"] is not None

    # Move read_confirmed_at past 3 days so the last chapter becomes eligible
    meta["read_confirmed_at"] = time.time() - (4 * 86400)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    preview_expired = typeset_stage.preview_purge_local_images_sync(purge_after_days=3)
    assert preview_expired["to_purge_count"] == 1
    assert preview_expired["to_purge"][0]["folder"] == "last_ch"

    # Purge must succeed cleanly even when it's the only/last chapter in the series
    purge_res = typeset_stage.purge_expired_local_images_sync(force=True, purge_after_days=3)
    assert purge_res["ok"] is True
    assert purge_res["count"] == 1
    assert purge_res["purged"] == ["last_ch"]
    assert not (ch_dir / "001.png").exists()
    assert (ch_dir / "cover.jpg").exists()

    # Re-running preview/purge when all chapters are purged must not break
    preview_after = typeset_stage.preview_purge_local_images_sync(purge_after_days=3)
    assert preview_after["to_purge_count"] == 0
    assert preview_after["to_keep"][0]["reason"] == "already_purged"


def test_library_series_rejects_generic_seo_synopsis(lib_env):
    client = lib_env["client"]
    core_library_series.upsert_library_series(
        "King of the Octagon",
        source_url="https://comix.li/title/6wqz-king-of-the-octagon",
        synopsis="Comix is the best site to read manga online for free.",
    )
    core_library_series.upsert_library_series(
        "Another Series",
        source_url="https://comix.li/title/xyz-another",
        synopsis="أفضل موقع لقراءة مانغا",
    )
    core_library_series.upsert_library_series(
        "Real Story",
        source_url="https://comix.li/title/abc-real",
        synopsis="A young fighter climbs the underground ranks.",
    )

    r_list = client.get("/api/library/series")
    assert r_list.status_code == 200
    by_name = {s["name"]: s for s in r_list.json()["series"]}
    assert by_name["King of the Octagon"]["synopsis"] == ""
    assert by_name["Another Series"]["synopsis"] == ""
    assert by_name["Real Story"]["synopsis"] == "A young fighter climbs the underground ranks."


def test_receive_capture_preserves_cover_url_and_local_series_cover(lib_env, monkeypatch):
    import base64

    monkeypatch.setattr(captures_router, "record_discover_source", lambda _url: None)
    monkeypatch.setattr(captures_router, "invalidate_captures_cache", lambda *_a, **_kw: None)

    client = lib_env["client"]
    captures_dir = lib_env["captures_dir"]
    covers_dir = lib_env["covers_dir"]

    # Seed a cached poster cover file
    poster_bytes = b"\xff\xd8\xff\xe0real-poster-bytes"
    cached_fname = core_library_series.cache_series_cover_bytes(
        "Poster Series", poster_bytes, ext=".jpg", overwrite=True
    )
    assert cached_fname
    assert (covers_dir / cached_fname).is_file()

    tiny_png = base64.b64encode(b"\x89PNG\r\n\x1a\npage1").decode("ascii")
    r_cap = client.post(
        "/api/capture",
        json={
            "chapter_folder": "Poster_Series_Ch1",
            "title": "Poster Series — Ch.1",
            "url": "https://comix.li/title/poster/1-chapter-1",
            "series": "Poster Series",
            "chapter": "1",
            "cover_url": f"http://127.0.0.1:8000/api/library/series-cover/{cached_fname}",
            "lang": "en",
            "slice_index": 1,
            "filename": "001.png",
            "image_data_url": f"data:image/png;base64,{tiny_png}",
        },
    )
    assert r_cap.status_code == 200
    ch_dir = captures_dir / r_cap.json()["folder"]
    assert (ch_dir / "cover.jpg").read_bytes() == poster_bytes

    meta = core_storage.read_capture_json(ch_dir / "chapter_info.json", {})
    assert meta["cover_url"] == f"/api/library/series-cover/{cached_fname}"

    r_list = client.get("/api/captures")
    assert r_list.status_code == 200
    cap_item = next(c for c in r_list.json()["chapters"] if c["folder"] == r_cap.json()["folder"])
    assert cap_item["cover_url"] == f"/captures/{ch_dir.name}/cover.jpg"


def test_build_capture_summary_falls_back_to_cached_series_cover(lib_env):
    captures_dir = lib_env["captures_dir"]
    covers_dir = lib_env["covers_dir"]

    cached_fname = core_library_series.cache_series_cover_bytes(
        "Cached Poster Series", b"\xff\xd8\xff\xe0cached-poster", ext=".jpg", overwrite=True
    )
    assert cached_fname and (covers_dir / cached_fname).is_file()

    ch_dir = captures_dir / "Cached_Poster_Series_Ch24"
    prep_dir = ch_dir / "prepared"
    prep_dir.mkdir(parents=True)
    (prep_dir / "004.webp").write_bytes(b"RIFFfakewebp")
    core_storage.atomic_write_json(
        ch_dir / "chapter_info.json",
        {
            "title": "Cached Poster Series — Episode 24",
            "series": "Cached Poster Series",
            "chapter": "24",
            "lang": "zh",
        },
    )

    summary = captures_router._build_capture_summary(ch_dir)
    assert summary["cover_url"] == f"/api/library/series-cover/{cached_fname}"
