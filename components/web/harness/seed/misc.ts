import type {
  Maintenance,
  Shutdown,
  ShutdownAgent,
} from "../../src/api/maintenance";
import type {
  Catalog,
  HaUsers,
  NotifyServices,
  SettingValues,
  SettingsHistoryEntry,
  SettingsResponse,
  SettingsScope,
  Skill,
  SkillDetail,
  DiagnosticsStatus,
  MemoryReport,
} from "../../src/api/types";
import { HEATING } from "./agents";
import { MACHINE_NEW } from "./machineNew";
import type { OutputWrite } from "../../src/api/outputs";
import { DAY, HOUR, MINUTE, ago, hexId } from "./util";
import HARNESSES from "../../src/test/fixtures/harnesses.json";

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

/** The write history of an output of the machine agent. */
export function outputHistoryOf(key: string): OutputWrite[] {
  if (key === "people_home")
    return [
      outputWrite(key, 3, 40, 2),
      outputWrite(key, 2, 190, 1),
      outputWrite(key, 1, 600, 3),
    ];
  // The agent changed the unit twice (TASK-282), and the oldest writes are
  // from before the app recorded the unit.
  if (key === "sun_elevation")
    return [
      ...[14.2, 11.8, 7.5].map((value, i) =>
        outputWrite(key, 11 - i, 10 + i * 60, value, { unit: "°" }),
      ),
      outputWrite(key, 8, 170, null, { unit: "°", invocation_id: null }),
      ...[0.08, 0.05].map((value, i) =>
        outputWrite(key, 7 - i, 200 + i * 60, value, { unit: "rad" }),
      ),
      outputWrite(key, 5, 300, null, { unit: "rad", invocation_id: null }),
      outputWrite(key, 4, 330, 2.1, { unit: "°" }),
      outputWrite(key, 3, 390, 1.4, { unit: "°" }),
      outputWrite(key, 2, 700, 12.5),
      outputWrite(key, 1, 760, 16),
    ];
  if (key === "doorbell")
    return [12, 15, 900].map((minutes, i) =>
      outputWrite(key, 3 - i, minutes, "ring"),
    );
  if (key === "jobs")
    return [
      outputWrite(key, 2, 240, { items: 1, open: 1 }),
      outputWrite(key, 1, 700, { items: 3, open: 2 }),
    ];
  return [outputWrite(key, 1, 180, false)];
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

const SETTING_DEFAULTS: SettingValues = {
  daily_budget_usd: 5,
  agent_daily_budget_usd: 1,
  low_credit_threshold_usd: 5,
  spend_difference_usd: 1,
  price_overrides: {},
  genai_prices_auto_update: true,
  openrouter_anthropic_first_party: true,
  cache_lifetime_overrides: {},
  allowed_models: ["*"],
  library_skills_default: ["report-writing"],
  record_retention: {
    audit_read_days: 14,
    audit_reads_per_agent: 100000,
    chat_days: 400,
    chats_per_agent: 20000,
  },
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
  egress_standard_hosts: [
    "pypi.org:443",
    "files.pythonhosted.org:443",
    "registry.npmjs.org:443",
    "deb.debian.org:80",
    "deb.debian.org:443",
    "crates.io:443",
    "index.crates.io:443",
    "static.crates.io:443",
    "api.nuget.org:443",
    "github.com:443",
    "release-assets.githubusercontent.com:443",
  ],
  default_image: MACHINE_NEW.image,
  database_warning_mb: 4096,
  stall_threshold_ms: 500,
  true_last_reported: false,
  pin_notify: { users: [], services: [] },
  model_labels: {},
};

/** The general settings (TASK-208.4); each other setting belongs to the
 * harnesses that name it in their descriptor. */
const GENERAL_SETTINGS = [
  "low_credit_threshold_usd",
  "spend_difference_usd",
  "price_overrides",
  "genai_prices_auto_update",
  "openrouter_anthropic_first_party",
  "cache_lifetime_overrides",
  "pin_notify",
  "database_warning_mb",
  "stall_threshold_ms",
  "true_last_reported",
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
    "machine.daily_budget_usd": 8,
    "machine.allowed_models": ["openai/*", "anthropic/claude-haiku-*"],
    // TASK-210.40: documentation networks, no real home.
    "machine.egress_refused_networks": ["203.0.113.7/32", "2001:db8:1200::/56"],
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
  },
  defaults: stored(SETTING_DEFAULTS),
  scopes: SCOPES,
};

