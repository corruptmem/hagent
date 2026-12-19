import defaults from "../../src/test/fixtures/defaults.json";
import type {
  Agent,
  AgentDefinition,
  AgentSummary,
  Prompts,
  VersionSummary,
} from "../../src/api/types";
import { DAY, HOUR, MINUTE, ago, hexId } from "./util";

const FAULT = new URLSearchParams(location.search).get("fault");

// The fixture holds the default definition of a machine agent, with none
// of the fields of the other kinds (TASK-255.3).
export const DEFAULTS = defaults.definition as unknown as AgentDefinition;
export const PROMPTS = defaults.prompts as Prompts;

export const HEATING = hexId(0xa001, 1);
export const LIGHTING = hexId(0xa001, 2);
export const ENERGY = hexId(0xa001, 3);
export const ASSIST = hexId(0xa001, 4);
export const GARDEN = hexId(0xa001, 5);
export const NIGHT = hexId(0xa001, 6);
export const MACHINE = hexId(0xa001, 7);

export const STORE_HOUSE = hexId(0xb001, 1);
export const STORE_ENERGY = hexId(0xb001, 2);
export const STORE_EMPTY = hexId(0xb001, 3);
export const STORE_ASSIST = hexId(0xb001, 4);

const MODEL = {
  provider: "openrouter" as const,
  model: "vendor/model-large",
  reasoning_effort: "medium" as const,
};
const MINI = {
  provider: "openrouter" as const,
  model: "vendor/model-mini",
  reasoning_effort: null,
};

const ALL = {
  all: true,
  entities: [],
  devices: [],
  areas: [],
  floors: [],
  labels: [],
  domains: [],
};
const NONE = { ...ALL, all: false };

// The seed agents of the removed pipeline harness are code agents now
// (TASK-255.3).
function definition(change: Partial<AgentDefinition>): AgentDefinition {
  return {
    ...DEFAULTS,
    kind: "code",
    models: { ...DEFAULTS.models, chat: MODEL },
    tools: {
      ...DEFAULTS.tools,
      ha: {
        read: ALL,
        control: NONE,
        services: { any: true, allow: [] },
        admin: false,
      },
    },
    ...change,
  };
}

interface AgentSeed {
  summary: AgentSummary;
  definition: AgentDefinition;
}

