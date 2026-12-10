import type {
  ApiErrorBody,
  AuditJobResponse,
  ClientDecisionRequest,
  ClientDecisionResponse,
  ClientReviewResponse,
  CreateProjectResponse,
  FreelancerDecision,
  IntakeResponse,
  ProjectDetail,
  ProjectListResponse,
  ProjectRequirementsResponse,
  ReviewRequest,
  ReviewResponse,
  SendResponse,
  SourceType,
} from "../types/api";
import type { ErrorCode } from "../mocks";
import {
  createProjectMock,
  errorStubs,
  getAuditJobMock,
  getIntakeMock,
  mockScenario,
  postAuditMock,
  postReviewMock,
  postSendMock,
  scenarioClientReviewMock,
  scenarioProjectMock,
  scenarioRequirementsMock,
} from "../mocks";

const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === "true";
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? "").replace(
  /\/$/,
  "",
);

export class ApiError extends Error {
  constructor(
    public code: string,
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

// ---- Mock-only utilities ----
let __forceMockErrorCode: ErrorCode | null = null;

export function setMockError(code: ErrorCode | null): void {
  __forceMockErrorCode = code;
}

function mockDelay<T>(data: T, delayMs = 400): Promise<T> {
  return new Promise((resolve, reject) => {
    setTimeout(() => {
      if (__forceMockErrorCode) {
        const stub = errorStubs[__forceMockErrorCode];
        reject(new ApiError(stub.error.code, 400, stub.error.message));
        return;
      }
      resolve(data);
    }, delayMs);
  });
}

function mockReject<T>(error: ApiError, delayMs = 400): Promise<T> {
  return new Promise((_resolve, reject) => {
    setTimeout(() => reject(error), delayMs);
  });
}

function mockScenarioError(code: ErrorCode, status: number): ApiError {
  const stub = errorStubs[code];
  return new ApiError(stub.error.code, status, stub.error.message);
}

// Scenario state for the client review mocks (kept in memory, reset on page reload).
const __mockStartedAt = Date.now();
let __mockDecisionMade = false;

// ---- Real HTTP helpers ----
async function http<T>(path: string, init?: RequestInit): Promise<T> {
  if (!API_BASE_URL) {
    throw new ApiError(
      "config_missing",
      0,
      "VITE_API_BASE_URL is not set and VITE_USE_MOCKS is not 'true'.",
    );
  }
  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${path}`, init);
  } catch {
    // fetch only throws when no response arrived: server down, wrong URL or CORS.
    throw new ApiError(
      "network_error",
      0,
      `Cannot reach the backend at ${API_BASE_URL}. Check that the AI service is running.`,
    );
  }
  if (!res.ok) {
    let body: ApiErrorBody | null = null;
    try {
      body = (await res.json()) as ApiErrorBody;
    } catch {
      // ignore — non-JSON body
    }
    throw new ApiError(
      body?.error.code ?? "unknown_error",
      res.status,
      body?.error.message ?? "Something went wrong. Please try again.",
    );
  }
  return (await res.json()) as T;
}

// ---- Polling helper ----
interface PollOptions {
  intervalMs: number;
  timeoutMs: number;
}

async function poll<T>(
  fetcher: () => Promise<T>,
  isTerminal: (result: T) => boolean,
  opts: PollOptions,
): Promise<T> {
  const start = Date.now();
  // eslint-disable-next-line no-constant-condition
  while (true) {
    const result = await fetcher();
    if (isTerminal(result)) return result;
    if (Date.now() - start >= opts.timeoutMs) {
      throw new ApiError(
        "poll_timeout",
        0,
        "This is taking longer than usual. Please try again later.",
      );
    }
    await new Promise((r) => setTimeout(r, opts.intervalMs));
  }
}

// ---- Endpoint functions ----

/**
 * POST /intake — the ONLY real backend endpoint right now.
 * Returns a NormalizedDoc directly (no project wrapper yet).
 */
export function intake(
  file: File,
  source_type: SourceType,
  uploaded_by: string,
): Promise<IntakeResponse> {
  if (USE_MOCKS) return mockDelay(getIntakeMock, 800);
  const fd = new FormData();
  fd.append("file", file);
  fd.append("source_type", source_type);
  fd.append("uploaded_by", uploaded_by);
  return http<IntakeResponse>("/intake", { method: "POST", body: fd });
}

export function createProject(
  file: File,
  source_type: SourceType,
  uploaded_by: string,
): Promise<CreateProjectResponse> {
  if (USE_MOCKS) return mockDelay(createProjectMock);
  const fd = new FormData();
  fd.append("file", file);
  fd.append("source_type", source_type);
  fd.append("uploaded_by", uploaded_by);
  return http<CreateProjectResponse>("/projects", {
    method: "POST",
    body: fd,
  });
}

export function getProject(projectId: string): Promise<ProjectDetail> {
  if (USE_MOCKS) return mockDelay(scenarioProjectMock());
  return http<ProjectDetail>(`/projects/${projectId}`);
}

export function listProjects(): Promise<ProjectListResponse> {
  if (USE_MOCKS) {
    const p = scenarioProjectMock();
    const reqs = p.status === "processing" || p.status === "failed" ? null : scenarioRequirementsMock();
    return mockDelay({
      projects: [
        {
          project_id: p.project_id,
          name: p.name,
          status: p.status,
          current_version: p.current_version,
          source_type: p.source_type,
          created_at: p.created_at,
          requirement_count: reqs?.requirements.length ?? 0,
        },
      ],
    });
  }
  return http<ProjectListResponse>("/projects");
}

/** Run requirement extraction again for a failed project (uses the stored document). */
export function retryProject(projectId: string): Promise<CreateProjectResponse> {
  if (USE_MOCKS) return mockDelay<CreateProjectResponse>({ project_id: projectId, status: "processing" });
  return http<CreateProjectResponse>(`/projects/${projectId}/retry`, { method: "POST" });
}

export function getRequirements(
  projectId: string,
): Promise<ProjectRequirementsResponse> {
  if (USE_MOCKS) return mockDelay(scenarioRequirementsMock());
  return http<ProjectRequirementsResponse>(
    `/projects/${projectId}/requirements`,
  );
}

export function postReview(
  projectId: string,
  body: ReviewRequest,
): Promise<ReviewResponse> {
  if (USE_MOCKS) return mockDelay(postReviewMock);
  return http<ReviewResponse>(`/projects/${projectId}/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function sendToClient(projectId: string): Promise<SendResponse> {
  if (USE_MOCKS) return mockDelay(postSendMock);
  return http<SendResponse>(`/projects/${projectId}/send`, {
    method: "POST",
  });
}

export function getClientReview(
  token: string,
): Promise<ClientReviewResponse> {
  if (USE_MOCKS) {
    if (mockScenario === "invalid_token") {
      return mockReject(mockScenarioError("invalid_token", 404));
    }
    // network_error: loads in the first 1.5 s after page load fail (this covers React
    // StrictMode's double effect in dev); pressing Retry after that succeeds.
    if (mockScenario === "network_error" && Date.now() - __mockStartedAt < 1500) {
      return mockReject(
        new ApiError("network_error", 0, "Cannot reach the server."),
      );
    }
    const review = scenarioClientReviewMock();
    // wrong_status: after the rejected decision, a reload shows the project as approved.
    if (mockScenario === "wrong_status" && __mockDecisionMade) {
      return mockDelay({ ...review, status: "approved_locked" });
    }
    return mockDelay(review);
  }
  return http<ClientReviewResponse>(`/review/${encodeURIComponent(token)}`);
}

export function postClientDecision(
  token: string,
  body: ClientDecisionRequest,
): Promise<ClientDecisionResponse> {
  if (USE_MOCKS) return mockClientDecision(body);
  return http<ClientDecisionResponse>(`/review/${encodeURIComponent(token)}/decision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function mockClientDecision(
  body: ClientDecisionRequest,
): Promise<ClientDecisionResponse> {
  if (mockScenario === "invalid_token") {
    return mockReject(mockScenarioError("invalid_token", 404));
  }
  if (mockScenario === "approved" || mockScenario === "wrong_status") {
    __mockDecisionMade = true;
    return mockReject(mockScenarioError("wrong_status", 409));
  }
  if (body.decision === "changes_requested") {
    if (!body.comment?.trim()) {
      return mockReject(
        new ApiError("invalid_input", 400, "A comment is required when requesting changes."),
      );
    }
    return mockDelay<ClientDecisionResponse>({ status: "changes_requested" });
  }
  const review = scenarioClientReviewMock();
  return mockDelay<ClientDecisionResponse>({
    status: "approved_locked",
    approval_record: {
      version: review.version,
      requirements_hash: `sha256:mock${review.version}c4e1a9b7d2f05e3a`,
      approved_at: new Date().toISOString(),
      approver_name: body.approver_name.trim(),
      approver_email: body.approver_email.trim(),
    },
  });
}

export function startAudit(
  projectId: string,
  zip: File,
): Promise<{ job_id: string; status: "queued" }> {
  if (USE_MOCKS) return mockDelay(postAuditMock);
  const fd = new FormData();
  fd.append("file", zip);
  return http<{ job_id: string; status: "queued" }>(
    `/projects/${projectId}/audit`,
    { method: "POST", body: fd },
  );
}

export function getAuditJob(
  projectId: string,
  jobId: string,
): Promise<AuditJobResponse> {
  if (USE_MOCKS) return mockDelay(getAuditJobMock);
  return http<AuditJobResponse>(`/projects/${projectId}/audit/${jobId}`);
}

// ---- Polling wrappers ----

export const pollProjectStatus = (
  projectId: string,
): Promise<ProjectDetail> =>
  poll(() => getProject(projectId), (p) => p.status !== "processing", {
    intervalMs: 3000,
    timeoutMs: 10 * 60_000,
  });

export const pollAuditJob = (
  projectId: string,
  jobId: string,
): Promise<AuditJobResponse> =>
  poll(
    () => getAuditJob(projectId, jobId),
    (a) => a.status === "done" || a.status === "failed",
    { intervalMs: 5000, timeoutMs: 15 * 60_000 },
  );

export type { FreelancerDecision };