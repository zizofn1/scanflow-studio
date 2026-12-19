"""Pydantic request schemas shared across routers."""

from typing import List, Optional
from pydantic import BaseModel

from core.config import LLAMA_SERVER_URL


class CapturePayload(BaseModel):
    chapter_folder: str
    title: str = ""
    url: str = ""
    source_url: str = ""
    lang: str = "korean"
    slice_index: int = 1
    filename: str
    width: Optional[int] = None
    height: Optional[int] = None
    image_data_url: str


class ImportImageItem(BaseModel):
    url: str = ""
    data_url: Optional[str] = None


class ImportChapterRequest(BaseModel):
    title: str = "Imported Chapter"
    url: str = ""
    lang: str = "korean"
    series: str = ""
    chapter: str = ""
    cover_url: str = ""
    images: List[ImportImageItem]


class OCRRequest(BaseModel):
    folder: str
    lang: str = "auto"
    auto_stitch: bool = True
    slice_height: int = 2500
    overlap: int = 200
    min_score: float = 0.65


class OCRBatchRequest(BaseModel):
    folders: List[str]
    lang: str = "auto"
    auto_stitch: bool = True
    workers: int = 3


class TranslateRequest(BaseModel):
    folder: str
    lang: str = "auto"
    series: Optional[str] = None
    server: str = LLAMA_SERVER_URL
    workers: int = 6
    ctx_window: int = 1
    glossary_path: Optional[str] = None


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
    lang: str = "korean"
    auto_stitch: bool = True


class DatasetSampleUpdateRequest(BaseModel):
    text: str
    translation: Optional[str] = None


class AutoCollectChapterRequest(BaseModel):
    title: str = "Chapter"
    url: str = ""
    series: str = ""
    chapter: str = "01"
    lang: str = "korean"
    auto_stitch: bool = True
    webp_quality: int = 80
    images: List[ImportImageItem]


class PipelineJobRequest(BaseModel):
    folder: str
    lang: str = "korean"
    series: Optional[str] = None
    auto_stitch: bool = True
    run_ocr: bool = True
    run_translate: bool = True
    run_typeset: bool = True
    stream_pages: bool = True
    resume: bool = False
    ctx_window: int = 1
    workers: int = 6


class SeriesPipelineRequest(BaseModel):
    folders: List[str]
    series: Optional[str] = None
    lang: str = "auto"
    auto_stitch: bool = True
    resume: bool = True
    ctx_window: int = 1
    workers: int = 6


class OvernightQueueRequest(BaseModel):
    series_urls: List[str]
    chapters_per_series: int = 10
    lang: str = "auto"
    auto_stitch: bool = True
    ocr_workers: int = 3
    collect_dataset: bool = True
    skip_existing: bool = True


class ChapterCacheWriteRequest(BaseModel):
    url: str
    title: str = ""
    synopsis: str = ""
    description: str = ""
    chapters: List[dict]
    source: str = "extension"
