import type {
  AgentKind,
  Catalog,
  HandlerStats,
  HaUsers,
  NotifyServices,
  Item,
  ItemContent,
  ItemVersion,
  KnowledgeStatus,
  Pipeline,
  PipelineRollback,
  PipelineVersionSummary,
  RuleDetail,
  RuleSummary,
  SandboxStatus,
  SettingValues,
  SettingsResponse,
  SettingsScope,
  Skill,
  SkillDetail,
  DiagnosticsStatus,
  MemoryReport,
  Store,
  StoreFolder,
  StoreFolderEntry,
  WorkspaceFilePart,
  WorkspaceFolder,
  WorkspaceFolderEntry,
} from "../../src/api/types";
import {
  AGENTS,
  ASSIST,
  ENERGY,
  HEATING,
  LIGHTING,
  STORE_ASSIST,
  STORE_EMPTY,
  STORE_ENERGY,
  STORE_HOUSE,
} from "./agents";
import { RULE_IDS } from "./inspect";
import type { OutputState, OutputWrite } from "../../src/api/outputs";
import { DAY, HOUR, MINUTE, ago, hexId } from "./util";
import HARNESSES from "../../src/test/fixtures/harnesses.json";

// ----------------------------------------------------------- knowledge

const HOUSE_FILES: Record<string, string> = {
  "rooms/living-room.md":
    "# Living room\n\n- Thermostat: climate.living_room\n- Window sensor: binary_sensor.window_living\n- Target by day: 20.5 °C\n",
  "rooms/bedroom.md":
    "# Bedroom\n\n- Thermostat: climate.bedroom\n- Night target: 16.5 °C\n",
  "rooms/study.md": "# Study\n\nSun after 13:00. The valve can close early.\n",
  "rooms/hall.md": "# Hall\n\nMotion sensor and the hall light.\n",
  "devices/boiler.md":
    "# Boiler\n\nNever turn the boiler off. Service due in March.\n",
  "devices/meter.md":
    "# Meter\n\nThe meter reports every 10 s. `sensor.meter_power` is in kW.\n",
  "notes/tariff.md":
    "# Tariff\n\n## Peak\n\n16:00 to 19:00: 0.38 per kWh.\n\n## Night\n\n00:30 to 04:30: 0.09 per kWh.\n",
  "notes/routines.md":
    "# Routines\n\nWeekdays: up at 06:30, out at 08:15, back at 17:45.\n",
  "manuals/thermostat-manual.pdf": "(document)",
};

const ENERGY_FILES: Record<string, string> = Object.fromEntries(
  Array.from({ length: 24 }, (_, n) => {
    const day = String(n + 1).padStart(2, "0");
    return [
      `reports/2026-11-${day}.md`,
      `# Energy report 2026-11-${day}\n\nUse: ${(12 + (n % 7)).toFixed(1)} kWh. Peak: ${(2 + (n % 5) * 0.4).toFixed(1)} kW.\n`,
    ];
  }),
);
ENERGY_FILES["summary/2026-10.md"] = "# October\n\nMean 15.1 kWh a day.\n";
ENERGY_FILES["memory/preferences.md"] =
  "# Preferences\n\nThe user wants the report before 07:30. Short, with one table.\n";

const STORE_FILES: Record<string, Record<string, string>> = {
  [STORE_HOUSE]: HOUSE_FILES,
  [STORE_ENERGY]: ENERGY_FILES,
  [STORE_EMPTY]: {},
  [STORE_ASSIST]: {
    "memory/people.md": "# People\n\nTwo residents. One guest room.\n",
    "memory/voice.md": "# Voice\n\nAnswer in one sentence.\n",
  },
};

function size(text: string): number {
  return new TextEncoder().encode(text).length;
}

function storeOf(
  id: string,
  name: string,
  description: string,
  priv: boolean,
  owner: string | null,
  kind: AgentKind,
): Store {
  const files = STORE_FILES[id] ?? {};
  const docs = Object.keys(files).filter((p) => p.endsWith(".pdf")).length;
  return {
    id,
    name,
    description,
    private: priv,
    owner_agent_id: owner,
    agent_kind: kind,
    copy_of: null,
    size_limit: 50 * 1024 * 1024,
    size:
      Object.values(files).reduce((s, t) => s + size(t), 0) + docs * 812_000,
    files: Object.keys(files).length - docs,
    documents: docs,
    created_at: ago(60 * DAY),
    updated_at: ago(5 * HOUR),
    attached: Object.values(AGENTS)
      .filter((a) => a.definition.knowledge.some((k) => k.store_id === id))
      .map((a) => {
        const k = a.definition.knowledge.find((x) => x.store_id === id);
        return {
          agent_id: a.id,
          agent_name: a.name,
          access: k?.access ?? "read",
          inject_main: k?.inject_main ?? false,
        };
      }),
  };
}

