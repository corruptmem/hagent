/**
 * The rows of the read-only definition view (TASK-105). Each row is one
 * entry of `DEFINITION_FIELDS`: a definition path with a label and a help
 * text. A row covers each field below its path.
 */
import { showsField } from "../../harnesses/descriptors";
import type { HarnessDescriptor } from "../../api/types";
import type { AgentDefinition, DefaultJob, ModelRef } from "../../api/types";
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
    prefixes: ["name", "kind", "mode", "instructions"],
  },
  { id: "models", title: SECTION.models, prefixes: ["models"] },
  { id: "guardrails", title: SECTION.guardrails, prefixes: ["guardrails"] },
  {
    id: "io",
    title: SECTION.io,
    prefixes: ["inputs", "outputs", "result"],
  },
  {
    id: "tools",
    title: SECTION.tools,
    prefixes: [
      "tools",
      "workspace",
      "tool_results",
      "history",
      "sandbox",
      "worker",
      "turns",
      "capabilities",
    ],
  },
  { id: "peers", title: SECTION.peers, prefixes: ["peers"] },
  {
    id: "knowledge",
    title: SECTION.knowledge,
    prefixes: ["knowledge", "retrieval", "skills"],
  },
  {
    id: "limits",
    title: SECTION.limits,
    prefixes: ["assist", "budget", "concurrency", "on_failure"],
  },
  {
    id: "scheduling",
    title: SECTION.scheduling,
    prefixes: ["scheduling"],
  },
  {
    id: "prompts",
    title: SECTION.prompts,
    prefixes: ["summary.instructions"],
  },
];

/**
 * The paths that the view does not show as a row. The operator
 * instructions and the library skills have their own controls.
 */
const OWN_CONTROL = new Set(["operator_instructions", "library_skills"]);

function under(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}.`);
}

/** The section of a row path. */
export function sectionOf(path: string): string | undefined {
  return SECTIONS.find((s) => s.prefixes.some((p) => under(path, p)))?.id;
}

/** The row paths of a section, for an agent of the definition `d`. */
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

/** A model reference as "provider / model", or null. */
function modelText(value: unknown, withEffort: boolean): string | null {
  if (typeof value !== "object" || value === null) return null;
  const ref = value as {
    provider?: unknown;
    model?: unknown;
    reasoning_effort?: unknown;
  };
  if (typeof ref.provider !== "string" || typeof ref.model !== "string")
    return null;
  const effort =
    withEffort && typeof ref.reasoning_effort === "string"
      ? `, effort ${ref.reasoning_effort}`
      : "";
  return `${ref.provider} / ${ref.model}${effort}`;
}

/**
 * The value of a row as a short text, or undefined when the generic
 * readable form fits better (lists of objects, JSON values).
 */
/** The installation default of each job (the setting job_models over its
 * built-in defaults, TASK-168). */
export type JobDefaults = Partial<Record<DefaultJob, ModelRef | "chat">>;

/** The text of an unset job: the settings default, with the model that it
 * names when the settings are at hand. */
function jobDefaultText(value: ModelRef | "chat" | undefined): string {
  if (value === undefined) return "Settings default";
  if (value === "chat") return "Settings default (chat model)";
  const effort = value.reasoning_effort ? `, ${value.reasoning_effort}` : "";
  return `Settings default (${value.model}${effort})`;
}

export function rowText(
  path: string,
  d: AgentDefinition,
  agentName?: (id: string) => string,
  jobDefaults?: JobDefaults,
): string | undefined {
  const value = getPath(d, path);
  if (path === "models.chat") return modelText(value, false) ?? undefined;
  if (path === "models.summary")
    return value === null
      ? "Fallback model"
      : (modelText(value, true) ?? undefined);
  if (path.startsWith("models.jobs."))
    return value === null || value === undefined
      ? jobDefaultText(
          jobDefaults?.[path.slice("models.jobs.".length) as DefaultJob],
        )
      : (modelText(value, true) ?? undefined);
  if (path === "models.refusal_fallback") {
    if (value === "off") return "off";
    if (value === null || value === undefined) return "Settings default";
    return modelText(value, true) ?? undefined;
  }
  if (path === "budget.daily_usd" && value === null) return "Settings default";
  if ((path === "peers.send_to" || path === "peers.accept_from") && agentName)
    return Array.isArray(value) && value.length
      ? value.map((id) => agentName(String(id))).join(", ")
      : "none";
  const options = (
    DEFINITION_OPTIONS as Record<string, Record<string, string>>
  )[path];
  if (options && typeof value === "string") return options[value] ?? value;
  if (path === "models.chat.reasoning_effort")
    return typeof value === "string" ? value : "Provider default";
  return undefined;
}
