import { vi } from "vitest";
import type {
  Agent,
  AgentDefinition,
  HarnessDescriptor,
  HarnessList,
  Skill,
  ModelCatalogue,
  VersionSummary,
} from "../api/types";
import type { MachineNew } from "../api/machineNew";
import type { Maintenance } from "../api/maintenance";
import defaults from "./fixtures/defaults.json";
import harnesses from "./fixtures/harnesses.json";

// The defaults of the default harness (the machine).
export const DEFAULTS = defaults.definition as unknown as AgentDefinition;
/** The body of GET api/harnesses without the schemas (TASK-208.3). A
 * Python test keeps it equal to the app. The fixture has the result of the
 * check on the test host, so the fake API says that machines can run. */
export const HARNESSES: HarnessList = {
  ...(harnesses as HarnessList),
  harnesses: (harnesses as HarnessList).harnesses.map((h) => ({
    ...h,
    available: true,
    unavailable_reason: null,
  })),
};
/** The descriptor of a harness of the fixture. */
export function harnessOf(kind: string): HarnessDescriptor {
  const found = HARNESSES.harnesses.find((h) => h.kind === kind);
  if (!found) throw new Error(`no harness ${kind}`);
  return found;
}
/** An installed skill that the operator wrote. */
export function makeSkill(change: Partial<Skill> = {}): Skill {
  return {
    id: "5".repeat(32),
    name: "agent-notes",
    owner_agent_id: null,
    shared: true,
    source: { kind: "operator", url: null, ref: null, path: null, pin: null },
    promoted_from: null,
    version: 1,
    description: "Keep AGENTS.md short.",
    size: 100,
    sha256: "ab".repeat(32),
    created_at: "2026-11-14T10:00:00+00:00",
    updated_at: "2026-11-14T10:00:00+00:00",
    ...change,
  };
}

/** The installed skills of GET api/skills. */
export const INSTALLED_SKILLS: Skill[] = [
  makeSkill(),
  makeSkill({
    id: "6".repeat(32),
    name: "systematic-debugging",
    description: "Find the root cause first.",
  }),
];
/** GET api/machine/new (TASK-210.30): one installed default skill. */
export const MACHINE_NEW: MachineNew = {
  limits: {
    daily_usd: 0.5,
    memory_mib: 1024,
    cpus: 1,
    disk_gib: 8,
    max: { daily_usd: 5, memory_mib: 2048, cpus: 2, disk_gib: 16 },
  },
  skills: [{ name: "tariff-math", description: "Tariffs.", source: null }],
  image:
    "https://github.com/example/image/releases/download/default-template-v1.2.1/machine.tar.xz",
};
/** GET api/maintenance in the normal mode (TASK-288). */
export const MAINTENANCE_OFF: Maintenance = {
  state: "off",
  now: "2026-12-30T10:00:00+00:00",
  current: null,
  last: null,
  defaults: { prepare_seconds: 300, expected_seconds: 300 },
  limits: { prepare_seconds: 86400, expected_seconds: 604800, reason: 500 },
};
/** GET api/github with no connection (TASK-66.11.1). */
export const GITHUB_OFF = {
  connected: false,
  slug: null,
  owner: null,
  installed: false,
  manage_url: null,
  app_url: null,
};
export const AGENT_ID = "a".repeat(32);

export interface Call {
  method: string;
  path: string;
  body: unknown;
  /** A body that is not text, for example an uploaded file. */
  raw?: unknown;
  headers?: Record<string, string>;
}

type Reply = { status: number; body: unknown } | undefined;
export type Handler = (call: Call) => Reply;

export function makeAgent(change: Partial<Agent> = {}): Agent {
  return {
    id: AGENT_ID,
    name: "Test agent",
    enabled: true,
    version: 2,
    created_at: "2026-11-14T10:00:00+00:00",
    updated_at: "2026-11-14T11:00:00+00:00",
    definition: {
      ...DEFAULTS,
      name: "Test agent",
    },
    ...change,
  };
}

export const VERSIONS: VersionSummary[] = [
  {
    version: 2,
    change: "edit",
    source_agent_id: null,
    source_version: null,
    created_at: "2026-11-14T11:00:00+00:00",
  },
  {
    version: 1,
    change: "create",
    source_agent_id: null,
    source_version: null,
    created_at: "2026-11-14T10:00:00+00:00",
  },
];

/** GET api/models/catalogue: two models. */
export const MODEL_CATALOGUE: ModelCatalogue = {
  sources: {
    genai_prices: { snapshot: "2026-12-05T00:00:00" },
    openrouter: { refreshed_at: null, error: null, error_at: null },
  },
  refresh_enabled: true,
  total: 2,
  models: [
    {
      provider: "openai",
      model: "gpt-6.2-sol",
      name: "GPT-6.2 Sol",
      context_window: 1050000,
      prices: { input: 2, output: 10, cache_read: 0.1, cache_write: 2.5 },
      price_known: true,
      reasoning: true,
      reasoning_efforts: ["high", "low", "medium"],
      first_seen: null,
      sources: ["genai-prices"],
      allowed: true,
      tier: "standard",
      note: "good at code review",
      usage: null,
    },
    {
      provider: "openai",
      model: "gpt-6-luna",
      name: "GPT-6 Luna",
      context_window: 400000,
      prices: null,
      price_known: false,
      reasoning: true,
      reasoning_efforts: [],
      first_seen: null,
      sources: ["genai-prices"],
      allowed: true,
    },
  ],
};

