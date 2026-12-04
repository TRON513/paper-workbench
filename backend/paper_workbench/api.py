"""Standalone API for the Research Evidence Workbench."""

import sqlite3
from contextlib import asynccontextmanager

import httpx
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from .config import Settings, get_settings
from .deep_research_routes import router as deep_research_router
from .hypothesis_routes import router as hypothesis_router

from .library_store import LibraryStore
from .method_suggestion_routes import router as method_suggestion_router
from .method_tree_routes import router as method_tree_router
from .rag_retrieval import RagRetriever
from .rag_routes import router as rag_router
from .run_routes import router as research_router
from .run_store import RunStore
from .worker_runtime import readiness
from .zotero_routes import router as zotero_router

router = APIRouter()
router.include_router(research_router)
router.include_router(zotero_router)
router.include_router(rag_router)
router.include_router(deep_research_router)
router.include_router(hypothesis_router)
router.include_router(method_tree_router)
router.include_router(method_suggestion_router)


def initialize_workbench(app: FastAPI, settings: Settings) -> None:
    app.state.library = LibraryStore(settings.workbench_data_dir)
    app.state.workbench_runs = RunStore(app.state.library.db)
    app.state.workbench_settings = settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        initialize_workbench(app, settings)
        retrieval = RagRetriever(settings, app.state.library)
        try:
            with httpx.Client(timeout=httpx.Timeout(60, connect=5), trust_env=False) as client:
                app.state.rag_retriever = retrieval
                app.state.rag_client = client
                yield
        finally:
            retrieval.close()

    api = FastAPI(title="Paper Workbench API", lifespan=lifespan)
    api.include_router(router)
    api.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @api.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/ready", responses={503: {"description": "Worker or database unavailable"}})
    def ready(request: Request, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        try:
            worker_ready, queued, running = readiness(request.app.state.library.db)
        except sqlite3.Error:
            response.status_code = 503
            return {"status": "unavailable", "worker": "unavailable", "queued": None, "running": None,
                    "reason": "database_unavailable"}
        if not worker_ready:
            response.status_code = 503
            return {"status": "unavailable", "worker": "unavailable", "queued": queued, "running": running,
                    "reason": "worker_unavailable"}
        return {"status": "ok", "worker": "ready", "queued": queued, "running": running}

    return api


app = create_app()
