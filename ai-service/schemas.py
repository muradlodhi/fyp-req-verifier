"""Canonical shared Pydantic models (source of truth for backend and API)."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

# ---------------------------------------------------------------------------
# Intake / Document models
# ---------------------------------------------------------------------------
SourceType = Literal["client_brief", "freelancer_srs"]
ChunkKind = Literal["heading", "paragraph", "list", "table"]
SectionRole = Literal["front_matter", "toc", "body", "appendix", "unknown"]
DocumentStyle = Literal["structured_srs", "user_stories", "informal_brief", "unknown"]


class Chunk(BaseModel):
    chunk_id: str = Field(description='Sequential id assigned by code, e.g. "c001".')
    text: str = Field(description="Exactly NormalizedDoc.raw_text[start_char:end_char].")
    start_char: int = Field(ge=0, description="Inclusive offset into raw_text.")
    end_char: int = Field(gt=0, description="Exclusive offset into raw_text.")
    page: Optional[int] = Field(default=None, description="1-based page (PDF only).")
    section_heading: Optional[str] = Field(
        default=None, description="Nearest heading above (or equal to) this chunk."
    )
    kind: ChunkKind
    # --- added in intake v2 (all optional, with defaults) ---
    section_path: list[str] = Field(
        default_factory=list,
        description='Headings from the top level down, e.g. ["3. Specific requirements", "3.2 Functional requirements"].',
    )
    section_role: SectionRole = Field(
        default="unknown",
        description="front_matter (cover, revision history), toc, body, appendix.",
    )
    requirement_refs: list[str] = Field(
        default_factory=list,
        description="Requirement IDs mentioned in this chunk (excluding defines_ref), in order.",
    )
    defines_ref: Optional[str] = Field(
        default=None,
        description='The requirement ID this chunk defines, e.g. "FR6" for a block starting "ID: FR6".',
    )
    contains_pii: bool = Field(
        default=False,
        description="True if personal data (ID number, email, phone) was found here and replaced "
        "with a placeholder ([ID NUMBER], [EMAIL], [PHONE]).",
    )


class Detected(BaseModel):
    has_glossary: bool = False
    has_vision_section: bool = False
    has_use_cases: bool = False
    has_tables: bool = False
    headings: list[str] = Field(default_factory=list)
    # --- added in intake v2 ---
    has_requirement_ids: bool = False
    id_scheme: list[str] = Field(
        default_factory=list, description='ID prefixes in use, most frequent first, e.g. ["FR", "QR"].'
    )
    document_style: DocumentStyle = "unknown"


class RemovedLine(BaseModel):
    text: str = Field(description="One example of the removed line.")
    count: int = Field(ge=1)
    reason: str = Field(
        description="repeated_header_footer | page_number | unreadable_characters | hidden_text | personal_data"
    )


class PageStat(BaseModel):
    page: int = Field(ge=1)
    chars_raw: int = Field(ge=0, description="Non-whitespace characters extracted from the page.")
    chars_final: int = Field(ge=0, description="Non-whitespace characters kept after cleaning.")


class ExtractionReport(BaseModel):
    """How much text survived extraction. Character counts ignore whitespace."""

    pages_total: int = Field(default=0, ge=0, description="0 for non-PDF files.")
    pages_with_text: int = Field(default=0, ge=0)
    chars_raw: int = Field(default=0, ge=0)
    chars_final: int = Field(default=0, ge=0)
    retention_ratio: float = Field(
        default=1.0,
        ge=0,
        description="chars_final / (chars_raw - characters in removed_lines). Below 0.85 means text went missing.",
    )
    removed_lines: list[RemovedLine] = Field(default_factory=list)
    per_page: list[PageStat] = Field(default_factory=list)
    suspect: bool = Field(default=False, description="True if coverage checks failed; see warnings.")


class NormalizedDoc(BaseModel):
    doc_id: str
    filename: str = Field(description="Display only. Never used as a file path.")
    source_type: SourceType
    uploaded_by: str
    sha256: str = Field(description="SHA-256 of the ORIGINAL uploaded bytes.")
    uploaded_at: datetime
    page_count: Optional[int] = Field(default=None, description="PDF only.")
    raw_text: str = Field(
        description="The CLEANED text. All chunk offsets point into this string."
    )
    chunks: list[Chunk] = Field(default_factory=list)
    detected: Detected = Field(default_factory=Detected)
    warnings: list[str] = Field(default_factory=list)
    extraction_report: Optional[ExtractionReport] = Field(
        default=None, description="Added in intake v2. Always set by ingest()."
    )

    @model_validator(mode="after")
    def _check_chunk_offsets(self) -> "NormalizedDoc":
        """The core guarantee: raw_text[start:end] == chunk.text for every chunk."""
        seen: set[str] = set()
        prev_end = 0
        for c in self.chunks:
            if c.chunk_id in seen:
                raise ValueError(f"duplicate chunk_id {c.chunk_id}")
            seen.add(c.chunk_id)
            if not (0 <= c.start_char < c.end_char <= len(self.raw_text)):
                raise ValueError(f"{c.chunk_id}: offsets out of range")
            if self.raw_text[c.start_char : c.end_char] != c.text:
                raise ValueError(f"{c.chunk_id}: text does not match raw_text slice")
            if c.start_char < prev_end:
                raise ValueError(f"{c.chunk_id}: overlaps or out of order")
            prev_end = c.end_char
        return self


# ---------------------------------------------------------------------------
# Requirement models
# ---------------------------------------------------------------------------
RequirementType = Literal["functional", "non_functional"]
RequirementPriority = Literal["must", "should", "could", "wont"]
VerificationMethod = Literal["test", "static_check", "manual"]
RequirementStatus = Literal["draft", "clear", "needs_clarification", "deferred"]


class Requirement(BaseModel):
    id: str = Field(description='Sequential requirement ID, e.g. "REQ-001".')
    source_quote: str = Field(
        description="Verbatim quote copied from NormalizedDoc.raw_text."
    )
    chunk_id: str
    source_ref: Optional[str] = Field(
        default=None,
        description='The document\'s own ID for this requirement, e.g. "FR6" (set by code from the chunk).',
    )
    text: str
    type: RequirementType
    priority: RequirementPriority
    ambiguities: list[str] = Field(default_factory=list)
    clarifying_questions: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    verification_method: VerificationMethod
    status: RequirementStatus
    version: int = Field(default=1, ge=1)


class RequirementList(BaseModel):
    summary: str
    requirements: list[Requirement] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Project workflow & API envelope models
# ---------------------------------------------------------------------------
ProjectStatus = Literal[
    "processing",
    "ready_for_review",
    "sent_to_client",
    "changes_requested",
    "approved_locked",
    "superseded",
    "failed",
]


class ApprovalRecord(BaseModel):
    version: int = Field(ge=1)
    requirements_hash: str
    approved_at: datetime
    approver_name: str
    approver_email: str


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorEnvelope(BaseModel):
    error: ErrorDetail


class ClientRequirement(BaseModel):
    """Client-safe view of a Requirement (omits freelancer/internal fields)."""

    id: str
    source_quote: str
    text: str
    type: RequirementType
    priority: RequirementPriority
    clarifying_questions: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)


class CreateProjectResponse(BaseModel):
    project_id: str
    status: Literal["processing"]


class ProjectProgress(BaseModel):
    """How far requirement extraction has got (only while status is "processing")."""

    stage: Literal["queued", "extracting", "rechecking", "summarizing"]
    done: int = Field(ge=0)
    total: int = Field(ge=0)


class ProjectDetail(BaseModel):
    project_id: str
    name: str
    status: ProjectStatus
    current_version: int = Field(ge=0)
    source_type: SourceType
    uploaded_by: str
    created_at: datetime
    warnings: list[str] = Field(default_factory=list)
    progress: Optional[ProjectProgress] = None


class ProjectSummary(BaseModel):
    """One row of the project list."""

    project_id: str
    name: str
    status: ProjectStatus
    current_version: int = Field(ge=0)
    source_type: SourceType
    created_at: datetime
    requirement_count: int = Field(ge=0)


class ProjectListResponse(BaseModel):
    projects: list[ProjectSummary]


class ProjectRequirementsResponse(RequirementList):
    project_id: str
    version: int = Field(ge=1)
    status: ProjectStatus


class ReviewEdit(BaseModel):
    req_id: str
    text: Optional[str] = None
    priority: Optional[RequirementPriority] = None
    status: Optional[RequirementStatus] = None


class ReviewAnswer(BaseModel):
    req_id: str
    question_index: int = Field(ge=0)
    answer: str


FreelancerDecision = Literal["ready_to_send", "revise"]


class ReviewRequest(BaseModel):
    version: int = Field(ge=1)
    edits: list[ReviewEdit] = Field(default_factory=list)
    answers: list[ReviewAnswer] = Field(default_factory=list)
    freelancer_decision: FreelancerDecision


class ReviewResponse(BaseModel):
    version: int = Field(ge=1)
    status: ProjectStatus


class SendResponse(BaseModel):
    version: int = Field(ge=1)
    token: str
    client_url: str
    status: Literal["sent_to_client"]


class ClientQuestion(BaseModel):
    req_id: str
    question_index: int = Field(ge=0)
    question: str


class ClientReviewResponse(BaseModel):
    project_name: str
    version: int = Field(ge=1)
    prepared_by: str
    status: ProjectStatus
    summary: str
    requirements: list[ClientRequirement] = Field(default_factory=list)
    questions: list[ClientQuestion] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    changed_req_ids: list[str] = Field(default_factory=list)


class ClientDecisionAnswer(BaseModel):
    req_id: str
    question_index: int = Field(ge=0)
    answer: str
    accepted_as_open: bool = False


class ClientDecisionRequest(BaseModel):
    decision: Literal["approve", "changes_requested"]
    comment: Optional[str] = None
    answers: Optional[list[ClientDecisionAnswer]] = None
    approver_name: str
    approver_email: str


class ClientDecisionResponse(BaseModel):
    status: ProjectStatus
    approval_record: Optional[ApprovalRecord] = None
