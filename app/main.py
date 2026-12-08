"""FastAPI application entry point. Every route lives under /api."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import admin, auth, health, library_admin, school
from app.core.config import settings
from app.core.database import check_rls_safety
from app.core.keepalive import KeepAlive
from app.library.worker import start_worker, stop_worker

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if problem := check_rls_safety():
        log.warning("SECURITY: %s", problem)
    start_worker()  # reads uploaded textbooks in the background
    yield
    stop_worker()


app = FastAPI(
    title=f"{settings.app_name} API",
    version="0.2.0",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

# Slow saves send spaces while they work, so Cloudflare doesn't give up (error 524).
app.add_middleware(KeepAlive)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for module in (health, auth, admin, library_admin, school):
    app.include_router(module.router, prefix="/api")
