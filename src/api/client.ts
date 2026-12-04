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
  getClientReviewMock,
  getIntakeMock,
  getProjectMock,
  getRequirementsMock,
  postAuditMock,
  postClientDecisionMock,
  postReviewMock,
  postSendMock,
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

// ---- Real HTTP helpers ----
async function http<T>(path: string, init?: RequestInit): Promise<T> {
  if (!API_BASE_URL) {
    throw new ApiError(
      "config_missing",
      0,
      "VITE_API_BASE_URL is not set and VITE_USE_MOCKS is not 'true'.",
    );
  }
  const res = await fetch(`${API_BASE_URL}${path}`, init);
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

// /intake uses FastAPI's default { detail: { code, message } } shape.
async function httpIntake<T>(path: string, init: RequestInit): Promise<T> {
  if (!API_BASE_URL) {
    throw new ApiError(
      "config_missing",
      0,
      "VITE_API_BASE_URL is not set and VITE_USE_MOCKS is not 'true'.",
    );
  }
  const res = await fetch(`${API_BASE_URL}${path}`, init);
  if (!res.ok) {
    let detail: { detail?: { code?: string; message?: string } } | null = null;
    try {
      detail = await res.json();
    } catch {
      // ignore
    }
    throw new ApiError(
      detail?.detail?.code ?? "unknown_error",
      res.status,
      detail?.detail?.message ?? "Something went wrong. Please try again.",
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
  return httpIntake<IntakeResponse>("/intake", { method: "POST", body: fd });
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
  if (USE_MOCKS) return mockDelay(getProjectMock);
  return http<ProjectDetail>(`/projects/${projectId}`);
}

export function getRequirements(
  projectId: string,
): Promise<ProjectRequirementsResponse> {
  if (USE_MOCKS) return mockDelay(getRequirementsMock);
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
  if (USE_MOCKS) return mockDelay(getClientReviewMock);
  return http<ClientReviewResponse>(`/review/${token}`);
}

export function postClientDecision(
  token: string,
  body: ClientDecisionRequest,
): Promise<ClientDecisionResponse> {
  if (USE_MOCKS) return mockDelay(postClientDecisionMock);
  return http<ClientDecisionResponse>(`/review/${token}/decision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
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