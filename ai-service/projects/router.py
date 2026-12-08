"""FastAPI router for project lifecycle and client review endpoints."""
from __future__ import annotations

import logging
import secrets
import threading
from pathlib import PurePosixPath
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse

from agents.summarizer import cache_key, summarizer_node
from intake.intake import MAX_BYTES, FileTooLargeError, IntakeError, InvalidInputError, ingest
from llm import LLMError
from schemas import (
    ClientDecisionRequest,
    ClientDecisionResponse,
    ClientQuestion,
    ClientRequirement,
    ClientReviewResponse,
    CreateProjectResponse,
    NormalizedDoc,
    ProjectDetail,
    ProjectListResponse,
    ProjectProgress,
    ProjectSummary,
    ProjectRequirementsResponse,
    Requirement,
    ReviewRequest,
    ReviewResponse,
    SendResponse,
)

from .status import WrongStatusError
from .storage import InvalidTokenError, ProjectNotFoundError, ProjectStore

log = logging.getLogger("projects")
router = APIRouter()


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def get_store(request: Request) -> ProjectStore:
    return request.app.state.store


def _project_name_from_filename(filename: str) -> str:
    stem = PurePosixPath(filename).stem.replace("_", " ").replace("-", " ").strip()
    return stem or filename


# Extraction progress of projects still processing (kept in memory: it only matters live).
_progress: dict[str, ProjectProgress] = {}
_progress_lock = threading.Lock()

CACHE_HIT_WARNING = (
    "Loaded the saved extraction for this exact document; no new LLM calls were made."
)


def _set_progress(project_id: str, stage: str, done: int, total: int) -> None:
    with _progress_lock:
        _progress[project_id] = ProjectProgress(stage=stage, done=done, total=total)  # type: ignore[arg-type]


# One extraction at a time: every document shares the same LLM rate limit (tokens per
# minute), so running several at once makes all of them hit HTTP 429 and fail.
# Later uploads wait in the "queued" stage until the running one finishes.
_extraction_lock = threading.Lock()


def _summarize_in_background(
    store: ProjectStore, project_id: str, doc: NormalizedDoc
) -> None:
    try:
        key = cache_key(doc)
        req_list = store.get_cached_summary(key) if key else None
        if req_list is not None:
            log.info("Summarizer result reused from cache for project=%s", project_id)
            store.add_warning(project_id, CACHE_HIT_WARNING)
        else:
            _set_progress(project_id, "queued", 0, 0)
            with _extraction_lock:
                _set_progress(project_id, "extracting", 0, 0)
                req_list = summarizer_node(
                    doc, progress=lambda stage, done, total: _set_progress(project_id, stage, done, total)
                )
            if key:
                store.save_cached_summary(key, req_list)
        store.complete_processing(project_id, req_list)
    except LLMError as exc:
        log.warning(
            "Background summarizer failed for project=%s (%s)",
            project_id,
            type(exc).__name__,
        )
        store.fail_processing(
            project_id,
            f"Requirement extraction failed: {exc}",
        )
    except Exception as exc:
        log.error(
            "Unexpected error in summarizer background task (project=%s error=%s)",
            project_id,
            type(exc).__name__,
        )
        store.fail_processing(
            project_id,
            "Requirement extraction failed due to an unexpected internal error.",
        )
    finally:
        with _progress_lock:
            _progress.pop(project_id, None)


def _to_client_requirement(req: Requirement) -> ClientRequirement:
    return ClientRequirement(
        id=req.id,
        source_quote=req.source_quote,
        text=req.text,
        type=req.type,
        priority=req.priority,
        clarifying_questions=list(req.clarifying_questions),
        assumptions=list(req.assumptions),
        version=req.version,
    )


def _compute_changed_req_ids(
    current: list[Requirement], previous: Optional[list[Requirement]]
) -> list[str]:
    if previous is None:
        return []
    prev_by_id = {r.id: r for r in previous}
    changed: list[str] = []
    for req in current:
        old = prev_by_id.get(req.id)
        if old is None:
            changed.append(req.id)
            continue
        if (
            old.text != req.text
            or old.priority != req.priority
            or old.type != req.type
            or old.source_quote != req.source_quote
            or old.clarifying_questions != req.clarifying_questions
            or old.assumptions != req.assumptions
        ):
            changed.append(req.id)
    return changed


