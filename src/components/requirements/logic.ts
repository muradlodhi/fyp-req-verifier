import type {
  RequirementPriority,
  RequirementStatus,
  RequirementType,
} from "../../types/api";

export const PRIORITIES: readonly RequirementPriority[] = ["must", "should", "could", "wont"];
export const STATUSES: readonly RequirementStatus[] = [
  "draft",
  "clear",
  "needs_clarification",
  "deferred",
];

export const PRIORITY_LABEL: Record<RequirementPriority, string> = {
  must: "Must",
  should: "Should",
  could: "Could",
  wont: "Won't",
};

export const STATUS_LABEL: Record<RequirementStatus, string> = {
  draft: "Draft",
  clear: "Clear",
  needs_clarification: "Needs clarification",
  deferred: "Deferred",
};

export const TYPE_LABEL: Record<RequirementType, string> = {
  functional: "Functional",
  non_functional: "Non-functional",
};

/** Visual tone of a chip. The chip always carries text too, so colour is never the only signal. */
export type Tone = "neutral" | "ok" | "warn" | "muted" | "info" | "err";

export const STATUS_TONE: Record<RequirementStatus, Tone> = {
  draft: "neutral",
  clear: "ok",
  needs_clarification: "warn",
  deferred: "muted",
};

export function isPriority(v: string): v is RequirementPriority {
  return (PRIORITIES as readonly string[]).includes(v);
}

export function isStatus(v: string): v is RequirementStatus {
  return (STATUSES as readonly string[]).includes(v);
}

/**
 * The backend stores an answer as the assumption "<question> -> <answer>".
 * Returns the latest stored answer for a question, or null.
 */
export function previousAnswer(assumptions: readonly string[], question: string): string | null {
  const prefix = `${question} -> `;
  for (let i = assumptions.length - 1; i >= 0; i--) {
    if (assumptions[i].startsWith(prefix)) return assumptions[i].slice(prefix.length);
  }
  return null;
}

/** Group name: section_label when present, otherwise the requirement type. */
export function groupName(sectionLabel: string | undefined, type: RequirementType): string {
  const label = sectionLabel?.trim();
  return label ? label : TYPE_LABEL[type];
}

/** Groups items by name, keeping the order in which names first appear. */
export function groupBy<T>(items: readonly T[], nameOf: (item: T) => string): { name: string; items: T[] }[] {
  const map = new Map<string, T[]>();
  for (const item of items) {
    const name = nameOf(item);
    const list = map.get(name);
    if (list) list.push(item);
    else map.set(name, [item]);
  }
  return Array.from(map, ([name, list]) => ({ name, items: list }));
}

export function matchesSearch(id: string, text: string, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return id.toLowerCase().includes(q) || text.toLowerCase().includes(q);
}

export const answerKey = (reqId: string, index: number): string => `${reqId}#${index}`;

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
export const isValidEmail = (v: string): boolean => EMAIL_RE.test(v.trim());

export const plural = (n: number, one: string, many: string): string => `${n} ${n === 1 ? one : many}`;
