"""FastAPI entry point. Configure logging before other imports, register security, rate-limiting, HTTP logging and CORS middleware, then mount health, auth, ingestion and chat routes. Run locally with `uvicorn app.main:app --reload`."""

from app.config.settings import settings
from app.logger import configure_logger, logger

# Configure logging before importing routers and before
# lifespan creates the shared service container.
configure_logger()

if settings.app_env.lower() not in {"development", "local", "test"} and (
    len(settings.auth_secret_key) < 32 or settings.auth_secret_key.startswith("change-me")
):
    raise RuntimeError("AUTH_SECRET_KEY must be a random value of at least 32 characters outside development (openssl rand -hex 32).")

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from app.middleware import (
    LoggingMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.routers.auth_router import router as auth_router
from app.routers.health_router import router as health_router
from app.routers.ingest_router import router as ingest_router
from app.routers.chat_router import router as chat_router
from app.routers.observability_router import router as observability_router
from app.service_container import ApplicationServices


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Create network clients in the active worker and close them on shutdown."""
    services = ApplicationServices()
    application.state.services = services
    try:
        yield
    finally:
        await services.close()

app = FastAPI(
    title=settings.app_name,
    version="0.0.1",
    description="Agentic RAG Platform backend with auth, Redis memory, MongoDB Atlas hybrid search (full-text + vector), LangGraph orchestration, and RAG-oriented agents.",
    lifespan=lifespan,
)


@app.exception_handler(RedisError)
async def account_storage_unavailable(_: Request, exc: RedisError) -> JSONResponse:
    logger.bind(error_type=type(exc).__name__).error("Account storage unavailable.")
    return JSONResponse(status_code=503, content={"detail": "Account storage is temporarily unavailable. Please try again."})


app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware, requests_per_minute=settings.rate_limit_requests_per_minute)
app.add_middleware(LoggingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.backend_cors_origins,
    allow_origin_regex=(
        settings.backend_cors_dev_origin_regex
        if settings.app_env.lower() in {"development", "local"}
        else None
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(auth_router)
app.include_router(ingest_router)
app.include_router(chat_router)
app.include_router(observability_router)

logger.bind(
    app_name=settings.app_name,
    api_prefix=settings.api_prefix,
    llm_provider=settings.llm_provider,
    mongodb_collection=settings.mongodb_collection,
).info("Application startup configured.")
