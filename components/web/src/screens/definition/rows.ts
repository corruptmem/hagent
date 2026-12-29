/**
 * The rows of the read-only definition view (TASK-105). Each row is one
 * entry of `DEFINITION_FIELDS`: a definition path with a label and a help
 * text. A row covers each field below its path.
 */
import { showsField, under } from "../../harnesses/descriptors";
import type { HarnessDescriptor } from "../../api/types";
import type { AgentDefinition } from "../../api/types";
import { getPath } from "../../definition";
import {
  DEFINITION_FIELDS,
  DEFINITION_OPTIONS,
  DEFINITION_SECTIONS as SECTION,
} from "../../help";

/** A section of the view: its title and the path prefixes of its rows. */
export interface Section {
  id: string;
  title: string;
  prefixes: string[];
}

/** The sections, in the order of the view. The first match wins. */
export const SECTIONS: Section[] = [
  {
    id: "general",
    title: SECTION.general,
    prefixes: ["name", "kind", "instructions"],
  },
  { id: "models", title: SECTION.models, prefixes: ["models"] },
  { id: "guardrails", title: SECTION.guardrails, prefixes: ["guardrails"] },
  {
    id: "io",
    title: SECTION.io,
    prefixes: ["inputs", "result"],
  },
  {
    id: "tools",
    title: SECTION.tools,
    prefixes: ["tools"],
  },
  { id: "peers", title: SECTION.peers, prefixes: ["peers"] },
  // The notices of a machine agent (TASK-210.16).
  { id: "notices", title: SECTION.notices, prefixes: ["machine"] },
  {
    id: "skills",
    title: SECTION.skills,
    prefixes: ["skills"],
  },
  {
    id: "limits",
    title: SECTION.limits,
    prefixes: ["assist", "budget", "concurrency", "on_failure"],
  },
];

/** The brief has its own control, so the view does not show it as a row. */
const OWN_CONTROL = new Set(["operator_instructions"]);

/** The section of a row path. */
export function sectionOf(path: string): string | undefined {
  return SECTIONS.find((s) => s.prefixes.some((p) => under(path, p)))?.id;
}

/** The row paths of a section, for an agent of the harness `harness`: the
 * descriptor hides the fields that the harness does not read and the
 * harness fields of other harnesses (TASK-208.3). */
export function rowsOf(
  section: Section,
  harness: HarnessDescriptor | undefined,
): string[] {
  return Object.keys(DEFINITION_FIELDS).filter(
    (path) =>
      !OWN_CONTROL.has(path) &&
      sectionOf(path) === section.id &&
      showsField(harness, path),
  );
}

/** A model reference as "provider / model", or undefined. */
function modelText(value: unknown): string | undefined {
  if (typeof value !== "object" || value === null) return undefined;
  const ref = value as { provider?: unknown; model?: unknown };
  return typeof ref.provider === "string" && typeof ref.model === "string"
    ? `${ref.provider} / ${ref.model}`
    : undefined;
}

/**
 * The value of a row as a short text, or undefined when the generic
 * readable form fits better (lists of objects, JSON values).
 */
export function rowText(
  path: string,
  d: AgentDefinition,
  agentName?: (id: string) => string,
): string | undefined {
  const value = getPath(d, path);
  if (path === "models.chat") return modelText(value);
  if (path === "budget.daily_usd" && value === null) return "Settings default";
  if (
    path === "guardrails.output_keys" &&
    Array.isArray(value) &&
    !value.length
  )
    return "Any key";
  if (
    path === "guardrails.output_platforms" &&
    Array.isArray(value) &&
    !value.length
  )
    return "Any platform";
  if ((path === "peers.send_to" || path === "peers.accept_from") && agentName)
    return Array.isArray(value) && value.length
      ? value.map((id) => agentName(String(id))).join(", ")
      : "none";
  const options = Object.hasOwn(DEFINITION_OPTIONS, path)
    ? (DEFINITION_OPTIONS as Record<string, Record<string, string>>)[path]
    : undefined;
  if (options && typeof value === "string")
    return Object.hasOwn(options, value) ? (options[value] ?? value) : value;
  if (path === "models.chat.reasoning_effort")
    return typeof value === "string" ? value : "Provider default";
  return undefined;
}
