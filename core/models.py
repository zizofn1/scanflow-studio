"""Pydantic request schemas and canonical language resolution shared across routers."""

from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, field_validator

from core.categories import normalize_category
from core.config import LLAMA_SERVER_URL


class LangEnum(str, Enum):
    KR = "kr"
    ZH = "zh"
    EN = "en"
    AUTO = "auto"


_LANG_ALIASES: dict[str, LangEnum] = {
    "kr": LangEnum.KR,
    "ko": LangEnum.KR,
    "kor": LangEnum.KR,
    "korean": LangEnum.KR,
    "zh": LangEnum.ZH,
    "cn": LangEnum.ZH,
    "ch": LangEnum.ZH,
    "chinese": LangEnum.ZH,
    "zh-hant": LangEnum.ZH,
    "zh-hans": LangEnum.ZH,
    "en": LangEnum.EN,
    "eng": LangEnum.EN,
    "english": LangEnum.EN,
}

_OCR_LANG_MAP: dict[LangEnum, str] = {
    LangEnum.KR: "korean",
    LangEnum.ZH: "ch",
    LangEnum.EN: "en",
}

VALID_GLOSSARY_MODES = ("off", "before", "after")


def normalize_glossary_mode(value: object) -> Optional[str]:
    if value is None:
        return None
    norm = str(value).strip().lower()
    if not norm:
        return None
    if norm not in VALID_GLOSSARY_MODES:
        raise ValueError(f"Unsupported glossary_mode: {value!r}. Expected one of: off, before, after")
    return norm


def resolve_glossary_mode(auto_glossary: bool = False, glossary_mode: Optional[str] = None) -> str:
    norm = normalize_glossary_mode(glossary_mode)
    if norm in VALID_GLOSSARY_MODES:
        return norm
    return "before" if auto_glossary else "off"

_TRANSLATOR_LANG_MAP: dict[LangEnum, str] = {
    LangEnum.KR: "kr",
    LangEnum.ZH: "cn",
    LangEnum.EN: "en",
}

_DISPLAY_LANG_MAP: dict[LangEnum, str] = {
    LangEnum.KR: "KR",
    LangEnum.ZH: "ZH",
    LangEnum.EN: "EN",
}


def resolve_lang(value: object, *, allow_auto: bool = False) -> LangEnum:
    """Resolve a language token to a canonical LangEnum, rejecting invalid/ambiguous values."""
    if isinstance(value, LangEnum):
        if value is LangEnum.AUTO and not allow_auto:
            raise ValueError("Language 'auto' is not allowed here; specify one of: kr, zh, en")
        return value
    if not isinstance(value, str) or not value.strip():
        allowed = "kr, zh, en, auto" if allow_auto else "kr, zh, en"
        raise ValueError(f"Invalid or empty language value: {value!r}. Expected one of: {allowed}")
    norm = value.strip().lower()
    if norm == "auto":
        if allow_auto:
            return LangEnum.AUTO
        raise ValueError("Language 'auto' is not allowed here; specify one of: kr, zh, en")
    if norm in _LANG_ALIASES:
        return _LANG_ALIASES[norm]
    allowed = "kr, zh, en, auto" if allow_auto else "kr, zh, en"
    raise ValueError(f"Unsupported or ambiguous language: {value!r}. Expected one of: {allowed}")


def to_ocr_lang(value: object) -> str:
    return _OCR_LANG_MAP[resolve_lang(value, allow_auto=False)]


def to_translator_lang(value: object) -> str:
    return _TRANSLATOR_LANG_MAP[resolve_lang(value, allow_auto=False)]


def to_display_lang(value: object) -> str:
    return _DISPLAY_LANG_MAP[resolve_lang(value, allow_auto=False)]


class CapturePayload(BaseModel):
    chapter_folder: str
    title: str = ""
    url: str = ""
    source_url: str = ""
    series: str = ""
    chapter: str = ""
    cover_url: str = ""
    category: str = ""
    lang: LangEnum = LangEnum.KR
    slice_index: int = 1
    filename: str
    width: Optional[int] = None
    height: Optional[int] = None
    expected_count: Optional[int] = None
    total_images: Optional[int] = None
    image_data_url: str

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=False)

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, v: object) -> str:
        return normalize_category(v, strict=True)


class ImportImageItem(BaseModel):
    url: str = ""
    data_url: Optional[str] = None


class ImportChapterRequest(BaseModel):
    title: str = "Imported Chapter"
    url: str = ""
    referer: str = ""
    lang: LangEnum = LangEnum.KR
    series: str = ""
    chapter: str = ""
    cover_url: str = ""
    category: str = ""
    images: List[ImportImageItem]

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=False)

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, v: object) -> str:
        return normalize_category(v, strict=True)


class ReimportChapterImagesRequest(BaseModel):
    images: List[ImportImageItem]
    referer: str = ""
    chapter_url: str = ""
    cover_url: str = ""

    @field_validator("images", mode="before")
    @classmethod
    def _coerce_images(cls, v: object) -> object:
        if isinstance(v, list):
            coerced = []
            for item in v:
                if isinstance(item, str):
                    s = item.strip()
                    if s.startswith("data:"):
                        coerced.append({"data_url": s})
                    else:
                        coerced.append({"url": s})
                else:
                    coerced.append(item)
            return coerced
        return v