export const STORES: Store[] = [
  storeOf(
    STORE_HOUSE,
    "house_notes",
    "Rooms, devices, tariffs and routines of the house.",
    false,
    null,
    "pipeline",
  ),
  storeOf(
    STORE_ENERGY,
    "energy_report_private",
    "Private store of the Energy report agent.",
    true,
    ENERGY,
    "pipeline",
  ),
  storeOf(
    STORE_ASSIST,
    "assistant_private",
    "Private store of the Assistant agent.",
    true,
    ASSIST,
    "pipeline",
  ),
  {
    ...storeOf(STORE_EMPTY, "garden_plans", "", false, null, "code"),
    copy_of: STORE_HOUSE,
  },
];

function itemOf(path: string, text: string, n: number): Item {
  const doc = path.endsWith(".pdf");
  return {
    path,
    kind: doc ? "document" : "file",
    version: 1 + (n % 4),
    size: doc ? 812_000 : size(text),
    updated_at: ago(n * 7 * HOUR + 20 * MINUTE),
    updated_by_agent_id: n % 3 === 0 ? null : ENERGY,
    ...(doc ? { media_type: "application/pdf", pages: 24 } : {}),
  };
}

export function storeItems(id: string): Item[] {
  return Object.entries(STORE_FILES[id] ?? {}).map(([p, t], n) =>
    itemOf(p, t, n),
  );
}

export function storeFolder(id: string, path: string): StoreFolder {
  const prefix = path ? `${path}/` : "";
  const items = storeItems(id);
  const dirs = new Map<string, { n: number; bytes: number }>();
  const entries: StoreFolderEntry[] = [];
  for (const item of items) {
    if (!item.path.startsWith(prefix)) continue;
    const rest = item.path.slice(prefix.length);
    const [head, ...tail] = rest.split("/");
    if (!head) continue;
    if (tail.length) {
      const d = dirs.get(head) ?? { n: 0, bytes: 0 };
      dirs.set(head, { n: d.n + 1, bytes: d.bytes + item.size });
    } else {
      entries.push({
        name: head,
        path: item.path,
        kind: item.kind,
        version: item.version,
        size: item.size,
        updated_at: item.updated_at,
        updated_by_agent_id: item.updated_by_agent_id,
        ...(item.media_type
          ? { media_type: item.media_type, pages: item.pages ?? null }
          : {}),
      });
    }
  }
  const folders: StoreFolderEntry[] = [...dirs.entries()].map(([name, d]) => ({
    name,
    path: prefix + name,
    kind: "dir",
    version: null,
    size: 0,
    updated_at: ago(5 * HOUR),
    updated_by_agent_id: null,
    entries: d.n,
    total_bytes: d.bytes,
  }));
  const all = [...folders, ...entries];
  return {
    path,
    entries: all,
    count: all.length,
    folders: folders.length,
    items: entries.length,
    offset: 0,
    limit: 200,
    sort: "name",
    order: "asc",
    truncated: false,
    next_offset: null,
  };
}

export function storeItem(id: string, path: string): ItemContent | undefined {
  const files = STORE_FILES[id] ?? {};
  const text = files[path];
  if (text === undefined) return undefined;
  const n = Object.keys(files).indexOf(path);
  return { ...itemOf(path, text, n), content: text };
}

export function itemHistory(id: string, path: string): ItemVersion[] {
  const item = storeItems(id).find((i) => i.path === path);
  if (!item) return [];
  return Array.from({ length: item.version }, (_, n) => ({
    version: item.version - n,
    kind: item.kind,
    change: n === item.version - 1 ? "create" : "update",
    deleted: false,
    author: n % 2 ? "user" : "agent",
    author_agent_id: n % 2 ? null : ENERGY,
    size: item.size - n * 40,
    created_at: ago((n + 1) * DAY),
  }));
}

export const KNOWLEDGE_STATUS: KnowledgeStatus = {
  search_mode: "hybrid",
  fallback_reason: null,
  sqlite_vec: true,
  embedding: {
    provider: "openai",
    model: "text-embedding-3-small",
    dimensions: 1536,
  },
  search_embedding: {
    provider: "openai",
    model: "text-embedding-3-small",
    dimensions: 1536,
  },
  pending_embeddings: 3,
  budget_skipped_texts: [],
  last_error: null,
  entity_catalog: 412,
};

// ---------------------------------------------------------- workspace

const WS: Record<string, [number, number]> = {
  "reports/2026-11.md": [2410, 2],
  "data/meter-2026-11.csv": [1_840_000, 5],
  "data/meter-2026-10.csv": [1_790_000, 40],
  "charts/week-47.png": [88_000, 30],
  "charts/week-48.png": [91_000, 6],
  "keep/tariff.json": [612, 300],
  "scratch.py": [1_204, 1],
};

