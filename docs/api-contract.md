# API Contract — Requirement Verification Tool

All responses may return an error body in the standard envelope:

- `{ "error": { "code": "...", "message": "..." } }`

## POST /intake ⚠️ CURRENTLY THE ONLY REAL ENDPOINT

Caller: freelancer (UploadBrief) — temporarily called directly.
Request: multipart — file (PDF/DOCX/TXT/MD), source_type, uploaded_by
Response 200: NormalizedDoc (see src/types/api.ts)
Errors:
  400 `{"error": {"code": "...", "message": "..."}}` — invalid_input / empty_file / unsupported_file / corrupt_file / encrypted_file
  413 `{"error": {"code": "file_too_large", "message": "..."}}`
  500 `{"error": {"code": "internal_error", "message": "..."}}`

Notes:
- `NormalizedDoc.page_count` is nullable (PDF only).
- `chunk.text === raw_text[start_char:end_char]` is validated server-side.
- Chunks are ordered, never overlap, and cover every non-whitespace character.
- `raw_text` keeps meaningful line breaks (before `TITLE:`/`DESC:`/`DEP:` fields,
  bullets, and every Gherkin line). Ordinary wrapped lines are joined with a space.
- Chunks aim for 400–1,500 characters. One requirement block (e.g. `ID: FR6` with its
  TITLE/DESC/RAT/DEP or its Feature + Scenarios) stays in one chunk up to 2,500 characters.

Added in intake v2 (all additive, with defaults):

| Where | Field | Meaning |
|---|---|---|
| Chunk | `section_path: string[]` | Headings from the top level down. |
| Chunk | `section_role` | `front_matter` \| `toc` \| `body` \| `appendix` \| `unknown`. |
| Chunk | `requirement_refs: string[]` | Requirement IDs mentioned in the chunk (not its own). |
| Chunk | `defines_ref: string \| null` | The requirement ID this chunk defines (body only). |
| Chunk | `contains_pii: boolean` | Personal ID number, email or phone found. Text is not redacted. |
| Detected | `has_requirement_ids: boolean` | The document defines or uses requirement IDs. |
| Detected | `id_scheme: string[]` | ID prefixes in use, most frequent first, e.g. `["FR","QR"]`. |
| Detected | `document_style` | `structured_srs` \| `user_stories` \| `informal_brief` \| `unknown`. |
| NormalizedDoc | `extraction_report` | `pages_total`, `pages_with_text`, `chars_raw`, `chars_final`, `retention_ratio`, `removed_lines[{text,count,reason}]`, `per_page[{page,chars_raw,chars_final}]`, `suspect`. |

## POST /projects

Caller: freelancer (UploadBrief)
Request: multipart — file (PDF/DOCX/TXT/MD), source_type ("client_brief"|"freelancer_srs"), uploaded_by (string)
Response 201: { project_id, status: "processing" }
Errors: invalid_file, file_too_large, invalid_input

Runs intake() and stores the NormalizedDoc, then runs the Summarizer in the background
(status `processing` -> `ready_for_review`, or `failed` with the reason in `warnings`).
The Summarizer sends body chunks in batches of about `SUMMARIZER_BATCH_CHARS` (default 6000)
characters, so a long SRS takes several LLM calls, sent `SUMMARIZER_CONCURRENCY` (default 3)
at a time. Each `Requirement` has an optional `source_ref` with the document's own ID (e.g. `FR6`).

The finished result is saved, keyed by document text + model + prompts + summarizer code.
Uploading the same document again reuses it with no LLM calls, and the project's `warnings`
then include "Loaded the saved extraction for this exact document; ...". `SUMMARIZER_CACHE=0`
switches this off. Failed extractions are never saved.

## GET /projects/{id}

Caller: freelancer (ProjectStatus — polled while status == "processing")
Response 200: { project_id, name, status, current_version, source_type, uploaded_by, created_at, warnings: string[], progress? }

`progress` (optional, added): `{ stage: "extracting" | "rechecking" | "summarizing", done, total }`
while status is `processing`, otherwise null. `done`/`total` count batches.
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

Caller: freelancer (FreelancerReview, when ready_for_review)
Response 200: { version, token, client_url, status: "sent_to_client" }
Errors: not_found, wrong_status

## GET /review/{token}

Caller: client (ClientReview — no login)
Response 200: { project_name, version, prepared_by, status, summary, requirements: ClientRequirement[], questions: [{ req_id, question_index, question }], assumptions: string[], changed_req_ids: string[] }
Errors: invalid_token, not_found

## POST /review/{token}/decision

Caller: client (ClientReview)
Request: { decision: "approve" | "changes_requested", comment?, answers?: [{ req_id, question_index, answer, accepted_as_open }], approver_name, approver_email }
Response 200: { status, approval_record?: { version, requirements_hash, approved_at, approver_name, approver_email } }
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

processing → ready_for_review (or failed) → (POST /send) → sent_to_client
  → (client approve) → approved_locked (POST /review auto-forks new ready_for_review version; prior becomes superseded)
  → (client request changes) → changes_requested → (POST /review) → ready_for_review (new version; prior becomes superseded) → (POST /send) → sent_to_client

## Resolved design notes

1. `GET /review/{token}` returns `ClientRequirement[]` (omitting `chunk_id`, `verification_method`, `ambiguities`, and `status`).
2. After `POST /projects/{id}/review` on `changes_requested`, a new `ready_for_review` version is created directly (previous version marked `superseded`).
3. Calling `POST /projects/{id}/review` on `approved_locked` auto-forks a new `ready_for_review` version while keeping the approved version and its approval record immutable (`superseded` status).
4. `changed_req_ids` is computed server-side by diffing against the previous version.