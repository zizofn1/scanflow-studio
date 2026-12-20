"""Focused offline tests for Batch G2 (FEAT-05 & FEAT-07).

All tests use tmp_path and monkeypatching so live data/, tm_cache.json, and
models_ov/ are never mutated.
"""

import hashlib
import io
import json
import zipfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import translator as tr
import vault
from routers import settings as settings_router


def _make_img(path: Path, size=(64, 64), color=(80, 120, 160), fmt="PNG") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format=fmt)
    return path.read_bytes()


def _make_app() -> TestClient:
    app = FastAPI()
    app.include_router(settings_router.router)
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Backup ZIP export & SHA-256 manifest verification + exclusions (FEAT-05)
# ---------------------------------------------------------------------------

def test_backup_export_zip_manifest_and_exclusions(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    gloss_dir = tmp_path / "glossaries"
    (gloss_dir / "private").mkdir(parents=True)

    vault_key = data_dir / ".vault_key"
    settings_json = data_dir / "settings.json"
    root_glossary = tmp_path / "glossary.json"
    catalog_tags = data_dir / "catalog_tags.json"
    discover_sources = data_dir / "discover_sources.json"
    chapters_index = data_dir / "chapters_index.json"
    library_series = data_dir / "library_series.json"
    reading_state = data_dir / "reading_state.json"

    vault_key.write_text("SECRET_TEST_KEY_12345678901234567890", encoding="utf-8")
    settings_json.write_text(json.dumps({"llm_profile": "turbo"}), encoding="utf-8")
    root_glossary.write_text(json.dumps({"Hero": "بطل"}), encoding="utf-8")
    catalog_tags.write_text(json.dumps({"s1": "fav"}), encoding="utf-8")
    discover_sources.write_text(json.dumps([]), encoding="utf-8")
    chapters_index.write_text(json.dumps({"ch1": {}}), encoding="utf-8")
    library_series.write_text(json.dumps([]), encoding="utf-8")
    reading_state.write_text(json.dumps({"progress": {}}), encoding="utf-8")
    (gloss_dir / "public.json").write_text(json.dumps({"A": "أ"}), encoding="utf-8")
    (gloss_dir / "private" / "secret.json").write_text(json.dumps({"B": "ب"}), encoding="utf-8")
    (gloss_dir / "ignore.tmp").write_text("temp", encoding="utf-8")

    # Heavy dirs that must NEVER appear in the backup ZIP
    for heavy in (
        data_dir / "captures" / "ch1" / "chapter_vault.sflow",
        data_dir / "auto_dataset" / "a.zip",
        data_dir / "training_dataset" / "b.png",
        tmp_path / "models" / "model.gguf",
        tmp_path / "models_ov" / "model_fp16.bin",
    ):
        heavy.parent.mkdir(parents=True, exist_ok=True)
        heavy.write_bytes(b"HEAVY_DATA")

    monkeypatch.setattr(settings_router, "VAULT_KEY_PATH", vault_key)
    monkeypatch.setattr(settings_router, "SETTINGS_PATH", settings_json)
    monkeypatch.setattr(settings_router, "ROOT_GLOSSARY_PATH", root_glossary)
    monkeypatch.setattr(settings_router, "GLOSSARIES_DIR", gloss_dir)
    monkeypatch.setattr(settings_router, "CATALOG_TAGS_PATH", catalog_tags)
    monkeypatch.setattr(settings_router, "DISCOVER_SOURCES_PATH", discover_sources)
    monkeypatch.setattr(settings_router, "CHAPTERS_INDEX_PATH", chapters_index)
    monkeypatch.setattr(settings_router, "LIBRARY_SERIES_PATH", library_series)
    monkeypatch.setattr(settings_router, "READING_STATE_PATH", reading_state)

    client = _make_app()
    resp = client.get("/api/settings/backup/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert "scanflow_backup_" in resp.headers.get("content-disposition", "")

    with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        expected = {
            "data/.vault_key",
            "data/settings.json",
            "glossary.json",
            "data/catalog_tags.json",
            "data/discover_sources.json",
            "data/chapters_index.json",
            "data/library_series.json",
            "data/reading_state.json",
            "glossaries/public.json",
            "glossaries/private/secret.json",
        }
        assert expected.issubset(names)
        assert "glossaries/ignore.tmp" not in names

        for forbidden_prefix in (
            "data/captures/",
            "data/auto_dataset/",
            "data/training_dataset/",
            "models/",
            "models_ov/",
        ):
            assert not any(n.startswith(forbidden_prefix) for n in names)

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["file_count"] == len(expected)
        for entry in manifest["files"]:
            raw = zf.read(entry["path"])
            assert entry["size_bytes"] == len(raw)
            assert entry["sha256"] == hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# 2. TM Cache backward compat, search, single delete & purge (FEAT-05)
# ---------------------------------------------------------------------------

def test_tm_cache_backward_compat_and_crud_endpoints(tmp_path, monkeypatch):
    legacy_path = tmp_path / "legacy_tm_cache.json"
    tm_path = tmp_path / "data" / "cache" / "tm_cache.json"
    tm_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tr, "LEGACY_TM_CACHE_PATH", str(legacy_path))
    monkeypatch.setattr(tr, "DEFAULT_TM_CACHE_PATH", str(tm_path))

    k_legacy = "leg001"
    k_turbo = tr.tm_key("en", "Hello hero", model="Hy-MT3-1.8B")
    k_quality = tr.tm_key("kr", "안녕하세요", model="Hy-MT3-7B")
    k_quality_2 = tr.tm_key("en", "Wait for me", model="Hy-MT3-7B")

    initial = {
        k_legacy: "ترجمة قديمة",
        k_turbo: tr.make_tm_entry("Hello hero", "مرحبا أيها البطل", lang="en", model="Hy-MT3-1.8B"),
        k_quality: tr.make_tm_entry("안녕하세요", "مرحبا", lang="kr", model="Hy-MT3-7B"),
        k_quality_2: tr.make_tm_entry("Wait for me", "انتظرني", lang="en", model="Hy-MT3-7B"),
    }
    tm_path.write_text(json.dumps(initial, ensure_ascii=False), encoding="utf-8")

    # Verify translator.translate_one_instrumented reads legacy & rich entries and writes rich dict
    class FakePool:
        def __init__(self):
            self.calls = 0

        def post_json(self, path, payload):
            self.calls += 1
            return {"choices": [{"message": {"content": "جديد"}}], "usage": {}, "timings": {}}

    pool = FakePool()
    mem = dict(initial)
    hit_rich = tr.translate_one_instrumented(
        pool, 0, "Hello hero", [], "en", False, 120, None, mem, None, model="Hy-MT3-1.8B"
    )
    assert hit_rich["cache_hit"] is True
    assert hit_rich["ar"] == "مرحبا أيها البطل"
    assert pool.calls == 0

    miss = tr.translate_one_instrumented(
        pool, 1, "New line", [], "en", False, 120, None, mem, None, model="Hy-MT3-1.8B"
    )
    assert miss["cache_hit"] is False
    new_key = tr.tm_key("en", "New line", model="Hy-MT3-1.8B")
    assert isinstance(mem[new_key], dict)
    assert mem[new_key]["src"] == "New line"
    assert mem[new_key]["ar"] == "جديد"
    assert mem[new_key]["lang"] == "en"
    assert mem[new_key]["model"] == "Hy-MT3-1.8B"
    assert mem[new_key]["updated_at"]

    client = _make_app()

    # Summary + pagination
    r = client.get("/api/settings/tm-cache?limit=2&offset=0")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 4
    assert body["filtered_total"] == 4
    assert body["legacy_untagged_count"] == 1
    assert body["models"] == {"Hy-MT3-7B": 2, "Hy-MT3-1.8B": 1}
    assert body["size_bytes"] > 0
    assert len(body["entries"]) == 2

    # Search by src / ar
    r_q = client.get("/api/settings/tm-cache?q=انتظرني")
    assert r_q.status_code == 200
    assert r_q.json()["filtered_total"] == 1
    assert r_q.json()["entries"][0]["key"] == k_quality_2

    # Filter legacy
    r_leg = client.get("/api/settings/tm-cache?model=__legacy__")
    assert r_leg.status_code == 200
    assert r_leg.json()["filtered_total"] == 1
    assert r_leg.json()["entries"][0]["key"] == k_legacy
    assert r_leg.json()["entries"][0]["legacy"] is True

    # Filter by model
    r_m = client.get("/api/settings/tm-cache?model=Hy-MT3-7B")
    assert r_m.status_code == 200
    assert r_m.json()["filtered_total"] == 2

    # Single delete + 404 on missing
    r_del = client.delete(f"/api/settings/tm-cache/{k_quality_2}")
    assert r_del.status_code == 200
    assert client.delete(f"/api/settings/tm-cache/{k_quality_2}").status_code == 404
    assert client.get("/api/settings/tm-cache").json()["total"] == 3

    # Purge by model
    r_pm = client.post("/api/settings/tm-cache/purge", json={"mode": "model", "model": "Hy-MT3-7B"})
    assert r_pm.status_code == 200
    assert r_pm.json()["removed"] == 1
    assert r_pm.json()["remaining"] == 2

    # Purge legacy
    r_pl = client.post("/api/settings/tm-cache/purge", json={"mode": "legacy"})
    assert r_pl.status_code == 200
    assert r_pl.json()["removed"] == 1
    assert r_pl.json()["remaining"] == 1

    # Purge all
    r_pa = client.post("/api/settings/tm-cache/purge", json={"mode": "all"})
    assert r_pa.status_code == 200
    assert r_pa.json()["removed"] == 1
    assert r_pa.json()["remaining"] == 0


# ---------------------------------------------------------------------------
# 3. Storage breakdown & compact-vaults dry-run + execute (FEAT-07)
# ---------------------------------------------------------------------------

def test_storage_breakdown_and_compact_vaults_dry_run_and_execute(tmp_path, monkeypatch):
    captures_dir = tmp_path / "captures"
    ch_dir = captures_dir / "ch_compact"
    ch_dir.mkdir(parents=True)

    # Create cover, redundant root raw slices, prepared/, translated/, and verified ocr_bubbles.json
    _make_img(ch_dir / "cover.jpg", size=(64, 64), color=(10, 20, 30), fmt="JPEG")
    _make_img(ch_dir / "001.png", size=(128, 128), color=(200, 100, 50), fmt="PNG")
    _make_img(ch_dir / "002.png", size=(128, 128), color=(50, 150, 200), fmt="PNG")
    _make_img(ch_dir / "prepared" / "001.webp", size=(64, 64), color=(80, 90, 100), fmt="WEBP")
    _make_img(ch_dir / "translated" / "001.webp", size=(64, 64), color=(120, 130, 140), fmt="WEBP")
    (ch_dir / "ocr_bubbles.json").write_text(
        json.dumps([{"image": "001.webp", "bubbles": []}], ensure_ascii=False),
        encoding="utf-8",
    )

    # Pack keeping root raw slices so we simulate a legacy bloated vault
    vault.pack_chapter_vault(ch_dir, drop_root_raw_if_prepared=False)
    before_names = set(vault.list_vault_files(ch_dir))
    assert {"cover.jpg", "001.webp", "002.webp", "prepared/001.webp", "translated/001.webp"}.issubset(before_names) or {
        "cover.jpg",
        "001.png",
        "002.png",
        "prepared/001.webp",
        "translated/001.webp",
    }.issubset(before_names)

    # Other breakdown dirs
    ov_dir = tmp_path / "models_ov"
    ov_cache = ov_dir / "ov_cache"
    ov_cache.mkdir(parents=True)
    (ov_cache / "dead.cl_cache").write_bytes(b"X" * 100)
    (ov_cache / "cpu.blob").write_bytes(b"Y" * 200)

    auto_dir = tmp_path / "auto_dataset"
    auto_dir.mkdir()
    (auto_dir / "s.zip").write_bytes(b"Z" * 50)

    train_dir = tmp_path / "training_dataset"
    train_dir.mkdir()
    (train_dir / "t.png").write_bytes(b"T" * 60)

    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()
    (thumbs_dir / "th.webp").write_bytes(b"W" * 40)

    jobs_state = tmp_path / "jobs_state.json"
    jobs_state.write_text("{}", encoding="utf-8")

    legacy_tm = tmp_path / "legacy_tm_cache.json"
    tm_path = tmp_path / "tm_cache.json"
    tm_path.write_text(json.dumps({"k1": "v1"}), encoding="utf-8")

    monkeypatch.setattr(settings_router, "CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(settings_router, "OV_MODELS_DIR", ov_dir)
    monkeypatch.setattr(settings_router, "AUTO_DATASET_DIR", auto_dir)
    monkeypatch.setattr(settings_router, "DATASET_DIR", train_dir)
    monkeypatch.setattr(settings_router, "THUMBS_CACHE_DIR", thumbs_dir)
    monkeypatch.setattr(settings_router, "JOBS_STATE_PATH", jobs_state)
    monkeypatch.setattr(settings_router, "invalidate_captures_cache", lambda *a, **kw: None)
    monkeypatch.setattr(settings_router, "is_any_pipeline_job_active", lambda: False)
    monkeypatch.setattr("core.storage.CAPTURES_DIR", captures_dir)
    monkeypatch.setattr("core.pipeline.typeset_stage.CAPTURES_DIR", captures_dir)
    monkeypatch.setattr(tr, "LEGACY_TM_CACHE_PATH", str(legacy_tm))
    monkeypatch.setattr(tr, "DEFAULT_TM_CACHE_PATH", str(tm_path))

    client = _make_app()

    # Check expanded storage breakdown
    r_st = client.get("/api/settings/storage")
    assert r_st.status_code == 200
    st = r_st.json()
    assert "total_bytes" in st  # backward compatible
    bd = st["breakdown"]
    assert bd["captures"]["compactable_chapters"] == 1
    assert bd["captures"]["reclaimable_raw_bytes"] > 0
    assert bd["ov_cache"]["dead_cl_cache_count"] == 1
    assert bd["ov_cache"]["dead_cl_cache_bytes"] == 100
    assert bd["ov_cache"]["blob_count"] == 1
    assert bd["auto_dataset"]["bytes"] == 50
    assert bd["training_dataset"]["bytes"] == 60
    assert bd["thumbs_cache"]["bytes"] == 40
    assert bd["jobs_state"]["exists"] is True
    assert bd["tm_cache"]["entries"] == 1

    # Dry-run must NOT mutate vault
    r_dry = client.post("/api/settings/storage/compact-vaults?dry_run=true")
    assert r_dry.status_code == 200
    dry = r_dry.json()
    assert dry["dry_run"] is True
    assert dry["chapters_count"] == 1
    assert dry["redundant_files"] == 2
    assert dry["reclaimable_bytes"] > 0
    assert set(vault.list_vault_files(ch_dir)) == before_names

    # Execute must drop root raw slices and preserve cover.*, prepared/, translated/
    r_exec = client.post("/api/settings/storage/compact-vaults?dry_run=false")
    assert r_exec.status_code == 200
    ex = r_exec.json()
    assert ex["dry_run"] is False
    assert ex["chapters_count"] == 1
    assert ex["removed_files"] == 2
    assert ex["reclaimed_bytes"] > 0

    after_names = set(vault.list_vault_files(ch_dir))
    assert "cover.jpg" in after_names
    assert "prepared/001.webp" in after_names
    assert "translated/001.webp" in after_names
    assert not any("/" not in n and Path(n).stem in ("001", "002") for n in after_names)


# ---------------------------------------------------------------------------
# 4. prune-ov-cache dry-run + execute preserves .xml/.bin/.blob (FEAT-07)
# ---------------------------------------------------------------------------

def test_prune_ov_cache_dry_run_and_execute_preserves_ir_and_blobs(tmp_path, monkeypatch):
    ov_dir = tmp_path / "models_ov"
    ov_cache = ov_dir / "ov_cache"
    ov_cache.mkdir(parents=True)

    xml_f = ov_dir / "model_fp16.xml"
    bin_f = ov_dir / "model_fp16.bin"
    blob_f = ov_cache / "cpu.blob"
    cl_1 = ov_cache / "a.cl_cache"
    cl_2 = ov_cache / "b.cl_cache"

    xml_f.write_bytes(b"<xml/>")
    bin_f.write_bytes(b"BIN_WEIGHTS")
    blob_f.write_bytes(b"CPU_BLOB")
    cl_1.write_bytes(b"1" * 128)
    cl_2.write_bytes(b"2" * 256)

    monkeypatch.setattr(settings_router, "OV_MODELS_DIR", ov_dir)

    client = _make_app()

    # Dry-run
    r_dry = client.post("/api/settings/storage/prune-ov-cache?dry_run=true")
    assert r_dry.status_code == 200
    dry = r_dry.json()
    assert dry["dry_run"] is True
    assert dry["removed_files"] == 2
    assert dry["freed_bytes"] == 384
    assert cl_1.exists() and cl_2.exists()

    # Execute
    r_exec = client.post("/api/settings/storage/prune-ov-cache?dry_run=false")
    assert r_exec.status_code == 200
    ex = r_exec.json()
    assert ex["dry_run"] is False
    assert ex["removed_files"] == 2
    assert ex["freed_bytes"] == 384

    assert not cl_1.exists()
    assert not cl_2.exists()
    assert xml_f.exists()
    assert bin_f.exists()
    assert blob_f.exists()