export function workspaceFolder(path: string): WorkspaceFolder {
  const prefix = path ? `${path}/` : "";
  const dirs = new Map<string, { n: number; bytes: number }>();
  const entries: WorkspaceFolderEntry[] = [];
  for (const [p, [bytes, hours]] of Object.entries(WS)) {
    if (!p.startsWith(prefix)) continue;
    const [head, ...tail] = p.slice(prefix.length).split("/");
    if (!head) continue;
    if (tail.length) {
      const d = dirs.get(head) ?? { n: 0, bytes: 0 };
      dirs.set(head, { n: d.n + 1, bytes: d.bytes + bytes });
    } else {
      entries.push({
        name: head,
        path: p,
        kind: "file",
        size: bytes,
        modified: ago(hours * HOUR),
        addressable: true,
        last_used: ago(hours * HOUR - 600_000),
        pinned: p.startsWith("keep/"),
      });
    }
  }
  const folders: WorkspaceFolderEntry[] = [...dirs.entries()].map(
    ([name, d]) => ({
      name,
      path: prefix + name,
      kind: "dir",
      size: 4096,
      modified: ago(2 * HOUR),
      entries: d.n,
      total_bytes: d.bytes,
      addressable: true,
      last_used: null,
      pinned: name === "keep",
    }),
  );
  const all = [...folders, ...entries];
  return {
    path,
    entries: all,
    count: all.length,
    offset: 0,
    limit: 200,
    sort: "name",
    order: "asc",
    truncated: false,
    next_offset: null,
    listing_truncated: false,
    totals_truncated: false,
    used_bytes: Object.values(WS).reduce((s, [b]) => s + b, 0),
    used_partial: false,
    workspace_entries: Object.keys(WS).length + 4,
    quota_bytes: 50 * 1024 * 1024,
    max_entries: 10000,
    quota_mb: 50,
    quota_source: "settings",
    eviction: "lru",
    pins: [],
  };
}

export function workspaceFile(path: string): WorkspaceFilePart {
  const text = path.endsWith(".csv")
    ? "time,power_kw\n" +
      Array.from(
        { length: 60 },
        (_, n) =>
          `2026-11-29T${String(Math.floor(n / 6)).padStart(2, "0")}:${String((n % 6) * 10).padStart(2, "0")}:00,${(0.3 + (n % 9) * 0.21).toFixed(2)}`,
      ).join("\n")
    : path.endsWith(".md")
      ? "# November report\n\n| Week | kWh |\n|---|---:|\n| 45 | 101.2 |\n| 46 | 98.4 |\n| 47 | 104.9 |\n| 48 | 95.0 |\n\nThe mean fell by 3 % after the night setback.\n"
      : "import pandas as pd\n\ndf = pd.read_csv('data/meter-2026-11.csv', parse_dates=['time'])\nprint(df.resample('D', on='time').sum())\n";
  return {
    path,
    size: WS[path]?.[0] ?? text.length,
    offset: 0,
    length: text.length,
    content: path.endsWith(".png") ? null : text,
    binary: path.endsWith(".png"),
    content_type: path.endsWith(".png") ? "image/png" : "text/plain",
    truncated: path.endsWith(".csv"),
    next_offset: path.endsWith(".csv") ? text.length : null,
  };
}

// ------------------------------------------------------ pipeline, rules

const RULE_NAMES = [
  "Report at 07:00",
  "High peak alert",
  "Night tariff note",
  "Weekend summary",
];

export const RULES: RuleSummary[] = RULE_IDS.map((id, n) => ({
  id,
  position: n,
  state: (["active", "active", "shadow", "draft"] as const)[n] ?? "off",
  current_version: 3 - (n % 2),
  latest_version: 3,
  updated_at: ago((n + 1) * 20 * HOUR),
  spec: {
    name: RULE_NAMES[n],
    match:
      n === 1
        ? "{{ states('sensor.meter_power') | float > 3.5 }}"
        : "{{ trigger.source == 'schedule' }}",
    action: {
      type: "text",
      text: "The use was {{ states('sensor.meter_energy_today') }} kWh.",
    },
  },
}));

export function ruleDetail(id: string): RuleDetail | undefined {
  const r = RULES.find((x) => x.id === id);
  if (!r) return undefined;
  return {
    id,
    state: r.state,
    current_version: r.current_version,
    latest_version: r.latest_version,
    deleted: false,
    spec: r.spec,
    versions: [1, 2, 3].map((v) => ({
      version: v,
      created_at: ago((4 - v) * 3 * DAY),
      matched: 40 * v,
      answered: 36 * v,
      declined: 3 * v,
      cache_hits: 0,
      errors: v === 2 ? 1 : 0,
      cost_usd: 0,
      last_used_at: ago(v * HOUR),
      last_error: v === 2 ? "Template error: float of 'unavailable'" : null,
      backtest: {
        runs: v,
        cost_usd: 0.002 * v,
        agreement_rate: 0.8 + v * 0.05,
      },
      trial: {
        runs: 10,
        agreed: 9,
        disagreed: 1,
        errors: 0,
        budget: 20,
        agreement_rate: 0.9,
        cost_usd: 0.011,
      },
    })),
  };
}

