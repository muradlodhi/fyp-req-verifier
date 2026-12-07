"""Intake Agent: turns an uploaded file into a clean, chunked NormalizedDoc.

No LLM calls happen in this package. Uploaded documents are untrusted data.
"""
from .intake import (
    EmptyFileError,
    EncryptedFileError,
    FileTooLargeError,
    IntakeError,
    InvalidFileError,
    InvalidInputError,
    UnsupportedFileError,
    ingest,
)
from .schemas import Chunk, Detected, NormalizedDoc

__all__ = [
    "ingest",
    "Chunk",
    "Detected",
    "NormalizedDoc",
    "IntakeError",
    "InvalidInputError",
    "EmptyFileError",
    "UnsupportedFileError",
    "InvalidFileError",
    "EncryptedFileError",
    "FileTooLargeError",
]
