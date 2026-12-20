"""Tests for Batch G1: FEAT-04 (.cbz/.pdf offline export) and FEAT-06 (cached thumbs + ETag/304)."""

import io
import json
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import core.config as core_config
import core.storage as core_storage
import routers.captures as captures_router
import vault


def _make_img_bytes(size=(800, 1200), color=(40, 120, 200), fmt="PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def g1_env(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    thumbs_dir = tmp_path / "thumbs"
    captures_dir.mkdir(parents=True, exist_ok=True)
    vault_key_path = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir, raising=False)
    monkeypatch.setattr(core_config, "THUMBS_CACHE_DIR", thumbs_dir, raising=False)
    monkeypatch.setattr(captures_router, "THUMBS_CACHE_DIR", thumbs_dir, raising=False)
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key_path)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )

    app = FastAPI()
    app.include_router(captures_router.router)
    client = TestClient(app)
    return {
        "client": client,
        "captures_dir": captures_dir,
        "thumbs_dir": thumbs_dir,
    }


def _seed_chapter(
    captures_dir: Path,
    folder: str,
    *,
    series: str = "Demo Series",
    chapter: str = "1",
    title: str = "Chapter 1",
    lang: str = "kr",
    with_translated: bool = True,
    with_cover: bool = True,
    pack_vault: bool = True,
    purged: bool = False,
) -> Path:
    d = captures_dir / folder
    d.mkdir(parents=True, exist_ok=True)
    meta = {
        "title": title,
        "series": series,
        "chapter": chapter,
        "lang": lang,
        "local_images_purged": purged,
    }
    (d / "chapter_info.json").write_text(json.dumps(meta), encoding="utf-8")

    if not purged:
        if with_cover:
            (d / "cover.png").write_bytes(_make_img_bytes((600, 900), (200, 50, 50)))
        (d / "001.png").write_bytes(_make_img_bytes((800, 1200), (10, 20, 30)))
        (d / "002.png").write_bytes(_make_img_bytes((800, 1200), (20, 30, 40)))
        if with_translated:
            tr_dir = d / "translated"
            tr_dir.mkdir(exist_ok=True)
            (tr_dir / "001_ar.png").write_bytes(_make_img_bytes((800, 1200), (50, 150, 90)))
            (tr_dir / "002_ar.png").write_bytes(_make_img_bytes((800, 1200), (70, 170, 110)))
        if pack_vault:
            vault.pack_chapter_vault(d)
    return d


def test_open_chapter_vault_reads_packed_and_loose(g1_env):
    d = _seed_chapter(g1_env["captures_dir"], "demo_vault_ch1", pack_vault=True)
    with vault.open_chapter_vault(d) as cv:
        files = cv.list_files()
        assert any(f.startswith("cover.") for f in files)
        assert any(f.startswith("translated/001_ar.") for f in files)
        tr_file = next(f for f in files if f.startswith("translated/001_ar."))
        raw = cv.read_file(tr_file)
        assert raw is not None and len(raw) > 50

    d2 = _seed_chapter(g1_env["captures_dir"], "demo_loose_ch2", pack_vault=False)
    with vault.open_chapter_vault(d2) as cv:
        raw = cv.read_file("001.png")
        assert raw is not None and raw.startswith(b"\x89PNG")


def test_single_chapter_cbz_export_and_comicinfo(g1_env):
    _seed_chapter(
        g1_env["captures_dir"],
        "solo_ch1",
        series="Solo Manhwa",
        chapter="1",
        title="Episode 1",
        with_translated=True,
        with_cover=True,
        pack_vault=True,
    )
    client = g1_env["client"]

    # Translated CBZ
    r_tr = client.get("/api/captures/solo_ch1/export?format=cbz&mode=translated")
    assert r_tr.status_code == 200
    assert r_tr.headers["content-type"] == "application/vnd.comicbook+zip"
    assert ".cbz" in r_tr.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(r_tr.content), "r") as zf:
        names = zf.namelist()
        assert "ComicInfo.xml" in names
        page_names = [n for n in names if n != "ComicInfo.xml"]
        assert len(page_names) == 2
        assert all("cover" not in n.lower() for n in page_names)
        root = ET.fromstring(zf.read("ComicInfo.xml"))
        assert root.findtext("Title") == "Episode 1"
        assert root.findtext("Series") == "Solo Manhwa"
        assert root.findtext("Number") == "1"
        assert root.findtext("LanguageISO") == "ar"
        assert root.findtext("PageCount") == "2"

    # Raw CBZ also excludes cover.*
    r_raw = client.get("/api/captures/solo_ch1/export?format=cbz&mode=raw")
    assert r_raw.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_raw.content), "r") as zf:
        names = zf.namelist()
        page_names = [n for n in names if n != "ComicInfo.xml"]
        assert len(page_names) == 2
        assert all("cover" not in n.lower() for n in page_names)