export function pipelineOf(id: string): Pipeline {
  const has = id === ENERGY || id === ASSIST;
  return {
    agent_id: id,
    version: has ? 6 : 0,
    reason: has
      ? "Turn on the rule 'High peak alert' after 20 agreeing trials."
      : null,
    author: has ? "agent" : null,
    created_at: has ? ago(26 * HOUR) : null,
    config: {
      handlers: has
        ? RULES.map((r) => ({
            type: "rule",
            rule_id: r.id,
            version: r.current_version,
            state: r.state,
          }))
        : [],
      settings: {
        decision_model: { provider: "openrouter", model: "vendor/model-mini" },
      },
    },
    handlers: has
      ? RULES.map((r, n) => ({
          id: r.id,
          type: "rule",
          name: RULE_NAMES[n] ?? null,
          version: r.current_version,
          state: r.state,
          model: null,
        }))
      : [],
    triggers: [],
  };
}

export function pipelineStats(): { handlers: HandlerStats[] } {
  return {
    handlers: RULES.map((r, n) => ({
      handler_id: r.id,
      version: r.current_version,
      matched: 120 - n * 25,
      answered: 110 - n * 25,
      declined: 6,
      cache_hits: 0,
      errors: n === 1 ? 2 : 0,
      cost_usd: 0,
      last_used_at: ago((n + 1) * HOUR),
      last_error: n === 1 ? "Template error: float of 'unavailable'" : null,
      last_decline: "The meter was unavailable.",
    })),
  };
}

export const PIPELINE_VERSIONS: PipelineVersionSummary[] = [
  6, 5, 4, 3, 2, 1,
].map((v) => ({
  version: v,
  reason:
    [
      "",
      "Create the pipeline with the rule 'Report at 07:00'.",
      `Add the rule ${RULE_IDS[1] ?? ""} in shadow mode.`,
      "Move the weekend summary after the night tariff note.",
      "Roll back to version 3: the failure rate rose by 25 %.",
      "Change the decision model to vendor/model-mini.",
      "Turn on the rule 'High peak alert' after 20 agreeing trials.",
    ][v] ?? "",
  author: v === 4 ? "app" : "agent",
  created_at: ago((7 - v) * 2 * DAY + 2 * HOUR),
  handlers: Math.min(4, v),
}));

export const ROLLBACKS: PipelineRollback[] = [
  {
    id: 1,
    agent_id: ENERGY,
    watched_version: 4,
    first_version: 4,
    target_version: 3,
    new_version: 5,
    outcome: "rolled_back",
    reason: "The failure rate rose from 2 % to 27 %.",
    metrics: {
      before: {
        invocations: 48,
        failure_rate: 0.02,
        fallback_rate: 0.04,
        mean_cost_usd: 0.0021,
      },
      after: {
        invocations: 33,
        failure_rate: 0.27,
        fallback_rate: 0.12,
        mean_cost_usd: 0.0034,
      },
    },
    created_at: ago(6 * DAY),
    notified_at: ago(6 * DAY),
    notified_invocation: null,
  },
];

/** One write of an output, at `minutes` ago. */
function outputWrite(
  key: string,
  id: number,
  minutes: number,
  value: OutputWrite["value"],
  change: Partial<OutputWrite> = {},
): OutputWrite {
  return {
    id,
    key,
    invocation_id: hexId(0x1001, (id % 5) + 1),
    written_at: ago(minutes * MINUTE),
    value,
    shadow: false,
    changed: true,
    ...change,
  };
}

/** The write history of the flow target: every 15 minutes for 12 hours,
 * with a few shadow writes and confirmations. */
export function outputHistoryOf(id: string, key: string): OutputWrite[] {
  if (id !== HEATING && id !== LIGHTING) return [];
  if (key === "flow_target") {
    const writes: OutputWrite[] = [];
    for (let i = 0; i < 48; i++) {
      const value = Math.round((38 + 6 * Math.sin(i / 6)) * 2) / 2;
      writes.push(
        outputWrite(key, 100 - i, 5 + 15 * i, value, { changed: i % 4 !== 3 }),
      );
      if (i % 6 === 0)
        writes.push(
          outputWrite(key, 200 - i, 7 + 15 * i, value + 1.5, { shadow: true }),
        );
    }
    // IDs grow with time, as in the table.
    return writes
      .sort((a, b) => b.written_at.localeCompare(a.written_at))
      .map((w, i, all) => ({ ...w, id: all.length - i }));
  }
  if (key === "heating_mode")
    return [
      outputWrite(key, 3, 12, "eco"),
      outputWrite(key, 2, 190, "comfort"),
      outputWrite(key, 1, 600, "eco"),
    ];
  return [outputWrite(key, 1, 180, false)];
}