@router.post("/projects", response_model=CreateProjectResponse, status_code=201)
def create_project(
    background_tasks: BackgroundTasks,
    file: Optional[UploadFile] = File(None),
    source_type: Optional[str] = Form(None),
    uploaded_by: Optional[str] = Form(None),
    store: ProjectStore = Depends(get_store),
) -> CreateProjectResponse | JSONResponse:
    if file is None or not file.filename:
        return error_response(400, "invalid_file", "A requirements document file is required.")

    data = file.file.read(MAX_BYTES + 1)
    try:
        doc = ingest(data, file.filename, source_type or "", uploaded_by or "")
    except FileTooLargeError as exc:
        return error_response(413, "file_too_large", str(exc))
    except InvalidInputError as exc:
        return error_response(400, "invalid_input", str(exc))
    except IntakeError as exc:
        return error_response(400, "invalid_file", str(exc))
    except Exception as exc:
        log.error("Project intake failed unexpectedly: %s", type(exc).__name__)
        return error_response(500, "internal_error", "Could not process the uploaded file.")

    project_id = f"proj_{secrets.token_hex(6)}"
    store.create_project(
        project_id=project_id,
        name=_project_name_from_filename(doc.filename),
        doc=doc,
    )
    background_tasks.add_task(_summarize_in_background, store, project_id, doc)
    return CreateProjectResponse(project_id=project_id, status="processing")


@router.get("/projects", response_model=ProjectListResponse)
def list_projects(store: ProjectStore = Depends(get_store)) -> ProjectListResponse:
    return ProjectListResponse(projects=[ProjectSummary(**p) for p in store.list_projects()])


@router.post("/projects/{project_id}/retry", response_model=CreateProjectResponse, status_code=202)
def retry_project(
    project_id: str,
    background_tasks: BackgroundTasks,
    store: ProjectStore = Depends(get_store),
) -> CreateProjectResponse | JSONResponse:
    """Run requirement extraction again for a failed project, from its stored document."""
    try:
        doc = store.restart_processing(project_id)
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")
    except WrongStatusError:
        return error_response(409, "wrong_status", "Only a failed extraction can be retried.")
    background_tasks.add_task(_summarize_in_background, store, project_id, doc)
    return CreateProjectResponse(project_id=project_id, status="processing")


@router.get("/projects/{project_id}", response_model=ProjectDetail)
def get_project(
    project_id: str, store: ProjectStore = Depends(get_store)
) -> ProjectDetail | JSONResponse:
    try:
        proj = store.get_project(project_id)
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")
    detail = ProjectDetail(**proj)
    if detail.status == "processing":
        with _progress_lock:
            detail.progress = _progress.get(project_id)
    return detail


@router.get("/projects/{project_id}/requirements", response_model=ProjectRequirementsResponse)
def get_project_requirements(
    project_id: str, store: ProjectStore = Depends(get_store)
) -> ProjectRequirementsResponse | JSONResponse:
    try:
        proj = store.get_project(project_id)
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")

    if proj["status"] in ("processing", "failed") or proj["current_version"] < 1:
        return error_response(
            409,
            "wrong_status",
            f"Requirements are not available while project status is '{proj['status']}'.",
        )

    ver = store.get_version(project_id, proj["current_version"])
    if ver is None:
        return error_response(404, "not_found", "Requirements version not found.")

    return ProjectRequirementsResponse(
        project_id=project_id,
        version=ver["version"],
        status=proj["status"],
        summary=ver["summary"],
        requirements=ver["requirements"],
        assumptions=ver["assumptions"],
    )


