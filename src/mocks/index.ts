import type {
  AuditJobResponse,
  AuditStartResponse,
  ClientDecisionResponse,
  ClientReviewResponse,
  CreateProjectResponse,
  IntakeResponse,
  ProjectDetail,
  ProjectRequirementsResponse,
  ReviewResponse,
  SendResponse,
} from "../types/api";

import createProjectJson from "./createProject.json";
import getProjectJson from "./getProject.json";
import getRequirementsJson from "./getRequirements.json";
import postReviewJson from "./postReview.json";
import postSendJson from "./postSend.json";
import getClientReviewJson from "./getClientReview.json";
import postClientDecisionJson from "./postClientDecision.json";
import postAuditJson from "./postAudit.json";
import getAuditJobJson from "./getAuditJob.json";
import getIntakeJson from "./getIntake.json";
import errorsJson from "./errors.json";
import largeRequirementsJson from "./large/requirements.large.json";
import largeReviewJson from "./large/review.large.json";
import largeReviewV2Json from "./large/review.v2.large.json";

export const createProjectMock = createProjectJson as CreateProjectResponse;
export const getProjectMock = getProjectJson as ProjectDetail;
export const getRequirementsMock =
  getRequirementsJson as ProjectRequirementsResponse;
export const postReviewMock = postReviewJson as ReviewResponse;
export const postSendMock = postSendJson as SendResponse;
export const getClientReviewMock =
  getClientReviewJson as ClientReviewResponse;
export const postClientDecisionMock =
  postClientDecisionJson as ClientDecisionResponse;
export const postAuditMock = postAuditJson as AuditStartResponse;
export const getAuditJobMock = getAuditJobJson as AuditJobResponse;
export const getIntakeMock = getIntakeJson as IntakeResponse;

export type ErrorCode =
  | "invalid_file"
  | "invalid_token"
  | "wrong_status"
  | "llm_failed"
  | "failed_audit";

export const errorStubs: Record<
  ErrorCode,
  { error: { code: string; message: string } }
> = errorsJson;
// ---- Mock scenarios (VITE_MOCK_SCENARIO) ----

export const MOCK_SCENARIOS = [
  "small",
  "large",
  "v2",
  "invalid_token",
  "approved",
  "wrong_status",
  "network_error",
] as const;
export type MockScenario = (typeof MOCK_SCENARIOS)[number];

function readScenario(raw: string | undefined): MockScenario {
  const found = MOCK_SCENARIOS.find((s) => s === raw);
  return found ?? "small";
}

export const mockScenario: MockScenario = readScenario(
  import.meta.env.VITE_MOCK_SCENARIO,
);

const largeRequirementsMock =
  largeRequirementsJson as ProjectRequirementsResponse;
const largeReviewMock = largeReviewJson as ClientReviewResponse;
const largeReviewV2Mock = largeReviewV2Json as ClientReviewResponse;

/** "small" keeps the original stubs; every other scenario uses the large data. */
export function scenarioProjectMock(): ProjectDetail {
  if (mockScenario === "small") return getProjectMock;
  return {
    ...getProjectMock,
    project_id: largeRequirementsMock.project_id,
    name: "Restaurant finder app",
    current_version: largeRequirementsMock.version,
  };
}

export function scenarioRequirementsMock(): ProjectRequirementsResponse {
  return mockScenario === "small" ? getRequirementsMock : largeRequirementsMock;
}

export function scenarioClientReviewMock(): ClientReviewResponse {
  switch (mockScenario) {
    case "small":
      return getClientReviewMock;
    case "v2":
      return largeReviewV2Mock;
    case "approved":
      return { ...largeReviewMock, status: "approved_locked" };
    default:
      return largeReviewMock;
  }
}