export function outputsOf(id: string): OutputState[] {
  if (id !== HEATING && id !== LIGHTING) return [];
  const base = {
    agent_id: id,
    entity_id: null,
    created_at: ago(20 * DAY),
    last_shadow: null,
    mode: "live" as const,
  };
  const flow = outputHistoryOf(id, "flow_target");
  const heating = outputWrite("heating_mode", 3, 12, "eco");
  const windowOpen = outputWrite("window_open", 1, 180, false);
  return [
    {
      ...base,
      id: hexId(0x0a01, 3),
      key: "flow_target",
      name: "Flow target",
      platform: "sensor",
      spec: {
        name: "Flow target",
        unit: "°C",
        device_class: "temperature",
        state_class: "measurement",
      },
      value: flow.find((w) => !w.shadow)?.value ?? null,
      value_at: ago(5 * MINUTE),
      last_confirmed: ago(5 * MINUTE),
      unique_id: `hagent_${id.slice(0, 8)}_flow_target`,
      updated_at: ago(5 * MINUTE),
      required: true,
      stale_after_seconds: 300,
      last_live: flow.find((w) => !w.shadow) ?? null,
      last_shadow: flow.find((w) => w.shadow) ?? null,
      last: flow.find((w) => !w.shadow) ?? null,
      changed_at: ago(5 * MINUTE),
      freshness: "fresh",
    },
    {
      ...base,
      id: hexId(0x0a01, 1),
      key: "heating_mode",
      name: "Heating mode",
      platform: "sensor",
      spec: { name: "Heating mode", icon: "mdi:radiator" },
      value: "eco",
      value_at: ago(12 * MINUTE),
      last_confirmed: ago(12 * MINUTE),
      unique_id: `hagent_${id.slice(0, 8)}_heating_mode`,
      updated_at: ago(12 * MINUTE),
      required: true,
      stale_after_seconds: 600,
      last_live: heating,
      last: heating,
      changed_at: ago(12 * MINUTE),
      freshness: "stale",
    },
    {
      ...base,
      id: hexId(0x0a01, 2),
      key: "window_open",
      name: "A window is open",
      platform: "binary_sensor",
      spec: { name: "A window is open", device_class: "window" },
      value: false,
      value_at: ago(3 * HOUR),
      last_confirmed: ago(3 * HOUR),
      unique_id: `hagent_${id.slice(0, 8)}_window_open`,
      updated_at: ago(3 * HOUR),
      required: false,
      stale_after_seconds: null,
      last_live: windowOpen,
      last: windowOpen,
      changed_at: ago(8 * HOUR),
      freshness: null,
    },
    {
      ...base,
      id: hexId(0x0a01, 4),
      key: "boost_until",
      name: "Boost until",
      platform: "sensor",
      spec: { name: "Boost until" },
      value: null,
      value_at: null,
      last_confirmed: null,
      unique_id: `hagent_${id.slice(0, 8)}_boost_until`,
      updated_at: ago(20 * DAY),
      required: false,
      stale_after_seconds: null,
      last_live: null,
      last: null,
      changed_at: null,
      freshness: "missing",
    },
  ];
}

// ---------------------------------------------------------- skills

/** Two skills from GitHub, for the machine agent (TASK-210.29). */
const GITHUB_SKILLS: Skill[] = [
  [
    "appliance-scheduling",
    "Plan appliance runs around the price of energy and the comfort of the home.",
  ],
  ["door-checks", "Check each door and window before the night."],
].map(([name = "", description = ""], n) => ({
  id: hexId(0x5c02, n + 1),
  name,
  owner_agent_id: null,
  shared: true,
  source: {
    kind: "git",
    url: "https://github.com/example/home-skills",
    ref: "HEAD",
    path: `skills/${name}`,
    pin: "9f2c1e0",
  },
  promoted_from: null,
  version: 1,
  description,
  size: 3100,
  sha256: "ab".repeat(32),
  created_at: ago(4 * DAY),
  updated_at: ago(4 * DAY),
}));

const OWN_SKILLS: Skill[] = [
  [
    "report-writing",
    "Write a short daily report with one table and one key figure.",
    null,
    true,
  ],
  [
    "tariff-math",
    "Compute the cost of energy use with peak and night tariffs.",
    null,
    true,
  ],
  [
    "thermostat-quirks",
    "Known issues of the thermostat firmware and their fixes.",
    HEATING,
    false,
  ],
].map(([name, description, owner, shared], n) => ({
  id: hexId(0x5c01, n + 1),
  name: name as string,
  owner_agent_id: owner as string | null,
  shared: shared as boolean,
  source: {
    kind: n === 1 ? "git" : n === 2 ? "agent" : "operator",
    url: n === 1 ? "https://example.org/skills.git" : null,
    ref: n === 1 ? "main" : null,
    path: n === 1 ? "tariff-math" : null,
    pin: n === 1 ? "9f2c1e0" : null,
  },
  promoted_from: null,
  version: 2 + n,
  description: description as string,
  size: 2400 + n * 800,
  sha256: "ab".repeat(32),
  created_at: ago((30 - n * 5) * DAY),
  updated_at: ago((n + 1) * DAY),
}));

