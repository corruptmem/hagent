// The New machine agent page (TASK-210.30): the defaults of a new machine
// agent and the check of an image. Synthetic data only.
import type {
  AgentImage,
  ImageCheck,
  ImageManifest,
  MachineNew,
} from "../../src/api/machineNew";

const RELEASE = "default-template-v1.2.1";

export const MACHINE_NEW: MachineNew = {
  limits: {
    daily_usd: 0.5,
    memory_mib: 1024,
    cpus: 1,
    disk_gib: 8,
    max: { daily_usd: 5, memory_mib: 4096, cpus: 2, disk_gib: 32 },
  },
  skills: [
    {
      name: "sql-reports",
      description: "Answer questions with SQL over the recorder data.",
      source: null,
    },
  ],
  image: `https://github.com/corruptmem/hagent/releases/download/${RELEASE}/machine.tar.xz`,
};

const SHA256 = "3f9c2a18d41e07c0".repeat(4);

/** The skills and the settings of the template (TASK-297.1), one of each type. */
const MANIFEST: ImageManifest = {
  manifest: 1,
  name: "Default agent",
  description: "A general agent for the home.",
  skills: [
    {
      name: "systemd-services",
      title: "Services",
      description:
        "Runs a program as a service of the machine, and keeps it running after a restart.",
      default: true,
    },
    {
      name: "ha-history",
      title: "History of Home Assistant",
      description: "Reads the past states of entities and makes a table.",
      default: true,
    },
    {
      name: "web-pages",
      title: "Web pages",
      description: "Builds a small web page that you can open from the chat.",
      default: false,
    },
  ],
  settings: [
    {
      key: "AGENTD_HISTORY_TOKENS",
      type: "choice",
      label: "Length of the history",
      help: "How much of the chat the model reads in each turn.",
      default: "60000",
      choices: [
        { value: "20000", label: "Short", hint: "Costs the least." },
        { value: "60000", label: "Normal", hint: "Fits most agents." },
        {
          value: "150000",
          label: "Long",
          hint: "For long projects. Each turn costs more.",
        },
      ],
    },
    {
      key: "AGENTD_SUMMARIES",
      type: "toggle",
      label: "Daily summary",
      help: "The agent writes one short summary at the end of the day.",
      default: false,
    },
    {
      key: "AGENTD_MAX_STEPS",
      type: "number",
      label: "Steps in one turn",
      help: "",
      default: 40,
      min: 5,
      max: 200,
      integer: true,
    },
    {
      key: "AGENTD_LANGUAGE",
      type: "text",
      label: "Language of the answers",
      help: "Empty: the language of your message.",
      default: null,
    },
    {
      key: "AGENTD_SMALL_MODEL",
      type: "model",
      label: "Model for summaries",
      help: "",
      default: null,
    },
    {
      key: "AGENTD_EFFORT",
      type: "effort",
      label: "Effort",
      help: "How long the model thinks before it answers.",
      default: "low",
    },
  ],
};

/** The image at any address. */
export function imageCheck(body: unknown): ImageCheck {
  const { url } = JSON.parse(String(body)) as { url: string };
  return {
    address: url,
    url,
    release: /\/releases\/download\/([^/]+)\//.exec(url)?.[1] ?? null,
    sha256: SHA256,
    imported: url === MACHINE_NEW.image,
    manifest: MANIFEST,
    manifest_sha256: SHA256,
  };
}

export const AGENT_IMAGE: AgentImage = {
  address: MACHINE_NEW.image,
  url: MACHINE_NEW.image,
  release: RELEASE,
  sha256: SHA256,
  created_at: "2026-12-20T09:00:00+00:00",
  manifest: MANIFEST,
};
