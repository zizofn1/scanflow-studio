"""Background job state, locks, persistence, cancellation, and progress tracking."""

import asyncio
import copy
import json
import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.events import publish_event
from core.storage import atomic_write_json

logger = logging.getLogger(__name__)

ocr_lock = asyncio.Lock()
translate_lock = asyncio.Lock()
series_queue_lock = asyncio.Lock()

jobs: Dict[str, dict] = {}
JOBS_STATE_PATH = Path("data") / "jobs_state.json"
_jobs_lock = threading.RLock()
_jobs_persist_lock = threading.Lock()
_jobs_status_lock = threading.Lock()
_last_jobs_save_ts = 0.0
jobs_persistence_status: Dict[str, Any] = {
    "ok": True,
    "last_error": None,
    "last_failed_at": None,
    "last_saved_at": None,
}


def is_any_pipeline_job_active() -> bool:
    """Return True if any OCR, translation, or series pipeline job is currently active."""
    if ocr_lock.locked() or translate_lock.locked() or series_queue_lock.locked():
        return True
    with _jobs_lock:
        for j in jobs.values():
            if j.get("status") in ("running", "queued", "paused") and j.get("_alive", True):
                return True
    return False


def get_active_job_for_folder(folder_name: str) -> Optional[str]:
    """Return the job_id of an active (running/queued/paused) job targeting folder_name, if any."""
    with _jobs_lock:
        for jid, j in jobs.items():
            if not j.get("_alive"):
                continue
            if j.get("status") not in ("running", "queued", "paused"):
                continue
            if j.get("folder") == folder_name:
                return jid
            folders = j.get("folders")
            if isinstance(folders, list) and folder_name in folders:
                return jid
    return None


def get_jobs_persistence_status() -> Dict[str, Any]:
    """Return a copy of the latest jobs_state.json persistence health status."""
    with _jobs_status_lock:
        return dict(jobs_persistence_status)


def get_job_cancel_event(job: dict) -> threading.Event:
    """Get or create the unified threading.Event cancellation token for a job."""
    with _jobs_lock:
        ev = job.get("_cancel_event")
        if not isinstance(ev, threading.Event):
            ev = threading.Event()
            job["_cancel_event"] = ev
        if job.get("cancelled"):
            ev.set()
        return ev


def cancel_job_state(job: dict) -> None:
    """Mark a job cancelled under lock and signal its cancellation event immediately."""
    with _jobs_lock:
        job["cancelled"] = True
        job["paused"] = False
        ev = job.get("_cancel_event")
        if not isinstance(ev, threading.Event):
            ev = threading.Event()
            job["_cancel_event"] = ev
        ev.set()
        job_id = job.get("job_id")
    publish_event("jobs_changed", {"job_id": job_id, "status": "cancelled"})


def is_job_cancelled(job_id: str) -> bool:
    """Return True if the job with `job_id` has been cancelled."""
    with _jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return False
        if job.get("cancelled"):
            return True
        ev = job.get("_cancel_event")
        return bool(isinstance(ev, threading.Event) and ev.is_set())


def snapshot_job(job_id: str) -> Optional[dict]:
    """Return a deep-copied, JSON-safe snapshot of a job dict under lock."""
    with _jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            return None
        return copy.deepcopy({k: v for k, v in job.items() if not k.startswith("_")})


def serialize_job_snapshot(job_id: str) -> Tuple[Optional[str], Optional[str]]:
    """Serialize a clean snapshot of a job under lock for SSE streaming."""
    with _jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            return None, None
        clean = copy.deepcopy({k: v for k, v in job.items() if not k.startswith("_")})
        return json.dumps(clean, ensure_ascii=False), clean.get("status")


def snapshot_all_jobs() -> List[dict]:
    """Return deep-copied, JSON-safe snapshots of all jobs under lock."""
    with _jobs_lock:
        return [
            copy.deepcopy({k: v for k, v in j.items() if not k.startswith("_")})
            for j in jobs.values()
        ]


