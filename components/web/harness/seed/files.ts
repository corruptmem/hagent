/**
 * `?fault=config-files` (TASK-300): the chat of a machine agent that asks for the right
 * to the config files, proposes a change and has a written change.
 */
import type {
  ConfigFilesRequest,
  FileChangeRequest,
  FileContent,
  FileLine,
  HarnessRequest,
} from "../../src/api/machineChat";
import { ago, DAY, hexId, HOUR, MINUTE } from "./util";

const digest = (n: number) => String(n).repeat(64);
const common = (n: number, minutes: number) => ({
  id: `req-${hexId(0xd300, n)}`,
  message_id: `post-${hexId(0xd301, n)}`,
  created_at: ago(minutes * MINUTE),
  expires_at: ago(-7 * DAY + HOUR),
  state: "open" as const,
  decision: null,
  undos: [],
  entities: [],
  grant: null,
  grant_problem: null,
});
const line = (
  mark: FileLine["mark"],
  text: string,
  ...warnings: FileLine["warnings"]
): FileLine => ({ mark, text, warnings });

const RIGHT: ConfigFilesRequest = {
  ...common(1, 50),
  kind: "config_files",
  title: "Config files access request: read the files and propose changes",
  reason: "You asked me to add a frost guard to the heating package.",
  config_files: true,
  grant: {
    base_version: 3,
    add: ["config_files"],
    changes: [
      "Config files: on (the agent can read the YAML files of Home Assistant, also a password that is typed in one of them. It can propose changes; a person approves each one)",
    ],
  },
};

const NEEDS = {
  reload: [],
  restart: [],
  unused: [],
  unchecked: [],
  no_undo: null,
  active: null,
  problem: null,
  writing: false,
  operation: null,
  undoing: false,
  right_off: false,
  link_problem: null,
};

const CHANGE: FileChangeRequest = {
  ...common(2, 30),
  kind: "file_change",
  title: "Config file request: change 3 config files of Home Assistant",
  reason:
    "You asked for a frost guard. This adds a switch and a sensor to the heating package, and a script that sends a message when it starts.",
  change: {
    ...NEEDS,
    files: [
      {
        path: "packages/frost_mqtt.yaml",
        action: "add",
        base: null,
        digest: digest(1),
        ha_writes: false,
      },
      {
        path: "packages/heating.yaml",
        action: "edit",
        base: digest(1),
        digest: digest(2),
        ha_writes: false,
      },
      {
        path: "scripts.yaml",
        action: "edit",
        base: digest(3),
        digest: digest(4),
        ha_writes: true,
      },
    ],
    digest: digest(5),
    reload: ["input_boolean.reload", "script.reload", "template.reload"],
    restart: ["mqtt"],
  },
};

const CONTENT: FileContent = {
  digest: digest(5),
  files: [
    {
      path: "packages/frost_mqtt.yaml",
      name: "packages/frost_mqtt.yaml",
      diff: [
        line("+", "mqtt:"),
        line("+", "  sensor:"),
        line("+", "    - name: Frost guard"),
        line("+", "      state_topic: heating/frost"),
        line("+", "      password: not-a-real-password", "secret"),
      ],
    },
    {
      path: "packages/heating.yaml",
      name: "packages/heating.yaml",
      diff: [
        line("@", "3 equal lines"),
        line(" ", "input_boolean:"),
        line(" ", "  heating_away:"),
        line("-", "    name: Away"),
        line("+", "    name: Heating away"),
        line("+", "  frost_guard:"),
        line("+", "    name: Frost guard"),
        line("+", "    icon: mdi:snowflake-alert"),
        line(" ", "template:"),
        line(
          "+",
          "  - binary_sensor: [{name: Frost, state: \"{{ states('sensor.outside_temperature') | float(10) < 3 }}\"}]",
        ),
        line("@", "41 equal lines"),
      ],
    },
    {
      path: "scripts.yaml",
      name: "scripts.yaml",
      diff: [
        line("@", "88 equal lines"),
        line("+", "frost_warning:"),
        line("+", "  sequence:"),
        line("+", "    - action: rest_command.send_message", "runs"),
        line("+", "      data:"),
        line("+", "        token: !secret message_token", "uses_secret"),
      ],
    },
  ],
};

const DECISION = {
  by: "operator" as const,
  at: ago(9 * MINUTE),
  note: null,
  version: null,
  granted: null,
  not_granted: null,
};

const DONE: FileChangeRequest = {
  ...common(3, 10),
  state: "approved",
  decision: DECISION,
  kind: "file_change",
  title: "Config file request: change 1 config file of Home Assistant",
  reason: "You asked me to rename the switch for the holiday.",
  change: {
    ...NEEDS,
    files: [
      {
        path: "packages/heating.yaml",
        action: "edit",
        base: digest(2),
        digest: digest(6),
        ha_writes: false,
      },
    ],
    digest: digest(7),
    reload: ["input_boolean.reload"],
    restart: ["mqtt"],
    active: false,
  },
};

const FAILED: FileChangeRequest = {
  ...common(4, 6),
  kind: "file_change",
  title: "Config file request: change 1 config file of Home Assistant",
  reason: "This makes the frost guard start at 4 °C.",
  change: {
    ...NEEDS,
    files: [
      {
        path: "packages/heating.yaml",
        action: "edit",
        base: digest(6),
        digest: digest(8),
        ha_writes: false,
      },
    ],
    digest: digest(9),
    reload: ["template.reload"],
    unchecked: ["frost_guard"],
    no_undo:
      "an undo would bring this problem back: Invalid config for 'template' at packages/heating.yaml, line 14",
    problem: {
      code: "conflict",
      message:
        "packages/heating.yaml has another content now, so hagent wrote nothing. The agent must read the file again and send a new change",
      at: ago(5 * MINUTE),
      undo: false,
    },
    link_problem:
      'the option for config files is off in Home Assistant. A person turns it on in Home Assistant: Settings > Devices & services > hagent > Configure, "Allow hagent to read and change config files"',
  },
};

const small = (n: number): FileContent => ({
  digest: digest(n),
  files: [
    {
      path: "packages/heating.yaml",
      name: "packages/heating.yaml",
      diff: [
        line("@", "12 equal lines"),
        line("-", "        | float(10) < 3"),
        line("+", "        | float(10) < 4"),
        line("@", "38 equal lines"),
      ],
    },
  ],
});

const CONTENTS: Record<string, FileContent> = {
  [CHANGE.id]: CONTENT,
  [DONE.id]: small(7),
  [FAILED.id]: small(9),
};

export const fileRequests: HarnessRequest[] = [RIGHT, CHANGE, DONE, FAILED];

export const fileContent = (id: string) => CONTENTS[id];
