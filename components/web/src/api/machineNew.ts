/**
 * The routes of the New machine agent page (TASK-210.30, TASK-264.2,
 * docs/api.md "New machine agent").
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
  /** The address of the default image (TASK-264.2). */
  image: string;
}

/** `POST api/machine/image/check`: the image at an address. */
export interface ImageCheck {
  /** The address that the person gave. */
  address: string;
  /** The address of the file after the redirects to the release. */
  url: string;
  release: string | null;
  sha256: string;
  /** True: Incus has the image, so the create downloads nothing. */
  imported: boolean;
}

/** The image that an agent started from. */
export interface AgentImage {
  address: string;
  url: string;
  release: string | null;
  sha256: string;
  created_at: string;
}

export interface MachineCreate {
  definition: AgentDefinition;
  /** The image that the page showed. The app refuses another hash. */
  image: { url: string; sha256: string };
}

export const machineNewApi = {
  defaults: () => request<MachineNew>("GET", "api/machine/new"),
  check: (url: string) =>
    request<ImageCheck>("POST", "api/machine/image/check", { url }),
  create: (body: MachineCreate) =>
    request<Agent>("POST", "api/machine/agents", body),
  /** Null: the agent is older than the image records. */
  image: (agentId: string) =>
    request<{ image: AgentImage | null }>(
      "GET",
      `api/agents/${agentId}/machine/image`,
    ),
};

export const machineNewKeys = {
  defaults: ["machine-new"] as const,
  check: (url: string) => ["machine-new", "image", url] as const,
  image: (agentId: string) => ["machine-image", agentId] as const,
};