export const SKILLS: Skill[] = [...OWN_SKILLS, ...GITHUB_SKILLS];

export function skillDetail(id: string): SkillDetail | undefined {
  const s = SKILLS.find((x) => x.id === id);
  if (!s) return undefined;
  const text = `---\nname: ${s.name}\ndescription: ${s.description}\n---\n\n# ${s.name}\n\n1. Read the data.\n2. Compute the figures.\n3. Write the result in short sentences.\n`;
  const versions = Array.from({ length: s.version }, (_, n) => ({
    version: s.version - n,
    description: s.description,
    sha256: "ab".repeat(32),
    size: s.size - n * 100,
    author_agent_id: s.owner_agent_id,
    source_pin: null,
    note: n === 0 ? "Shorter steps." : "",
    created_at: ago((n + 1) * 3 * DAY),
    files: n === 0 ? ["SKILL.md", "examples/report.md"] : ["SKILL.md"],
  }));
  const first = versions[0];
  if (!first) return undefined;
  return {
    ...s,
    current: {
      ...first,
      skill_id: id,
      text,
      file_text: { "examples/report.md": "# Example\n\nUse: 14.2 kWh.\n" },
      extra: {},
    },
    versions,
  };
}

// ---------------------------------------------------------- settings

const LIGHT_JOB = {
  provider: "openai",
  model: "gpt-6-luna",
  reasoning_effort: "low",
} as const;

const SETTING_DEFAULTS: SettingValues = {
  daily_budget_usd: 5,
  agent_daily_budget_usd: 1,
  low_credit_threshold_usd: 5,
  price_overrides: {},
  genai_prices_auto_update: true,
  openrouter_anthropic_first_party: true,
  anthropic_max_output_tokens: 32000,
  compaction_max_output_tokens: 16000,
  decision_models: [],
  review_prompt:
    "Review the last day. Improve the rules where the agent answered the same question many times.",
  summary_instructions: "Summarise the conversation in at most 200 words.",
  default_cache_lifetime: null,
  cache_lifetime_overrides: {},
  workspace_quota_mb: 50,
  tool_result_threshold_chars: 4000,
  tool_result_retention_days: 30,
  workspace_max_entries: 10000,
  sandbox_limits: {
    cpu_seconds: 30,
    wall_seconds: 60,
    memory_mb: 512,
    processes: 16,
    run_memory_mb: 256,
    output_kb: 256,
    runs_per_turn: 10,
  },
  sandbox_min_free_disk_mb: 500,
  rule_backtest_cases: 200,
  rule_backtest_seconds: 120,
  repo_git_warning_mb: 8192,
  commit_reminder_hours: 6,
  refusal_fallback_model: {
    provider: "openrouter",
    model: "anthropic/claude-opus-5.5",
  },
  job_models: {
    chat_compaction: LIGHT_JOB,
    advisor: {
      provider: "openrouter",
      model: "anthropic/claude-opus-5.5",
      reasoning_effort: "high",
    },
    trajectory_judge: LIGHT_JOB,
    smart_search: LIGHT_JOB,
    file_understanding: { provider: "openai", model: "gpt-6-luna" },
    goal_verify: "chat",
    sub_agent: LIGHT_JOB,
  },
  allowed_models: ["*"],
  library_skills_default: [
    "agent-notes",
    "systematic-debugging",
    "writing-plans",
  ],
  code_retention: {
    audit_read_days: 14,
    audit_reads_per_agent: 100000,
    turn_days: 400,
    turns_per_agent: 20000,
    trace_days: 30,
    shadow_write_days: 30,
  },
  pipeline_retention: { turn_days: 30, turns_per_agent: 500 },
  trace_limits: {
    retention_days: 7,
    spans_per_request: 5000,
    spans_per_hour: 50000,
    spans_per_day: 200000,
    mib_per_hour: 256,
    agent_mib: 256,
    install_mib: 2048,
  },
  egress_refused_networks: [],
  database_warning_mb: 4096,
  stall_threshold_ms: 500,
  sandbox_memory_guard: { min_available_mb: 256, pressure_percent: 20 },
  pin_notify: { users: [], services: [] },
  model_labels: {},
};

/** The general settings (TASK-208.4); each other setting belongs to the
 * harnesses that name it in their descriptor. */
const GENERAL_SETTINGS = [
  "low_credit_threshold_usd",
  "price_overrides",
  "genai_prices_auto_update",
  "openrouter_anthropic_first_party",
  "anthropic_max_output_tokens",
  "compaction_max_output_tokens",
  "cache_lifetime_overrides",
  "pin_notify",
  "database_warning_mb",
  "sandbox_memory_guard",
  "stall_threshold_ms",
  "model_labels",
];