const seeds: AgentSeed[] = [
  {
    summary: {
      id: HEATING,
      name: "Heating",
      enabled: true,
      version: 14,
      created_at: ago(40 * DAY),
      updated_at: ago(3 * HOUR),
      private_store: null,
    },
    definition: definition({
      name: "Heating",
      kind: "code",
      instructions:
        "Keep each room at its target temperature. Lower the targets when nobody is at home.",
      operator_instructions:
        "# Operator notes\n\nKeep the bedroom below 19 °C at night. Never turn off the boiler.\n",
      tools: {
        ...DEFAULTS.tools,
        ha: {
          read: NONE,
          control: { ...NONE, domains: ["climate", "sensor"] },
          services: {
            any: false,
            allow: ["climate.set_temperature", "climate.set_hvac_mode"],
          },
          admin: false,
        },
      },
    }),
  },
  {
    summary: {
      id: LIGHTING,
      name: "Lighting",
      enabled: true,
      version: 6,
      created_at: ago(21 * DAY),
      updated_at: ago(2 * DAY),
      private_store: null,
    },
    definition: definition({
      name: "Lighting",
      kind: "code",
      mode: "shadow",
      instructions:
        "Turn the hall and stair lights on at dusk and off at the set bed time.",
      operator_instructions: null,
    }),
  },
  {
    summary: {
      id: ENERGY,
      name: "Energy report",
      enabled: true,
      version: 9,
      created_at: ago(30 * DAY),
      updated_at: ago(26 * HOUR),
      private_store: { id: STORE_ENERGY, name: "energy_report_private" },
    },
    definition: definition({
      name: "Energy report",
      instructions:
        "Each morning, write a short report of the energy use of the last day. Answer questions about the meter data.",
      tools: {
        ...DEFAULTS.tools,
        self: true,
        workspace: true,
        sandbox: true,
        ha: {
          read: ALL,
          control: NONE,
          services: { any: true, allow: [] },
          admin: false,
        },
      },
      knowledge: [
        { store_id: STORE_ENERGY, access: "read_write", inject_main: true },
        { store_id: STORE_HOUSE, access: "read", inject_main: false },
      ],
    }),
  },
  {
    summary: {
      id: ASSIST,
      name: "Assistant",
      enabled: true,
      version: 22,
      created_at: ago(55 * DAY),
      updated_at: ago(45 * MINUTE),
      private_store: { id: STORE_ASSIST, name: "assistant_private" },
    },
    definition: definition({
      name: "Assistant",
      instructions:
        "Answer voice requests. Ask before you unlock a door or open the garage.",
      assist: { enabled: true },
      tools: {
        ...DEFAULTS.tools,
        ha: {
          read: NONE,
          control: ALL,
          services: { any: true, allow: [] },
          admin: false,
        },
      },
      knowledge: [
        { store_id: STORE_ASSIST, access: "read_write", inject_main: true },
        { store_id: STORE_HOUSE, access: "read", inject_main: true },
      ],
    }),
  },
  {
    summary: {
      id: GARDEN,
      name: "Garden watering",
      enabled: false,
      version: 3,
      created_at: ago(70 * DAY),
      updated_at: ago(12 * DAY),
      private_store: null,
    },
    definition: definition({
      name: "Garden watering",
      models: { ...DEFAULTS.models, chat: MINI },
      instructions:
        "Water the beds at dawn when the soil sensor reads below 30 % and no rain is due.",
    }),
  },
  {
    summary: {
      id: NIGHT,
      name: "Night check (sub-agent)",
      enabled: true,
      version: 2,
      created_at: ago(9 * DAY),
      updated_at: ago(9 * DAY),
      private_store: null,
      parent_agent_id: ASSIST,
    },
    definition: definition({
      name: "Night check (sub-agent)",
      models: { ...DEFAULTS.models, chat: MINI },
      instructions: "Check that the doors and windows are closed.",
    }),
  },
  // The last one: the rows of `api/usage/today` follow this order.
  {
    summary: {
      id: MACHINE,
      name: "House watch",
      enabled: true,
      version: 3,
      created_at: ago(6 * DAY),
      updated_at: ago(5 * HOUR),
      private_store: null,
    },
    definition: definition({
      name: "House watch",
      kind: "machine",
      machine: {
        notify_critical: true,
        egress: ["api.example.org:443", "github.com:443", "pypi.org:443"],
      },
      models: { ...DEFAULTS.models, chat: MINI },
      operator_instructions:
        "Watch the doors, the boiler pressure and the humidity. Tell me when something needs me. Never unlock a door.\n",
      // `?fault=no-skills`: a machine agent with no skills (TASK-210.29).
      skills:
        FAULT === "no-skills"
          ? []
          : [
              { name: "report-writing", version: null },
              { name: "tariff-math", version: 3 },
              { name: "appliance-scheduling", version: null },
              { name: "door-checks", version: null, enabled: false },
              { name: "old-notes", version: null },
            ],
      // The /permissions panel (TASK-210.28): Control of the hall light,
      // Read of the rest, three hosts and two peer agents.
      tools: {
        ...DEFAULTS.tools,
        ha: {
          read: NONE,
          control: {
            ...NONE,
            entities: ["light.hall", "input_boolean.guest_mode"],
          },
          services: { any: true, allow: [] },
          admin: false,
        },
      },
      inputs: {
        entities: ["sun.sun", "lock.front_door", "sensor.boiler_pressure"],
        devices: [],
      },
      peers: {
        ...DEFAULTS.peers,
        send_to: [HEATING],
        accept_from: [LIGHTING],
      },
    }),
  },
];

export const AGENT_SUMMARIES: AgentSummary[] = seeds.map((s) => ({
  ...s.summary,
  kind: s.definition.kind,
  mode: s.definition.mode,
}));

export const AGENTS: Record<string, Agent> = Object.fromEntries(
  seeds.map((s) => [
    s.summary.id,
    { ...s.summary, definition: s.definition, prompts: PROMPTS },
  ]),
);

export function isCode(id: string): boolean {
  return AGENTS[id]?.definition.kind === "code";
}

export function agentName(id: string): string {
  return AGENTS[id]?.name ?? id.slice(0, 8);
}

export function versionsOf(id: string): VersionSummary[] {
  const agent = AGENTS[id];
  if (!agent) return [];
  const out: VersionSummary[] = [];
  for (let v = agent.version; v >= 1; v -= 1) {
    out.push({
      version: v,
      change: v === 1 ? "create" : v % 5 === 0 ? "restore" : "edit",
      source_agent_id: null,
      source_version: v % 5 === 0 ? v - 2 : null,
      created_at: ago((agent.version - v) * 2 * DAY + 3 * HOUR),
    });
  }
  return out;
}
