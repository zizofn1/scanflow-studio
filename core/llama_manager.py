"""Centralized llama-server lifecycle, Windows Job Object ownership, and memory manager."""

import ctypes
import gc
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx
import psutil

from core.config import LLAMA_SERVER_URL
from core.settings import (
    build_llama_server_args,
    detect_profile_from_model_path,
    load_settings,
    resolve_model_path,
)

logger = logging.getLogger(__name__)

RESTART_EXIT_CODE = 42

_lock = threading.RLock()
_llama_proc: Optional[subprocess.Popen] = None
_ner_proc: Optional[subprocess.Popen] = None
_job_handle: Optional[int] = None
_restart_requested = False
_restart_hook: Optional[Callable[[], None]] = None

MODELS_DIR = Path("models")
NER_DEFAULT_PORT = 18091

# Windows Job Object & memory trim constants/structs
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_CREATE_NO_WINDOW = 0x08000000
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

if sys.platform == "win32":
    from ctypes import wintypes

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.windll.kernel32
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.SetProcessWorkingSetSize.argtypes = [
        wintypes.HANDLE,
        ctypes.c_size_t,
        ctypes.c_size_t,
    ]
    _kernel32.SetProcessWorkingSetSize.restype = wintypes.BOOL


def register_restart_hook(fn: Optional[Callable[[], None]]) -> None:
    """Register callback invoked when /api/settings/system/restart triggers graceful shutdown."""
    global _restart_hook
    with _lock:
        _restart_hook = fn


def is_restart_requested() -> bool:
    with _lock:
        return _restart_requested


def reset_restart_state() -> None:
    global _restart_requested
    with _lock:
        _restart_requested = False


def trigger_system_restart() -> None:
    """Mark restart requested and invoke registered uvicorn shutdown hook."""
    global _restart_requested
    with _lock:
        _restart_requested = True
        hook = _restart_hook
    if hook is not None:
        try:
            hook()
        except Exception as exc:
            logger.exception("Restart hook raised an error: %s", exc)


def _ensure_job_object() -> Optional[int]:
    """Create (once) a Windows Job Object with KILL_ON_JOB_CLOSE enabled."""
    global _job_handle
    if sys.platform != "win32":
        return None
    if _job_handle is not None:
        return _job_handle
    handle = _kernel32.CreateJobObjectW(None, None)
    if not handle:
        logger.warning("CreateJobObjectW failed (error=%s)", ctypes.get_last_error())
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = _kernel32.SetInformationJobObject(
        handle,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        logger.warning("SetInformationJobObject failed (error=%s)", ctypes.get_last_error())
        _kernel32.CloseHandle(handle)
        return None
    _job_handle = int(handle)
    return _job_handle


def _assign_pid_to_job(pid: int) -> bool:
    """Assign a spawned child PID to the Job Object so closing console/Ctrl+C kills it."""
    if sys.platform != "win32":
        return False
    job = _ensure_job_object()
    if not job:
        return False
    proc_handle = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
    if not proc_handle:
        logger.warning("OpenProcess(%s) failed for Job assignment", pid)
        return False
    try:
        ok = bool(_kernel32.AssignProcessToJobObject(job, proc_handle))
        if not ok:
            logger.warning("AssignProcessToJobObject(%s) failed", pid)
        return ok
    finally:
        _kernel32.CloseHandle(proc_handle)


def _get_llama_port() -> int:
    try:
        parsed = urlparse(LLAMA_SERVER_URL)
        return int(parsed.port or 8080)
    except Exception:
        return 8080


def _find_llama_pids_on_port(port: Optional[int] = None) -> List[int]:
    """Return PIDs of llama-server processes tracked or listening on the LLM port."""
    target_port = _get_llama_port() if port is None else int(port)
    found: List[int] = []
    seen = set()

    if _llama_proc is not None and _llama_proc.poll() is None:
        pid = int(_llama_proc.pid)
        found.append(pid)
        seen.add(pid)

    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                continue
            if int(conn.laddr.port) != target_port:
                continue
            pid = conn.pid
            if not pid or pid in seen:
                continue
            try:
                proc_name = (psutil.Process(pid).name() or "").lower()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if "llama-server" in proc_name:
                found.append(int(pid))
                seen.add(int(pid))
    except (psutil.AccessDenied, OSError, Exception) as exc:
        logger.debug("net_connections scan skipped: %s", exc)

    return found


def probe_llama_sync(timeout: float = 1.5) -> Dict[str, Any]:
    """Probe llama-server /health and /props synchronously."""
    online = False
    model_path = ""
    total_slots = 0
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(f"{LLAMA_SERVER_URL}/health")
            if r.status_code == 200:
                online = True
                try:
                    pr = client.get(f"{LLAMA_SERVER_URL}/props")
                    if pr.status_code == 200:
                        pdata = pr.json()
                        model_path = str(pdata.get("model_path") or "")
                        total_slots = int(pdata.get("total_slots") or 0)
                except Exception:
                    pass
    except Exception:
        pass
    return {
        "online": online,
        "url": LLAMA_SERVER_URL,
        "model_path": model_path,
        "total_slots": total_slots,
        "detected_profile": detect_profile_from_model_path(model_path),
    }


def stop_llm(timeout: float = 3.0) -> bool:
    """Gracefully terminate tracked llama-server and any listener matching llama-server on port 8080."""
    global _llama_proc
    with _lock:
        pids = _find_llama_pids_on_port()
        proc_obj = _llama_proc
        _llama_proc = None

        if not pids and (proc_obj is None or proc_obj.poll() is not None):
            return False

        ps_procs: List[psutil.Process] = []
        for pid in pids:
            try:
                p = psutil.Process(pid)
                p.terminate()
                ps_procs.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        if proc_obj is not None and proc_obj.poll() is None and proc_obj.pid not in pids:
            try:
                proc_obj.terminate()
            except Exception:
                pass

        _gone, alive = psutil.wait_procs(ps_procs, timeout=timeout)
        for p in alive:
            try:
                p.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=1.5)

        if proc_obj is not None and proc_obj.poll() is None:
            try:
                proc_obj.kill()
                proc_obj.wait(timeout=1.5)
            except Exception:
                pass

        return bool(ps_procs or (proc_obj is not None))