class OCRRequest(BaseModel):
    folder: str
    lang: LangEnum = LangEnum.AUTO
    auto_stitch: bool = True
    slice_height: int = 2500
    overlap: int = 200
    min_score: float = 0.65
    overwrite_manual_edits: bool = False

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=True)


class OCRBatchRequest(BaseModel):
    folders: List[str]
    lang: LangEnum = LangEnum.AUTO
    auto_stitch: bool = True
    workers: int = 3
    overwrite_manual_edits: bool = False

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=True)


class TranslateRequest(BaseModel):
    folder: str
    lang: LangEnum = LangEnum.AUTO
    series: Optional[str] = None
    server: str = LLAMA_SERVER_URL
    workers: Optional[int] = None
    ctx_window: int = 1
    glossary_path: Optional[str] = None
    overwrite_manual_edits: bool = False
    flagged_only: bool = False
    bypass_tm_cache: bool = False
    repair_from_prev: bool = False

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=True)


class TypesetRequest(BaseModel):
    folder: str


class BubblesUpdateRequest(BaseModel):
    pages: List[dict]


class DatasetCollectRequest(BaseModel):
    folder: str
    page_idx: Optional[int] = None
    bubble_idx: Optional[int] = None
    pages: Optional[List[dict]] = None
    auto_ocr: bool = True
    lang: LangEnum = LangEnum.KR
    auto_stitch: bool = True

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=True)


class DatasetSampleUpdateRequest(BaseModel):
    text: Optional[str] = None
    ground_truth: Optional[str] = None
    translation: Optional[str] = None
    verified: Optional[bool] = None


class AutoCollectChapterRequest(BaseModel):
    title: str = "Chapter"
    url: str = ""
    series: str = ""
    chapter: str = "01"
    lang: LangEnum = LangEnum.KR
    category: str = ""
    auto_stitch: bool = True
    webp_quality: int = 80
    skip_existing: bool = True
    offload_to_drive: Optional[bool] = None
    images: List[ImportImageItem] = []

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=False)

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, v: object) -> str:
        return normalize_category(v, strict=True)


class ChapterCategoryUpdateRequest(BaseModel):
    category: str = ""

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, v: object) -> str:
        return normalize_category(v, strict=True)


class SeriesCategoryUpdateRequest(BaseModel):
    series: str
    category: str = ""
    apply_to_chapters: bool = True

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, v: object) -> str:
        return normalize_category(v, strict=True)


class AutoSeriesCategoryUpdateRequest(BaseModel):
    dir_rels: List[str] = []
    series_keys: List[str] = []
    category: str = ""

    @field_validator("category", mode="before")
    @classmethod
    def _validate_category(cls, v: object) -> str:
        return normalize_category(v, strict=True)


class PipelineJobRequest(BaseModel):
    folder: str
    lang: LangEnum = LangEnum.KR
    series: Optional[str] = None
    auto_stitch: bool = True
    run_ocr: bool = True
    run_translate: bool = True
    run_typeset: bool = True
    stream_pages: bool = True
    resume: bool = False
    reset_existing: bool = False
    ctx_window: int = 1
    workers: Optional[int] = None
    overwrite_manual_edits: bool = False
    flagged_only: bool = False
    bypass_tm_cache: bool = False
    repair_from_prev: bool = False
    auto_glossary: bool = False
    glossary_mode: Optional[str] = None

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=True)

    @field_validator("glossary_mode", mode="before")
    @classmethod
    def _validate_glossary_mode(cls, v: object) -> Optional[str]:
        return normalize_glossary_mode(v)


class SeriesPipelineRequest(BaseModel):
    folders: List[str]
    series: Optional[str] = None
    lang: LangEnum = LangEnum.AUTO
    auto_stitch: bool = True
    resume: bool = True
    ctx_window: int = 1
    workers: Optional[int] = None
    overwrite_manual_edits: bool = False
    auto_glossary: bool = False
    glossary_mode: Optional[str] = None

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=True)

    @field_validator("glossary_mode", mode="before")
    @classmethod
    def _validate_glossary_mode(cls, v: object) -> Optional[str]:
        return normalize_glossary_mode(v)


class SeriesGlossaryJobRequest(BaseModel):
    series: str
    folders: List[str]
    auto_merge: bool = True


class OvernightQueueRequest(BaseModel):
    series_urls: List[str]
    chapters_per_series: int = 10
    lang: LangEnum = LangEnum.AUTO
    auto_stitch: bool = True
    ocr_workers: int = 3
    collect_dataset: bool = True
    skip_existing: bool = True

    @field_validator("lang", mode="before")
    @classmethod
    def _validate_lang(cls, v: object) -> LangEnum:
        return resolve_lang(v, allow_auto=True)


class ChapterCacheWriteRequest(BaseModel):
    url: str
    alias_url: str = ""
    title: str = ""
    synopsis: str = ""
    description: str = ""
    chapters: List[dict]
    source: str = "extension"
    pages_scanned: int = 1


class ReadingProgressUpdateRequest(BaseModel):
    pct: float
    series: str = ""
    title: str = ""
    updated_at: Optional[str] = None


class LegacyRecentReadItem(BaseModel):
    folder: str
    series: str = ""
    title: str = ""
    pct: float = 0.0
    updated_at: Optional[str] = None


class LegacyReadingStateImportRequest(BaseModel):
    progress: dict = {}
    recent_reads: List[dict] = []
    read_chapters: List[str] = []