def save_jobs_state(
    force: bool = False,
    *,
    jobs_state_path: Optional[Path] = None,
    write_json_fn=None,
) -> bool:
    """Persist all jobs to data/jobs_state.json so progress survives crashes/restarts."""
    global _last_jobs_save_ts
    path = jobs_state_path if jobs_state_path is not None else JOBS_STATE_PATH
    writer = write_json_fn if write_json_fn is not None else atomic_write_json
    now = time.time()
    if not force and (now - _last_jobs_save_ts) < 2.0:
        with _jobs_status_lock:
            return bool(jobs_persistence_status.get("ok", True))
    with _jobs_persist_lock:
        now = time.time()
        if not force and (now - _last_jobs_save_ts) < 2.0:
            with _jobs_status_lock:
                return bool(jobs_persistence_status.get("ok", True))
        _last_jobs_save_ts = now
        with _jobs_lock:
            snapshot = {}
            for jid, j in list(jobs.items())[-80:]:
                clean = copy.deepcopy({k: v for k, v in j.items() if not k.startswith("_")})
                if clean.get("status") in ("done", "error", "cancelled"):
                    clean.pop("completed_pages", None)
                clean.setdefault("category", "translation")
                clean.setdefault("updated_at", time.strftime("%Y-%m-%d %H:%M:%S"))
                snapshot[jid] = clean
        try:
            writer(path, snapshot)
            with _jobs_status_lock:
                jobs_persistence_status["ok"] = True
                jobs_persistence_status["last_error"] = None
                jobs_persistence_status["last_saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            return True
        except Exception as exc:
            logger.exception("Failed to save jobs state to %s", path)
            with _jobs_status_lock:
                jobs_persistence_status["ok"] = False
                jobs_persistence_status["last_error"] = f"{type(exc).__name__}: {exc}"
                jobs_persistence_status["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            return False


def load_jobs_state(*, jobs_state_path: Optional[Path] = None) -> bool:
    """Load persisted jobs on startup and mark any interrupted running/queued jobs."""
    path = jobs_state_path if jobs_state_path is not None else JOBS_STATE_PATH
    if not path.exists():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.exception("Failed to load jobs state from %s", path)
        with _jobs_status_lock:
            jobs_persistence_status["ok"] = False
            jobs_persistence_status["last_error"] = f"{type(exc).__name__}: {exc}"
            jobs_persistence_status["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return False
    if not isinstance(data, dict):
        msg = f"Invalid jobs_state.json root type: expected dict, got {type(data).__name__}"
        logger.error(msg)
        with _jobs_status_lock:
            jobs_persistence_status["ok"] = False
            jobs_persistence_status["last_error"] = msg
            jobs_persistence_status["last_failed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return False
    changed = False
    with _jobs_lock:
        for jid, j in data.items():
            if not isinstance(j, dict):
                continue
            if j.get("status") in ("running", "queued"):
                j["status"] = "interrupted"
                j["message"] = "Interrompu (coupure/redémarrage) — cliquez Resume pour reprendre"
                changed = True
            j["_alive"] = False
            j["_cancel_event"] = threading.Event()
            jobs[jid] = j
    if changed:
        save_jobs_state(force=True, jobs_state_path=path)
    return True


def mark_job_started(job: dict, *, now: Optional[float] = None) -> float:
    """Record the Unix timestamp when job execution actually starts."""
    ts = round(time.time() if now is None else now, 3)
    with _jobs_lock:
        if not isinstance(job.get("started_at"), (int, float)) or float(job["started_at"]) <= 0:
            job["started_at"] = ts
        job.setdefault("finished_at", None)
        job.setdefault("elapsed_s", 0.0)
        job.setdefault("elapsed_sec", 0.0)
        if not isinstance(job.get("step_timings"), dict):
            job["step_timings"] = {}
        started = float(job["started_at"])
        job_id = job.get("job_id")
        status = job.get("status")
    publish_event("jobs_changed", {"job_id": job_id, "status": status})
    return started


def record_step_timing(
    job: dict,
    step_name: str,
    duration_s: float,
    *,
    accumulate: bool = True,
) -> None:
    """Record or accumulate exact seconds spent in a pipeline step."""
    dur = max(0.0, float(duration_s))
    with _jobs_lock:
        timings = job.get("step_timings")
        if not isinstance(timings, dict):
            timings = {}
            job["step_timings"] = timings
        if accumulate and isinstance(timings.get(step_name), (int, float)):
            timings[step_name] = round(float(timings[step_name]) + dur, 1)
        else:
            timings[step_name] = round(dur, 1)


@contextmanager
def track_job_step(job: dict, step_name: str, *, accumulate: bool = True):
    """Context manager that records wall-clock seconds spent in a pipeline step."""
    t0 = time.time()
    try:
        yield t0
    finally:
        record_step_timing(job, step_name, time.time() - t0, accumulate=accumulate)


def mark_job_finished(
    job: dict,
    status: str,
    message: Optional[str] = None,
    *,
    error: Optional[str] = None,
    now: Optional[float] = None,
) -> float:
    """Freeze finished_at and exact wall-clock elapsed_s/elapsed_sec upon job termination."""
    ts = round(time.time() if now is None else now, 3)
    with _jobs_lock:
        job["status"] = status
        job["eta_sec"] = 0
        job["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        if message is not None:
            job["message"] = message
        if error is not None:
            job["error"] = error
        if status == "done":
            job["pct"] = 100
        if job.get("finished_at") is None:
            job["finished_at"] = ts
        started_at = job.get("started_at")
        if isinstance(started_at, (int, float)) and float(started_at) > 0:
            elapsed = max(0.0, round(float(job["finished_at"]) - float(started_at), 1))
        else:
            prev = job.get("elapsed_s", job.get("elapsed_sec", 0.0))
            elapsed = max(0.0, round(float(prev or 0.0), 1))
        job["elapsed_s"] = elapsed
        job["elapsed_sec"] = elapsed
        job_id = job.get("job_id")
        folder = job.get("folder")
    publish_event("jobs_changed", {"job_id": job_id, "status": status})
    if status == "done" and folder:
        publish_event("captures_changed", {"action": "updated", "folder": folder})
    return elapsed


def update_job_progress(
    job: dict,
    stage: str,
    cur: int,
    tot: int,
    message: str,
    stage_start_ts: float,
    pct_offset: int = 0,
    pct_span: int = 100,
) -> None:
    tot = max(1, tot)
    frac = min(1.0, max(0.0, cur / tot))
    now_ts = time.time()
    stage_elapsed = now_ts - stage_start_ts
    with _jobs_lock:
        started_at = job.get("started_at")
        if isinstance(started_at, (int, float)) and float(started_at) > 0:
            total_elapsed = max(0.0, round(now_ts - float(started_at), 1))
        else:
            total_elapsed = max(0.0, round(stage_elapsed, 1))
        job["stage"] = stage
        job["current"] = cur
        job["total"] = tot
        job["pct"] = min(100, max(0, int(round(pct_offset + frac * pct_span))))
        job["message"] = message
        job["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        job["elapsed_s"] = total_elapsed
        job["elapsed_sec"] = total_elapsed
        if cur > 0 and cur < tot and stage_elapsed > 0.3:
            job["eta_sec"] = max(1, int(round((stage_elapsed / cur) * (tot - cur))))
        elif cur >= tot:
            job["eta_sec"] = 0
    save_jobs_state(force=False)
