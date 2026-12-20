import asyncio
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import dataset_manager as dm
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
from core.library_series import seed_library_series_from_captures
from core.pipeline_runtime import purge_expired_local_images_sync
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
        await asyncio.to_thread(reconcile_reading_state_with_captures)
    except Exception as e:
        print(f"[ReadingReconcile] Startup error: {e}")
    try:
        await asyncio.to_thread(seed_library_series_from_captures)
    except Exception as e:
        print(f"[LibrarySeriesSeed] Startup error: {e}")

    async def _purge_loop():
        while True:
            try:
                await asyncio.sleep(6 * 3600)
                await asyncio.to_thread(purge_expired_local_images_sync)
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[PurgeLoop] Error: {e}")

    purge_task = asyncio.create_task(_purge_loop())
    try:
        yield
    finally:
        purge_task.cancel()
        await close_browser()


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


def _count_captures_sync() -> int:
    if not CAPTURES_DIR.exists():
        return 0
    return sum(1 for d in CAPTURES_DIR.iterdir() if d.is_dir())


@app.get("/health")
async def health_check():
    llama_online = False
    llama_model = ""
    llama_slots = 0
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{LLAMA_SERVER_URL}/health")
            if r.status_code == 200:
                llama_online = True
                try:
                    pr = await client.get(f"{LLAMA_SERVER_URL}/props")
                    if pr.status_code == 200:
                        pdata = pr.json()
                        llama_model = pdata.get("model_path", "")
                        llama_slots = pdata.get("total_slots", 0)
                except Exception:
                    pass
    except Exception:
        pass

    captures_count = await asyncio.to_thread(_count_captures_sync)

    return {
        "status": "ok",
        "version": "3.1-turbo",
        "browser_warm": is_browser_warm(),
        "llama_online": llama_online,
        "llama_url": LLAMA_SERVER_URL,
        "llama_model": llama_model,
        "llama_slots": llama_slots,
        "captures_count": captures_count,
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
    import os
    import sys

    reload_enabled = (
        "--dev" in sys.argv
        or os.getenv("SCANFLOW_RELOAD", "0").strip().lower() in ("1", "true", "yes")
    )
    uvicorn.run(
        "scraper_bridge:app",
        host=os.environ.get("SCANFLOW_HOST", "0.0.0.0"),
        port=8000,
        reload=reload_enabled,
        reload_includes=["*.py"] if reload_enabled else None,
        reload_excludes=["data/*", "frontend/*", "models/*", "ocr-env/*"] if reload_enabled else None,
    )
