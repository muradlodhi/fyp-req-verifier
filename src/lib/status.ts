import type { ProjectStatus, SourceType } from "../types/api";
import type { Tone } from "../components/requirements/logic";

/** Plain-language project status for the freelancer views. */
export const PROJECT_STATUS: Record<ProjectStatus, { label: string; tone: Tone }> = {
  processing: { label: "Extracting", tone: "info" },
  ready_for_review: { label: "Ready for review", tone: "warn" },
  sent_to_client: { label: "With client", tone: "neutral" },
  changes_requested: { label: "Changes requested", tone: "warn" },
  approved_locked: { label: "Approved", tone: "ok" },
  superseded: { label: "Replaced", tone: "muted" },
  failed: { label: "Failed", tone: "err" },
};

export const SOURCE_TYPE: Record<SourceType, { label: string; hint: string }> = {
  client_brief: { label: "Brief from your client", hint: "A description of what the client wants built." },
  freelancer_srs: { label: "SRS you wrote", hint: "Your own requirements specification to check." },
};

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** "3 minutes ago", "yesterday"; "just now" under a minute. */
export function relativeTime(iso: string, now = Date.now()): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  const seconds = Math.round((t - now) / 1000);
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) return rtf.format(Math.round(seconds / size), unit);
  }
  return "just now";
}

/** "4 min 05 s" / "45 s". */
export function formatDuration(totalSeconds: number): string {
  const s = Math.max(0, Math.round(totalSeconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ${String(s % 60).padStart(2, "0")} s`;
  return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
}
