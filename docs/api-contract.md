# API Contract — Requirement Verification Tool

All responses may return an error body.
Two error shapes exist in the codebase today:

- Standard (frontend contract): `{ "error": { "code": "...", "message": "..." } }`
- FastAPI default (used by /intake): `{ "detail": { "code": "...", "message": "..." } }`

The frontend wraps /intake with `httpIntake()` until the error shape is standardized.

## POST /intake ⚠️ CURRENTLY THE ONLY REAL ENDPOINT

Caller: freelancer (UploadBrief) — temporarily called directly.
Request: multipart — file (PDF/DOCX/TXT/MD), source_type, uploaded_by
Response 200: NormalizedDoc (see src/types/api.ts)
Errors:
  400 `{"detail": {"code": "...", "message": "..."}}` — invalid_input / empty_file / unsupported_file / corrupt_file / encrypted_file
  413 `{"detail": {"code": "file_too_large", "message": "..."}}`
  500 `{"detail": {"code": "internal_error", "message": "..."}}`

Notes:
- `NormalizedDoc.page_count` is nullable (PDF only).
- `chunk.text === raw_text[start_char:end_char]` is validated server-side.
- Chunks are ordered, never overlap, and cover every non-whitespace character.

## POST /projects — ⚠️ NOT IMPLEMENTED YET

Caller: freelancer (UploadBrief)
Request: multipart — file (PDF/DOCX), source_type ("client_brief"|"freelancer_srs"), uploaded_by (string)
Response 201: { project_id, status: "processing" }
Errors: invalid_file, file_too_large, llm_failed

When implemented, this should internally call intake() and store the resulting NormalizedDoc.

## GET /projects/{id}

Caller: freelancer (ProjectStatus — polled while status == "processing")
Response 200: { project_id, name, status, current_version, source_type, uploaded_by, created_at, warnings: string[] }
Errors: not_found

## GET /projects/{id}/requirements

Caller: freelancer (FreelancerReview)
Response 200: { project_id, version, status, summary, requirements: Requirement[], assumptions: string[] }
Errors: not_found, wrong_status

## POST /projects/{id}/review

Caller: freelancer (FreelancerReview)
Request: { version, edits: [{ req_id, text?, priority?, status? }], answers: [{ req_id, question_index, answer }], freelancer_decision: "ready_to_send" | "revise" }
Response 200: { version, status }
Errors: not_found, wrong_status, llm_failed

## POST /projects/{id}/send

Caller: freelancer (FreelancerReview, when ready_for_review or changes_requested)
Response 200: { version, token, client_url, status: "sent_to_client" }
Errors: not_found, wrong_status

## GET /review/{token}

Caller: client (ClientReview — no login)
Response 200: { project_name, version, prepared_by, status, summary, requirements: Requirement[], questions: [{ req_id, question_index, question }], assumptions: string[], changed_req_ids: string[] }
Errors: invalid_token, not_found

## POST /review/{token}/decision

Caller: client (ClientReview)
Request: { decision: "approve" | "changes_requested", comment?, answers?: [{ req_id, question_index, answer, accepted_as_open }], approver_name, approver_email }
Response 200: { status, approval_record?: { version, requirements_hash, approved_at, approver_email } }
Errors: invalid_token, wrong_status

## POST /projects/{id}/audit

Caller: freelancer (AuditUpload — only in approved_locked)
Request: multipart — file (ZIP)
Response 202: { job_id, status: "queued" }
Errors: invalid_file, file_too_large, not_found, wrong_status

## GET /projects/{id}/audit/{job_id}

Caller: freelancer (AuditReport — polled until done/failed)
Response 200: {
  job_id,
  status: "queued" | "running" | "done" | "failed",
  compatibility: { supported: boolean, project_type: string, message: string },
  results: [{ req_id, verdict, evidence: [{ file, lines, snippet }], reasoning, test_result }],
  unrequested_features: string[]
}
Errors: not_found

## Status flow

processing → ready_for_review → (POST /send) → sent_to_client
  → (client approve) → approved_locked
  → (client request changes) → changes_requested → (POST /review + /send) → sent_to_client
    (new version; previous becomes superseded)

## Open questions for backend team

1. Should GET /review/{token} return full Requirement or a ClientRequirement shape
   omitting verification_method, ambiguities, and status?
2. After POST /projects/{id}/review on changes_requested — status goes back through
   processing, or straight to ready_for_review?
3. Is there a "create new draft from approved_locked" endpoint, or does POST /review
   on an approved project auto-fork?
4. Is there a diff endpoint for "changes since last approval", or is changed_req_ids
   computed server-side (as the mock assumes)?
5. Please standardize the error shape across all endpoints — /intake currently uses
   {"detail": {...}} while the rest of the contract says {"error": {...}}.