// TASK-293.6: the changes of the settings, the newest first.
const change = (
  id: number,
  hours: number,
  before: Record<string, unknown>,
  after: Record<string, unknown>,
  more: Partial<SettingsHistoryEntry> = {},
): SettingsHistoryEntry => ({
  id,
  changed_at: ago(hours * HOUR),
  actor: { kind: "person", id: null },
  action: "change",
  names: Object.keys(after),
  before: { ...SETTINGS.settings, ...before },
  after: { ...SETTINGS.settings, ...after },
  restored_from: null,
  ...more,
});

export const SETTINGS_HISTORY: SettingsHistoryEntry[] = [
  change(
    4,
    2,
    { "machine.daily_budget_usd": 3 },
    { "machine.daily_budget_usd": 8 },
  ),
  change(
    3,
    26,
    {},
    {},
    {
      action: "key_set",
      names: ["api_key.openai"],
    },
  ),
  change(
    2,
    50,
    {
      "machine.allowed_models": ["openai/*"],
      "machine.egress_refused_networks": ["203.0.113.7/32"],
      low_credit_threshold_usd: null,
    },
    {
      "machine.allowed_models": ["openai/*", "anthropic/claude-haiku-*"],
      "machine.egress_refused_networks": [
        "203.0.113.7/32",
        "2001:db8:1200::/56",
      ],
      low_credit_threshold_usd: 10,
    },
  ),
];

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

/** The memory report: the app and a child process (TASK-180). */
export const MEMORY_REPORT: MemoryReport = {
  now: ago(0),
  processes: [],
  totals: {
    all: memorySum(3, 450, false),
    roles: {
      app: memorySum(1, 410),
      child: memorySum(1, 30),
      other: memorySum(1, 10),
    },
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
          "hagent_app/machine/channel/very_long_module_name_for_wrapping.py:1234",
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

/** GET api/maintenance (TASK-288): `?fault=planned`, `stopping`, `stopping-fault`,
 * `maintenance` or `maintenance-last`. */
export function maintenanceOf(fault: string | null): Maintenance {
  const at = (seconds: number) =>
    new Date(Date.now() + seconds * 1000).toISOString();
  const base: Shutdown = {
    id: "1".repeat(32),
    state: "planned",
    origin: "ui",
    by: "Person A",
    reason: "An update of hagent",
    prepare_seconds: 300,
    expected_seconds: 300,
    created_at: at(-88),
    stops_at: at(212),
    closed_at: null,
    reached_at: null,
    ended_at: null,
    seconds: null,
  };
  const agent = (
    n: number,
    name: string,
    more: Partial<ShutdownAgent> = {},
  ): ShutdownAgent => ({
    agent_id: String(n).repeat(32),
    name,
    status: "off",
    ready_at: null,
    note: null,
    starts_again: true,
    ...more,
  });
  const note =
    "The backup automation keeps the tank between 40 and 60 %. The daily report waits.";
  const data: Maintenance = {
    state: "off",
    now: at(0),
    current: null,
    last: null,
    defaults: { prepare_seconds: 300, expected_seconds: 300 },
    limits: { prepare_seconds: 86400, expected_seconds: 604800, reason: 500 },
  };
  if (fault === "planned")
    return {
      ...data,
      state: "planned",
      current: {
        ...base,
        fault: null,
        agents: [
          agent(1, "Water agent", { status: "ready", note }),
          agent(2, "Heating agent", { status: "preparing" }),
          agent(3, "Garden agent", { starts_again: false }),
        ],
      },
    };
  if (
    fault === "stopping" ||
    fault === "stopping-fault" ||
    fault === "maintenance"
  ) {
    const state = fault === "maintenance" ? fault : "stopping";
    return {
      ...data,
      state,
      current: {
        ...base,
        state,
        fault:
          fault === "stopping-fault"
            ? "The machine harness does not run, so hagent cannot tell if a machine still runs. Look at the machine harness in Settings, repair it and restart hagent."
            : null,
        stops_at: at(-40),
        closed_at: at(-40),
        reached_at: fault === "maintenance" ? at(-30) : null,
        agents: [
          agent(1, "Water agent", { note }),
          agent(2, "Heating agent", {
            status: state === "stopping" ? "stopping" : "off",
          }),
          agent(3, "Garden agent", { starts_again: false }),
        ],
      },
    };
  }
  if (fault === "maintenance-last")
    return {
      ...data,
      last: {
        ...base,
        state: "ended",
        origin: "host",
        by: null,
        closed_at: at(-7200),
        ended_at: at(-6446),
        seconds: 754,
      },
    };
  return data;
}
