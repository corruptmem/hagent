// The New machine agent page (TASK-210.30): the defaults of a new machine
// agent and the preview of a template repository. Synthetic data only.
import type { MachineNew, TemplatePreview } from "../../src/api/machineNew";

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
  base: { name: "debian-13", label: "Debian 13" },
  template: "https://git.example.com/owner/default.git",
};

const REFS: [string, "branch" | "tag"][] = [
  ["main", "branch"],
  ["dev", "branch"],
  ["v1.2.0", "tag"],
  ["v1.1.0", "tag"],
  ["feature/overnight-charging-window-with-a-long-branch-name", "branch"],
];

/** The preview of any URL, at the branch or tag that the body names. */
export function templatePreview(body: unknown): TemplatePreview {
  const { url, ref } = JSON.parse(String(body)) as {
    url: string;
    ref?: string | null;
  };
  const refs = REFS.map(([name, kind], n) => ({
    name,
    kind,
    commit: `${["3f9c2a1", "8d41e07", "c0ffee5", "a1b2c3d", "5e6f7a8"][n] ?? "0000000"}${"e".repeat(33)}`,
  }));
  const chosen = refs.find((r) => r.name === (ref ?? "main")) ?? refs[0];
  if (!chosen) throw new Error("no refs");
  return {
    url,
    ref: chosen.name,
    ref_kind: chosen.kind,
    commit: chosen.commit,
    default_ref: "main",
    refs,
    manifest: true,
    base: { name: "debian-13", label: "Debian 13" },
    setup: "setup.sh",
    agent: "agent/main.py",
    ports: [{ name: "chat", mode: "ui", port: 8080 }],
    files: 14,
    bytes: 48_213,
    skipped: [],
    host_key: url.startsWith("git@")
      ? {
          host: url.slice(4).split(":")[0] ?? url,
          type: "ssh-ed25519",
          fingerprint: "SHA256:nThbg6kXUpJWGl7E1IGOCspRomTxdCARLviKw6E5SY8",
          first_use: true,
        }
      : null,
  };
}