def test_series_cbz_export_ascending_and_skips_purged(g1_env):
    _seed_chapter(g1_env["captures_dir"], "s_ch2", series="Asc Test", chapter="2", title="Ch 2")
    _seed_chapter(g1_env["captures_dir"], "s_ch1", series="Asc Test", chapter="1", title="Ch 1")
    _seed_chapter(g1_env["captures_dir"], "s_ch3", series="Asc Test", chapter="3", title="Ch 3", purged=True)

    resp = g1_env["client"].get(
        "/api/series/export?folders=s_ch2,s_ch3,s_ch1&series=Asc%20Test&format=cbz&mode=translated"
    )
    assert resp.status_code == 200
    assert resp.headers.get("x-scanflow-skipped-purged") == "s_ch3"

    with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
        names = zf.namelist()
        assert "ComicInfo.xml" in names
        page_names = sorted(n for n in names if n != "ComicInfo.xml")
        assert page_names[0].startswith("001_Ch_1/")
        assert page_names[-1].startswith("002_Ch_2/")
        root = ET.fromstring(zf.read("ComicInfo.xml"))
        assert root.findtext("Series") == "Asc Test"
        assert root.findtext("LanguageISO") == "ar"
        assert root.findtext("PageCount") == "4"


def test_pdf_export_roundtrip(g1_env):
    _seed_chapter(g1_env["captures_dir"], "pdf_ch1", series="PDF Series", chapter="1", title="Ch 1")
    _seed_chapter(g1_env["captures_dir"], "pdf_ch2", series="PDF Series", chapter="2", title="Ch 2")

    r_single = g1_env["client"].get("/api/captures/pdf_ch1/export?format=pdf&mode=translated")
    assert r_single.status_code == 200
    assert r_single.headers["content-type"] == "application/pdf"
    assert r_single.content.startswith(b"%PDF-")

    r_series = g1_env["client"].get(
        "/api/series/export?folders=pdf_ch1,pdf_ch2&series=PDF%20Series&format=pdf&mode=translated"
    )
    assert r_series.status_code == 200
    assert r_series.headers["content-type"] == "application/pdf"
    assert r_series.content.startswith(b"%PDF-")


def test_thumb_endpoint_generates_caches_and_returns_304(g1_env):
    _seed_chapter(g1_env["captures_dir"], "thumb_ch1", pack_vault=True)
    client = g1_env["client"]

    r1 = client.get("/captures/thumb_ch1/thumb?w=360")
    assert r1.status_code == 200
    assert r1.headers["content-type"] == "image/webp"
    assert r1.headers.get("etag")
    assert r1.headers.get("cache-control") == "private, max-age=60, must-revalidate"

    with Image.open(io.BytesIO(r1.content)) as thumb_img:
        assert thumb_img.format == "WEBP"
        assert thumb_img.width == 360

    cached_files = list(g1_env["thumbs_dir"].glob("*.webp"))
    assert len(cached_files) == 1

    # Matching If-None-Match returns 304
    r2 = client.get("/captures/thumb_ch1/thumb?w=360", headers={"If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 304

    # Clamps width safely (w=10 -> 64)
    r_small = client.get("/captures/thumb_ch1/thumb?w=10")
    assert r_small.status_code == 200
    with Image.open(io.BytesIO(r_small.content)) as small_img:
        assert small_img.width == 64


def test_serve_capture_file_etag_and_304(g1_env):
    # Loose file
    _seed_chapter(g1_env["captures_dir"], "etag_loose", pack_vault=False)
    client = g1_env["client"]

    r1 = client.get("/captures/etag_loose/001.png")
    assert r1.status_code == 200
    assert r1.headers.get("etag")
    assert r1.headers.get("cache-control") == "private, max-age=60, must-revalidate"

    r2 = client.get("/captures/etag_loose/001.png", headers={"If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 304

    # Vault-packed file
    _seed_chapter(g1_env["captures_dir"], "etag_vault", pack_vault=True)
    r3 = client.get("/captures/etag_vault/cover.png")
    assert r3.status_code == 200
    assert r3.headers.get("etag")

    r4 = client.get("/captures/etag_vault/cover.png", headers={"If-None-Match": r3.headers["etag"]})
    assert r4.status_code == 304
