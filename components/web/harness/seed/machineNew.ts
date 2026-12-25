// The New machine agent page (TASK-210.30): the defaults of a new machine
// agent and the check of an image. Synthetic data only.
import type {
  AgentImage,
  ImageCheck,
  MachineNew,
} from "../../src/api/machineNew";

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
  image:
    "https://github.com/example/image/releases/latest/download/machine.tar.xz",
};

const SHA256 = "3f9c2a18d41e07c0".repeat(4);

/** The image at any address. */
export function imageCheck(body: unknown): ImageCheck {
  const { url } = JSON.parse(String(body)) as { url: string };
  return {
    address: url,
    url: url.replace("latest/download", "download/v1.2.0"),
    release: "v1.2.0",
    sha256: SHA256,
    imported: url === MACHINE_NEW.image,
  };
}

export const AGENT_IMAGE: AgentImage = {
  address: MACHINE_NEW.image,
  url: MACHINE_NEW.image.replace("latest/download", "download/v1.2.0"),
  release: "v1.2.0",
  sha256: SHA256,
  created_at: "2026-12-20T09:00:00+00:00",
};
