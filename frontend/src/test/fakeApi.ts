import { vi } from "vitest";
import type {
  Agent,
  AgentDefinition,
  CacheLifetimeTable,
  HarnessDescriptor,
  HarnessList,
  LibrarySkill,
  ModelCatalogue,
  Prompts,
  VersionSummary,
} from "../api/types";
import type { MachineNew } from "../api/machineNew";
import defaults from "./fixtures/defaults.json";
import harnesses from "./fixtures/harnesses.json";

// The defaults of the default harness (the machine). No harness takes every
// field since TASK-255.3 removed the pipeline, so the fixture has no
// `scheduling` or `tool_results`, as the API sends it.
export const DEFAULTS = defaults.definition as unknown as AgentDefinition;
/** The body of GET api/harnesses without the schemas (TASK-208.3). A
 * Python test keeps it equal to the app. */
export const HARNESSES = harnesses as HarnessList;
/** The descriptor of a harness of the fixture. */
export function harnessOf(kind: string): HarnessDescriptor {
  const found = HARNESSES.harnesses.find((h) => h.kind === kind);
  if (!found) throw new Error(`no harness ${kind}`);
  return found;
}
export const PROMPTS = defaults.prompts as Prompts;

/** The skill library of GET api/agents/library-skills (TASK-115). */
export const LIBRARY_SKILLS: LibrarySkill[] = [
  {
    name: "agent-notes",
    description: "Keep AGENTS.md short.",
    license: null,
    id: null,
    source: null,
  },
  {
    name: "systematic-debugging",
    description: "Find the root cause first.",
    license: "MIT. LICENSE.txt has the full terms.",
    id: null,
    source: null,
  },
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
  base: { name: "debian-13", label: "Debian 13" },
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
export const STORE_ID = "b".repeat(32);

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
    private_store: { id: STORE_ID, name: "test_agent_private" },
    // A code agent: the pipeline agent of the older tests went with
    // TASK-255.3.
    definition: {
      ...DEFAULTS,
      kind: "code",
      name: "Test agent",
      knowledge: [
        { store_id: STORE_ID, access: "read_write", inject_main: true },
      ],
    },
    prompts: PROMPTS,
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

/** A small lifetime table: one model of each request form. */
export const CACHE_LIFETIMES: CacheLifetimeTable = {
  lifetimes: [
    { id: "in_memory", label: "In memory (5 to 10 minutes)" },
    { id: "5m", label: "5 minutes" },
    { id: "30m", label: "30 minutes" },
    { id: "1h", label: "1 hour" },
    { id: "12h", label: "12 hours" },
    { id: "24h", label: "24 hours" },
  ],
  models: {
    "openai:gpt-6-luna": {
      form: "openai_ttl",
      default: "30m",
      default_needs_markers: false,
      lifetimes: [
        {
          id: "30m",
          write_multiplier: 1.25,
          effect: "30 minutes: cache writes cost 1.25x input",
        },
        {
          id: "12h",
          write_multiplier: 2.5,
          effect: "12 hours: cache writes cost 2.5x input",
        },
      ],
    },
    "openai:gpt-5-mini": {
      form: "openai_retention",
      default: null,
      default_needs_markers: false,
      lifetimes: [
        {
          id: "in_memory",
          write_multiplier: 1,
          effect: "In memory (5 to 10 minutes): no cache-write charge",
        },
        {
          id: "24h",
          write_multiplier: 1,
          effect: "24 hours: no cache-write charge",
        },
      ],
    },
  },
  default_cache_lifetime: null,
};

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
        return { status: 200, body: harnesses };
      case "GET /api/agents/cache-lifetimes":
        return { status: 200, body: CACHE_LIFETIMES };
      case "GET /api/agents/library-skills":
        return { status: 200, body: { skills: LIBRARY_SKILLS } };
      // No GitHub connection (TASK-66.11.1).
      case "GET /api/github":
        return { status: 200, body: GITHUB_OFF };
      case "GET /api/machine/new":
        return { status: 200, body: MACHINE_NEW };
      case `GET /api/agents/${AGENT_ID}`:
        return { status: 200, body: agent };
      case `GET /api/agents/${AGENT_ID}/versions`:
        return { status: 200, body: { versions: VERSIONS } };
      // The loop figures of the Diagnostics section (TASK-180).
      case "GET /api/diagnostics":
        return { status: 200, body: DIAGNOSTICS };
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
