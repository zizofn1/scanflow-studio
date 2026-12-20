"""Global pytest fixtures ensuring tests NEVER mutate live data/ files."""

import pytest

import core.config as core_config
import core.library_series as library_series
import core.pipeline.progress as pipeline_progress
import core.reading_state as reading_state
import routers.captures as routers_captures
import routers.catalog as routers_catalog


@pytest.fixture(autouse=True)
def _isolate_live_data(monkeypatch, tmp_path):
    """Redirect all mutable data/ paths into a per-test tmp_path directory."""
    lib_path = tmp_path / "library_series.json"
    covers_dir = tmp_path / "series_covers"
    reading_path = tmp_path / "reading_state.json"
    settings_path = tmp_path / "settings.json"
    catalog_tags_path = tmp_path / "catalog_tags.json"
    jobs_state_path = tmp_path / "jobs_state.json"
    captures_dir = tmp_path / "captures"
    thumbs_dir = tmp_path / "thumbs"

    # Never spawn a real llama-server during tests
    monkeypatch.setenv("SCANFLOW_AUTO_START_LLM", "0")

    # Redirect core.config paths dynamically
    monkeypatch.setattr(core_config, "LIBRARY_SERIES_PATH", lib_path, raising=False)
    monkeypatch.setattr(core_config, "SERIES_COVERS_DIR", covers_dir, raising=False)
    monkeypatch.setattr(core_config, "READING_STATE_PATH", reading_path, raising=False)
    monkeypatch.setattr(core_config, "SETTINGS_PATH", settings_path, raising=False)
    monkeypatch.setattr(core_config, "CATALOG_TAGS_PATH", catalog_tags_path, raising=False)
    monkeypatch.setattr(core_config, "JOBS_STATE_PATH", jobs_state_path, raising=False)
    monkeypatch.setattr(core_config, "CAPTURES_DIR", captures_dir, raising=False)
    monkeypatch.setattr(core_config, "THUMBS_CACHE_DIR", thumbs_dir, raising=False)

    # Redirect module-level references that may have been imported by value
    monkeypatch.setattr(library_series, "LIBRARY_SERIES_PATH", lib_path, raising=False)
    monkeypatch.setattr(library_series, "SERIES_COVERS_DIR", covers_dir, raising=False)
    monkeypatch.setattr(reading_state, "READING_STATE_PATH", reading_path, raising=False)
    monkeypatch.setattr(routers_catalog, "CATALOG_TAGS_PATH", catalog_tags_path, raising=False)
    monkeypatch.setattr(routers_catalog, "CAPTURES_DIR", captures_dir, raising=False)
    monkeypatch.setattr(routers_captures, "CAPTURES_DIR", captures_dir, raising=False)
    monkeypatch.setattr(routers_captures, "THUMBS_CACHE_DIR", thumbs_dir, raising=False)
    monkeypatch.setattr(pipeline_progress, "JOBS_STATE_PATH", jobs_state_path, raising=False)

    # Clear cached seeded roots so each test starts with a clean registry view
    library_series._seeded_roots.clear()
    yield
