// All types mirror the backend Pydantic schemas exactly.
// Do not add fields that are not in the schemas.

export type RequirementType = "functional" | "non_functional";
export type RequirementPriority = "must" | "should" | "could" | "wont";
export type RequirementStatus =
  | "draft"
  | "clear"
  | "needs_clarification"
  | "deferred";
export type VerificationMethod = "test" | "static_check" | "manual";

export type ProjectStatus =
  | "processing"
  | "ready_for_review"
  | "sent_to_client"
  | "changes_requested"
  | "approved_locked"
  | "superseded"
  | "failed";

export type AuditVerdict =
  | "satisfied"
  | "not_satisfied"
  | "cannot_verify"
  | "needs_human_review";

export type ChunkKind = "heading" | "paragraph" | "list" | "table";
export type SourceType = "client_brief" | "freelancer_srs";

// ---- Schema 1 ----
export interface Requirement {
  id: string;
  source_quote: string;
  chunk_id: string;
  source_ref?: string | null; // the document's own ID, e.g. "FR6"
  text: string;
  type: RequirementType;
  priority: RequirementPriority;
  ambiguities: string[];
  clarifying_questions: string[];
  assumptions: string[];
  verification_method: VerificationMethod;
  status: RequirementStatus;
  version: number;
  // FRONTEND ADDITION (not yet in the backend schema): the section the requirement
  // belongs to, e.g. "User", "Restaurant owner", "Performance". Used only for grouping.
  // When missing, the UI groups by `type` instead.
  section_label?: string;
}

// ---- Schema 2 ----
export type SectionRole = "front_matter" | "toc" | "body" | "appendix" | "unknown";
export type DocumentStyle = "structured_srs" | "user_stories" | "informal_brief" | "unknown";

export interface Chunk {
  chunk_id: string;
  text: string;
  start_char: number;
  end_char: number;
  page?: number | null;
  section_heading?: string | null;
  kind: ChunkKind;
  // Added in intake v2 (always sent by the backend; optional here for old mocks)
  section_path?: string[];
  section_role?: SectionRole;
  requirement_refs?: string[];
  defines_ref?: string | null;
  contains_pii?: boolean;
}

export interface Detected {
  has_glossary: boolean;
  has_vision_section: boolean;
  has_use_cases: boolean;
  has_tables: boolean;
  headings: string[];
  // Added in intake v2
  has_requirement_ids?: boolean;
  id_scheme?: string[];
  document_style?: DocumentStyle;
}

export interface RemovedLine {
  text: string;
  count: number;
  reason: string; // repeated_header_footer | page_number | unreadable_characters | hidden_text | personal_data
}

export interface PageStat {
  page: number;
  chars_raw: number;
  chars_final: number;
}

export interface ExtractionReport {
  pages_total: number;
  pages_with_text: number;
  chars_raw: number;
  chars_final: number;
  retention_ratio: number;
  removed_lines: RemovedLine[];
  per_page: PageStat[];
  suspect: boolean;
}

export interface NormalizedDoc {
  doc_id: string;
  filename: string;
  source_type: SourceType;
  uploaded_by: string;
  sha256: string;
  uploaded_at: string;
  page_count: number | null;
  raw_text: string;
  chunks: Chunk[];
  detected: Detected;
  warnings: string[];
  extraction_report?: ExtractionReport | null; // added in intake v2
}

// Convenience alias — POST /intake returns exactly this.
export type IntakeResponse = NormalizedDoc;

// ---- Error envelope ----
export interface ApiErrorBody {
  error: { code: string; message: string };
}

// ---- Endpoint request/response types ----

export interface CreateProjectResponse {
  project_id: string;
  status: "processing";
}

export interface ProjectProgress {
  stage: "queued" | "extracting" | "rechecking" | "summarizing";
  done: number;
  total: number;
}

export interface ProjectDetail {
  project_id: string;
  name: string;
  status: ProjectStatus;
  current_version: number;
  source_type: SourceType;
  uploaded_by: string;
  created_at: string;
  warnings: string[];
  progress?: ProjectProgress | null; // only while status is "processing"
}

export interface ProjectSummary {
  project_id: string;
  name: string;
  status: ProjectStatus;
  current_version: number;
  source_type: SourceType;
  created_at: string;
  requirement_count: number;
}

export interface ProjectListResponse {
  projects: ProjectSummary[];
}

export interface RequirementList {
  summary: string;
  requirements: Requirement[];
  assumptions: string[];
}

export interface ProjectRequirementsResponse extends RequirementList {
  project_id: string;
  version: number;
  status: ProjectStatus;
}

export interface ReviewEdit {
  req_id: string;
  text?: string;
  priority?: RequirementPriority;
  status?: RequirementStatus;
}

export interface ReviewAnswer {
  req_id: string;
  question_index: number;
  answer: string;
}

export type FreelancerDecision = "ready_to_send" | "revise";

export interface ReviewRequest {
  version: number;
  edits: ReviewEdit[];
  answers: ReviewAnswer[];
  freelancer_decision: FreelancerDecision;
}

export interface ReviewResponse {
  version: number;
  status: ProjectStatus;
}

export interface SendResponse {
  version: number;
  token: string;
  client_url: string;
  status: "sent_to_client";
}

export interface ClientQuestion {
  req_id: string;
  question_index: number;
  question: string;
}

export interface ClientRequirement {
  id: string;
  source_quote: string;
  text: string;
  type: RequirementType;
  priority: RequirementPriority;
  clarifying_questions: string[];
  assumptions: string[];
  version: number;
  // FRONTEND ADDITION, same field as Requirement.section_label (copied through unchanged).
  section_label?: string;
}

export interface ClientReviewResponse {
  project_name: string;
  version: number;
  prepared_by: string;
  status: ProjectStatus;
  summary: string;
  requirements: ClientRequirement[];
  questions: ClientQuestion[];
  assumptions: string[];
  changed_req_ids: string[];
}

export interface ClientDecisionAnswer {
  req_id: string;
  question_index: number;
  answer: string;
  accepted_as_open: boolean;
}

export interface ClientDecisionRequest {
  decision: "approve" | "changes_requested";
  comment?: string;
  answers?: ClientDecisionAnswer[];
  approver_name: string;
  approver_email: string;
}

export interface ApprovalRecord {
  version: number;
  requirements_hash: string;
  approved_at: string;
  approver_name: string;
  approver_email: string;
}

export interface ClientDecisionResponse {
  status: ProjectStatus;
  approval_record?: ApprovalRecord;
}

export interface AuditStartResponse {
  job_id: string;
  status: "queued";
}

export type AuditJobStatus = "queued" | "running" | "done" | "failed";

export interface AuditCompatibility {
  supported: boolean;
  project_type: string;
  message: string;
}

export interface AuditEvidence {
  file: string;
  lines: string;
  snippet: string;
}

export interface AuditResult {
  req_id: string;
  verdict: AuditVerdict;
  evidence: AuditEvidence[];
  reasoning: string;
  test_result: string;
}

export interface AuditJobResponse {
  job_id: string;
  status: AuditJobStatus;
  compatibility: AuditCompatibility;
  results: AuditResult[];
  unrequested_features: string[];
}