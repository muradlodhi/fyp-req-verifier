"""Re-export shared document intake models from canonical ai-service/schemas.py."""
from schemas import (
    Chunk,
    ChunkKind,
    Detected,
    DocumentStyle,
    ExtractionReport,
    NormalizedDoc,
    PageStat,
    RemovedLine,
    SectionRole,
    SourceType,
)

__all__ = [
    "Chunk",
    "ChunkKind",
    "Detected",
    "DocumentStyle",
    "ExtractionReport",
    "NormalizedDoc",
    "PageStat",
    "RemovedLine",
    "SectionRole",
    "SourceType",
]