@router.post("/projects/{project_id}/review", response_model=ReviewResponse)
def review_project(
    project_id: str,
    body: ReviewRequest,
    store: ProjectStore = Depends(get_store),
) -> ReviewResponse | JSONResponse:
    try:
        proj = store.get_project(project_id)
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")

    if proj["status"] not in ("ready_for_review", "changes_requested", "approved_locked"):
        return error_response(
            409,
            "wrong_status",
            f"Cannot review project while status is '{proj['status']}'.",
        )
    if body.version != proj["current_version"]:
        return error_response(
            409,
            "wrong_status",
            f"Version mismatch: current version is {proj['current_version']}.",
        )

    ver = store.get_version(project_id, proj["current_version"])
    if ver is None:
        return error_response(404, "not_found", "Requirements version not found.")

    reqs = [r.model_copy(deep=True) for r in ver["requirements"]]
    by_id = {r.id: r for r in reqs}

    for edit in body.edits:
        target = by_id.get(edit.req_id)
        if target is None:
            return error_response(
                400, "invalid_input", f"Unknown requirement id: {edit.req_id}"
            )
        if edit.text is not None:
            target.text = edit.text
        if edit.priority is not None:
            target.priority = edit.priority
        if edit.status is not None:
            target.status = edit.status

    for ans in body.answers:
        target = by_id.get(ans.req_id)
        if target is None:
            return error_response(
                400, "invalid_input", f"Unknown requirement id: {ans.req_id}"
            )
        if ans.question_index < 0 or ans.question_index >= len(target.clarifying_questions):
            return error_response(
                400,
                "invalid_input",
                f"Invalid question_index {ans.question_index} for {ans.req_id}.",
            )
        question_text = target.clarifying_questions[ans.question_index]
        target.assumptions.append(f"{question_text} -> {ans.answer}")

    try:
        new_version, new_status = store.save_review(
            project_id=project_id,
            expected_version=body.version,
            updated_requirements=reqs,
        )
    except WrongStatusError as exc:
        return error_response(409, exc.code, str(exc))
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")

    return ReviewResponse(version=new_version, status=new_status)  # type: ignore[arg-type]


@router.post("/projects/{project_id}/send", response_model=SendResponse)
def send_project_to_client(
    project_id: str, store: ProjectStore = Depends(get_store)
) -> SendResponse | JSONResponse:
    token = secrets.token_urlsafe(32)
    try:
        version = store.freeze_and_send(project_id, token)
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")
    except WrongStatusError as exc:
        return error_response(409, exc.code, str(exc))

    return SendResponse(
        version=version,
        token=token,
        client_url=f"/review/{token}",
        status="sent_to_client",
    )


@router.get("/review/{token}", response_model=ClientReviewResponse)
def get_client_review(
    token: str, store: ProjectStore = Depends(get_store)
) -> ClientReviewResponse | JSONResponse:
    try:
        proj, ver = store.get_version_by_token(token)
    except InvalidTokenError as exc:
        return error_response(404, exc.code, str(exc))
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")

    prev_reqs: Optional[list[Requirement]] = None
    if ver["version"] > 1:
        prev_ver = store.get_version(proj["project_id"], ver["version"] - 1)
        if prev_ver is not None:
            prev_reqs = prev_ver["requirements"]

    reqs: list[Requirement] = ver["requirements"]
    questions = [
        ClientQuestion(req_id=req.id, question_index=idx, question=q)
        for req in reqs
        for idx, q in enumerate(req.clarifying_questions)
    ]

    return ClientReviewResponse(
        project_name=proj["name"],
        version=ver["version"],
        prepared_by=proj["uploaded_by"],
        status=ver["status"],
        summary=ver["summary"],
        requirements=[_to_client_requirement(r) for r in reqs],
        questions=questions,
        assumptions=ver["assumptions"],
        changed_req_ids=_compute_changed_req_ids(reqs, prev_reqs),
    )


@router.post("/review/{token}/decision", response_model=ClientDecisionResponse)
def post_client_decision(
    token: str,
    body: ClientDecisionRequest,
    store: ProjectStore = Depends(get_store),
) -> ClientDecisionResponse | JSONResponse:
    if body.decision == "changes_requested" and (not body.comment or not body.comment.strip()):
        return error_response(
            400,
            "invalid_input",
            "A comment is required when requesting changes.",
        )

    answers_payload = (
        [a.model_dump(mode="json") for a in body.answers]
        if body.answers is not None
        else None
    )
    try:
        status, approval = store.record_client_decision(
            token=token,
            decision=body.decision,
            comment=body.comment.strip() if body.comment else None,
            answers=answers_payload,
            approver_name=body.approver_name.strip(),
            approver_email=body.approver_email.strip(),
        )
    except InvalidTokenError as exc:
        return error_response(404, exc.code, str(exc))
    except ProjectNotFoundError:
        return error_response(404, "not_found", "Project not found.")
    except WrongStatusError as exc:
        return error_response(409, exc.code, str(exc))

    return ClientDecisionResponse(status=status, approval_record=approval)  # type: ignore[arg-type]
