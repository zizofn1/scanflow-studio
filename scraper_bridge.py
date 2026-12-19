import asyncio
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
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
    FRONTEND_LEGACY_DIR,
    GLOSSARIES_DIR,
    LLAMA_SERVER_URL,
)
from core.pipeline_runtime import purge_expired_local_images_sync
from routers import captures, catalog, dataset, gdrive, glossaries, pipeline_jobs, settings
from sites.utils import close_browser, is_browser_warm


@asynccontextmanager
async def lifespan(app: FastAPI):
    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    AUTO_DATASET_DIR.mkdir(parents=True, exist_ok=True)
    GLOSSARIES_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVED_JSON_DIR.mkdir(parents=True, exist_ok=True)
    dm.ensure_dataset_dirs()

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
    allow_origin_regex=r"^chrome-extension://.*$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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

    captures_count = 0
    if CAPTURES_DIR.exists():
        captures_count = sum(1 for d in CAPTURES_DIR.iterdir() if d.is_dir())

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
if FRONTEND_LEGACY_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_LEGACY_DIR)), name="static")
elif FRONTEND_DIR.exists():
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
@app.get("/settings")
@app.get("/studio")
@app.get("/studio/{folder:path}")
async def serve_frontend(folder: str = "", series_id: str = ""):
    dist_idx = FRONTEND_DIST_DIR / "index.html"
    if dist_idx.exists():
        return FileResponse(str(dist_idx))
    idx = FRONTEND_DIR / "index.html"
    if idx.exists():
        return FileResponse(str(idx))
    legacy = FRONTEND_LEGACY_DIR / "index.html"
    if legacy.exists():
        return FileResponse(str(legacy))
    return {"status": "ok", "message": "ScanFlow Studio API running."}


@app.get("/dataset-studio")
async def serve_dataset_studio():
    ds_page = FRONTEND_LEGACY_DIR / "dataset.html"
    if ds_page.exists():
        return FileResponse(str(ds_page))
    raise HTTPException(status_code=404, detail="dataset.html not found")


@app.get("/auto-collector")
async def serve_auto_collector():
    page = FRONTEND_LEGACY_DIR / "auto_collector.html"
    if page.exists():
        return FileResponse(str(page))
    raise HTTPException(status_code=404, detail="auto_collector.html not found")


if __name__ == "__main__":
    import os
    import sys

    reload_enabled = (
        "--dev" in sys.argv
        or os.getenv("SCANFLOW_RELOAD", "0").strip().lower() in ("1", "true", "yes")
    )
    uvicorn.run(
        "scraper_bridge:app",
        host="127.0.0.1",
        port=8000,
        reload=reload_enabled,
        reload_includes=["*.py"] if reload_enabled else None,
        reload_excludes=["data/*", "frontend/*", "frontend2/*", "models/*", "ocr-env/*"] if reload_enabled else None,
    )
