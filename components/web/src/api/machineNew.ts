/**
 * The routes of the New machine agent page (TASK-210.30, docs/api.md "New
 * machine agent").
 */
import { request } from "./client";
import type { Agent, AgentDefinition, SkillSource } from "./types";

/** The values of a new machine agent, and their ceilings. */
export interface MachineNewLimits {
  daily_usd: number;
  memory_mib: number;
  cpus: number;
  disk_gib: number;
  max: {
    daily_usd: number;
    memory_mib: number;
    cpus: number;
    disk_gib: number;
  };
}

/** One default skill of a new machine agent: an installed skill. */
export interface MachineNewSkill {
  name: string;
  description: string | null;
  source: SkillSource | null;
}

/** `GET api/machine/new`. */
export interface MachineNew {
  limits: MachineNewLimits;
  skills: MachineNewSkill[];
  base: { name: string; label: string };
  /** The URL of the default template (TASK-261.2), or null for a machine
   * with no template. */
  template: string | null;
}

/** A branch or a tag of a template repository. */
export interface TemplateRef {
  name: string;
  kind: "branch" | "tag";
  commit: string;
}

/** `POST api/machine/template/check`: what the template holds. */
export interface TemplatePreview {
  url: string;
  ref: string;
  ref_kind: "branch" | "tag";
  commit: string;
  default_ref: string | null;
  refs: TemplateRef[];
  manifest: boolean;
  base: { name: string; label: string };
  setup: string | null;
  agent: string | null;
  ports: { name: string; mode: string; port: number }[];
  files: number;
  bytes: number;
  skipped: string[];
  /** The SSH host key of the template host. `first_use` is true when hagent
   * saw the key first in this check: the page shows the fingerprint. */
  host_key: TemplateHostKey | null;
}

export interface TemplateHostKey {
  host: string;
  type: string;
  fingerprint: string;
  first_use: boolean;
}

/** The template of a create: the commit that the page showed. */
export interface TemplateChoice {
  url: string;
  ref: string;
  ref_kind: "branch" | "tag";
  commit: string;
}

export interface MachineCreate {
  definition: AgentDefinition;
  /** Null: a machine with no template. */
  template: TemplateChoice | null;
  deploy_key?: string | null;
}

export const machineNewApi = {
  defaults: () => request<MachineNew>("GET", "api/machine/new"),
  check: (body: {
    url: string;
    ref?: string | null;
    deploy_key?: string | null;
  }) => request<TemplatePreview>("POST", "api/machine/template/check", body),
  create: (body: MachineCreate) =>
    request<Agent>("POST", "api/machine/agents", body),
};

export const machineNewKeys = {
  defaults: ["machine-new"] as const,
  template: (url: string) => ["machine-new", "template", url] as const,
};
