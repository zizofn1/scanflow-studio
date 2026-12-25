import asyncio
import os
import threading
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import dataset_manager as dm
from core import llama_manager
from core.config import (
    ARCHIVED_JSON_DIR,
    AUTO_DATASET_DIR,
    CAPTURES_DIR,
    DATASET_DIR,
    FRONTEND_DIR,
    FRONTEND_DIST_DIR,
    GLOSSARIES_DIR,
    LLAMA_SERVER_URL,
)
from core.ext_cache import purge_expired_chapter_cache
from core.http_images import close_proxy_client
from core.library_series import seed_library_series_from_captures
from core.pipeline_runtime import load_jobs_state, purge_expired_local_images_sync
from core.reading_state import reconcile_reading_state_with_captures
from routers import captures, catalog, dataset, gdrive, glossaries, library, pipeline_jobs, reading, settings
from sites.utils import close_browser, is_browser_warm


@asynccontextmanager
async def lifespan(app: FastAPI):
    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    AUTO_DATASET_DIR.mkdir(parents=True, exist_ok=True)
    GLOSSARIES_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVED_JSON_DIR.mkdir(parents=True, exist_ok=True)
    dm.ensure_dataset_dirs()
    try:
        await asyncio.to_thread(load_jobs_state)
    except Exception as e:
        print(f"[JobsState] Startup load error: {e}")
    try:
        await asyncio.to_thread(reconcile_reading_state_with_captures)
    except Exception as e:
        print(f"[ReadingReconcile] Startup error: {e}")
    try:
        await asyncio.to_thread(seed_library_series_from_captures)
    except Exception as e:
        print(f"[LibrarySeriesSeed] Startup error: {e}")

    if os.environ.get("SCANFLOW_AUTO_START_LLM", "1").strip() != "0":
        cli_profile = os.environ.get("SCANFLOW_CLI_PROFILE", "").strip() or None
        cli_slots_raw = os.environ.get("SCANFLOW_CLI_SLOTS", "").strip()
        cli_slots = int(cli_slots_raw) if cli_slots_raw.isdigit() else None

        def _boot_llm():
            try:
                res = llama_manager.start_llm(
                    profile=cli_profile,
                    slots=cli_slots,
                    wait_ready=True,
                    timeout=60.0,
                )
                if res.get("ok"):
                    print(
                        f"[LLM] Ready: profile={res.get('profile')} "
                        f"slots={res.get('total_slots') or res.get('slots')} "
                        f"model={res.get('model_path')}"
                    )
                else:
                    print(f"[LLM] Auto-start warning: {res.get('error')}")
            except Exception as exc:
                print(f"[LLM] Auto-start error: {exc}")

        threading.Thread(target=_boot_llm, name="llm-autostart", daemon=True).start()

    async def _purge_loop():
        while True:
            try:
                await asyncio.sleep(6 * 3600)
                await asyncio.to_thread(purge_expired_local_images_sync)
                await asyncio.to_thread(purge_expired_chapter_cache)
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[PurgeLoop] Error: {e}")

    purge_task = asyncio.create_task(_purge_loop())
    try:
        yield
    finally:
        purge_task.cancel()
        try:
            await purge_task
        except asyncio.CancelledError:
            pass
        await close_proxy_client()
        await close_browser()
        try:
            await asyncio.to_thread(llama_manager.stop_llm)
        except Exception as e:
            print(f"[LLM] Shutdown stop error: {e}")


app = FastAPI(title="ScanFlow Studio API", version="3.1-turbo", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
    ],
    allow_origin_regex=r"^(chrome-extension://.*|http://(192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


_HEALTH_LLAMA_TTL = 5.0
_HEALTH_CAPTURES_TTL = 10.0
_HEALTH_LLAMA_CACHE: dict = {"ts": -1e9, "online": False, "model": "", "slots": 0}
_HEALTH_CAPTURES_CACHE: dict = {"ts": -1e9, "count": 0}


def _count_captures_sync() -> int:
    if not CAPTURES_DIR.exists():
        return 0
    return sum(1 for d in CAPTURES_DIR.iterdir() if d.is_dir())


@app.get("/health")
@app.get("/api/health")
async def health_check():
    import time as _time

    now = _time.monotonic()
    if now - _HEALTH_LLAMA_CACHE["ts"] >= _HEALTH_LLAMA_TTL:
        async def _probe_llama():
            timeout = httpx.Timeout(connect=0.4, read=0.9, write=0.4, pool=0.4)
            online = False
            model = ""
            slots = 0
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.get(f"{LLAMA_SERVER_URL}/health")
                if r.status_code == 200:
                    online = True
                    try:
                        pr = await client.get(f"{LLAMA_SERVER_URL}/props")
                        if pr.status_code == 200:
                            pdata = pr.json()
                            model = str(pdata.get("model_path", "") or "")
                            slots = int(pdata.get("total_slots", 0) or 0)
                    except Exception:
                        pass
            return online, model, slots

        try:
            llama_online, llama_model, llama_slots = await asyncio.wait_for(_probe_llama(), timeout=1.5)
            _HEALTH_LLAMA_CACHE["online"] = llama_online
            _HEALTH_LLAMA_CACHE["model"] = llama_model
            _HEALTH_LLAMA_CACHE["slots"] = llama_slots
        except Exception:
            _HEALTH_LLAMA_CACHE["online"] = False
            _HEALTH_LLAMA_CACHE["model"] = ""
            _HEALTH_LLAMA_CACHE["slots"] = 0
        finally:
            _HEALTH_LLAMA_CACHE["ts"] = now

    if now - _HEALTH_CAPTURES_CACHE["ts"] >= _HEALTH_CAPTURES_TTL:
        try:
            cnt = await asyncio.wait_for(asyncio.to_thread(_count_captures_sync), timeout=1.0)
            _HEALTH_CAPTURES_CACHE["count"] = cnt
        except Exception:
            pass
        finally:
            _HEALTH_CAPTURES_CACHE["ts"] = now

    return {
        "status": "ok",
        "version": "3.1-turbo",
        "browser_warm": is_browser_warm(),
        "llama_online": _HEALTH_LLAMA_CACHE["online"],
        "llama_url": LLAMA_SERVER_URL,
        "llama_model": _HEALTH_LLAMA_CACHE["model"],
        "llama_slots": _HEALTH_LLAMA_CACHE["slots"],
        "captures_count": _HEALTH_CAPTURES_CACHE["count"],
    }