/** The scopes of the settings, as `GET api/settings` gives them. */
const SCOPES: SettingsScope[] = [
  { scope: "general", title: "General", settings: GENERAL_SETTINGS },
  ...HARNESSES.harnesses.map((h) => ({
    scope: h.kind,
    title: h.title,
    settings: h.settings.map((n) => `${h.kind}.${n}`),
  })),
];

/** `values` by stored name: each setting of each scope. */
function stored(values: Partial<SettingValues>): Record<string, unknown> {
  const plain = values as Record<string, unknown>;
  return Object.fromEntries(
    SCOPES.flatMap((scope) =>
      scope.settings.map((name) => {
        const dot = scope.scope === "general" ? -1 : name.indexOf(".");
        return [name, plain[name.slice(dot + 1)] ?? null];
      }),
    ),
  );
}

export const SETTINGS: SettingsResponse = {
  keys: {
    openai: {
      set: true,
      hint: "…3f9a",
      source: "settings",
      default_source: "options",
      saved_at: "2026-11-27T09:00:00Z",
    },
    openrouter: {
      set: true,
      hint: "…c21b",
      source: "environment",
      default_source: "environment",
    },
    anthropic: { set: false, hint: null, source: null, default_source: null },
  },
  settings: {
    ...stored({}),
    "code.daily_budget_usd": 8,
    "machine.allowed_models": ["openai/*", "anthropic/claude-haiku-*"],
    // TASK-210.40: documentation networks, no real home.
    "machine.egress_refused_networks": ["203.0.113.7/32", "2001:db8:1200::/56"],
    "code.allowed_models": [
      "openai/gpt-6-*",
      "openrouter/anthropic/claude-*",
      "anthropic/claude-opus-5.5",
    ],
    low_credit_threshold_usd: 10,
    price_overrides: {
      "openai:gpt-6-luna": { input: 1.25, output: 10, cache_read: 0.13 },
      "openrouter:vendor/model-large": {
        input: 15,
        output: 75,
        cache_read: 1.5,
        cache_write: 18.75,
        cache_write_lifetimes: { "5m": 18.75, "1h": 30 },
      },
    },
    pin_notify: { users: ["user-1"], services: ["persistent_notification"] },
    model_labels: {
      "openai:gpt-6-luna": { tier: "light", note: "Fast and cheap" },
    },
    sandbox_memory_guard: { min_available_mb: 512, pressure_percent: null },
    "pipeline.decision_models": [
      { provider: "openrouter", model: "vendor/model-mini" },
    ],
  },
  defaults: stored(SETTING_DEFAULTS),
  scopes: SCOPES,
  built_in_decision_models: [{ provider: "openai", model: "gpt-5-mini" }],
};

export const SANDBOX: SandboxStatus = {
  available: true,
  reason: null,
  checked_at: ago(3 * HOUR),
  mode: "isolated_uid",
  rootfs: "/opt/hagent/rootfs",
  limits: {
    cpu_seconds: 30,
    wall_seconds: 60,
    memory_mb: 512,
    processes: 16,
    run_memory_mb: 256,
    output_kb: 256,
    runs_per_turn: 10,
  },
  min_free_disk_mb: 500,
  memory_guard: {
    min_available_mb: 256,
    pressure_percent: 20,
    stops: 0,
    available_mb: 5222,
    pressure_now_percent: 0.4,
  },
};

const MIB = 1024 * 1024;

/** The loop figures with one past stall (TASK-180). */
export const DIAGNOSTICS: DiagnosticsStatus = {
  now: ago(0),
  loop: {
    running: true,
    started_at: ago(6 * HOUR),
    stall_seconds: 0.5,
    stall_ms: 500,
    beat_seconds: 0.25,
    window_seconds: 300,
    max_lag_seconds: 13.6,
    recent_max_lag_seconds: 0.012,
    recent_mean_lag_seconds: 0.0011,
    last_beat_seconds_ago: 0.1,
    stalled: false,
    stall_count: 1,
    stalls: [
      {
        started_at: ago(25 * MINUTE),
        seconds: 13.6,
        starved: false,
        stack: [
          '  File "hagent_app/scheduler/component.py", line 210, in _tick\n',
        ],
      },
    ],
  },
  tracemalloc: {
    enabled: false,
    frames: null,
    since: null,
    traced_bytes: null,
    traced_peak_bytes: null,
    overhead_bytes: null,
  },
  database: {
    file_bytes: 2400 * MIB,
    wal_bytes: 12 * MIB,
    used_bytes: 1800 * MIB,
    free_bytes: 600 * MIB,
    page_size: 4096,
    large: false,
    warning_mb: 4096,
  },
};

const memorySum = (processes: number, rss: number, complete = true) => ({
  processes,
  rss_bytes: rss * MIB,
  swap_bytes: 4 * MIB,
  pss_bytes: rss * MIB,
  pss_complete: complete,
});

