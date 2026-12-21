"""Core configuration, paths, and constants for ScanFlow Studio."""

import os
import re
from pathlib import Path

import dataset_manager as dm

ARCHIVED_JSON_DIR = Path("data") / "training_data" / "archived_chapters"
PURGE_AFTER_SECONDS = 3 * 86400  # 3 days after confirmed read

CAPTURES_DIR = Path("data") / "captures"
AUTO_DATASET_DIR = Path("data") / "auto_dataset"
DATASET_DIR = dm.DATASET_ROOT
GLOSSARIES_DIR = Path("glossaries")
PRIVATE_GLOSSARIES_DIR = GLOSSARIES_DIR / "private"
FRONTEND_DIR = Path("frontend")
FRONTEND_DIST_DIR = FRONTEND_DIR / "dist"

DISCOVER_SOURCES_PATH = Path("data") / "discover_sources.json"
CHAPTERS_INDEX_PATH = Path("data") / "chapters_index.json"
CATALOG_TAGS_PATH = Path("data") / "catalog_tags.json"
SITE_HEALTH_PATH = Path("data") / "site_health.json"
SETTINGS_PATH = Path("data") / "settings.json"
READING_STATE_PATH = Path("data") / "reading_state.json"
LIBRARY_SERIES_PATH = Path("data") / "library_series.json"
DATASET_CATEGORIES_MAP_PATH = Path("data") / "dataset_categories_map.json"
AUTO_DATASET_DRIVE_INDEX_PATH = Path("data") / "auto_dataset_drive_index.json"
SERIES_COVERS_DIR = Path("data") / "series_covers"
CHAPTERS_CACHE_DIR = Path("data") / "cache" / "chapters"
THUMBS_CACHE_DIR = Path("data") / "cache" / "thumbs"
CHAPTERS_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours

LLAMA_SERVER_URL = os.environ.get("LLAMA_SERVER_URL", "http://127.0.0.1:8080")
VALID_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

AD_RE = re.compile(
    r"(logo|avatar|icon|favicon|banner|discord|patreon|ads|doubleclick|gravatar|emoji|spinner|loading|bg_transparency|blank\.gif|pixel\.gif|\.svg|/cover/|cover\.mihumh\.top|api\.qrserver\.com|apk\.mihumh\.top)",
    re.I,
)

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
