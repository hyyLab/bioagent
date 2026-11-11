"""BioResearch Agent - FastAPI application entry point."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.config import get_settings
from app.database import init_db
from app.task_worker import start_worker


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    start_worker()
    yield


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="BioResearch Agent",
                  description="ReAct + Multi-Agent bioinformatics research assistant",
                  version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)

    # serve the built frontend if present (production-style deployment).
    # /assets is served statically; every other non-API path falls back to
    # index.html so client-side routes (React Router) work on refresh.
    dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
    if dist.exists():
        assets = dist / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        from fastapi import HTTPException
        from fastapi.responses import FileResponse

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str):
            if full_path.startswith("api/") or full_path == "api":
                raise HTTPException(404, "Not Found")
            candidate = (dist / full_path).resolve()
            if candidate.is_file() and str(candidate).startswith(str(dist.resolve())):
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")
    return app


app = create_app()