/** The memory report: the app and two code workers (TASK-180). */
export const MEMORY_REPORT: MemoryReport = {
  now: ago(0),
  processes: [],
  totals: {
    all: memorySum(11, 640, false),
    roles: {
      app: memorySum(1, 410),
      code_worker: memorySum(8, 190, false),
      render_worker: memorySum(1, 30),
      other: memorySum(1, 10),
    },
    agents: [
      { agent_id: HEATING, ...memorySum(4, 110, false) },
      { agent_id: LIGHTING, ...memorySum(4, 80, false) },
    ],
  },
  cgroup: {
    available: true,
    version: 2,
    current_bytes: 980 * MIB,
    peak_bytes: 1300 * MIB,
    max_bytes: null,
    swap_bytes: 260 * MIB,
    swap_max_bytes: null,
    anon_bytes: 700 * MIB,
    file_bytes: 250 * MIB,
    kernel_bytes: 20 * MIB,
    shmem_bytes: 1 * MIB,
    slab_bytes: 10 * MIB,
    sock_bytes: 0,
    memory_pressure: {
      some: { avg10: 2.4, avg60: 0.8, avg300: 0.2, total_usec: 41_000_000 },
      full: { avg10: 1.1, avg60: 0.3, avg300: 0.1, total_usec: 12_000_000 },
    },
    cpu: {
      usage_usec: 9_000_000_000,
      nr_periods: 0,
      nr_throttled: 0,
      throttled_usec: 0,
    },
    stat: {},
  },
  // The trace runs, so that the capture shows the growth list.
  allocations: {
    enabled: true,
    frames: 1,
    since: ago(HOUR),
    traced_bytes: 52 * MIB,
    traced_peak_bytes: 60 * MIB,
    overhead_bytes: 9 * MIB,
    largest: [],
    growth: [
      {
        where:
          "hagent_app/code/runtime/very_long_module_name_for_wrapping.py:1234",
        size_bytes: 8 * MIB,
        size_diff_bytes: 3 * MIB,
        count_diff: 15000,
        stack: null,
      },
      {
        where: "aiohttp/client_reqrep.py:88",
        size_bytes: 2 * MIB,
        size_diff_bytes: 1 * MIB,
        count_diff: 400,
        stack: null,
      },
    ],
  },
};

export const HA_USERS: HaUsers = {
  source: "auth",
  reason: null,
  users: [
    {
      id: "user-1",
      name: "Resident A",
      username: "resident_a",
      is_admin: true,
      person: true,
    },
    {
      id: "user-2",
      name: "Resident B",
      username: "resident_b",
      is_admin: false,
      person: true,
    },
    // The account of a service: no person links it.
    {
      id: "user-3",
      name: "Example service",
      username: "example_service",
      is_admin: true,
      person: false,
    },
  ],
};

export const NOTIFY_SERVICES: NotifyServices = {
  stale: false,
  services: [
    "notify.mobile_app_phone_a",
    "notify.mobile_app_phone_b",
    "notify.persistent_notification",
  ],
};

const ENTITIES: [string, string, string][] = [
  ["climate.living_room", "Living room", "heat"],
  ["climate.bedroom", "Bedroom", "heat"],
  ["climate.study", "Study", "off"],
  ["sensor.hall_temperature", "Hall temperature", "19.4"],
  ["sensor.bedroom_temperature", "Bedroom temperature", "17.9"],
  ["sensor.meter_power", "Meter power", "0.41"],
  ["sensor.meter_energy_today", "Energy today", "6.3"],
  ["light.hall", "Hall light", "off"],
  ["light.stairs", "Stair light", "off"],
  ["lock.front_door", "Front door", "locked"],
  ["lock.back_door", "Back door", "locked"],
  ["cover.garage", "Garage door", "closed"],
  ["binary_sensor.window_landing", "Landing window", "off"],
  ["sun.sun", "Sun", "above_horizon"],
  ["sensor.boiler_pressure", "Boiler pressure", "1.4"],
  ["input_boolean.guest_mode", "Guest mode", "off"],
];

export const CATALOG: Catalog = {
  stale: false,
  entities: ENTITIES.map(([entity_id, name, state]) => ({
    entity_id,
    name,
    domain: entity_id.split(".")[0] ?? "",
    state,
    device_id: null,
    area_id: null,
    labels: [],
    disabled: false,
  })),
  devices: [],
  areas: [
    { id: "living_room", name: "Living room", floor_id: null },
    { id: "bedroom", name: "Bedroom", floor_id: null },
  ],
  floors: [],
  labels: [],
  domains: ["binary_sensor", "climate", "cover", "light", "lock", "sensor"],
  services: [
    "climate.set_temperature",
    "climate.set_hvac_mode",
    "light.turn_on",
    "light.turn_off",
    "lock.lock",
    "lock.unlock",
    "cover.open_cover",
  ],
};
