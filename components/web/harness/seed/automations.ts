/**
 * `?fault=automations` (TASK-290): the chat of a machine agent that asks for
 * rights on the automations, proposes a change and a new automation, and made
 * a change with no question.
 */
import type {
  AutomationChangeRequest,
  AutomationContent,
  AutomationsRequest,
  HarnessRequest,
} from "../../src/api/machineChat";
import { ago, DAY, hexId, HOUR, MINUTE } from "./util";

const digest = (n: number) => String(n).repeat(64);
const common = (n: number, minutes: number) => ({
  id: `req-${hexId(0xd290, n)}`,
  message_id: `post-${hexId(0xd291, n)}`,
  created_at: ago(minutes * MINUTE),
  expires_at: ago(-7 * DAY + HOUR),
  state: "open" as const,
  decision: null,
  undos: [],
  grant: null,
  grant_problem: null,
});

const NIGHT = {
  entity_id: "automation.hall_night_light",
  name: "Hall night light",
  known: true,
};

const RIGHTS: AutomationsRequest = {
  ...common(1, 50),
  kind: "automations",
  title: "Automations access request: view, run 1 automation, propose",
  reason: "You asked me to make the night light in the hall less bright.",
  automations: { view: true, run: [NIGHT.entity_id], propose: true },
  entities: [NIGHT],
  grant: {
    base_version: 3,
    add: ["view", `run:${NIGHT.entity_id}`, "propose"],
    changes: [
      "View: each automation with its content, which can hold private data, and its last runs",
      `Run: start and switch on or off ${NIGHT.entity_id}. Home Assistant runs an automation with full rights, so this can have an effect outside the scope of the agent`,
      "Propose: the agent can send a new or changed automation. A person approves each one",
    ],
  },
};

const CHANGE: AutomationChangeRequest = {
  ...common(2, 30),
  kind: "automation_change",
  title: `Automation request: change ${NIGHT.entity_id}`,
  reason:
    "The hall light went to full brightness at night. This change uses 20 % and switches it off after 5 minutes.",
  entities: [NIGHT],
  change: {
    action: "edit",
    automation_id: "1700000000001",
    entity_id: NIGHT.entity_id,
    name: NIGHT.name,
    target: NIGHT.entity_id,
    right_off: false,
    base: digest(1),
    digest: digest(2),
    direct: false,
    writing: false,
    operation: null,
    undoing: false,
  },
};

const DIRECT: AutomationChangeRequest = {
  ...common(3, 10),
  kind: "automation_change",
  state: "approved",
  title: "Automation added: Water the plants",
  reason: "The soil sensor reads 12 %.",
  entities: [
    {
      entity_id: "automation.water_the_plants",
      name: "Water the plants",
      known: true,
    },
  ],
  change: {
    action: "add",
    automation_id: "1700000000002",
    entity_id: "automation.water_the_plants",
    name: "Water the plants",
    target: "automation.water_the_plants",
    right_off: false,
    base: null,
    digest: digest(3),
    direct: true,
    writing: false,
    operation: null,
    undoing: false,
  },
  decision: {
    by: "app",
    at: ago(10 * MINUTE),
    note: null,
    version: null,
    granted: null,
    not_granted: null,
  },
};

/** HA gave no answer, and the agent lost its right meanwhile. */
const WAITING: AutomationChangeRequest = {
  ...CHANGE,
  ...common(4, 5),
  change: {
    ...CHANGE.change,
    right_off: true,
    writing: true,
    operation: "op-1",
  },
};

const NO_NAMES = { devices: [], areas: [], floors: [], labels: [] };
const added = (text: string) =>
  text.split("\n").map((line) => ({ mark: "+" as const, text: line }));

const CONTENTS: Record<string, AutomationContent> = {
  [CHANGE.id]: {
    digest: digest(2),
    name: NIGHT.name,
    diff: [
      { mark: "@", text: "6 equal lines" },
      { mark: " ", text: "actions:" },
      { mark: " ", text: "- action: light.turn_on" },
      { mark: " ", text: "  target:" },
      { mark: " ", text: "    entity_id: light.hall" },
      { mark: "-", text: "  data:" },
      { mark: "-", text: "    brightness_pct: 100" },
      { mark: "+", text: "  data:" },
      { mark: "+", text: "    brightness_pct: 20" },
      { mark: "+", text: "- delay:" },
      { mark: "+", text: "    minutes: 5" },
      { mark: "+", text: "- action: light.turn_off" },
      { mark: "+", text: "  target:" },
      { mark: "+", text: "    entity_id: light.hall" },
      { mark: " ", text: "mode: restart" },
    ],
    names: {
      ...NO_NAMES,
      entities: ["binary_sensor.hall_motion", "light.hall"],
      services: ["light.turn_off", "light.turn_on"],
      blueprint: null,
      templates: false,
    },
  },
  [WAITING.id]: {
    digest: digest(2),
    name: NIGHT.name,
    diff: added("use_blueprint:\n  path: homeassistant/motion_light.yaml"),
    names: {
      ...NO_NAMES,
      entities: ["binary_sensor.hall_motion"],
      services: ["light.turn_off", "light.turn_on"],
      blueprint: "homeassistant/motion_light.yaml",
      templates: false,
    },
  },
  [DIRECT.id]: {
    digest: digest(3),
    name: "Water the plants",
    diff: added(
      "alias: Water the plants\ntriggers:\n- trigger: time\n  at: 07:00:00\nactions:\n- action: switch.turn_on\n  target:\n    entity_id: switch.pump",
    ),
    names: {
      ...NO_NAMES,
      entities: ["switch.pump"],
      services: ["switch.turn_on"],
      blueprint: null,
      templates: false,
    },
  },
};

export const automationRequests: HarnessRequest[] = [
  RIGHTS,
  CHANGE,
  WAITING,
  DIRECT,
];
export const automationContent = (id: string) => CONTENTS[id];
