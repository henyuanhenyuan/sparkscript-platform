from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api import assistant as assistant_api
from app.api import buyin_setup, research_worksheets
from app.core import buyin_setup_resume
from app.api import research_dashboard, research_creators, library_deletion
from app.api import research_model
from app.api import collections as collections_api
from app.api import creators as creators_api
from app.api import decisions as decisions_api
from app.api import douyin as douyin_api
from app.api import export as export_api
from app.api import feedback as feedback_api
from app.api import hooks as hooks_api
from app.api import knowledge as knowledge_api
from app.api import integrations as integrations_api
from app.api import mcp_servers as mcp_servers_api
from app.api import memories as memories_api
from app.api import model_settings as model_settings_api
from app.api import metrics as metrics_api
from app.api import pipeline as pipeline_api
from app.api import product_tasks as product_tasks_api
from app.api import research as research_api
from app.api import research_runs as research_runs_api
from app.api import research_upload as research_upload_api
from app.api import review_decisions as review_decisions_api
from app.api import reviews as reviews_api
from app.api import rewrite as rewrite_api
from app.api import roles as roles_api
from app.api import rpa as rpa_api
from app.api import scripts as scripts_api
from app.api import script_human_review
from app.api import sentences as sentences_api
from app.api import session as session_api
from app.api import skills as skills_api
from app.api import sessions as sessions_api
from app.api import users as users_api
from app.api import workbench as workbench_api
from app.core import llm
from app.core import knowledge_sync
from app.core.research import sources as research_sources
from app.core import auth
from app.core import buyin_setup as buyin_setup_core
from app.core import douyin_login
from app.core.research.runs import recover_interrupted_runs, shutdown as stop_research_runs
from app.core.scripts.review_runs import recover_interrupted_rewrites, shutdown as stop_script_rewrites
from app.core.collections import archive_stale
from app.core.db import database_ok, engine
from app.core.errors import ApiError
from app.core.hooks import seed_hooks
from app.core.local_mcp import ensure_local_mcp, shutdown_local_mcp
from app.core.research.model_selection import selected_model_ready
from app.core.pipeline import (
    recover_interrupted_steps,
    repair_empty_search_steps,
    repair_missing_selection,
    shutdown as stop_pipeline_tasks,
)
from app.core.scripts.drafts import recover_interrupted_drafts, shutdown as stop_script_drafts
from app.mcp import server as mcp_server
from app.core.rbac import init_rbac
from app.core.seed import ensure_admin, seed_rbac
from app.core.seed_data import seed_workbench_data


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_rbac()
    await seed_rbac()
    await ensure_admin()
    await seed_workbench_data()
    await seed_hooks()
    await archive_stale()
    await recover_interrupted_steps()
    await recover_interrupted_runs()
    await recover_interrupted_rewrites()
    await recover_interrupted_drafts()
    await repair_empty_search_steps()
    await repair_missing_selection()
    await ensure_local_mcp()
    await douyin_login.restore_cookie_file()
    knowledge_sync.touch("startup")
    yield
    await buyin_setup_resume.shutdown()
    buyin_setup_core.shutdown()
    await stop_research_runs()
    await stop_script_rewrites()
    await stop_script_drafts()
    await stop_pipeline_tasks()
    await knowledge_sync.stop()
    shutdown_local_mcp()
    await llm.close_client()
    await research_sources.close_client()
    await engine.dispose()


app = FastAPI(title="MCN Workbench API", version="1.0.0", lifespan=lifespan)

app.include_router(session_api.router, prefix="/api")
app.include_router(buyin_setup.router, prefix="/api")
app.include_router(research_worksheets.router, prefix="/api")
app.include_router(research_dashboard.router, prefix="/api")
app.include_router(research_creators.router, prefix="/api")
app.include_router(library_deletion.router, prefix="/api")
app.include_router(research_model.router, prefix="/api")
app.include_router(douyin_api.router, prefix="/api")
app.include_router(sessions_api.router, prefix="/api")
app.include_router(users_api.router, prefix="/api")
app.include_router(model_settings_api.router, prefix="/api")
app.include_router(roles_api.router, prefix="/api")
legacy_access = [Depends(auth.require_permission("legacy.workflow"))]
app.include_router(workbench_api.router, prefix="/api", dependencies=legacy_access)
app.include_router(scripts_api.router, prefix="/api")
app.include_router(script_human_review.router, prefix="/api")
app.include_router(feedback_api.router, prefix="/api")
app.include_router(reviews_api.router, prefix="/api")
app.include_router(sentences_api.router, prefix="/api")
app.include_router(decisions_api.router, prefix="/api")
app.include_router(export_api.router, prefix="/api")
app.include_router(rewrite_api.router, prefix="/api")
app.include_router(product_tasks_api.router, prefix="/api", dependencies=legacy_access)
app.include_router(research_api.router, prefix="/api")
app.include_router(research_runs_api.router, prefix="/api")
app.include_router(research_upload_api.router, prefix="/api")
app.include_router(pipeline_api.router, prefix="/api", dependencies=legacy_access)
app.include_router(review_decisions_api.router, prefix="/api", dependencies=legacy_access)
app.include_router(hooks_api.router, prefix="/api")
app.include_router(metrics_api.router, prefix="/api")
app.include_router(knowledge_api.router, prefix="/api")
app.include_router(integrations_api.router, prefix="/api")
app.include_router(memories_api.router, prefix="/api")
app.include_router(rpa_api.router, prefix="/api")
app.include_router(creators_api.router, prefix="/api")
app.include_router(collections_api.router, prefix="/api")
app.include_router(assistant_api.router, prefix="/api")
app.include_router(mcp_servers_api.router, prefix="/api")
app.include_router(skills_api.router, prefix="/api")
app.include_router(mcp_server.router)


@app.exception_handler(ApiError)
async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={**exc.details, "error": exc.message})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Per-endpoint messages are ported with each module; see docs/feature-parity.md.
    return JSONResponse(status_code=400, content={"error": "请求内容格式不正确。"})


@app.get("/healthz")
async def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.get("/readyz")
async def readyz() -> JSONResponse:
    database = await database_ok()
    model = database and await selected_model_ready()
    ready = bool(database and model)
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"ok": ready, "database": database, "model": model},
    )