app.include_router(captures.router)
app.include_router(library.router)
app.include_router(reading.router)
app.include_router(gdrive.router)
app.include_router(pipeline_jobs.router)
app.include_router(catalog.router)
app.include_router(dataset.router)
app.include_router(glossaries.router)
app.include_router(settings.router)

app.mount("/dataset", StaticFiles(directory=str(DATASET_DIR)), name="dataset")
if (FRONTEND_DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST_DIR / "assets")), name="frontend_assets")
if (FRONTEND_DIST_DIR / "src" / "assets").exists():
    app.mount("/src/assets", StaticFiles(directory=str(FRONTEND_DIST_DIR / "src" / "assets")), name="frontend_src_assets")
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
@app.get("/library")
@app.get("/library/{series_id:path}")
@app.get("/browse")
@app.get("/tagged")
@app.get("/jobs")
@app.get("/discover")
@app.get("/glossaries")
@app.get("/dataset-space")
@app.get("/dataset-studio")
@app.get("/auto-collector")
@app.get("/settings")
@app.get("/studio")
@app.get("/studio/{folder:path}")
def serve_frontend(folder: str = "", series_id: str = ""):
    dist_idx = FRONTEND_DIST_DIR / "index.html"
    if dist_idx.exists():
        return FileResponse(str(dist_idx), headers={"Cache-Control": "no-cache"})
    idx = FRONTEND_DIR / "index.html"
    if idx.exists():
        return FileResponse(str(idx), headers={"Cache-Control": "no-cache"})
    return {"status": "ok", "message": "ScanFlow Studio API running."}


if __name__ == "__main__":
    import argparse
    import signal
    import subprocess
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(description="ScanFlow Studio API server")
    parser.add_argument("--profile", choices=["turbo", "q8", "quality"], default=None)
    parser.add_argument("--slots", type=int, choices=[2, 4, 6], default=None)
    parser.add_argument("--dev", action="store_true")
    args, _unknown = parser.parse_known_args()

    if args.profile:
        os.environ["SCANFLOW_CLI_PROFILE"] = args.profile
    else:
        os.environ.pop("SCANFLOW_CLI_PROFILE", None)
    if args.slots is not None:
        os.environ["SCANFLOW_CLI_SLOTS"] = str(args.slots)
    else:
        os.environ.pop("SCANFLOW_CLI_SLOTS", None)

    reload_enabled = (
        bool(args.dev)
        or os.getenv("SCANFLOW_RELOAD", "0").strip().lower() in ("1", "true", "yes")
    )
    host = os.environ.get("SCANFLOW_HOST", "0.0.0.0")
    llama_manager.reset_restart_state()

    if reload_enabled:
        def _dev_restart_hook():
            try:
                os.kill(os.getpid(), signal.SIGINT)
            except Exception:
                pass

        llama_manager.register_restart_hook(_dev_restart_hook)
        uvicorn.run(
            "scraper_bridge:app",
            host=host,
            port=8000,
            reload=True,
            reload_includes=["*.py"],
            reload_excludes=["data/*", "frontend/*", "models/*", "models_ov/*", "ocr-env/*"],
        )
    else:
        config = uvicorn.Config("scraper_bridge:app", host=host, port=8000)
        server = uvicorn.Server(config)

        def _prod_restart_hook():
            server.should_exit = True

        llama_manager.register_restart_hook(_prod_restart_hook)
        server.run()

    if llama_manager.is_restart_requested():
        try:
            llama_manager.stop_llm()
        except Exception:
            pass
        if os.environ.get("SCANFLOW_SUPERVISED") == "1":
            sys.exit(llama_manager.RESTART_EXIT_CODE)
        reexec_cmd = [sys.executable, str(Path(__file__).resolve())]
        if args.dev:
            reexec_cmd.append("--dev")
        reexec_env = dict(os.environ)
        reexec_env.pop("SCANFLOW_CLI_PROFILE", None)
        reexec_env.pop("SCANFLOW_CLI_SLOTS", None)
        flags = 0x00000008 if sys.platform == "win32" else 0  # DETACHED_PROCESS
        try:
            subprocess.Popen(reexec_cmd, env=reexec_env, creationflags=flags, close_fds=True)
        except Exception as exc:
            print(f"[RESTART] Standalone re-exec failed: {exc}")
        sys.exit(0)