const NO_COST = {
  calls: 0,
  cost_usd: 0,
  embedding_cost_usd: 0,
  input_tokens: 0,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  output_tokens: 0,
  uncached_input_tokens: 0,
  reasoning_tokens: 0,
};

/** GET api/inspect/cost: no spend. */
export const EMPTY_COST = {
  since: "2026-12-01T00:00:00+00:00",
  total: NO_COST,
  by_agent: [],
  by_day: [],
  by_path: [],
  by_type: [],
  by_purpose: [],
  by_day_agent: [],
};

/** A healthy loop with no stall and no trace (TASK-180). */
export const DIAGNOSTICS = {
  now: "2026-12-06T18:00:00+00:00",
  loop: {
    running: true,
    started_at: "2026-12-06T12:00:00+00:00",
    stall_seconds: 0.5,
    stall_ms: 500,
    beat_seconds: 0.25,
    window_seconds: 300,
    max_lag_seconds: 0.02,
    recent_max_lag_seconds: 0.004,
    recent_mean_lag_seconds: 0.001,
    last_beat_seconds_ago: 0.1,
    stalled: false,
    stall_count: 0,
    stalls: [],
  },
  tracemalloc: {
    enabled: false,
    frames: null,
    since: null,
    traced_bytes: null,
    traced_peak_bytes: null,
    overhead_bytes: null,
  },
};

/**
 * Replace `fetch` with a fake management API. `handler` answers first; the
 * default routes answer the rest. Every call is recorded in `calls`.
 */
export function fakeApi(handler: Handler = () => undefined, base = "") {
  const calls: Call[] = [];
  const agent = makeAgent();
  const defaultsRoute = (call: Call): NonNullable<Reply> => {
    const key = `${call.method} ${call.path}`;
    if (key.startsWith("GET /api/models/catalogue?")) {
      return { status: 200, body: MODEL_CATALOGUE };
    }
    // The cost of the Report tab and the agent drop-down (TASK-161).
    if (key.startsWith("GET /api/inspect/cost?")) {
      return { status: 200, body: EMPTY_COST };
    }
    switch (key) {
      case "GET /api/agents":
        return {
          status: 200,
          body: { agents: [{ ...agent, definition: undefined }] },
        };
      case "GET /api/agents/defaults":
        return { status: 200, body: defaults };
      case "GET /api/harnesses":
        return { status: 200, body: HARNESSES };
      case "GET /api/skills?owner=shared":
        return { status: 200, body: { skills: INSTALLED_SKILLS } };
      // The login is off (TASK-267.1).
      case "GET /api/session":
        return { status: 200, body: { login: false, person: null } };
      case "GET /api/push":
        return {
          status: 200,
          body: { available: false, public_key: null, devices: [] },
        };
      // The login is off, so no program connects (TASK-274).
      case "GET /api/programs":
        return { status: 200, body: { available: false, programs: [] } };
      case "GET /api/programs/proposals":
        return { status: 200, body: { proposals: [] } };
      case "GET /api/maintenance":
        return { status: 200, body: MAINTENANCE_OFF };
      case "GET /api/integration/state":
        return { status: 200, body: { connections: 1, config_files: "on" } };
      // No GitHub connection (TASK-66.11.1).
      case "GET /api/github":
        return { status: 200, body: GITHUB_OFF };
      case "GET /api/machine/new":
        return { status: 200, body: MACHINE_NEW };
      // An agent that is older than the records of the images (TASK-264.2).
      case `GET /api/agents/${AGENT_ID}/machine/image`:
        return { status: 200, body: { image: null } };
      case `GET /api/agents/${AGENT_ID}`:
        return { status: 200, body: agent };
      case `GET /api/agents/${AGENT_ID}/versions`:
        return { status: 200, body: { versions: VERSIONS } };
      // The loop figures of the Diagnostics section (TASK-180).
      case "GET /api/diagnostics":
        return { status: 200, body: DIAGNOSTICS };
      // No messages (TASK-267.3).
      case "GET /api/chats":
        return { status: 200, body: { chats: [] } };
      // No rooms (TASK-268.3).
      case "GET /api/rooms":
        return { status: 200, body: { items: [] } };
      // No open pins (TASK-158).
      case "GET /api/pins":
        return { status: 200, body: { pins: [] } };
      case `GET /api/agents/${AGENT_ID}/pins?state=open`:
        return { status: 200, body: { agent_id: AGENT_ID, pins: [] } };
      // No entity that the agent changed (TASK-245).
      case `GET /api/agents/${AGENT_ID}/outputs/changed?limit=500&offset=0`:
        return {
          status: 200,
          body: {
            items: [],
            total: 0,
            next_offset: null,
            since: "2026-12-06T10:00:00+00:00",
            days: 7,
            truncated: false,
            skipped: 0,
          },
        };
      default:
        return {
          status: 404,
          body: { error: { code: "not_found", message: "no route" } },
        };
    }
  };
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input));
    const call: Call = {
      method: init?.method ?? "GET",
      path: url.pathname + url.search,
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
    };
    if (init?.body != null && typeof init.body !== "string") {
      call.raw = init.body;
      call.headers = init.headers as Record<string, string>;
    }
    calls.push(call);
    const local = { ...call, path: call.path.slice(base.length) };
    const reply = call.path.startsWith(base)
      ? (handler(local) ?? defaultsRoute(local))
      : { status: 404, body: null };
    return Promise.resolve(
      new Response(JSON.stringify(reply.body), {
        status: reply.status,
        headers: { "Content-Type": "application/json" },
      }),
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, agent };
}
