"""FastAPI application entrypoint mounting intake and project workflow routers."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from intake.router import router as intake_router
from projects.router import router as projects_router
from projects.storage import ProjectStore

log = logging.getLogger("app")
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def _load_env_file(path: Path = ENV_FILE) -> None:
    """Load KEY=value lines from the repo-root .env. Real environment variables win; blank values are skipped."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


_load_env_file()
DEFAULT_FRONTEND_ORIGIN = "http://localhost:5173"
# Our own loggers. They log metadata only (timings, counts, ids), never document text or keys.
APP_LOGGERS = ("app", "intake", "llm", "summarizer", "projects")


def _configure_logging() -> None:
    """Show INFO lines from our loggers in the uvicorn terminal (e.g. LLM call timings)."""
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)-9s %(name)s: %(message)s"))
    for name in APP_LOGGERS:
        logger = logging.getLogger(name)
        if not logger.handlers:
            logger.addHandler(handler)
            logger.setLevel(level)


_configure_logging()


def _allowed_origins() -> list[str]:
    raw = os.getenv("FRONTEND_ORIGIN", DEFAULT_FRONTEND_ORIGIN)
    origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    return origins or [DEFAULT_FRONTEND_ORIGIN]


def create_app(db_path: str | Path | None = None) -> FastAPI:
    app = FastAPI(title="Requirement Verification AI Service")
    app.state.store = ProjectStore(db_path=db_path)
    interrupted = app.state.store.fail_interrupted()
    if interrupted:
        log.warning("Marked %d interrupted extraction(s) as failed; they can be retried.", interrupted)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_request: Request, exc: StarletteHTTPException):
        code = "not_found" if exc.status_code == 404 else "http_error"
        message = str(exc.detail) if exc.detail else "Request failed."
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            code = str(exc.detail["code"])
            message = str(exc.detail.get("message", message))
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": code, "message": message}},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "invalid_input", "message": "Request validation failed."}},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception):
        log.error("Unhandled exception: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "Internal server error."}},
        )

    app.include_router(intake_router)
    app.include_router(projects_router)
    return app


app = create_app()