def start_llm(
    profile: Optional[str] = None,
    slots: Optional[int] = None,
    wait_ready: bool = True,
    timeout: float = 60.0,
    skip_initial_probe: bool = False,
) -> Dict[str, Any]:
    """Start (or reuse if exact match) llama-server using hardware-safe Vulkan flags."""
    global _llama_proc
    with _lock:
        cfg = load_settings()
        eff_profile = str(profile or cfg.get("llm_profile") or "turbo").strip().lower()
        eff_slots = int(slots if slots is not None else (cfg.get("llm_slots") or 2))

        exe = shutil.which("llama-server")
        if not exe:
            return {
                "ok": False,
                "error": "llama-server introuvable dans le PATH Windows.",
                "profile": eff_profile,
                "slots": eff_slots,
            }

        model_path = resolve_model_path(eff_profile)
        if not model_path or not Path(model_path).exists():
            return {
                "ok": False,
                "error": f"Fichier modele GGUF introuvable pour le profil '{eff_profile}'.",
                "profile": eff_profile,
                "slots": eff_slots,
            }

        if skip_initial_probe:
            live = {
                "online": False,
                "url": LLAMA_SERVER_URL,
                "model_path": "",
                "total_slots": 0,
                "detected_profile": None,
            }
        else:
            live = probe_llama_sync(timeout=1.0)
        if (
            live["online"]
            and live["detected_profile"] == eff_profile
            and int(live["total_slots"] or 0) == eff_slots
        ):
            pids = _find_llama_pids_on_port()
            return {
                "ok": True,
                "already_running": True,
                "pid": pids[0] if pids else None,
                "profile": eff_profile,
                "slots": eff_slots,
                "model_path": live["model_path"],
                "total_slots": live["total_slots"],
            }

        if live["online"] or (_llama_proc is not None and _llama_proc.poll() is None):
            logger.info(
                "Restarting llama-server (current=%s/%s -> target=%s/%s)",
                live["detected_profile"],
                live["total_slots"],
                eff_profile,
                eff_slots,
            )
            stop_llm()

        port = _get_llama_port()
        args = build_llama_server_args(eff_profile, eff_slots, model_path=model_path, port=port)
        creationflags = (_CREATE_NO_WINDOW | _BELOW_NORMAL_PRIORITY_CLASS) if sys.platform == "win32" else 0

        # Guardrail for 7B quality profile on laptops: free idle parked OCR buffers before loading weights
        try:
            if eff_profile == "quality":
                avail_bytes = psutil.virtual_memory().available
                if avail_bytes < int(3.2 * 1024 * 1024 * 1024):
                    prog_mod = sys.modules.get("core.pipeline.progress")
                    jobs_active = False
                    if prog_mod is not None and hasattr(prog_mod, "is_any_pipeline_job_active"):
                        jobs_active = bool(prog_mod.is_any_pipeline_job_active())
                    if not jobs_active:
                        from core.pipeline.ocr_stage import unload_ocr_engines

                        unloaded = unload_ocr_engines()
                        if unloaded:
                            logger.info(
                                "Unloaded %s idle OCR engine(s) to free RAM before starting quality 7B LLM",
                                unloaded,
                            )
            trim_process_memory()
        except Exception as exc:
            logger.debug("Pre-launch RAM trim/guardrail skipped: %s", exc)

        try:
            proc = subprocess.Popen(
                [exe, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Impossible de lancer llama-server: {exc}",
                "profile": eff_profile,
                "slots": eff_slots,
            }

        _llama_proc = proc
        if sys.platform == "win32":
            _assign_pid_to_job(proc.pid)

        if not wait_ready:
            return {
                "ok": True,
                "already_running": False,
                "starting": True,
                "pid": proc.pid,
                "profile": eff_profile,
                "slots": eff_slots,
                "model_path": model_path,
                "total_slots": eff_slots,
            }

        deadline = time.monotonic() + max(5.0, float(timeout))
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return {
                    "ok": False,
                    "error": f"llama-server s'est arrete prematurement (code {proc.returncode}).",
                    "profile": eff_profile,
                    "slots": eff_slots,
                    "pid": proc.pid,
                }
            status = probe_llama_sync(timeout=1.5)
            if status["online"]:
                return {
                    "ok": True,
                    "already_running": False,
                    "pid": proc.pid,
                    "profile": eff_profile,
                    "slots": eff_slots,
                    "model_path": status["model_path"] or model_path,
                    "total_slots": status["total_slots"] or eff_slots,
                }
            time.sleep(0.15)

        return {
            "ok": False,
            "error": f"Timeout ({int(timeout)}s) en attendant que llama-server soit pret.",
            "profile": eff_profile,
            "slots": eff_slots,
            "pid": proc.pid,
        }


def ensure_llm_running(timeout: float = 60.0) -> Dict[str, Any]:
    """Idempotently wake llama-server with saved settings if port 8080 is offline."""
    live = probe_llama_sync(timeout=1.0)
    if live["online"]:
        return {"ok": True, "already_running": True, **live}
    res = start_llm(wait_ready=True, timeout=timeout, skip_initial_probe=True)
    if not res.get("ok"):
        raise RuntimeError(res.get("error") or "Impossible de demarrer llama-server.")
    return res


def find_ner_model_path(models_dir: Optional[Path] = None) -> Optional[Path]:
    """Resolve the configured GGUF NER model from settings, or auto-discover Qwen3-4B in models/."""
    base = Path(models_dir) if models_dir is not None else MODELS_DIR
    if not base.exists() or not base.is_dir():
        return None
    selected = str(load_settings().get("ner_model", "auto") or "auto").strip()
    if selected.lower().startswith("gliner:"):
        return None
    if selected.lower() != "auto":
        if "/" in selected or "\\" in selected or ".." in selected:
            logger.warning("Invalid ner_model setting '%s'", selected)
            return None
        target = base / selected
        if target.exists() and target.is_file():
            return target
        logger.warning("Configured ner_model '%s' not found in %s", selected, base)
        return None
    exact = base / "Qwen3-4B-Q4_K_M.gguf"
    if exact.exists() and exact.is_file():
        return exact
    for cand in sorted(base.glob("*.gguf")):
        name_l = cand.name.lower()
        if "qwen3" in name_l and "4b" in name_l and cand.is_file():
            return cand
    return None


def is_ner_model_available(models_dir: Optional[Path] = None) -> bool:
    """Return True if any configured/installed NER engine (GLiNER ONNX or GGUF) is available."""
    from core.settings import resolve_active_ner_config

    return resolve_active_ner_config(models_dir) is not None


def _probe_url_health(base_url: str, timeout: float = 1.5) -> bool:
    """Return True iff GET {base_url}/health responds with HTTP 200."""
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(f"{base_url.rstrip('/')}/health")
            return r.status_code == 200
    except Exception:
        return False


def stop_ner_llm(port: int = NER_DEFAULT_PORT, timeout: float = 10.0) -> bool:
    """Terminate and wait on the auxiliary NER llama-server process and free RAM."""
    global _ner_proc
    with _lock:
        proc_obj = _ner_proc
        _ner_proc = None
        pids = _find_llama_pids_on_port(port)

        if not pids and (proc_obj is None or proc_obj.poll() is not None):
            return False

        ps_procs: List[psutil.Process] = []
        for pid in pids:
            try:
                p = psutil.Process(pid)
                p.terminate()
                ps_procs.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        if proc_obj is not None and proc_obj.poll() is None and proc_obj.pid not in pids:
            try:
                proc_obj.terminate()
            except Exception:
                pass
            try:
                proc_obj.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    proc_obj.kill()
                    proc_obj.wait(timeout=5.0)
                except Exception:
                    pass
            except Exception:
                pass

        _gone, alive = psutil.wait_procs(ps_procs, timeout=timeout)
        for p in alive:
            try:
                p.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=5.0)

        try:
            trim_process_memory()
        except Exception:
            pass
        return bool(ps_procs or (proc_obj is not None))


