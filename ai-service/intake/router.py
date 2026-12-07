"""FastAPI router: POST /intake."""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse

from .intake import MAX_BYTES, IntakeError, ingest
from .schemas import NormalizedDoc

log = logging.getLogger("intake")
router = APIRouter()


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


@router.post("/intake", response_model=NormalizedDoc)
def intake_endpoint(
    file: Optional[UploadFile] = File(None),
    source_type: Optional[str] = Form(None),
    uploaded_by: Optional[str] = Form(None),
) -> NormalizedDoc | JSONResponse:
    """Accept a multipart upload and return the NormalizedDoc as JSON.

    This is a plain `def` on purpose: parsing is CPU-bound, so FastAPI runs it
    in a worker thread instead of blocking the event loop.
    """
    if file is None or not file.filename:
        return _error_response(400, "invalid_input", "file is required")
    # Read at most MAX_BYTES + 1 so an oversize file is detected without loading all of it.
    data = file.file.read(MAX_BYTES + 1)
    try:
        return ingest(data, file.filename, source_type or "", uploaded_by or "")
    except IntakeError as exc:
        return _error_response(exc.status_code, exc.code, str(exc))
    except Exception as exc:
        # Never log or return document text. Only the exception type is logged.
        log.error("intake failed unexpectedly: %s", type(exc).__name__)
        return _error_response(500, "internal_error", "could not process the file")
