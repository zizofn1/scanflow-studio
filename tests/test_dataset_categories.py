"""Offline tests for Dataset Categories & Quota Tracker (strictly tmp_path-isolated)."""

import base64
import json
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.config as core_config
import core.library_series as core_library_series
import core.storage as core_storage
import dataset_manager as dm
import gdrive_sync
import routers.captures as captures_router
import routers.dataset as dataset_router
import routers.library as library_router
import vault
from core.models import AutoCollectChapterRequest, ImportImageItem


def _make_tiny_png_data_url() -> str:
    img = np.full((32, 32, 3), 240, dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


@pytest.fixture
def cat_env(tmp_path: Path, monkeypatch):
    captures_dir = tmp_path / "captures"
    covers_dir = tmp_path / "series_covers"
    auto_dir = tmp_path / "auto_dataset"
    ds_root = tmp_path / "training_dataset"
    captures_dir.mkdir(parents=True)
    covers_dir.mkdir(parents=True)
    auto_dir.mkdir(parents=True)
    lib_path = tmp_path / "library_series.json"
    vault_key = tmp_path / ".vault_key"

    for mod in (core_config, core_storage, captures_router, dataset_router, vault):
        monkeypatch.setattr(mod, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(core_config, "LIBRARY_SERIES_PATH", lib_path)
    monkeypatch.setattr(core_config, "DATASET_CATEGORIES_MAP_PATH", tmp_path / "dataset_categories_map.json")
    monkeypatch.setattr(core_config, "SERIES_COVERS_DIR", covers_dir)
    monkeypatch.setattr(core_config, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(dataset_router, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(dm, "DATASET_CATEGORIES_MAP_PATH", tmp_path / "dataset_categories_map.json")
    monkeypatch.setattr(vault, "VAULT_KEY_PATH", vault_key)
    monkeypatch.setattr(vault, "_CACHED_KEY", None)
    real_has_locked = vault._has_locked_vault_data
    monkeypatch.setattr(
        vault,
        "_has_locked_vault_data",
        lambda cd=None: real_has_locked(captures_dir if cd is None else cd),
    )

    monkeypatch.setattr(dm, "DATASET_ROOT", ds_root)
    monkeypatch.setattr(dm, "RAW_ORGANIZED_ROOT", ds_root / "dataset_raw")
    monkeypatch.setattr(dm, "REC_DIR", ds_root / "ocr_rec")
    monkeypatch.setattr(dm, "REC_CROPS_DIR", ds_root / "ocr_rec" / "crops")
    monkeypatch.setattr(dm, "DET_DIR", ds_root / "ocr_det")
    monkeypatch.setattr(dm, "DET_IMGS_DIR", ds_root / "ocr_det" / "images")
    monkeypatch.setattr(dm, "TR_DIR", ds_root / "translation")
    monkeypatch.setattr(dm, "SAMPLES_INDEX", ds_root / "samples.json")

    monkeypatch.setattr(gdrive_sync, "is_authorized", lambda: False)
    core_library_series._seeded_roots.clear()

    app = FastAPI()
    app.include_router(captures_router.router)
    app.include_router(library_router.router)
    app.include_router(dataset_router.router)
    client = TestClient(app)

    return {
        "client": client,
        "captures_dir": captures_dir,
        "auto_dir": auto_dir,
        "ds_root": ds_root,
        "lib_path": lib_path,
    }


def test_import_category_explicit_and_inherited(cat_env):
    client = cat_env["client"]
    data_url = _make_tiny_png_data_url()

    # 1. Explicit category on first import sets chapter AND series default
    r1 = client.post(
        "/api/chapters/import",
        json={
            "title": "Solo Leveling Ch 1",
            "series": "Solo Leveling",
            "chapter": "1",
            "lang": "kr",
            "category": "action_fantasy",
            "images": [{"data_url": data_url}],
        },
    )
    assert r1.status_code == 200
    assert r1.json()["capture"]["category"] == "action_fantasy"
    assert core_library_series.get_series_category("Solo Leveling") == "action_fantasy"

    # 2. Second import without category inherits series default automatically
    r2 = client.post(
        "/api/chapters/import",
        json={
            "title": "Solo Leveling Ch 2",
            "series": "Solo Leveling",
            "chapter": "2",
            "lang": "kr",
            "images": [{"data_url": data_url}],
        },
    )
    assert r2.status_code == 200
    assert r2.json()["capture"]["category"] == "action_fantasy"

    detail = client.get(f"/api/captures/{r2.json()['folder']}")
    assert detail.status_code == 200
    assert detail.json()["category"] == "action_fantasy"


def test_update_series_and_chapter_category_endpoints(cat_env):
    client = cat_env["client"]
    captures_dir = cat_env["captures_dir"]

    for folder, ch in (("nano_ch1", "1"), ("nano_ch2", "2")):
        d = captures_dir / folder
        d.mkdir(parents=True)
        vault.write_json_locked(
            d / "chapter_info.json",
            {"title": f"Nano Machine Ch {ch}", "series": "Nano Machine", "chapter": ch, "lang": "kr"},
        )

    # Propagate series category to all local chapters
    r_ser = client.put(
        "/api/library/series/category",
        json={"series": "Nano Machine", "category": "murim_cultivation", "apply_to_chapters": True},
    )
    assert r_ser.status_code == 200
    assert r_ser.json()["updated_chapters"] == 2

    # Override a single chapter's category
    r_ch = client.put(
        "/api/captures/nano_ch2/category",
        json={"category": "comedy_parody"},
    )
    assert r_ch.status_code == 200
    assert r_ch.json()["category"] == "comedy_parody"

    caps = {c["folder"]: c for c in client.get("/api/captures").json()["chapters"]}
    assert caps["nano_ch1"]["category"] == "murim_cultivation"
    assert caps["nano_ch2"]["category"] == "comedy_parody"


def test_auto_collector_persists_category_and_progress_counts(cat_env, monkeypatch):
    client = cat_env["client"]
    auto_dir = cat_env["auto_dir"]
    captures_dir = cat_env["captures_dir"]
    ds_root = cat_env["ds_root"]

    # Fake OCR engine for offline auto-collector test
    class _FakeOCR:
        def process_image(self, path, debug_out_path=None):
            return {"image": Path(path).name, "num_bubbles": 2, "bubbles": []}

    monkeypatch.setattr(dataset_router, "get_ocr_engine", lambda *a, **kw: _FakeOCR())

    work_dir = auto_dir / "test_series" / "_work_ch01"
    work_dir.mkdir(parents=True)
    # Use random noise so WebP output exceeds MIN_VALID_ARCHIVE_BYTES (10 KB)
    rng = np.random.default_rng(42)
    img = rng.integers(0, 256, size=(256, 256, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    (work_dir / "001.png").write_bytes(buf.tobytes())

    zip_out = auto_dir / "test_series" / "ch01.zip"
    req = AutoCollectChapterRequest(
        title="Test Series Ch 1",
        url="https://example.com/test/1",
        series="Test Series",
        chapter="1",
        lang="zh",
        category="murim_cultivation",
        auto_stitch=False,
        images=[ImportImageItem(url="https://example.com/001.png")],
    )
    res = dataset_router._auto_collect_ocr_and_compress(work_dir, zip_out, req, "test_series", "ch01")
    assert res["ok"] is True
    assert res["category"] == "murim_cultivation"

    with zipfile.ZipFile(zip_out, "r") as zf:
        meta = json.loads(zf.read("chapter_info.json").decode("utf-8"))
        assert meta["category"] == "murim_cultivation"

    # Also add one categorized and one uncategorized library chapter
    for folder, series, cat, lang in (
        ("lib_action", "Action Hero", "action_fantasy", "kr"),
        ("lib_uncat", "Mystery Uncat", "", "en"),
    ):
        d = captures_dir / folder
        d.mkdir(parents=True)
        vault.write_json_locked(
            d / "chapter_info.json",
            {"title": series, "series": series, "chapter": "1", "lang": lang, "category": cat},
        )

    # Seed one sample in samples.json
    dm.ensure_dataset_dirs()
    (ds_root / "samples.json").write_text(
        json.dumps(
            {
                "samples": [
                    {
                        "id": "s1",
                        "folder": "lib_action",
                        "series": "action_hero",
                        "chapter": "ch01",
                        "category": "action_fantasy",
                        "script": "korean",
                        "text": "안녕",
                    }
                ],
                "det_pages": {},
            }
        ),
        encoding="utf-8",
    )

    prog_res = client.get("/api/dataset/category-progress")
    assert prog_res.status_code == 200
    data = prog_res.json()
    assert data["totals"]["targets"]["total"] == 1300
    assert data["library_matrix"]["action_fantasy"]["chapters"]["kr"] == 1
    assert data["library_matrix"]["action_fantasy"]["series"]["kr"] == 1
    assert data["library_matrix"]["uncategorized"]["chapters"]["en"] == 1
    assert data["totals"]["library"]["uncategorized_chapters"] == 1
    # Dataset includes both samples.json (action_fantasy/kr) and auto-collector zip (murim_cultivation/cn)
    assert data["dataset_matrix"]["action_fantasy"]["chapters"]["kr"] == 1
    assert data["dataset_matrix"]["murim_cultivation"]["chapters"]["cn"] == 1
    assert data["totals"]["dataset"]["chapters"]["total"] == 2


def test_sync_manual_edits_preserves_category(cat_env):
    captures_dir = cat_env["captures_dir"]
    ds_root = cat_env["ds_root"]

    ch_dir = captures_dir / "rofan_ch1"
    ch_dir.mkdir(parents=True)
    vault.write_json_locked(
        ch_dir / "chapter_info.json",
        {
            "title": "Rofan Ch 1",
            "series": "Rofan Story",
            "chapter": "1",
            "lang": "kr",
            "category": "romance_rofan",
        },
    )
    vault.write_json_locked(
        ch_dir / "translated_bubbles.json",
        [
            {
                "image": "001.png",
                "bubbles": [
                    {
                        "id": 1,
                        "text": "사랑해요",
                        "translation": "أحبك",
                        "edited_by": "user",
                        "script": "korean",
                    }
                ],
            }
        ],
    )

    res = dm.sync_manual_edits_to_dataset(captures_dir)
    assert res["ok"] is True
    assert res["exported"] == 1
    lines = (ds_root / "translation" / "pairs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["category"] == "romance_rofan"
    assert rec["src"] == "사랑해요"
    assert rec["ar"] == "أحبك"


def test_auto_collector_prevents_generic_series_folder_collisions(cat_env, monkeypatch):
    client = cat_env["client"]
    auto_dir = cat_env["auto_dir"]
    data_url = _make_tiny_png_data_url()

    class _FakeOCR:
        def process_image(self, path, debug_out_path=None):
            return {"image": Path(path).name, "num_bubbles": 1, "bubbles": []}

    monkeypatch.setattr(dataset_router, "get_ocr_engine", lambda *a, **kw: _FakeOCR())

    # Two distinct Naver titleIds sent with generic series="List" must NOT collide in List/
    r1 = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "List",
            "url": "https://comic.naver.com/webtoon/list?titleId=758150",
            "series": "List",
            "chapter": "1",
            "lang": "kr",
            "auto_stitch": False,
            "images": [{"data_url": data_url}],
        },
    )
    r2 = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "List",
            "url": "https://comic.naver.com/webtoon/detail?titleId=812354&no=1",
            "series": "List",
            "chapter": "1",
            "lang": "kr",
            "auto_stitch": False,
            "images": [{"data_url": data_url}],
        },
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["series"] == "naver_758150"
    assert r2.json()["series"] == "naver_812354"
    assert (auto_dir / "naver_758150" / "ch01.zip").is_file()
    assert (auto_dir / "naver_812354" / "ch01.zip").is_file()
    assert not (auto_dir / "list").exists()
    assert not (auto_dir / "List").exists()

    with zipfile.ZipFile(auto_dir / "naver_758150" / "ch01.zip", "r") as zf:
        meta1 = json.loads(zf.read("chapter_info.json").decode("utf-8"))
        assert meta1["series"] == "naver_758150"

    # Explicit custom series name is preserved
    r3 = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "List",
            "url": "https://comic.naver.com/webtoon/list?titleId=758150",
            "series": "Teenage Mercenary",
            "chapter": "1",
            "lang": "kr",
            "auto_stitch": False,
            "images": [{"data_url": data_url}],
        },
    )
    assert r3.status_code == 200
    assert r3.json()["series"] == "teenage_mercenary"
    assert (auto_dir / "teenage_mercenary" / "ch01.zip").is_file()

    # Non-Naver generic series="index" gets deterministic host+hash folder
    r4 = client.post(
        "/api/auto-collector/process-chapter",
        json={
            "title": "Index",
            "url": "https://example.com/webtoon/index",
            "series": "index",
            "chapter": "1",
            "lang": "en",
            "auto_stitch": False,
            "images": [{"data_url": data_url}],
        },
    )
    assert r4.status_code == 200
    slug4 = r4.json()["series"]
    assert slug4.startswith("example_")
    assert slug4 != "index"
    assert (auto_dir / slug4 / "ch01.zip").is_file()


def _make_valid_zip(zip_path: Path, meta: dict, extra_files: dict | None = None) -> bytes:
    """Create a valid ZIP >= 10 KB with chapter_info.json and a padded image payload."""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    pad_bytes = b"\x00" * (12 * 1024)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("images/001.webp", pad_bytes)
        zf.writestr("chapter_info.json", json.dumps(meta, ensure_ascii=False))
        for fname, content in (extra_files or {}).items():
            zf.writestr(fname, content)
    return zip_path.read_bytes()


def test_recursive_scan_dedupe_lang_inference_and_skip_junk(cat_env):
    client = cat_env["client"]
    auto_dir = cat_env["auto_dir"]

    # Direct root demo/ch01.zip (kr, should win dedupe over v1/kr_demo/ch01.zip)
    _make_valid_zip(
        auto_dir / "demo" / "ch01.zip",
        {"series": "Demo", "chapter": "1", "lang": "korean", "category": "action_fantasy"},
    )
    # v1/kr_demo/ch01.zip (same series, same lang='kr', same ch01 -> dropped)
    _make_valid_zip(
        auto_dir / "v1" / "kr_demo" / "ch01.zip",
        {"series": "kr_demo", "chapter": "1", "lang": "korean", "category": ""},
    )
    # v1/en_demo/ch01.zip (same series, different lang='en' -> counted separately!)
    _make_valid_zip(
        auto_dir / "v1" / "en_demo" / "ch01.zip",
        {"series": "en_demo", "chapter": "1", "lang": "ch", "category": ""},
    )
    # v1/en_demo/ch02.zip (unique chapter -> included as EN, uncategorized)
    _make_valid_zip(
        auto_dir / "v1" / "en_demo" / "ch02.zip",
        {"series": "en_demo", "chapter": "2", "lang": "ch", "category": ""},
    )
    # Junk tiny ZIP (< 10 KB) -> skipped
    junk_dir = auto_dir / "junk_series"
    junk_dir.mkdir(parents=True)
    with zipfile.ZipFile(junk_dir / "ch01.zip", "w") as zf:
        zf.writestr("chapter_info.json", json.dumps({"series": "Junk", "chapter": "1"}))
    # Corrupt BadZipFile (>= 10 KB) -> skipped
    bad_zip = junk_dir / "ch02.zip"
    bad_zip.write_bytes(b"NOT_A_ZIP" * 2000)

    res = client.get("/api/dataset/category-progress")
    assert res.status_code == 200
    data = res.json()
    ds = data["totals"]["dataset"]
    assert data["skipped_invalid_zips"] == 2
    assert ds["skipped_invalid_zips"] == 2
    assert ds["chapters"]["total"] == 3
    assert ds["chapters"]["kr"] == 1
    assert ds["chapters"]["en"] == 2
    assert ds["classified_chapters"] == 1
    assert ds["uncategorized_chapters"] == 2
    # Ensure direct root won dedupe for kr ch01
    action_items = data["dataset_series_by_category"]["action_fantasy"]
    assert len(action_items) == 1
    assert action_items[0]["dir_rel"] == "demo"
    assert action_items[0]["from_v1"] is False
    # Ensure v1/en_demo (ch01 + ch02) is grouped under uncategorized with from_v1=True & lang='en'
    uncat_items = data["dataset_series_by_category"]["uncategorized"]
    assert len(uncat_items) == 1
    assert uncat_items[0]["dir_rel"] == "v1/en_demo"
    assert uncat_items[0]["from_v1"] is True
    assert uncat_items[0]["lang"] == "en"
    assert uncat_items[0]["chapters"] == 2


def test_tag_v1_writes_sidecar_only_and_never_touches_zip(cat_env):
    client = cat_env["client"]
    auto_dir = cat_env["auto_dir"]
    v1_zip = auto_dir / "v1" / "en_alpha" / "ch01.zip"
    orig_bytes = _make_valid_zip(
        v1_zip,
        {"series": "en_alpha", "chapter": "1", "lang": "ch", "category": ""},
    )
    orig_stat = v1_zip.stat()

    res = client.put(
        "/api/dataset/auto-series/category",
        json={"dir_rels": ["v1/en_alpha"], "category": "thriller_scifi"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["updated_v1_series"] == 1
    assert body["updated_zips"] == 0
    assert body["progress"]["dataset_matrix"]["thriller_scifi"]["chapters"]["en"] == 1
    assert body["progress"]["totals"]["dataset"]["classified_chapters"] == 1
    assert body["progress"]["totals"]["dataset"]["uncategorized_chapters"] == 0

    # Sidecar written as manual override
    smap = json.loads(dm.DATASET_CATEGORIES_MAP_PATH.read_text(encoding="utf-8"))
    assert smap["entries"]["v1/en_alpha"]["category"] == "thriller_scifi"
    assert smap["entries"]["v1/en_alpha"]["source"] == "manual"

    # v1/ ZIP MUST be byte-for-byte unchanged
    after_stat = v1_zip.stat()
    assert after_stat.st_size == orig_stat.st_size
    assert after_stat.st_mtime_ns == orig_stat.st_mtime_ns
    assert v1_zip.read_bytes() == orig_bytes


def test_tag_direct_series_updates_zip_atomically_and_preserves_images(cat_env):
    client = cat_env["client"]
    auto_dir = cat_env["auto_dir"]
    direct_zip = auto_dir / "beta_series" / "ch01.zip"
    _make_valid_zip(
        direct_zip,
        {"series": "Beta Series", "chapter": "1", "lang": "korean", "total_bubbles": 42, "category": ""},
        extra_files={"ocr_bubbles.json": "[]"},
    )
    with zipfile.ZipFile(direct_zip, "r") as zf:
        orig_img = zf.read("images/001.webp")

    res = client.put(
        "/api/dataset/auto-series/category",
        json={"dir_rels": ["beta_series"], "category": "murim_cultivation"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["updated_direct_series"] == 1
    assert body["updated_zips"] == 1
    assert body["progress"]["dataset_matrix"]["murim_cultivation"]["chapters"]["kr"] == 1

    with zipfile.ZipFile(direct_zip, "r") as zf:
        meta = json.loads(zf.read("chapter_info.json").decode("utf-8"))
        assert meta["category"] == "murim_cultivation"
        assert meta["total_bubbles"] == 42
        assert zf.read("images/001.webp") == orig_img
        assert zf.read("ocr_bubbles.json") == b"[]"
