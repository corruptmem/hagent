import defaults from "../../src/test/fixtures/defaults.json";
import type {
  Agent,
  AgentDefinition,
  AgentSummary,
  UnsupportedAgent,
  VersionSummary,
} from "../../src/api/types";
import { DAY, HOUR, MINUTE, ago, hexId } from "./util";

const FAULT = new URLSearchParams(location.search).get("fault");

// `?fault=links-many`: a long name beside the links of the agent (TASK-307).
const HOUSE_WATCH =
  FAULT === "links-many"
    ? "House watch for the doors, the boiler and the garden"
    : "House watch";

// The fixture holds the default definition of a machine agent, with none
// of the fields of the other kinds (TASK-255.3).
export const DEFAULTS = defaults.definition as unknown as AgentDefinition;
export const HEATING = hexId(0xa001, 1);
export const LIGHTING = hexId(0xa001, 2);
export const ENERGY = hexId(0xa001, 3);
export const ASSIST = hexId(0xa001, 4);
export const GARDEN = hexId(0xa001, 5);
export const NIGHT = hexId(0xa001, 6);
export const MACHINE = hexId(0xa001, 7);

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

function definition(change: Partial<AgentDefinition>): AgentDefinition {
  return {
    ...DEFAULTS,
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
    },
    definition: definition({
      name: "Heating",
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
    },
    definition: definition({
      name: "Lighting",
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
    },
    definition: definition({
      name: "Energy report",
      instructions:
        "Each morning, write a short report of the energy use of the last day. Answer questions about the meter data.",
      tools: {
        ...DEFAULTS.tools,
        self: true,
        ha: {
          read: ALL,
          control: NONE,
          services: { any: true, allow: [] },
          admin: false,
        },
      },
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
    },
    definition: definition({
      name: "Garden watering",
      instructions:
        "Water the beds at dawn when the soil sensor reads below 30 % and no rain is due.",
    }),
  },
  {
    summary: {
      id: NIGHT,
      name: "Night check",
      enabled: true,
      version: 2,
      created_at: ago(9 * DAY),
      updated_at: ago(9 * DAY),
    },
    definition: definition({
      name: "Night check",
      instructions: "Check that the doors and windows are closed.",
    }),
  },
  // The last one: the rows of `api/usage/today` follow this order.
  {
    summary: {
      id: MACHINE,
      name: HOUSE_WATCH,
      enabled: true,
      version: 3,
      created_at: ago(6 * DAY),
      updated_at: ago(5 * HOUR),
    },
    definition: definition({
      name: HOUSE_WATCH,
      machine: {
        notify_critical: true,
        egress: ["api.example.org:443"],
        egress_standard: true,
        limits: { memory_mib: 2048, disk_gib: 8 },
      },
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
}));

/** Two agents that the app cannot run (TASK-292.23). */
export const UNSUPPORTED: UnsupportedAgent[] = [
  {
    id: hexId(0xb0ff, 1),
    name: "Old heating",
    kind: "pipeline",
    version: 4,
    reason: "kind",
    problem: "this release has no harness for the kind 'pipeline'",
    restore_version: null,
  },
  {
    id: hexId(0xb0ff, 2),
    name: "Garden",
    kind: "machine",
    version: 7,
    reason: "definition",
    problem: "budget.daily_usd: Input should be greater than or equal to 0",
    restore_version: 6,
  },
];

export const AGENTS: Record<string, Agent> = Object.fromEntries(
  seeds.map((s) => [s.summary.id, { ...s.summary, definition: s.definition }]),
);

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
      // TASK-293.6: the person, and the note of an approved request.
      user_name: v % 3 === 0 ? "Alex Example" : null,
      note:
        v === agent.version - 1
          ? "Harness request r-12, approved. Granted: lock.*."
          : null,
    });
  }
  return out;
}
