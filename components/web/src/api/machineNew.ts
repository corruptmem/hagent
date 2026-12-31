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

/** One skill of the template in a machine image (TASK-297.1). */
export interface TemplateSkill {
  name: string;
  title: string;
  description: string;
  default: boolean;
}

interface SettingBase {
  key: string;
  label: string;
  help: string;
}

/** One setting of the template. Its type gives the control. */
export type TemplateSetting = SettingBase &
  (
    | {
        type: "choice";
        default: string;
        choices: { value: string; label: string; hint: string }[];
      }
    | { type: "toggle"; default: boolean }
    | { type: "text"; default: string | null }
    | {
        type: "number";
        default: number | null;
        min: number | null;
        max: number | null;
        /** Only whole numbers. */
        integer: boolean;
      }
    /** The key of a model, for example `openai/gpt-5.2`. */
    | { type: "model"; default: string | null }
    | { type: "effort"; default: string | null }
  );

/** What a machine image tells about its template. The app checks the form and
 * the limits. The texts come from the maker of the image. */
export interface ImageManifest {
  manifest: 1;
  name: string;
  description: string;
  skills: TemplateSkill[];
  settings: TemplateSetting[];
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
  /** Null: the image has no manifest (TASK-297.1). */
  manifest: ImageManifest | null;
  manifest_sha256: string | null;
}

/** The image that an agent started from. */
export interface AgentImage {
  address: string;
  url: string;
  release: string | null;
  sha256: string;
  created_at: string;
  /** Null: the image has no manifest, or the agent is older than the
   * manifests. */
  manifest: ImageManifest | null;
}

export interface MachineCreate {
  definition: AgentDefinition;
  /** The image and the manifest that the page showed. The app refuses others. */
  image: { url: string; sha256: string; manifest_sha256: string | null };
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