def start_ner_llm(
    model_path: Optional[Path] = None,
    port: int = NER_DEFAULT_PORT,
    timeout: float = 90.0,
) -> Dict[str, Any]:
    """Stop Hy-MT3 cleanly, spawn Qwen3-4B NER llama-server on `port`, and wait for /health."""
    global _ner_proc
    with _lock:
        resolved_model = Path(model_path) if model_path is not None else find_ner_model_path()
        if resolved_model is None or not resolved_model.exists():
            raise FileNotFoundError(
                "Modèle NER Qwen3-4B introuvable dans models/ (attendu: Qwen3-4B-Q4_K_M.gguf)."
            )

        exe = shutil.which("llama-server")
        if not exe:
            raise RuntimeError("llama-server introuvable dans le PATH Windows.")

        # RAM safety (~15.4 GB total): NEVER run Hy-MT3 and Qwen3-4B in RAM simultaneously.
        stop_llm()
        stop_ner_llm(port=port)
        try:
            trim_process_memory()
        except Exception:
            pass

        args = [
            "-m", str(resolved_model),
            "--host", "127.0.0.1",
            "--port", str(port),
            "-ngl", "99",
            "-t", "2",
            "-fa", "on",
            "-ctk", "q8_0",
            "-ctv", "q8_0",
            "-c", "4096",
            "-np", "1",
            "-b", "256",
            "-ub", "256",
            "--reasoning-budget", "0",
        ]
        creationflags = (_CREATE_NO_WINDOW | _BELOW_NORMAL_PRIORITY_CLASS) if sys.platform == "win32" else 0
        proc = subprocess.Popen(
            [exe, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        _ner_proc = proc
        if sys.platform == "win32":
            _assign_pid_to_job(proc.pid)

        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + max(5.0, float(timeout))
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stop_ner_llm(port=port)
                raise RuntimeError(
                    f"llama-server (Qwen3-4B NER) s'est arrete prematurement (code {proc.returncode})."
                )
            if _probe_url_health(base_url, timeout=1.5):
                return {
                    "ok": True,
                    "url": base_url,
                    "pid": proc.pid,
                    "model_path": str(resolved_model),
                    "port": port,
                }
            time.sleep(0.15)

        stop_ner_llm(port=port)
        raise RuntimeError(f"Timeout ({int(timeout)}s) en attendant Qwen3-4B NER sur {base_url}.")


def run_with_ner_model(
    fn: Callable[[str], Any],
    *,
    model_path: Optional[Path] = None,
    port: int = NER_DEFAULT_PORT,
    timeout: float = 90.0,
) -> Any:
    """Safely swap Hy-MT3 -> Qwen3-4B, invoke `fn(ner_base_url)`, and always stop Qwen3-4B in finally."""
    with _lock:
        info = start_ner_llm(model_path=model_path, port=port, timeout=timeout)
        try:
            return fn(info["url"])
        finally:
            stop_ner_llm(port=port)


def get_memory_stats() -> Dict[str, Any]:
    """Return live RAM usage stats for backend Python, llama-server, OCR engines, and system."""
    from core.pipeline.ocr_stage import get_loaded_ocr_count

    backend_ram_mb = 0.0
    try:
        backend_ram_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:
        pass

    llm_pids = _find_llama_pids_on_port()
    llm_ram_mb = 0.0
    llm_running = False
    llm_pid: Optional[int] = None
    for pid in llm_pids:
        try:
            p = psutil.Process(pid)
            llm_ram_mb += p.memory_info().rss / (1024 * 1024)
            llm_running = True
            if llm_pid is None:
                llm_pid = pid
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    vm = psutil.virtual_memory()
    return {
        "backend_ram_mb": round(backend_ram_mb, 1),
        "llm_ram_mb": round(llm_ram_mb, 1),
        "llm_running": llm_running,
        "llm_pid": llm_pid,
        "ocr_loaded_count": get_loaded_ocr_count(),
        "system_used_mb": round(vm.used / (1024 * 1024), 1),
        "system_available_mb": round(vm.available / (1024 * 1024), 1),
        "system_total_mb": round(vm.total / (1024 * 1024), 1),
        "system_percent": round(float(vm.percent), 1),
    }


def trim_process_memory() -> None:
    """Run garbage collection and ask Windows to trim unused working set pages."""
    gc.collect()
    if sys.platform == "win32":
        try:
            _kernel32.SetProcessWorkingSetSize(
                _kernel32.GetCurrentProcess(),
                ctypes.c_size_t(-1),
                ctypes.c_size_t(-1),
            )
        except Exception as exc:
            logger.debug("SetProcessWorkingSetSize skipped: %s", exc)
