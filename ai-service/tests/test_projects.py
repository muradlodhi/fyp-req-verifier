"""End-to-end and edge-case API tests for project workflow and review endpoints."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import projects.router as projects_router
from llm import LLMOutputError
from main import create_app
from schemas import NormalizedDoc, Requirement, RequirementList


def _fake_summary(doc: NormalizedDoc, progress=None) -> RequirementList:
    # Build two requirements whose source_quotes come from doc.raw_text.
    lines = [ln.strip() for ln in doc.raw_text.splitlines() if ln.strip()]
    q1 = lines[0] if lines else "Users must log in."
    q2 = lines[1] if len(lines) > 1 else q1
    return RequirementList(
        summary="Extracted project requirements.",
        assumptions=["Web application using HTTPS."],
        requirements=[
            Requirement(
                id="REQ-001",
                source_quote=q1,
                chunk_id=doc.chunks[0].chunk_id if doc.chunks else "c001",
                text="Users shall authenticate with email and password.",
                type="functional",
                priority="must",
                ambiguities=["password rules"],
                clarifying_questions=["What minimum password length is required?"],
                assumptions=[],
                verification_method="test",
                status="needs_clarification",
                version=1,
            ),
            Requirement(
                id="REQ-002",
                source_quote=q2,
                chunk_id=doc.chunks[-1].chunk_id if doc.chunks else "c001",
                text="Task list endpoint shall respond within 2 seconds.",
                type="non_functional",
                priority="should",
                ambiguities=[],
                clarifying_questions=[],
                assumptions=["Measured at 95th percentile."],
                verification_method="static_check",
                status="clear",
                version=1,
            ),
        ],
    )


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(projects_router, "summarizer_node", _fake_summary)
    app = create_app(db_path=tmp_path / "test.sqlite")
    return TestClient(app)


def _upload_sample(client: TestClient, content: bytes | None = None, name: str = "brief.txt"):
    data = (
        content
        if content is not None
        else b"Users must authenticate with email and password.\nThe task list must load quickly.\n"
    )
    return client.post(
        "/projects",
        data={"source_type": "client_brief", "uploaded_by": "murad"},
        files={"file": (name, data)},
    )


# --------------------------------------------------------------------------
# Happy path end-to-end
# --------------------------------------------------------------------------
def test_happy_path_create_review_send_and_approve(client: TestClient) -> None:
    # 1. Create project (POST /projects)
    r = _upload_sample(client)
    assert r.status_code == 201
    created = r.json()
    project_id = created["project_id"]
    assert created["status"] == "processing"

    # 2. Background summarizer completed -> ready_for_review
    r = client.get(f"/projects/{project_id}")
    assert r.status_code == 200
    proj = r.json()
    assert proj["status"] == "ready_for_review"
    assert proj["current_version"] == 1
    assert proj["source_type"] == "client_brief"
    assert proj["uploaded_by"] == "murad"

    # 3. Get requirements (freelancer view)
    r = client.get(f"/projects/{project_id}/requirements")
    assert r.status_code == 200
    reqs_body = r.json()
    assert reqs_body["version"] == 1
    assert reqs_body["status"] == "ready_for_review"
    assert len(reqs_body["requirements"]) == 2
    assert "chunk_id" in reqs_body["requirements"][0]
    assert "verification_method" in reqs_body["requirements"][0]

    # 4. Freelancer reviews & edits REQ-001
    r = client.post(
        f"/projects/{project_id}/review",
        json={
            "version": 1,
            "edits": [
                {
                    "req_id": "REQ-001",
                    "text": "Users shall authenticate with email and 12-char password.",
                    "status": "clear",
                }
            ],
            "answers": [
                {"req_id": "REQ-001", "question_index": 0, "answer": "12 chars minimum"}
            ],
            "freelancer_decision": "ready_to_send",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"version": 1, "status": "ready_for_review"}

    # 5. Send to client (freezes version + creates random token)
    r = client.post(f"/projects/{project_id}/send")
    assert r.status_code == 200
    send_body = r.json()
    token = send_body["token"]
    assert len(token) >= 32
    assert send_body["version"] == 1
    assert send_body["status"] == "sent_to_client"
    assert send_body["client_url"] == f"/review/{token}"

    # 6. Client views review link -> client-safe fields only
    r = client.get(f"/review/{token}")
    assert r.status_code == 200
    client_view = r.json()
    assert client_view["version"] == 1
    assert client_view["status"] == "sent_to_client"
    assert client_view["changed_req_ids"] == []
    assert "raw_text" not in client_view
    assert "warnings" not in client_view
    for item in client_view["requirements"]:
        assert "chunk_id" not in item
        assert "verification_method" not in item
        assert "ambiguities" not in item
        assert "status" not in item

    # 7. Client approves -> approved_locked + canonical SHA-256 approval record
    r = client.post(
        f"/review/{token}/decision",
        json={
            "decision": "approve",
            "approver_name": "Sara Client",
            "approver_email": "sara@example.com",
        },
    )
    assert r.status_code == 200
    dec_body = r.json()
    assert dec_body["status"] == "approved_locked"
    approval = dec_body["approval_record"]
    assert approval["version"] == 1
    assert approval["approver_name"] == "Sara Client"
    assert approval["approver_email"] == "sara@example.com"

    latest_reqs = client.get(f"/projects/{project_id}/requirements").json()["requirements"]
    canonical = json.dumps(latest_reqs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert approval["requirements_hash"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Changes requested -> new version -> superseded -> approved immutability
# --------------------------------------------------------------------------
def test_changes_requested_flow_creates_new_version_and_diff(client: TestClient) -> None:
    project_id = _upload_sample(client).json()["project_id"]
    token1 = client.post(f"/projects/{project_id}/send").json()["token"]

    # Missing comment on changes_requested must be rejected
    r = client.post(
        f"/review/{token1}/decision",
        json={
            "decision": "changes_requested",
            "comment": "   ",
            "approver_name": "Sara Client",
            "approver_email": "sara@example.com",
        },
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_input"

    # Valid changes_requested
    r = client.post(
        f"/review/{token1}/decision",
        json={
            "decision": "changes_requested",
            "comment": "Clarify password complexity.",
            "approver_name": "Sara Client",
            "approver_email": "sara@example.com",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"status": "changes_requested", "approval_record": None}

    # Cannot /send directly from changes_requested (must go through /review first)
    r = client.post(f"/projects/{project_id}/send")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "wrong_status"

    # Freelancer submits review -> creates version 2 (ready_for_review)
    r = client.post(
        f"/projects/{project_id}/review",
        json={
            "version": 1,
            "edits": [{"req_id": "REQ-001", "text": "Updated requirement text."}],
            "answers": [],
            "freelancer_decision": "ready_to_send",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"version": 2, "status": "ready_for_review"}

    # Old token can no longer record a decision (v1 is superseded)
    r = client.post(
        f"/review/{token1}/decision",
        json={
            "decision": "approve",
            "approver_name": "Sara Client",
            "approver_email": "sara@example.com",
        },
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "wrong_status"

    # Send version 2 -> client sees changed_req_ids = ["REQ-001"]
    send2 = client.post(f"/projects/{project_id}/send").json()
    assert send2["version"] == 2
    assert send2["token"] != token1
    review2 = client.get(f"/review/{send2['token']}").json()
    assert review2["version"] == 2
    assert review2["changed_req_ids"] == ["REQ-001"]


def test_approved_version_is_immutable_and_review_autoforks(client: TestClient) -> None:
    project_id = _upload_sample(client).json()["project_id"]
    token = client.post(f"/projects/{project_id}/send").json()["token"]
    r = client.post(
        f"/review/{token}/decision",
        json={
            "decision": "approve",
            "approver_name": "Sara Client",
            "approver_email": "sara@example.com",
        },
    )
    assert r.status_code == 200

    # Re-deciding on an approved token is rejected
    r = client.post(
        f"/review/{token}/decision",
        json={
            "decision": "changes_requested",
            "comment": "Wait, change it",
            "approver_name": "Sara Client",
            "approver_email": "sara@example.com",
        },
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "wrong_status"

    # Sending an approved project without creating a new version is rejected
    r = client.post(f"/projects/{project_id}/send")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "wrong_status"

    # Reviewing an approved project auto-forks v2 while preserving v1's approval record
    r = client.post(
        f"/projects/{project_id}/review",
        json={
            "version": 1,
            "edits": [{"req_id": "REQ-002", "priority": "must"}],
            "answers": [],
            "freelancer_decision": "ready_to_send",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"version": 2, "status": "ready_for_review"}

    store = client.app.state.store
    v1 = store.get_version(project_id, 1)
    assert v1 is not None and v1["status"] == "superseded"
    assert v1["requirements"][1].priority == "should"  # immutable v1 unchanged
    assert store.get_approval(project_id, 1) is not None


# --------------------------------------------------------------------------
# Every wrong_status, invalid_token, invalid_file, not_found, and failed case
# --------------------------------------------------------------------------
def test_wrong_status_in_processing_and_sent_to_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(db_path=tmp_path / "proc.sqlite")
    # Prevent BackgroundTasks from running so project stays in "processing".
    from fastapi import BackgroundTasks

    monkeypatch.setattr(BackgroundTasks, "add_task", lambda *args, **kwargs: None)
    monkeypatch.setattr(projects_router, "summarizer_node", _fake_summary)
    c = TestClient(app)

    project_id = _upload_sample(c).json()["project_id"]
    assert c.get(f"/projects/{project_id}").json()["status"] == "processing"

    assert c.get(f"/projects/{project_id}/requirements").json()["error"]["code"] == "wrong_status"
    assert (
        c.post(
            f"/projects/{project_id}/review",
            json={"version": 1, "edits": [], "answers": [], "freelancer_decision": "revise"},
        ).json()["error"]["code"]
        == "wrong_status"
    )
    assert c.post(f"/projects/{project_id}/send").json()["error"]["code"] == "wrong_status"

    # Now transition to ready_for_review -> sent_to_client and test sent_to_client blocks
    app.state.store.complete_processing(
        project_id,
        RequirementList(summary="ok", requirements=[], assumptions=[]),
    )
    assert c.post(f"/projects/{project_id}/send").status_code == 200
    assert (
        c.post(
            f"/projects/{project_id}/review",
            json={"version": 1, "edits": [], "answers": [], "freelancer_decision": "revise"},
        ).json()["error"]["code"]
        == "wrong_status"
    )
    assert c.post(f"/projects/{project_id}/send").json()["error"]["code"] == "wrong_status"


def test_failed_summarizer_sets_failed_status_with_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_summarizer(_doc: NormalizedDoc, progress=None) -> RequirementList:
        raise LLMOutputError("LLM output failed validation")

    monkeypatch.setattr(projects_router, "summarizer_node", failing_summarizer)
    app = create_app(db_path=tmp_path / "fail.sqlite")
    c = TestClient(app)

    project_id = _upload_sample(c).json()["project_id"]
    proj = c.get(f"/projects/{project_id}").json()
    assert proj["status"] == "failed"
    assert any("Requirement extraction failed" in w for w in proj["warnings"])

    assert c.get(f"/projects/{project_id}/requirements").json()["error"]["code"] == "wrong_status"
    assert c.post(f"/projects/{project_id}/send").json()["error"]["code"] == "wrong_status"


def test_invalid_token_cases(client: TestClient) -> None:
    r1 = client.get("/review/not-a-real-token")
    assert r1.status_code == 404
    assert r1.json()["error"]["code"] == "invalid_token"

    r2 = client.post(
        "/review/not-a-real-token/decision",
        json={
            "decision": "approve",
            "approver_name": "Alex",
            "approver_email": "alex@example.com",
        },
    )
    assert r2.status_code == 404
    assert r2.json()["error"]["code"] == "invalid_token"


@pytest.mark.parametrize(
    "name,data",
    [
        ("empty.txt", b""),
        ("malware.exe", b"MZ\x90\x00"),
        ("fake.pdf", b"not actually a pdf"),
        ("fake.docx", b"not actually a zip"),
    ],
)
def test_invalid_file_cases(client: TestClient, name: str, data: bytes) -> None:
    r = _upload_sample(client, content=data, name=name)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_file"


def test_missing_file_is_invalid_file_and_oversize_is_413(client: TestClient) -> None:
    r_missing = client.post(
        "/projects",
        data={"source_type": "client_brief", "uploaded_by": "murad"},
    )
    assert r_missing.status_code == 400
    assert r_missing.json()["error"]["code"] == "invalid_file"

    r_big = _upload_sample(client, content=b"a" * (10 * 1024 * 1024 + 1), name="huge.txt")
    assert r_big.status_code == 413
    assert r_big.json()["error"]["code"] == "file_too_large"


def test_not_found_project_returns_error_envelope(client: TestClient) -> None:
    assert client.get("/projects/missing-id").status_code == 404
    assert client.get("/projects/missing-id").json()["error"]["code"] == "not_found"
    assert client.get("/projects/missing-id/requirements").json()["error"]["code"] == "not_found"
    assert client.post("/projects/missing-id/send").json()["error"]["code"] == "not_found"


def test_cors_allows_configured_frontend_origin_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:5173")
    app = create_app(db_path=tmp_path / "cors.sqlite")
    c = TestClient(app)

    ok_res = c.options(
        "/projects",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert ok_res.headers.get("access-control-allow-origin") == "http://localhost:5173"

    bad_res = c.options(
        "/projects",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in bad_res.headers


def test_tokens_and_document_text_are_never_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    secret_phrase = "SUPER_SECRET_BRIEF_TEXT_NEVER_LOGGED"
    with caplog.at_level(logging.DEBUG):
        project_id = _upload_sample(client, content=secret_phrase.encode()).json()["project_id"]
        token = client.post(f"/projects/{project_id}/send").json()["token"]
        client.get(f"/review/{token}")

    app_logs = "\n".join(
        rec.getMessage()
        for rec in caplog.records
        if not rec.name.startswith(("httpx", "httpcore", "asyncio"))
    )
    assert secret_phrase not in app_logs
    assert token not in app_logs


# --------------------------------------------------------------------------
# Speed: saved results and live progress
# --------------------------------------------------------------------------
def _counting_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list) -> TestClient:
    def counting(doc: NormalizedDoc, progress=None) -> RequirementList:
        calls.append(doc.doc_id)
        return _fake_summary(doc)

    monkeypatch.setattr(projects_router, "summarizer_node", counting)
    return TestClient(create_app(db_path=tmp_path / "cache.sqlite"))


def test_same_document_twice_reuses_the_saved_extraction(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.delenv("SUMMARIZER_CACHE", raising=False)
    calls: list = []
    c = _counting_client(tmp_path, monkeypatch, calls)

    first = _upload_sample(c).json()["project_id"]
    second = _upload_sample(c).json()["project_id"]

    assert len(calls) == 1  # the second upload made no summarizer (LLM) call
    p2 = c.get(f"/projects/{second}").json()
    assert p2["status"] == "ready_for_review"
    assert projects_router.CACHE_HIT_WARNING in p2["warnings"]
    assert projects_router.CACHE_HIT_WARNING not in c.get(f"/projects/{first}").json()["warnings"]
    r1 = c.get(f"/projects/{first}/requirements").json()["requirements"]
    r2 = c.get(f"/projects/{second}/requirements").json()["requirements"]
    assert r1 == r2

    # A different document is extracted again.
    _upload_sample(c, content=b"The system shall export reports as PDF.\n")
    assert len(calls) == 2


def test_cache_can_be_switched_off(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.setenv("SUMMARIZER_CACHE", "0")
    calls: list = []
    c = _counting_client(tmp_path, monkeypatch, calls)
    _upload_sample(c)
    _upload_sample(c)
    assert len(calls) == 2


def test_failed_extraction_is_not_saved(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.delenv("SUMMARIZER_CACHE", raising=False)
    outcomes = [LLMOutputError("boom")]

    def flaky(doc: NormalizedDoc, progress=None) -> RequirementList:
        if outcomes:
            raise outcomes.pop()
        return _fake_summary(doc)

    monkeypatch.setattr(projects_router, "summarizer_node", flaky)
    c = TestClient(create_app(db_path=tmp_path / "flaky.sqlite"))
    first = _upload_sample(c).json()["project_id"]
    assert c.get(f"/projects/{first}").json()["status"] == "failed"
    second = _upload_sample(c).json()["project_id"]
    p2 = c.get(f"/projects/{second}").json()
    assert p2["status"] == "ready_for_review"
    assert projects_router.CACHE_HIT_WARNING not in p2["warnings"]


def test_progress_is_reported_while_processing_and_cleared_after(tmp_path, monkeypatch) -> None:
    from fastapi import BackgroundTasks

    monkeypatch.setattr(BackgroundTasks, "add_task", lambda *args, **kwargs: None)
    app = create_app(db_path=tmp_path / "progress.sqlite")
    c = TestClient(app)
    project_id = _upload_sample(c).json()["project_id"]
    assert c.get(f"/projects/{project_id}").json()["progress"] is None

    projects_router._set_progress(project_id, "extracting", 3, 12)
    assert c.get(f"/projects/{project_id}").json()["progress"] == {"stage": "extracting", "done": 3, "total": 12}

    # The background job clears it when it finishes.
    def reporting(doc: NormalizedDoc, progress=None) -> RequirementList:
        progress("extracting", 1, 1)
        return _fake_summary(doc)

    monkeypatch.setattr(projects_router, "summarizer_node", reporting)
    monkeypatch.setenv("SUMMARIZER_CACHE", "0")
    doc = NormalizedDoc.model_validate_json(_stored_doc_json(app, project_id))
    projects_router._summarize_in_background(app.state.store, project_id, doc)
    detail = c.get(f"/projects/{project_id}").json()
    assert detail["status"] == "ready_for_review" and detail["progress"] is None
    assert project_id not in projects_router._progress


def _stored_doc_json(app, project_id: str) -> str:
    import sqlite3

    with sqlite3.connect(str(app.state.store.db_path)) as conn:
        return conn.execute(
            "SELECT normalized_doc_json FROM projects WHERE project_id = ?", (project_id,)
        ).fetchone()[0]


# --------------------------------------------------------------------------
# Project list and retry
# --------------------------------------------------------------------------
def test_list_projects_newest_first_with_requirement_counts(client: TestClient) -> None:
    assert client.get("/projects").json() == {"projects": []}
    first = _upload_sample(client, name="first.txt").json()["project_id"]
    second = _upload_sample(client, content=b"Admins must export reports as CSV.\n", name="second.txt").json()[
        "project_id"
    ]
    rows = client.get("/projects").json()["projects"]
    assert [r["project_id"] for r in rows] == [second, first]
    assert rows[0]["name"] == "second"
    assert rows[0]["status"] == "ready_for_review"
    assert rows[0]["requirement_count"] == 2
    assert set(rows[0]) == {
        "project_id", "name", "status", "current_version", "source_type", "created_at", "requirement_count",
    }


def test_retry_failed_project_runs_extraction_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outcomes = [LLMOutputError("LLM rate limit (HTTP 429) exceeded after 6 retries")]

    def flaky(doc: NormalizedDoc, progress=None) -> RequirementList:
        if outcomes:
            raise outcomes.pop()
        return _fake_summary(doc)

    monkeypatch.setattr(projects_router, "summarizer_node", flaky)
    c = TestClient(create_app(db_path=tmp_path / "retry.sqlite"))
    project_id = _upload_sample(c).json()["project_id"]
    assert c.get(f"/projects/{project_id}").json()["status"] == "failed"
    assert c.get("/projects").json()["projects"][0]["requirement_count"] == 0

    r = c.post(f"/projects/{project_id}/retry")
    assert r.status_code == 202
    assert r.json() == {"project_id": project_id, "status": "processing"}

    proj = c.get(f"/projects/{project_id}").json()
    assert proj["status"] == "ready_for_review"
    assert not any(w.startswith("Requirement extraction failed") for w in proj["warnings"])
    assert len(c.get(f"/projects/{project_id}/requirements").json()["requirements"]) == 2


def test_retry_only_allowed_for_failed_projects(client: TestClient) -> None:
    project_id = _upload_sample(client).json()["project_id"]
    r = client.post(f"/projects/{project_id}/retry")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "wrong_status"
    assert client.post("/projects/proj_missing/retry").status_code == 404


def test_startup_marks_interrupted_extractions_failed_so_they_can_be_retried(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "restart.sqlite"
    store = projects_router.ProjectStore(db_path=db)
    c0 = TestClient(create_app(db_path=db))
    monkeypatch.setattr(projects_router, "summarizer_node", _fake_summary)
    # Simulate a project whose background task died with the old server.
    from intake.intake import ingest

    doc = ingest(b"Users must log in.\n", "brief.txt", "client_brief", "murad")
    store.create_project(project_id="proj_stuck", name="brief", doc=doc)
    assert c0.get("/projects/proj_stuck").json()["status"] == "processing"

    c = TestClient(create_app(db_path=db))  # "restart"
    proj = c.get("/projects/proj_stuck").json()
    assert proj["status"] == "failed"
    assert any("server restarted" in w for w in proj["warnings"])
    assert c.post("/projects/proj_stuck/retry").status_code == 202
    assert c.get("/projects/proj_stuck").json()["status"] == "ready_for_review"
