"""Compatibility facade re-exporting modular pipeline runtime from core.pipeline.*."""

from core.models import OCRRequest, PipelineJobRequest, TranslateRequest
from core.pipeline import progress as _progress
from core.pipeline.ocr_stage import (
    _bbox_iou,
    _merge_manual_edits_into_page,
    _merge_manual_edits_into_pages,
    _ocr_engine_init_lock,
    _ocr_engines,
    _resolve_ocr_and_canonical_lang,
    auto_detect_chapter_lang,
    cleanup_redundant_raw_images,
    get_loaded_ocr_count,
    get_ocr_engine,
    prune_dead_ov_gpu_cache,
    run_ocr_sync,
    unload_ocr_engines,
)
from core.pipeline.progress import (
    _jobs_lock,
    _jobs_persist_lock,
    cancel_job_state,
    get_active_job_for_folder,
    get_job_cancel_event,
    get_jobs_persistence_status,
    is_any_pipeline_job_active,
    is_job_cancelled,
    jobs,
    jobs_persistence_status,
    mark_job_finished,
    mark_job_started,
    ocr_lock,
    record_step_timing,
    serialize_job_snapshot,
    series_queue_lock,
    snapshot_all_jobs,
    snapshot_job,
    track_job_step,
    translate_lock,
    update_job_progress,
)
from core.pipeline.streaming import run_streaming_pipeline_sync
from core.pipeline.translate_stage import run_translate_sync
from core.pipeline.typeset_stage import (
    _measure_chapter_storage,
    archive_jsons_and_purge_images,
    get_captures_disk_usage_sync,
    parse_ch_num_simple,
    preview_purge_local_images_sync,
    purge_expired_local_images_sync,
    run_typeset_sync,
    sync_chapter_to_drive_sync,
    verify_translated_chapter_for_drive,
)
from core.storage import atomic_write_json

JOBS_STATE_PATH = _progress.JOBS_STATE_PATH


def save_jobs_state(force: bool = False) -> bool:
    return _progress.save_jobs_state(
        force=force,
        jobs_state_path=JOBS_STATE_PATH,
        write_json_fn=atomic_write_json,
    )


def load_jobs_state() -> bool:
    return _progress.load_jobs_state(jobs_state_path=JOBS_STATE_PATH)


__all__ = [
    "JOBS_STATE_PATH",
    "OCRRequest",
    "PipelineJobRequest",
    "TranslateRequest",
    "_bbox_iou",
    "_jobs_lock",
    "_jobs_persist_lock",
    "_measure_chapter_storage",
    "_merge_manual_edits_into_page",
    "_merge_manual_edits_into_pages",
    "_ocr_engine_init_lock",
    "_ocr_engines",
    "_resolve_ocr_and_canonical_lang",
    "archive_jsons_and_purge_images",
    "atomic_write_json",
    "auto_detect_chapter_lang",
    "cancel_job_state",
    "cleanup_redundant_raw_images",
    "get_active_job_for_folder",
    "get_captures_disk_usage_sync",
    "get_job_cancel_event",
    "get_jobs_persistence_status",
    "get_loaded_ocr_count",
    "get_ocr_engine",
    "is_any_pipeline_job_active",
    "is_job_cancelled",
    "jobs",
    "jobs_persistence_status",
    "load_jobs_state",
    "mark_job_finished",
    "mark_job_started",
    "ocr_lock",
    "parse_ch_num_simple",
    "preview_purge_local_images_sync",
    "prune_dead_ov_gpu_cache",
    "purge_expired_local_images_sync",
    "record_step_timing",
    "run_ocr_sync",
    "run_streaming_pipeline_sync",
    "run_translate_sync",
    "run_typeset_sync",
    "save_jobs_state",
    "serialize_job_snapshot",
    "series_queue_lock",
    "snapshot_all_jobs",
    "snapshot_job",
    "sync_chapter_to_drive_sync",
    "track_job_step",
    "translate_lock",
    "unload_ocr_engines",
    "update_job_progress",
    "verify_translated_chapter_for_drive",
]
