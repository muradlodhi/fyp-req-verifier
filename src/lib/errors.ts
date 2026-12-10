import { ApiError } from "../api/client";

export interface FriendlyError {
  /** Short headline, e.g. "The AI service is busy". */
  title: string;
  /** One or two sentences: what happened and what to do next. */
  detail: string;
  /** True when trying the same action again is likely to work. */
  retryable: boolean;
  /** The original message, for a collapsible "Technical details" line. */
  technical: string;
}

const FAILED_PREFIX = /^Requirement extraction failed:?\s*/i;

/**
 * Turns an API error or a stored failure message into plain language.
 * The original text is kept in `technical` so nothing is hidden from developers.
 */
export function friendlyError(err: unknown, fallback = "Something went wrong. Please try again."): FriendlyError {
  const raw =
    err instanceof ApiError || err instanceof Error ? err.message : typeof err === "string" ? err : fallback;
  const code = err instanceof ApiError ? err.code : "";
  const status = err instanceof ApiError ? err.status : 0;
  const msg = raw.replace(FAILED_PREFIX, "");
  const has = (re: RegExp) => re.test(msg);
  const make = (title: string, detail: string, retryable: boolean): FriendlyError => ({
    title,
    detail,
    retryable,
    technical: raw,
  });

  if (code === "network_error" || has(/cannot reach|failed to fetch/i)) {
    return make(
      "Can't reach the server",
      "Check that the backend is running and your connection is working, then try again.",
      true,
    );
  }
  if (has(/interrupted because the server restarted/i)) {
    return make(
      "Extraction was interrupted",
      "The server restarted while this document was being processed. Retry to run it again; your document is saved.",
      true,
    );
  }
  if (has(/HTTP 429|rate limit/i)) {
    return make(
      "The AI service is busy",
      "The AI provider's rate limit was reached. Wait about a minute, then retry. Your document is saved, so you won't need to upload it again.",
      true,
    );
  }
  if (has(/LLM_API_KEY|LLM_MODEL|environment variable is required/i)) {
    return make(
      "The AI service isn't set up",
      "The server is missing its AI settings (LLM_API_KEY or LLM_MODEL in .env). Add them, restart the backend, then retry.",
      true,
    );
  }
  if (code === "file_too_large" || status === 413) {
    return make("This file is too large", "Upload a file of 10 MB or less.", false);
  }
  if (has(/request too large|HTTP 413/i)) {
    return make(
      "Part of the document is too large for the AI model",
      "Try again; if it keeps failing, split the document into smaller files.",
      true,
    );
  }
  if (has(/timed out/i) || code === "poll_timeout") {
    return make("The AI service didn't respond in time", "This is usually temporary. Please retry.", true);
  }
  if (has(/not valid JSON|invalid JSON|validation|LLM output/i)) {
    return make(
      "The AI returned an answer we couldn't use",
      "This happens occasionally. Retrying usually works.",
      true,
    );
  }
  if (code === "invalid_file" || code === "invalid_input") {
    return make("This file can't be used", msg, false);
  }
  if (code === "not_found") {
    return make("Not found", "This project doesn't exist or was removed.", false);
  }
  if (code === "wrong_status") {
    return make("This action isn't available right now", msg, false);
  }
  if (has(/unexpected internal error|internal_error/i) || status >= 500) {
    return make("Something went wrong on the server", "Please retry. If it keeps happening, check the backend log.", true);
  }
  return make("Something went wrong", msg || fallback, true);
}
