/**
 * All help text of the management UI (task-28).
 *
 * Each label, help text, example, screen introduction and column
 * explanation comes from this module, so that a person can review and
 * change the text in one place. The text follows docs/design.md and
 * docs/api.md, in ASD-STE100 style: short sentences, active voice, one
 * idea in each sentence.
 *
 * Rules:
 * - A field help text says what the setting does, and what happens when it
 *   is on or off. The form adds "Default: <value>." from the defaults, so
 *   the text does not repeat the default. The store fields have no
 *   defaults context, so their text states the default.
 * - A field that takes JSON, a cron expression, an entity list or a scope
 *   has an `example`.
 * - Never write personal names, real entity IDs or details of a home. Use
 *   placeholders such as `light.<room>`.
 *
 * Each definition field and each setting needs an entry here.
 */

/** The label of the daily budget field of an agent definition (TASK-278). */
export const AGENT_BUDGET_LABEL = "Daily budget";

/** The labels of the limit fields of a new machine agent (TASK-278). The
 * form and its alert use this object. */
export const NEW_MACHINE_FIELD_LABELS = {
  "budget.daily_usd": "Budget (USD per day)",
  "machine.limits.memory_mib": "Memory (MiB)",
  "machine.limits.cpus": "CPUs",
  "machine.limits.disk_gib": "Disk (GiB)",
  "machine.limits.processes": "Processes",
} as const;

/** The text of one form field. */
export interface FieldText {
  /** The visible label. An empty label hides it (the control has its own). */
  label: string;
  /** The field name in the reset button and the dialogs. */
  name?: string;
  /** What the setting does, and the effect of each value. */
  help: string;
  /** A valid value, shown as code after the help text. */
  example?: string;
}

/** The text of one choice in a select. */
export type OptionText = Record<string, string>;

// ------------------------------------------------------------- definition

/**
 * The fields of the agent definition view, keyed by the definition path
 * (design section 7.1, docs/api.md "Agent definition"). The paths are the
 * API field names. They never change for a label.
 */
export const DEFINITION_FIELDS: Record<string, FieldText> = {
  name: {
    label: "Name",
    help: "The name of the agent in hagent and on its HA device. It must be unique among the agents. Use 1 to 64 characters.",
  },
  kind: {
    label: "Kind",
    help: "machine: a machine agent runs its own harness in its own Linux machine. You select the kind when you make the agent. Later it cannot change.",
  },
  operator_instructions: {
    label: "Operator instructions",
    help: "The brief of the agent: what it is for and the rules that it must follow. The agent reads the brief from the app and cannot change it. Empty: no brief.",
  },
  instructions: {
    label: "Instructions",
    help: "The fallback instructions: what the agent is for and how it must work, in plain text. The agent reads this text in each agent turn. The agent cannot change it. A change starts a new history epoch and queues one review turn. A history epoch is one part of the agent history. When an epoch starts, the summary model writes a summary of the old history, and that call costs money.",
  },
  "guardrails.max_ha_changes": {
    label: "Maximum HA changes per minute",
    help: "Limit HA service changes and admin changes across all calls of this agent in 60 seconds. Reads do not count. Set the limit in Outputs. Empty turns it off. Zero blocks each change. Choose a value well above normal use.",
  },
  "guardrails.max_outputs": {
    label: "Maximum managed outputs and inputs",
    help: "The most managed outputs and inputs, counted together, that the agent defines itself. A managed output is an HA entity that shows a value of the agent, for example a sensor or an image. A managed input is an HA entity that a person changes, for example a button or a thermostat. hagent refuses a new one past the limit. 0 refuses every new one. 0 to 500.",
  },
  "guardrails.max_output_changes": {
    label: "Maximum output and input value changes per minute",
    help: "The most managed output values that the agent changes in 60 seconds, from all its write paths together. hagent refuses a write past the limit, and the write stores nothing. A write of an unchanged value does not count. The changes of inputs in HA, and the input values that the agent sets, have the same limit with counts of their own. The limit only stops a runaway agent: set it far above the normal rate. 0 refuses every change. 0 to 2000.",
  },
  "guardrails.output_keys": {
    label: "Allowed output keys (JSON)",
    help: "The keys that a new managed output or input may have, as a JSON list of patterns. * matches any characters and ? one character. An empty list (the default) permits each key. hagent refuses a new one whose key matches no pattern.",
    example: '["flow_*", "heating_on"]',
  },
  "guardrails.output_platforms": {
    label: "Allowed output platforms (JSON)",
    help: 'The platforms that a new managed output or input may have, as a JSON list: "sensor", "binary_sensor", "event", "image" and "device_tracker" for outputs, "button", "select", "number", "text", "switch", "date", "time", "datetime", "climate" and "light" for inputs, "fan" and "todo" for both. An empty list (the default) permits each platform. hagent refuses a new output on another platform, and refuses such an input.',
    example: '["sensor"]',
  },
  "inputs.entities": {
    label: "Input entities",
    help: "Entities whose current states go into every invocation of the agent. Rule templates can read them too, also when the agent has no HA access. Type a name or an entity ID, then select it. A change starts a new history epoch.",
    example: "sensor.<room>_temperature, binary_sensor.<room>_window",
  },
  "inputs.devices": {
    label: "Input devices",
    help: "Devices whose entities go into every invocation of the agent, as input entities do. Type a device name, then select it. A change starts a new history epoch.",
    example: "<device name>",
  },
  "result.type": {
    label: "Result type",
    help: "What the agent returns to the caller. none: no result. text: plain text. structured: a JSON object that matches the result schema. A change starts a new history epoch.",
  },
  "result.schema": {
    label: "Result schema (JSON)",
    help: 'Only for the structured type. A JSON schema with "type": "object". The app checks each result against it. If a result does not match, the app asks the model once to correct it. Then it reports an error.',
    example:
      '{"type": "object", "properties": {"temperature": {"type": "number"}}, "required": ["temperature"]}',
  },
  "tools.self": {
    label: "Let the agent manage its own rules and schedules",
    help: "On: the agent can write, test, turn on and turn off its rules, and create, change and delete its triggers. Off: the agent has none of these tools, but its active rules and triggers continue to run. A change starts a new history epoch.",
  },
  "tools.peer": {
    label: "Let the agent message peer agents",
    help: "On: the agent can list its peer agents and send them short text messages. A message starts a new invocation of the peer, with the source 'peer'. The agent does not wait for an answer: the peer answers, if it wants to, with a message of its own. Each peer pays for its own work. Off: the agent cannot send messages. It still receives the messages that it accepts. A change starts a new history epoch.",
  },
  "tools.radio": {
    label: "Let the agent read the radio store",
    help: "On: the agent can read the radio store: the Bluetooth scanners of HA, the devices that they hear and the signal history of each device and scanner. Its triggers can also start on radio events, for example a new device or a device that the scanners no longer hear. Off: the agent has none of these tools, and its radio triggers do not start. The setting has no narrower form.",
  },
  "tools.notes": {
    label: "Let the agent change notes",
    help: "On: the agent can write, change and delete the note of each entity and each device in Home Assistant. The app keeps the old text of each change, and you can put it back in the Outputs panel. Off: the agent can only read the notes. Each agent can always read them. The setting has no narrower form. Home Assistant needs the custom integration Entity Notes.",
  },
  "tools.config_files": {
    label: "Let the agent read config files and propose changes",
    help: "On: the agent can read the YAML files in the config folder of Home Assistant, also a password that is typed in one of them. It can propose a change. A person sees the difference and approves each change; no setting goes past that. Off: the agent has no access. secrets.yaml, .storage, custom_components, the databases, the logs and the backups are always closed. Home Assistant also has its own option for this, which is off by default.",
  },
  "peers.send_to": {
    label: "Peers that it may message",
    help: "The agents that this agent may send messages to. A message arrives only when the peer also accepts messages from this agent. Turn on the peer tool group too.",
  },
  "peers.accept_from": {
    label: "Peers that it accepts messages from",
    help: "The agents whose messages this agent accepts. Each message starts an invocation of this agent with the source 'peer', and this agent pays for it from its own budget. The app refuses a message from any other agent, and the refused message costs nothing.",
  },
  "peers.max_depth": {
    label: "Message chain depth",
    help: "The most messages in one chain. A message from an invocation of another source has depth 1. An answer to a message has the depth of that message plus 1. The app uses the lower limit of the sender and the receiver, so two agents that answer every message stop. 1 to 10.",
  },
  "peers.max_per_hour": {
    label: "Messages per hour from one peer",
    help: "The most messages from one sender to one receiver in one hour. The app uses the lower limit of the sender and the receiver. It refuses a message past the limit, and the refused message costs nothing. 1 to 120.",
  },
  "machine.egress": {
    label: "Egress hosts",
    help: "The hosts that the programs of the machine can reach, as host:port or *.domain:port. Empty: no host.",
  },
  "machine.limits.memory_mib": {
    label: NEW_MACHINE_FIELD_LABELS["machine.limits.memory_mib"],
    help: "The memory of the machine. Empty: the value of the machine settings. A value above the settings fails. 128 to 1,048,576.",
  },
  "machine.limits.cpus": {
    label: NEW_MACHINE_FIELD_LABELS["machine.limits.cpus"],
    help: "The CPU time of the machine, in CPUs: 0.5 is half of one CPU. Empty: the value of the machine settings. A value above the settings fails. 0.1 to 256.",
  },
  "machine.limits.disk_gib": {
    label: NEW_MACHINE_FIELD_LABELS["machine.limits.disk_gib"],
    help: "The root disk of the machine, without the image. Empty: the value of the machine settings. A value above the settings fails. 1 to 65,536.",
  },
  "machine.limits.processes": {
    label: NEW_MACHINE_FIELD_LABELS["machine.limits.processes"],
    help: "The most processes and threads of the machine together. Empty: the value of the machine settings. A value above the settings fails. 100 to 1,000,000.",
  },
  "machine.notify_critical": {
    label: "Allow critical notices",
    help: "On: a message of the machine agent with the notice level 'critical' goes to the phones as a critical notice, which sounds also in Do Not Disturb. Off: such a message goes out as a normal notice. Critical notices count against the same limit as the other notices.",
  },
  skills: {
    label: "Skills in every turn",
    help: "The skills that the app adds to each turn of the agent, after the instructions. Give the name of a skill that the agent can see, and a version to keep one version. Without a version, the agent gets the current version. A skill from the internet or from an agent is guidance only: it cannot change the instructions, tools or scopes. A name that the agent cannot see shows as not available. A skill that is off stays in the list, but the agent does not get it. At most 20. A new version of a skill starts a new history epoch.",
  },
  "tools.ha.read.all": {
    label: "Read: all of Home Assistant",
    help: "On: the agent can read the states, history and statistics, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) for every entity. Off: only for the targets below. The app checks each tool call against the scope before it acts. A change starts a new history epoch.",
  },
  "tools.ha.read.entities": {
    label: "Read: entities",
    help: "The agent can read the states, history and statistics, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) for these entities. A change starts a new history epoch.",
    example: "light.<room>, sensor.<room>_temperature",
  },
  "tools.ha.read.devices": {
    label: "Read: devices",
    help: "The agent can read the states, history and statistics, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) for these devices: each entity of each device. Type a device name, then select it. A change starts a new history epoch.",
    example: "<device name>",
  },
  "tools.ha.read.areas": {
    label: "Read: areas",
    help: "The agent can read the states, history and statistics, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) for these areas: each entity in each area. When you move an entity to another area, the scope changes too, and HA gets a notification if the scope grows. A change starts a new history epoch.",
    example: "kitchen, living_room",
  },
  "tools.ha.read.floors": {
    label: "Read: floors",
    help: "The agent can read the states, history and statistics, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) for these floors: each entity on each floor. A change starts a new history epoch.",
    example: "ground_floor",
  },
  "tools.ha.read.labels": {
    label: "Read: labels",
    help: "The agent can read the states, history and statistics, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) for these HA labels: each entity with the label. A change starts a new history epoch.",
    example: "<label>, climate_control",
  },
  "tools.ha.read.domains": {
    label: "Read: domains",
    help: "The agent can read the states, history and statistics, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) for these domains: each entity of the domain. A change starts a new history epoch.",
    example: "light, sensor",
  },
  "tools.ha.read.except": {
    label: "Read exceptions",
    help: "These entities, devices, labels and domains block both Read and Control. The rules also apply to inputs and approved requests.",
  },
  "tools.ha.control.except": {
    label: "Control exceptions",
    help: "These entities, devices, labels and domains block Control. An independent Read target or input can still give Read.",
  },
  "tools.ha.control.all": {
    label: "Control: all of Home Assistant",
    help: "On: the agent can call services on them. Control also gives read for every entity. Off: only for the targets below. The app checks each tool call against the scope before it acts. A change starts a new history epoch.",
  },
  "tools.ha.control.entities": {
    label: "Control: entities",
    help: "The agent can call services on them. Control also gives read for these entities. A change starts a new history epoch.",
    example: "light.<room>, sensor.<room>_temperature",
  },
  "tools.ha.control.devices": {
    label: "Control: devices",
    help: "The agent can call services on them. Control also gives read for these devices: each entity of each device. Type a device name, then select it. A change starts a new history epoch.",
    example: "<device name>",
  },
  "tools.ha.control.areas": {
    label: "Control: areas",
    help: "The agent can call services on them. Control also gives read for these areas: each entity in each area. When you move an entity to another area, the scope changes too, and HA gets a notification if the scope grows. A change starts a new history epoch.",
    example: "kitchen, living_room",
  },
  "tools.ha.control.floors": {
    label: "Control: floors",
    help: "The agent can call services on them. Control also gives read for these floors: each entity on each floor. A change starts a new history epoch.",
    example: "ground_floor",
  },
  "tools.ha.control.labels": {
    label: "Control: labels",
    help: "The agent can call services on them. Control also gives read for these HA labels: each entity with the label. A change starts a new history epoch.",
    example: "<label>, climate_control",
  },
  "tools.ha.control.domains": {
    label: "Control: domains",
    help: "The agent can call services on them. Control also gives read for these domains: each entity of the domain. A change starts a new history epoch.",
    example: "light, sensor",
  },
  "tools.ha.services.any": {
    label: "Any direct service",
    help: "On: the agent can call each service on its control targets, except the indirect services. Indirect services can run other actions, for example script and automation services: name each one exactly in the allowed services. Off: only the allowed services. A change starts a new history epoch.",
  },
  "tools.ha.services.allow": {
    label: "Allowed services",
    help: "More services that the agent can call: an exact name (light.turn_on) or a domain wildcard (light.*). A call with no target, or on an entity of another domain, needs the exact name. A wildcard such as script.* never permits an indirect service. For an agent with only read targets: name each response-only service beyond the built-in data-only services here, exactly. A change starts a new history epoch.",
    example: "light.turn_on, climate.set_temperature, script.<name>",
  },
  "tools.ha.automations.view": {
    label: "Automations: view",
    help: "The agent can read each automation of HA with its content and its last runs. The content can hold private data, for example a phone number or a code.",
  },
  "tools.ha.automations.run.all": {
    label: "Automations: run each one",
    help: "The agent can start each automation, and switch it on and off. HA runs an automation with full rights, so it can control entities outside the HA access of the agent.",
  },
  "tools.ha.automations.run.entities": {
    label: "Automations: run",
    help: "The agent can start these automations, and switch them on and off. HA runs an automation with full rights, so it can control entities outside the HA access of the agent.",
    example: "automation.<name>",
  },
  "tools.ha.automations.propose": {
    label: "Automations: propose",
    help: "The agent can send a new or changed automation. A person sees the difference in the chat, and approves or denies it. HA gets nothing before the approval.",
  },
  "tools.ha.automations.change": {
    label: "Automations: change with no question",
    help: "The agent can add and change automations with no question. HA runs an automation with full rights, so the agent can then control each entity and call each service of HA. An agent cannot ask for this right.",
  },
  "tools.ha.admin": {
    label: "Home Assistant admin",
    help: "Full access to all of HA, also changes to automations, scripts, helpers, scenes and dashboards. Admin has no scope, because an automation runs with full rights. A change starts a new history epoch.",
  },
  "assist.enabled": {
    label: "Let people talk to this agent through Assist",
    help: "On: HA lists the agent as an Assist conversation agent. You can then select it in an Assist pipeline or in the HA chat window. Only HA administrators can talk to it. Off: Assist cannot reach the agent. The Chat tab works in both cases.",
  },
  "budget.daily_usd": {
    label: AGENT_BUDGET_LABEL,
    help: "The maximum cost of the agent in one day. When the agent reaches it, agent turns stop and return the fallback result until the next day. Rules continue. Your chat messages and a manual compaction still run, and their cost counts toward the budget. Empty: the default agent budget of the settings. 0 to 1000.",
  },
  "concurrency.max_unanswered": {
    label: "Maximum items with no answer",
    help: "The most calls, events and schedules of one inbox that can have no answer yet. An item counts until the agent ends it. An event or a schedule that joins an item of the same trigger that waits needs no place. 1 to 100. The chat has its own limit. Changes that people make in Home Assistant do not count here: they have their own limit of 200.",
  },
  "concurrency.when_full": {
    label: "One more item than the maximum",
    help: "refuse: the new item fails at once. replace_oldest: the oldest item ends as cancelled, and the new one takes its place. If the agent works on the oldest item already, the agent does not stop. Nothing replaces a message of another agent, a room or a connected program. These messages then have their own limit of 100.",
  },
  "on_failure.mode": {
    label: "Result when the agent cannot run",
    help: "The result when the fallback cannot run an agent turn: the budget is spent, the provider is not reachable, the turn reaches a limit, or the turn fails. last_result: the last result for the same question, with no new writes. A question is the same when its source, its result_key and its result schema are the same. fixed: the fixed result below. no_change: an empty result and no writes. error: an error to the caller.",
  },
  "on_failure.value": {
    label: "Fixed result (JSON)",
    help: "Only for the fixed mode. Any JSON value. The app applies its writes, if the result has writes.",
    example: '{"temperature": 20}',
  },
};

/** The section titles of the definition view. */
export const DEFINITION_SECTIONS = {
  general: "General",
  io: "Inputs and outputs",
  tools: "Tools and access",
  skills: "Skills",
  limits: "Assist, budget and limits",
  guardrails: "Guardrails",
  peers: "Peer agents",
  notices: "Notices",
} as const;

/** The labels of the choice values of the definition view. */
export const DEFINITION_OPTIONS = {
  "result.type": {
    none: "none: no result",
    text: "text",
    structured: "structured: JSON object",
  },
  kind: {
    code: "code: Python code in a repository",
  },
  "concurrency.when_full": {
    refuse: "refuse: the new item fails",
    replace_oldest: "replace_oldest: the oldest item ends",
  },
  "on_failure.mode": {
    last_result: "last_result: the last result",
    fixed: "fixed: the fixed result",
    no_change: "no_change: empty result",
    error: "error",
  },
} satisfies Record<string, OptionText>;

// --------------------------------------------------------------- settings

/**
 * The fields of the settings screen, keyed by the setting path
 * (docs/api.md "Settings"). Each setting name of the API is a key, or the
 * start of a key (`pin_notify.users`).
 */
export const SETTINGS_FIELDS: Record<string, FieldText> = {
  daily_budget_usd: {
    label: "Harness budget (USD per day)",
    help: "The maximum cost of all agents of this harness together in one day. When it is spent, the turns of these agents stop and return their fallback result until the next day. Rules continue. Agents of another harness are not stopped. Empty: the installation budget of the app options.",
  },
  low_credit_threshold_usd: {
    label: "Low credit warning (USD)",
    help: "HA shows a repair issue when the credit balance of the OpenRouter account is below this amount. The app reads the balance every 15 minutes. The issue clears after a top-up. 0 turns the warning off.",
  },
  spend_difference_usd: {
    label: "Spend difference warning (USD)",
    help: "HA shows a repair issue when the OpenRouter account spent this amount more than the app recorded in the same time of one day. Other programs that use the same account count too. 0 turns the warning off.",
  },
  agent_daily_budget_usd: {
    label: "Default agent budget (USD per day)",
    help: "The daily budget of each agent of this harness whose definition sets no budget. Empty: the value of the app options.",
  },
  "trace_limits.retention_days": {
    label: "Traces (days)",
    help: "How long the app keeps the traces of a machine agent, 1 to 90 days. The cost and the audit log stay: they do not come from traces. Empty: 7.",
  },
  "trace_limits.agent_mib": {
    label: "Trace size per agent (MiB)",
    help: "The most stored trace data of one agent, with the model messages, 16 to 1,000,000. The oldest traces of the agent go first. Empty: 256.",
  },
  "trace_limits.install_mib": {
    label: "Trace size of all agents (MiB)",
    help: "The most stored trace data of all machine agents together, 16 to 1,000,000. The oldest traces go first. Empty: 2,048.",
  },
  "trace_limits.spans_per_request": {
    label: "Spans per request",
    help: "A span is one step of a trace. The app drops and counts the spans past this number in one request, 100 to 100,000. Empty: 5,000.",
  },
  "trace_limits.spans_per_hour": {
    label: "Spans per hour",
    help: "The most spans of one agent in one hour, 1,000 to 10,000,000. The app drops and counts the rest. Empty: 50,000.",
  },
  "trace_limits.spans_per_day": {
    label: "Spans per day",
    help: "The most spans of one agent in one day, 1,000 to 100,000,000. The app drops and counts the rest. Empty: 200,000.",
  },
  "trace_limits.mib_per_hour": {
    label: "Trace data per hour (MiB)",
    help: "The most trace data that the app writes for one agent in one hour, 16 to 1,000,000. The app drops and counts the spans past it. Empty: 256.",
  },
  "record_retention.audit_read_days": {
    label: "Read audit rows (days)",
    help: "How long the app keeps the audit rows of permitted reads of an agent, 1 to 3,660 days. Rows of HA changes and refused calls always stay. Empty: 14.",
  },
  "record_retention.audit_reads_per_agent": {
    label: "Read audit rows per agent",
    help: "The most audit rows of permitted reads of one agent, 1,000 to 100,000,000. The oldest rows go first. Empty: 100,000.",
  },
  "record_retention.chat_days": {
    label: "Chat rows (days)",
    help: "How long the app keeps the messages and the ended invocations of an agent, 2 to 3,660 days. A message that a pin names stays. Empty: 400.",
  },
  "record_retention.chats_per_agent": {
    label: "Chat rows per agent",
    help: "The most messages, and the most ended invocations, of one agent, 100 to 10,000,000. The oldest rows go first. Empty: 20,000.",
  },
  egress_refused_networks: {
    label: "Refused networks",
    help: "Networks of your home that no machine agent reaches through the web proxy, also by a listed name. One on each line, for example the public address of your router. A listed IP address of an agent still works.",
  },
  egress_standard_hosts: {
    label: "Common developer sites",
    help: "The hosts that each agent with “Allow common developer sites” can reach, as host:port or *.domain:port, one on each line. Names only, no IP address. A change applies at once to each of these agents: a removed host closes. An agent can also send data to these sites. With the built-in list, you also get the changes of later versions of hagent.",
  },
  database_warning_mb: {
    label: "Warn when the database is larger than (MiB)",
    help: "HA shows a repair issue when the database uses more than this size. The used size is the file less its free space: it falls when the app deletes rows, but the file keeps its size. The app reads the size every 15 minutes. 0 turns the warning off.",
  },
  stall_threshold_ms: {
    label: "Report a stall after (ms)",
    help: "The app logs a stall when it does not answer for this long, with the stack of the blocked call. 500 to 60,000.",
  },
  true_last_reported: {
    label: "True report times",
    help: "On: an agent sees when an entity last reported, also with the same value. Off: this time often stands still while the value stays the same, so a live sensor can look lost. Programs of your agents can depend on the times, so check them first. After you turn it off, a time does not move back.",
  },
  "pin_notify.users": {
    label: "",
    name: "Pin notices to users",
    help: "The people who get a phone notification when an agent pins a chat message for the operator. The app sends to the mobile app phones of the person of each user. The notification holds the agent name and the pin title. The title is text of the agent model.",
  },
  "pin_notify.services": {
    label: "",
    name: "Pin notices to notify services",
    help: "Notify services of HA. Each gets the same notification as the people. The title in it is text of the agent model.",
  },
  model_labels: {
    label: "",
    name: "Model labels",
    help: "Your judgement of each model, for the agents that choose a model. The key is <provider>:<model>. The tier is the weight class: light, standard or heavy. The note is free text, at most 200 characters. The model list of the agents shows both. The model menu of delegate_task shows the tier. A model through another provider has its own label. Only you can change the labels.",
    example: "openai:gpt-6-luna, light, fast and cheap",
  },
  price_overrides: {
    label: "",
    name: "Price overrides",
    help: 'Prices in USD per million tokens. An override wins over the OpenRouter price list and the genai-prices library. The key is <price provider>:<model>. "By lifetime" sets the cache-write rate for single prompt cache lifetimes. A lifetime without a rate costs the input rate times the multiplier of the lifetime.',
    example:
      "openai:gpt-6 or openrouter:vendor/model; by lifetime: 30m=2.5, 12h=5",
  },
  allowed_models: {
    label: "Allowed models",
    help: "The models that agents may use. Each entry is a pattern of <provider>/<model>. * matches any text, for example openai/* or openrouter/anthropic/claude-*. * alone allows each model. An agent can choose its own models only inside this list. The app refuses each call outside the list. For new machines it offers openai/gpt-5-mini first if allowed, then exact entries in list order, then catalogue matches. The list has no price limits: the harness daily budget limits cost. It applies to the agents of this harness only. Only a person can change this setting.",
    example: "openai/* or openrouter/anthropic/claude-*",
  },
  default_image: {
    label: "Default image",
    help: "The https address of the machine image that a new machine agent starts from when you name no other one. Add .sha256 to this address to get the address of the hash file. The code of the image runs as root in the new machine. A change applies only to new agents.",
  },
  library_skills_default: {
    label: "Default skills",
    help: "The installed skills that a new agent gets. A change applies only to new agents. An agent that exists keeps its selection, and you change it in the Skills view of the agent. Only a person can install a skill or change this setting.",
  },
  genai_prices_auto_update: {
    label: "Automatically update from GitHub",
    help: "On: the app downloads the newest price data of the genai-prices project from GitHub each hour. Off: the app uses the genai-prices data that came with it. In both cases, the daily OpenRouter price list and your overrides also apply. The model list of the app also comes from this data, so with this off a new OpenAI model is known only after an app update.",
  },
  "api_key.openai": {
    label: "OpenAI",
    help: "The key for chat and decision calls to OpenAI.",
  },
  "api_key.openrouter": {
    label: "OpenRouter",
    help: "The key for chat and decision calls through OpenRouter.",
  },
  "api_key.anthropic": {
    label: "Anthropic",
    help: "The key for chat calls to Claude models through the Anthropic API. Claude models there compact the history at the provider, where the agent allows it. Anthropic has no decision models, and the app reads no credit balance for it.",
  },
};

/** The account page of the settings (TASK-267.1). */
export const ACCOUNT = {
  title: "Account",
  help: "You sign in with your Home Assistant account. Each person who signs in has all rights of the operator. The session of this browser ends when you sign out, after 30 days without use, or when Home Assistant removes or turns off your user.",
  off: "The login is off.",
};

/** The sessions of the people on the page Account (TASK-293.14). */
export const SESSIONS = {
  title: "Sessions",
  help: "Each browser with an open session. When you end a session, its open pages close, and the browser must sign in again. End the session of a device that you lost.",
  current: "This browser",
  unknown: "Unknown device",
  used: (ago: string) => `Last used ${ago}`,
  since: (date: string) => `Signed in ${date}`,
  end: "End session",
  endOf: (device: string, person: string) =>
    `End session: ${device}, ${person}`,
  ended: (device: string, person: string) =>
    `You ended the session of ${person}: ${device}.`,
} as const;

/** The messages of the connected programs in the chat and the inbox. */
export const PROGRAM_TEXT = {
  kind: "Program",
  by: "connected by",
} as const;

/** General > Connected programs (TASK-274). */
export const PROGRAMS = {
  title: "Connected programs",
  help: "A connected program is a program outside hagent, for example a coding agent on a laptop. It reaches only the agents that you pick, and it can do only what you allow. It never has the rights of the operator. Each person who signs in sees each program and can disconnect it. A program that connected without a token also loses its access after 30 days without use.",
  loginOff: "The login is off. Programs connect only with the login on.",
  none: "No program is connected.",
  command: "Connect Claude Code",
  addCommand: "Add command",
  loginCommand: "Login command",
  commandHelp:
    "Run the two commands on the computer of the program. The second one opens this site, and you pick the agents and permissions here. Another MCP program takes only the address at the end of the first command.",
  otherCommand: "Connect another coding agent",
  otherHelp:
    "Give this address to a coding agent. The page tells it how to sign in, send messages and propose changes. It is public and holds nothing about your agents.",
  guide: "Address of the guide for programs",
  newToken: "New token",
  tokenHelp:
    "A token is a secret for a program that runs with no person, for example a nightly job.",
  tokenOnce: "Copy the token now. hagent does not show it again.",
  name: "Name",
  agents: "Agents",
  permissions: "Permissions",
  days: "Ends",
  noAgents: "There is no agent to connect.",
  noAgentLeft: "No agent",
  deletedAgents: (n: number) => `${String(n)} deleted`,
  dayChoices: [
    [30, "After 30 days"],
    [90, "After 90 days"],
    [365, "After 1 year"],
    [null, "Never"],
  ],
  can: {
    message: {
      label: "Send messages",
      help: "It can write to the agents and read their replies.",
    },
    read: {
      label: "Read repositories",
      help: "It can read each committed file and the full history, also a secret in them.",
    },
    propose: {
      label: "Propose changes",
      help: "It can push branches of its own. The agent decides if it merges them.",
    },
  },
  token: "Token",
  by: "Connected by",
  used: (ago: string) => `Used ${ago}`,
  neverUsed: "Not used yet",
  ends: (date: string) => `Ends ${date}`,
  neverEnds: "No end",
  change: "Change",
  disconnect: "Disconnect",
  disconnectText: (name: string) =>
    `${name} loses its access at once. The app takes back its messages that wait. A message that the agent has already stays.`,
  disconnected: (name: string) => `${name} is disconnected.`,
  copied: "Copied.",
  copyFailed: "The browser did not copy it. Select the text and copy it.",
} as const;

/** The notices on a device (TASK-267.4). */
export const PUSH = {
  title: "This device",
  help: "A notice of an agent shows on this device, and a tap opens the message. It holds the title of the message and the name of the agent. The notices end when you sign out. On a phone or tablet, they replace the normal notices that Home Assistant sends to your phone. A computer does not replace them.",
  on: "Notices are on",
  off: "Notices are off",
  others: "Your other devices",
  loginOff: "Notices on a device need the login with Home Assistant.",
  unsupported: "This browser cannot show notices.",
  install:
    "Add hagent to the Home Screen first: tap Share, then Add to Home Screen.",
  blocked:
    "The browser blocks the notices of hagent. Allow them in its settings.",
  results: {
    sent: "The test notice is on its way.",
    gone: "The browser ended the notices. Turn them on again.",
    refused: "The push service refused the notice.",
    unreachable: "The push service does not answer. Try again.",
  },
};

/** The link to the integration in Home Assistant (TASK-293.15). */
export const INTEGRATION = {
  connected: "Connected",
  notConnected: "Not connected",
  newSecret: "New secret",
  secret: "Link secret",
  make: "Make a new secret",
  confirm:
    "The link to Home Assistant closes at once, and the entities of the agents are unavailable. Home Assistant asks for the new secret in the hagent entry. The link opens again when you enter it there. If Home Assistant does not ask, its hagent integration is older: add the integration again with the same address and the new secret.",
  once: "Copy the secret now and enter it in Home Assistant. This page does not show it again.",
  filesLabel: "Config files:",
  /** The access of hagent to the config files of HA (TASK-300). */
  filesState: {
    on: "on",
    off: "off",
    unknown: "no answer yet",
    no_link: "not connected",
    old_integration: "the integration is too old",
  },
  /** What a person must do. Null: nothing. */
  files: {
    on: null,
    unknown: null,
    off: 'The option for config files is off in Home Assistant, so no agent can read them or propose a change. To turn it on, open Home Assistant: Settings > Devices & services > hagent > Configure, "Allow hagent to read and change config files".',
    no_link:
      "The hagent integration is not connected, so no agent can use the config files.",
    old_integration:
      "The hagent integration in Home Assistant is too old for config files. Update it, then restart Home Assistant.",
  },
  /** Which report times the agents get (TASK-303). */
  reported: {
    on: "The agents get the true report times.",
    refresh_off:
      "The report times are as before: the app option states.report_refresh_seconds is 0.",
    no_link:
      "The report times are as before: the hagent integration is not connected.",
    old_integration:
      "The report times are as before: the hagent integration in Home Assistant is too old. Update it, then restart Home Assistant.",
  },
} as const;

/** The section titles and introductions of the settings screen. */
export const SETTINGS_SECTIONS = {
  integration: {
    title: "Home Assistant integration",
    intro:
      "The hagent integration in Home Assistant connects to the app with the link secret. Make a new secret when another person or program could have read the old one.",
  },
  github: {
    title: "GitHub",
    intro:
      "A GitHub App is an integration that GitHub owns, not a user account. The app pushes each machine repository with a remote to GitHub with a private GitHub App. The App has one permission: repository contents, read and write. It has no webhook. You install it only on the repositories of your agents. The app keeps the private key of the App in its data folder and never shows it.",
  },
  keys: {
    title: "Providers and API keys",
    intro:
      "The app shows a key only in masked form. It never sends keys to HA and never writes them to the log. A key set here wins over the app options and the environment.",
  },
  budgets: {
    title: "Budgets",
    intro:
      "Daily cost limits in USD. They start again at local midnight. Each harness has its own budget.",
  },
  pinNotify: {
    title: "Through Home Assistant",
    intro:
      "These people and services get the notices of the agents through Home Assistant. A person who turned the notices on in hagent on a phone or tablet gets only critical notices this way.",
  },
  creditWarning: {
    title: "Credit warning",
    intro:
      "The app reads the credit balance of the OpenRouter account. A low balance gives a repair issue in HA.",
  },
  providerSpend: {
    title: "Provider spend",
    intro:
      "The spend that the provider reports, next to the cost that the app recorded for all agents in the same time. Only OpenRouter reports its spend.",
  },
  models: {
    title: "Models",
    intro:
      "The models that agents of this type can use. The app refuses calls outside this list.",
  },
  skills: { title: "Skills" },
  modelLabels: {
    title: "Model labels",
    intro:
      "Agents choose models for helper tasks and questions. A tier and a note tell them which model suits which work. The suggestions come from the job model defaults: add them, or write your own.",
  },
  prices: {
    title: "Prices",
    intro:
      "The app calculates the cost of each provider call from a price table. Here you can replace the price of a model.",
  },
  retention: {
    title: "Retention",
    intro:
      "The app deletes old audit rows, chat rows and traces every hour. A row goes when it is older than the days or past the count of its agent. Only you can change these values, so that an agent cannot shorten its own audit trail.",
  },
  network: {
    title: "Network",
    intro:
      "The web proxy of machine agents refuses private addresses and the networks of the sandbox host. Add the other networks of your home here. The common developer sites are for each agent that has them on. Only you can change these values.",
  },
  newMachines: {
    title: "Image of new machines",
    intro:
      "A new machine agent starts from the image at this address. Only you can change this value.",
  },
  traceLimits: {
    title: "Traces",
    intro:
      "A machine agent can send traces: the steps of its work, as the agent reports them. These limits only stop a runaway. The app deletes old traces every hour. Only you can change these values.",
  },
  radioStore: {
    title: "Radio store",
    intro:
      "The app keeps the Bluetooth records of the radio tap in its own file, apart from the database. It keeps raw records for the raw window and per-minute figures for the long window. Above the disk cap it deletes the oldest data first. Change these values in the radio options of the app.",
  },
  database: {
    title: "Database",
    intro:
      "The app keeps its data in one SQLite database file. A large file makes each query slower and each HA backup larger. HA shows a repair issue above the warning size.",
  },
  diagnostics: {
    title: "Troubleshooting",
    intro:
      "Use these tools when the app is slow or stops. A stall goes to the app log. A memory snapshot shows here.",
  },
} as const;

/** The help texts of the Troubleshooting section (TASK-180). */
export const DIAGNOSTICS_TEXT = {
  trace:
    "On: the memory report shows the Python lines that grew most since the previous report. The trace costs memory and CPU time. Turn it off after the analysis.",
  container:
    "The memory of the whole app container. Anonymous memory is heap and stacks. The kernel can drop file cache. Pressure is the share of time in which tasks waited for memory.",
  processes:
    "RSS is the memory of a process in RAM. PSS divides each shared page between its processes, so PSS values add up. A + marks a sum with unknown PSS.",
  growth:
    "The Python lines whose memory grew most since the previous report. A leak grows in each report.",
} as const;

// ---------------------------------------------------------------- skills

/** The forms of the skills screen. */
export const SKILL_FIELDS = {
  kind: {
    label: "Source",
    help: "url: a SKILL.md file, a zip archive or a tar.gz archive at an HTTPS address. git: a folder of a Git repository at an HTTPS address. The app fetches only public addresses.",
  },
  url: {
    label: "Address",
    help: "The HTTPS address of the file, the archive or the repository. An address with a user name or a password fails.",
    example: "https://git.example.org/team/skills.git",
  },
  ref: {
    label: "Git ref",
    help: "The branch, the tag or the commit to import. The app records the commit, so that each version shows where it came from. Needed for git.",
    example: "v1.0",
  },
  path: {
    label: "Folder",
    help: "The folder of the skill in the archive or the repository. Empty: the folder of the only SKILL.md.",
    example: "skills/heating-guide",
  },
  text: {
    label: "SKILL.md",
    help: "The text of the skill in the Agent Skills format: a front matter between two --- lines with name and description, then the instructions in Markdown. The name has lower-case letters, digits and hyphens.",
  },
  owner: {
    label: "Owner",
    help: "Show all skills, the shared skills, or the skills of one agent.",
  },
  updateRef: {
    label: "New Git ref",
    help: "Optional. A new branch, tag or commit for the update. Empty: the recorded ref.",
  },
} satisfies Record<string, FieldText>;

/** Labels and messages of the skills screen. */
export const SKILL_TEXT = {
  shared: "Shared",
  readOnly: "Agents cannot change this skill.",
  agentOwned:
    "An agent wrote this skill. The agent can load it. Promote it to share it with every agent.",
  promote: "Promote to shared",
  promoteConfirm:
    "Move this skill to the shared library? Every agent can then load it, and no agent can change it.",
  update: "Update from source",
  delete: "Delete skill",
  deleteConfirm: "Delete this skill and all its versions?",
  preview: "Preview",
  import: "Import",
  create: "Create skill",
  skipped: "Files that the import did not keep:",
  unchanged: "The source has the same content.",
  usedBy: "Used by:",
  noSkills: "No skills yet.",
  files: "Files",
} as const;

/** The finder of skills (TASK-230). */
export const SKILL_FINDER = {
  label: "Find a skill",
  placeholder: "Find a skill to install, or paste a GitHub URL",
  footer: "Searches the installed skills and public GitHub skill repositories.",
  searching: "Searching…",
  none: "No skill found.",
  install: "Install",
  installed: "Installed",
  nameTaken: "Name in use",
  nameTakenHelp: "The app has another skill with this name.",
  retry: "Search again after",
  update: "Update",
  trust: "Read the text first: agents use it as guidance.",
  commitLink:
    "The link names a commit. It can come from a fork, not from this owner.",
  warning: "This text looks like an attack on an agent:",
  notInvocable:
    "No agent can load this skill: it sets disable-model-invocation.",
  installedDone: "is installed. Turn it on for new agents below.",
  installedInLibrary: "is installed in the skill library.",
  notInstalled: "The app did not install the skill.",
  addSkill: "Add skill",
  add: "Add",
  added: "Added",
  installAndAdd: "Install and add",
  existing:
    "An agent that exists keeps its skills: change them in its Definition tab.",
} as const;

/** The skills of a machine agent (TASK-210.29). */
/** The skills and the settings of the template of a machine (TASK-297.1). */
export const TEMPLATE_TEXT = {
  skills: "Skills of the template",
  skillsNote:
    "These skills are part of the machine image. The agent does not load a skill that is off. Its files stay in the machine, so this is no hard limit.",
  settings: "Settings of the template",
  from: (name: string) =>
    `${name} offers these settings. Changes apply from the next message.`,
  noSettings: "The machine image of this agent offers no settings.",
  default: "default",
  agentChooses: "Automatic",
  notAvailable: " (not available)",
  range: (min: number | null, max: number | null, value: number | null) => {
    const limits =
      min !== null && max !== null
        ? `${String(min)} to ${String(max)}`
        : min !== null
          ? `At least ${String(min)}`
          : max !== null
            ? `At most ${String(max)}`
            : null;
    const parts = [limits, value === null ? null : `default ${String(value)}`];
    return parts.filter((p) => p !== null).join(", ") || null;
  },
  changed: (saved: string) =>
    saved
      ? `The saved value is now ${saved}. Save replaces it.`
      : "The saved value is now the default. Save replaces it.",
} as const;

/** The limits of the machine in the Settings panel of an agent (TASK-327). */
export const MACHINE_LIMITS_TEXT = {
  title: "Limits of the machine",
  unknown:
    "hagent cannot read the limits of the machine now. The fields show the saved values.",
  range: (min: string, max: string) =>
    `${min} to ${max}. Empty: the machine setting, ${max}.`,
  used: (used: string) => `In use now: ${used}.`,
  differs: (live: string, saved: string) =>
    `The machine has ${live}, but the saved value is ${saved}.`,
  differsFromSetting: (live: string, setting: string) =>
    `The machine has ${live}, but the machine setting is ${setting}. This agent has no saved value.`,
  keep: (live: string) => `Save ${live}`,
  none: "The machine has no such limit in Incus. The field shows the value of hagent.",
  applying: (live: string | null) =>
    live === null
      ? "Saved. Applying…"
      : `Saved. Applying… The machine still has ${live}.`,
  /** `savable`: the field takes the live value. A disk of 7.5 GiB is no such value. */
  stays: (live: string, wanted: string, savable: boolean) =>
    `The machine keeps ${live}, because ${wanted} is no new value for hagent. To change it, save ${savable ? live : "another value that is large enough"} first, then ${wanted}.`,
  tooLow: {
    memory_mib: (used: string) =>
      `The machine uses ${used} now. With so little memory, the kernel stops programs of the agent.`,
    disk_gib: (used: string) =>
      `The machine uses ${used} now. With so little space, the agent cannot write files.`,
  },
} as const;

export const AGENT_SKILLS = {
  title: "Installed",
  none: "This agent has no skills.",
  missing:
    "The skill library does not have this skill. The agent cannot read it.",
  missingVersion:
    "The skill library does not have this version. The agent cannot read it.",
  noAdd: (name: string) => `The app did not add ${name} to this agent.`,
  onlyInstalled: (name: string) =>
    `${name} is installed in the skill library, but the app did not add it to this agent.`,
  noSwitch: (name: string) => `The app did not change ${name}.`,
  noRemove: (name: string) => `The app did not remove ${name}.`,
  noUndo: (name: string) => `The app did not put ${name} back.`,
  full: (most: number) =>
    `An agent has at most ${String(most)} skills. Remove one first.`,
} as const;

/** The pins (TASK-158). Titles and messages are agent text. */
export const PIN_TEXT = {
  bar: "Pinned messages",
  list: "Pinned",
  unpin: "Unpin",
  marker: (count: number) => `${String(count)} pinned`,
  waiting: (count: number) =>
    count === 1
      ? "1 pinned message waits for you"
      : `${String(count)} pinned messages wait for you`,
};

// ----------------------------------------------------------- test panel

// ---------------------------------------------------------- introductions

/**
 * The introduction of one screen or tab: one short sentence (TASK-105).
 * `agent` is the text in the agent view.
 */
export interface IntroText {
  all: string;
  agent?: string;
}

export const INTROS = {
  skills: {
    all: "Instruction documents that agents load for one kind of task.",
  },
  skill: {
    all: "One skill with its source and its versions.",
  },
  invocations: {
    all: "Each call to an agent, with its trace.",
    agent: "Each call to this agent, with its trace.",
  },
  trace: {
    all: "The full record of one invocation.",
  },
} satisfies Record<string, IntroText>;

export type IntroId = keyof typeof INTROS;

// ----------------------------------------------------------------- terms

/** The text of a column or a status value that a person can open in place. */
export interface TermText {
  /** The name in the button label: "About <name>". */
  name: string;
  text: string;
}

export const TERMS = {
  "activity.rule_share": {
    name: "Answered by rules",
    text: "The part of the finished invocations in the range that a rule answered, with no agent turn. An invocation that waits or runs does not count.",
  },
  "invocation.source": {
    name: "Source",
    text: "What started the invocation. invoke: an automation called hagent.invoke. ai_task and ai_task_evaluate: an HA AI Task action. schedule: a time trigger of the agent. event: an event trigger of the agent. review: a review that a trigger or the operator started. system: an invocation that the app makes. assist: an Assist conversation. chat: the Chat tab. The values test and wake are from older releases.",
  },
  "invocation.path": {
    name: "Path",
    text: "How the agent answered. machine: a machine agent answered. fallback: the agent could not answer, so the on-failure result of the definition applied. The other paths are from agents of removed kinds. rule: a rule answered. agent_turn: a model answered. code: the entry function of the agent code answered. conversation: a conversation turn answered.",
  },
  "invocation.result": {
    name: "Result",
    text: "queued: the invocation waits. running: it runs now. ok: it finished. fallback: the fallback result applied; the reason follows. error: it failed; the error code follows. cancelled: it stopped before the end and wrote nothing more. coalesced: it merged into another waiting invocation of the same trigger; that invocation answered both, and this one cost nothing.",
  },
  "cost.reasoning_effort": {
    name: "Requested effort",
    text: "The reasoning effort that the definition set for the model of the call. The request can carry the nearest level that the model accepts instead: for example, OpenRouter gets minimal as low. (not sent): the model has no reasoning, so the request had no effort. –: the definition set no effort, so the provider default applied.",
  },
  "cost.source": {
    name: "Source",
    text: "Where the cost of the call comes from: the provider reported it, or the app computed it from the price table. When the price table has no price, the amount that the app reserved before the call counts.",
  },
  "cost.cache_lifetime": {
    name: "Cache lifetime",
    text: "The prompt cache lifetime of the call: the lifetime that the request named, or the provider default.",
  },
  "cost.cache_hit": {
    name: "Cache hit",
    text: "The part of the input tokens that the provider read from the prompt cache.",
  },
  "pipeline.chain": {
    name: "Outcome",
    text: "The result of each handler that the invocation reached, in order. answered: the handler gave the result, and no later handler ran. declined: the handler passed the invocation on to the next handler. failed: the handler had an error, and the invocation went on. no_match: the match condition was false. It does not count toward the chain depth. skipped: the chain reached the maximum chain depth of the core. When no handler answers, the fallback gets the invocation and the reasons of the steps.",
  },
} satisfies Record<string, TermText>;

export type TermId = keyof typeof TERMS;

// ------------------------------------------------------------------ notes

/**
 * Other explanations in the screens: notes below actions, and the parts of
 * a text that name a value. Error messages and the questions of
 * confirmation dialogs stay in their components.
 */
/**
 * The remote of a machine repository (TASK-66.11.1, the definition field
 * `remote`). It has its own control, not a row of the definition view.
 */
export const REMOTE_FIELDS = {
  url: {
    label: "GitHub repository",
    help: "The app pushes the code and the run history of this agent to this repository after each commit. Use https://github.com/<owner>/<repository>. Install the GitHub App on it. Only you change the remote: the agent cannot.",
  },
  push: {
    label: "Push",
    help: "On: the app pushes after each commit. Off: the app keeps the address and does not push.",
  },
  allowPublic: {
    label: "Allow a public repository",
    help: "The run history holds chat text, tool results and Home Assistant states of your home. The app pushes to a public repository only when this is on.",
  },
} satisfies Record<string, FieldText>;

/** The repositories of a machine (TASK-241.7). */
export const MACHINE_REPO_TEXT = {
  template: "New version of the template",
  templateState: {
    offered: "the agent can take it from its git origin",
    taken: "the agent took it",
    refused: "the agent deleted the offer",
  },
  intro:
    "The git repositories that the machine registered. The commits of main go to the GitHub repository that you set. The machine never gets the GitHub token.",
  way: "How the commits get to the app",
  copy: "Automatic copy",
  copyHelp:
    "The app reads main from the machine after each new commit and pushes it to GitHub.",
  origin: "Origin",
  originHelp:
    "The app is the git origin of the repository. The agent uses git fetch, git merge and git push. It gets each branch of the GitHub repository.",
  noPath:
    "The machine registered no folder, so the app cannot copy this repository.",
  whoCanPush:
    "Each person who can push to main of the GitHub repository can offer code to this agent. The agent can merge and run this code.",
  otherHistory:
    "The GitHub repository has another history than the app. The app waits: it changes nothing until you confirm.",
  otherTitle: "GitHub has another history",
  otherQuestion:
    "GitHub wins: main of the GitHub repository replaces main of the app. The app keeps the old commit, but the agent and the programs do not see it any more. The files in the machine do not change.",
  otherConfirm: "Use the history of GitHub",
  replaced: "GitHub replaced main. The old commit of the app:",
  noMain:
    "The GitHub repository has no branch main any more. The app keeps the last one. Fetch now sends it to GitHub again.",
  besideMain:
    "The GitHub repository has no branch main, but branches with names such as main/topic. git cannot keep these beside main. The app keeps its last main and hides them. Rename them on GitHub, then use Fetch now. Hidden branches:",
  empty:
    "The machine registered no git repository. The runner registers the git repository of each agent folder when it starts.",
  remoteHelp:
    "Use https://github.com/<owner>/<repository>. Install the GitHub App on it. Only you change the remote: the agent cannot.",
  allowPublicHelp:
    "The repository can hold notes and data of your home. The app pushes to a public repository only when this is on.",
  diverged:
    "The machine rewrote main. The app keeps the old commits and does not push the new history: it never forces. Restore the old history in the machine.",
} as const;

/** The text in the place of a picture that did not load (TASK-315). */
export const PICTURE_TEXT = {
  gone: "This picture does not load. Perhaps its file is gone.",
} as const;

/** Why a view does not show in the chat, by the error code of the app. */
export const VIEW_TEXT: Record<string, string> = {
  agent_off: "The view does not show, because the agent is turned off.",
  machine_off:
    "The view does not show, because the machine of the agent does not run.",
  port_gone: "The view does not show, because the agent removed its server.",
  page_gone:
    "The view does not show, because the server of the agent does not have it any more.",
  no_answer:
    "The view does not show, because the server of the agent gives no answer.",
  busy: "The view does not show, because the server of the agent is busy.",
  too_large: "The view does not show, because it is too large.",
  origin_unavailable:
    "The view does not show, because hagent has no free port for the pages of this agent.",
  unsafe: "This browser is too old to show this view safely.",
  no_frame:
    "The view does not show, because this browser does not reach the page address of the agent.",
  no_start: "The view does not show, because its page did not start.",
  other: "The view does not show. hagent could not load it.",
};

export const NOTES = {
  chatComposer:
    "The agent answers with its own tools and scopes. Enter sends. Shift+Enter or Alt+Enter starts a new line.",
  chatComposerTouch:
    "The agent answers with its own tools and scopes. Enter starts a new line. The Send button sends.",
  stopTurn:
    "Asks the agent to end the work on this message. The app takes no answer to it any more, and the machine goes on.",
  stopAsked:
    "The agent did not confirm the stop yet. An older agent program does not know this stop and can go on with its work. To end all its work, stop its machine on the Status panel.",
  stopLate: "The answer was there before the stop.",
  chatJump:
    "Scroll to the newest entry. The chat then stays at the bottom when new entries arrive.",
  chatShowMore:
    "This text is long, so the chat shows only its start. Open it to see the full text.",
  requestId: "Provider request ID",
  requestIdHelp: "Give this ID to the support of the provider.",
  requestIdCopied: "Copied the request ID.",
  requestIdCopyFailed:
    "The browser did not copy the request ID. Select the ID and copy it.",
  modelAdd: "Add a model or pattern, then Enter",
  modelListed: "The list already has this entry.",
  patternInvalid:
    "Write <provider>/<model>, for example openai/gpt-6-*, or a pattern that starts with *, for example *claude*.",
  notifyTargets: "Notification targets",
  notifySearch: "Add a person or notify service",
  notifyEmpty:
    "Nobody gets notices this way. Add a person or a notify service below.",
  notifyNoMatch: "No person or notify service matches.",
  notifyNoLists: "HA does not give its people or notify services now.",
  notifyNoPeople: "HA does not give its people now.",
  notifyNoServices: "HA does not give its notify services now.",
  rowNoModel: (row: string) => `Row ${row} has no model.`,
  rowSameModel: (model: string) =>
    `Two rows have the model ${model}. Remove one.`,
  rowNoLabel: (row: string) => `Row ${row} needs a tier or a note.`,
  rowLifetime: (row: string) => `Row ${row}: write each lifetime as 12h=5.`,
  rowNoInput: (row: string) => `Row ${row} has no input price.`,
  rowRate: (rate: string) => `${rate} is not a price.`,
} as const;

/** The budget column of the agent list (TASK-182). */
export const BUDGET_TEXT = {
  header: "Budget today",
  title:
    "The spend of today against the daily budget of the agent. The spend includes the calls that run now. The day is the local day of HA.",
  none: "No budget",
  noData: "–",
  label: (name: string, usedUsd: string, budgetUsd: string) =>
    `Budget today of ${name}: ${usedUsd} of ${budgetUsd}`,
  noneLabel: (name: string) =>
    `Budget today of ${name}: no budget, the agent can make no model calls`,
  noDataLabel: (name: string) => `Budget today of ${name}: no data`,
} as const;

/** The toggletips of the /budget panel of a machine agent (TASK-231.9). */
export const MACHINE_BUDGET_TEXT = {
  daily:
    "The budget of this agent for each local day, in USD. An empty field gives the default budget of the settings.",
} as const;

/** The labels and toggletips of the limits in the /outputs panel (TASK-241.5). */
export const MACHINE_OUTPUTS_TEXT = {
  heading: "Limits",
  maxHaChangesLabel: "HA changes per minute",
  maxHaChanges:
    "This limit counts HA service calls that can make changes and admin changes. Reads do not count. Leave empty for no extra limit. Set 0 to block changes or 1 to 600 to stop a runaway agent.",
  invalidHaLimit: "Leave empty or enter a whole number from 0 to 600.",
  zeroHaWarning: "0 blocks HA service changes and admin changes.",
  maxOutputChangesLabel: "Value changes per minute",
  maxOutputChanges:
    "The most managed output values that the agent changes in 60 seconds. A confirmation of an unchanged value does not count. Managed input changes have the same limit with counts of their own. 0 refuses every change. 0 to 2,000. Default: 120.",
  maxOutputsLabel: "Outputs and inputs",
  maxOutputs:
    "The most managed outputs and managed inputs that the agent can define, counted together. 0 refuses every new one. 0 to 500. Default: 100.",
  outputKeysLabel: "Allowed keys",
  outputKeys:
    "The key patterns that a new managed output or input may have. * matches any characters and ? one character. Empty permits any key.",
  outputPlatformsLabel: "Allowed platforms",
  outputPlatforms:
    "The Home Assistant platforms that a new managed output or input may use. Empty permits any platform.",
  invalidLimit: "Enter a whole number from 0 to 2,000.",
  zeroWarning: "0 refuses every output and input value change.",
} as const;

/**
 * The last event of a trigger that the app did not deliver (TASK-233,
 * docs/api.md "Triggers"): what happened, and what the operator can do.
 */
export const DENIED_EVENT_TEXT = {
  refused: (type: string) =>
    `Home Assistant refused the event type ${type}. The trigger gets no events until Home Assistant accepts it.`,
  refusedNext:
    "Ask the agent to use another event type. The app tries again at each connect to Home Assistant.",
  scope: (event: string) =>
    `The scope of the agent does not permit this event (${event}), so the app did not deliver it.`,
  scopeNext:
    "Give the agent more Home Assistant scope, or ask it to change the trigger.",
  noRegistry: (event: string) =>
    `The app could not check the scope for this event (${event}), so it did not deliver it.`,
  noRegistryNext:
    "Check the connection to Home Assistant. The app checks each new event again.",
  registryChangingNext:
    "Home Assistant changes this entity or its device again and again. Find the integration that does it. The app checks each new event again.",
  reason: (text: string) => `Reason: ${text}`,
  /** The plain words of a denial code. Another code shows as it is. */
  codes: {
    out_of_scope: "an entity is outside the scope",
    level: "the agent has no read access to Home Assistant",
    event_not_permitted: "the agent cannot use this event type",
  } as Record<string, string>,
} as const;

/** The agents list and the Create agent menu (TASK-231.2). */
/** The bars below the top bar (TASK-267.3). */
export const SHELL_TEXT = {
  offline: (time: string) =>
    `No connection to hagent. This page can be old: the last contact was at ${time}.`,
  newVersion: "hagent has a new version.",
  reload: "Reload",
} as const;

/** The planned stop of all agents and the maintenance mode (TASK-288). */
export const MAINTENANCE = {
  help: "Before an update of hagent, plan a stop. Each running agent gets a notice and has time to bring its work to a safe state. Then hagent goes into the maintenance mode: no agent runs, and no model call. The entities in Home Assistant keep their last value, and messages wait. A restart does not end the mode. Only you end it, and the agents that ran before start again.",
  planTitle: "Stop all agents",
  plan: "Plan the stop",
  prepare: "Time to prepare",
  prepareHelp:
    "The stop comes earlier when each agent says that it is ready. With 0, it comes at once.",
  expected: "Expected length",
  expectedHelp: "The agents read it. The mode does not end by itself.",
  reason: "Reason",
  reasonHelp: "Optional. The agents read it.",
  reasonExample: "An update of hagent",
  minutes: "minutes",
  badMinutes: (name: string, max: number) =>
    `${name}: whole minutes from 0 to ${String(max)}.`,
  cancel: "Cancel the stop",
  end: "End maintenance",
  endTitle: "End the maintenance mode?",
  endText: (n: number) =>
    n === 0
      ? "No agent starts now."
      : `${String(n)} ${n === 1 ? "agent starts" : "agents start"} again.`,
  counting: "Looking which agents start…",
  keep: "Keep it on",
  details: "Details",
  barPlanned: (time: string) => `All agents stop at ${time}.`,
  barStopping: "The agents stop now. No agent can start.",
  barFault: "The stop waits: a machine can still run. No agent can start.",
  barOn: (time: string) => `Maintenance mode since ${time}. No agent runs.`,
  left: (time: string) => `${time} left`,
  ready: (n: number, all: number) => `${String(n)} of ${String(all)} ready`,
  plannedTitle: "A stop is planned",
  plannedText: "The agents work as normal until then.",
  stoppingTitle: "The agents stop",
  stoppingText: "The maintenance mode is on when no machine runs.",
  onTitle: "Maintenance mode",
  onText: "No agent runs. Messages wait until the end of the mode.",
  stops: "Stops",
  stopped: "Stopped",
  cancelled: "Cancelled",
  length: "Length",
  lengths: (real: string, expected: string) => `${real} (expected ${expected})`,
  by: "Planned by",
  host: "A program on the host",
  agents: "Agents",
  noAgents: "There is no agent.",
  status: {
    preparing: "Prepares",
    ready: "Ready",
    stopping: "Stops",
    off: "Off",
  },
  startsAgain: "Starts again",
  staysOff: "Stays off",
  lastTitle: "Last stop",
} as const;

/** The list of chats on a phone, and the unread counts (TASK-267.3). */
export const CHATS_TEXT = {
  list: "Chats",
  none: "No messages yet",
  unread: (n: number) =>
    n >= 100
      ? "99 or more unread messages"
      : `${n} unread ${n === 1 ? "message" : "messages"}`,
  manage: "Manage agents",
  off: "Off",
  unavailable: "Unavailable",
  /** Before a message that a person sent to the agent. */
  sent: "Sent:",
} as const;

/** The rooms (TASK-268.3): conversations of agents and people. */
export const ROOMS_TEXT = {
  more: "More rooms",
  delete: "Delete room",
  permanent: "Delete permanently",
  deleteWarning: "This deletes the room and its messages for everyone.",
  list: "Rooms",
  create: "New room",
  nameLabel: "Name",
  agentsLabel: "Agents",
  noAgents: "There is no agent to add.",
  empty: "No agents",
  none: "No messages yet",
  paused: "Paused",
  pause: "Pause",
  resume: "Resume",
  pausedLine: "This room is paused. No message wakes an agent.",
  missing: "The room does not exist.",
  agent: "Agent",
  agentTitle: "An agent wrote this message.",
  back: "All agents and rooms",
  start: "Write a message to start.",
  older: "Load older messages",
  loadingOlder: "Loading older messages…",
  history: "Messages",
  placeholder: "Message the room",
  tag: "Tag an agent",
  tagged: "Tagged agents",
  untag: (name: string) => `Remove the tag of ${name}`,
  tagList: "Agents to tag",
  all: "All",
  off: "off",
  wakesNone: "No agent reads this without a tag. Type @ to tag one.",
  wakesNoMember: "No agent wakes. This room has no agent.",
  wakesOff: "No agent wakes. Each agent is off.",
  wakesPaused: "No agent wakes. This room is paused.",
  tags: (names: string) => `Tags ${names}.`,
  notTagged: (names: string) =>
    `Your message did not tag ${names}: not in this room now.`,
  quiet: "Quiet",
  quietLine: "Only agents talked for a while. Post a message to wake them.",
  reading: (names: string, one: boolean) =>
    `${names} ${one ? "is" : "are"} reading…`,
  waiting: (names: string) => `Waiting to read: ${names}`,
  countAgents: (n: number) => `${String(n)} agents`,
  hearsLabel: (name: string) => `Messages that ${name} reads`,
  hears: { all: "Every message", mentions: "Only when tagged" },
  hearsNow: {
    all: (name: string) => `${name} reads every message now.`,
    mentions: (name: string) => `${name} reads a message only when tagged now.`,
  },
  react: (who: string) => `React to the message of ${who}`,
  reactions: "Reactions",
  emoji: (emoji: string) => `React with ${emoji}`,
  otherEmoji: "Another emoji",
  addEmoji: "Add",
  notEmoji: "Enter one emoji.",
  members: "Agents in this room",
  add: "Add an agent",
  addOne: (name: string) => `Add ${name}`,
  removeOne: (name: string) => `Remove ${name}`,
  byAgent: "added by an agent",
  /** A person adds an agent: the permission for this room. */
  granted: (name: string) =>
    `${name} may now talk with each agent in this room, also without a link.`,
  grantNew:
    "These agents may talk with each other in this room, also without links.",
  removed: (name: string) => `${name} is not in this room now.`,
  mentions: "Agents that this message tags",
  deletedAgent: "Deleted agent",
  aPerson: "A person",
  you: "You",
  withheld: (names: string, sender: string) =>
    `Not shown to ${names}: no permission to talk with ${sender} at that time.`,
  composer: {
    keys: "Type @ to tag an agent. Enter sends. Shift+Enter or Alt+Enter starts a new line.",
    touch:
      "Type @ to tag an agent. Enter starts a new line. The Send button sends.",
  },
} as const;

/** The state of a mention (docs/api.md, "Rooms"). */
export const MENTION_STATES = {
  waiting: "waiting",
  done: "done",
  refused: "not woken",
  failed: "failed",
} as const;

/** Why a mention woke no agent, or why its work failed. */
export const MENTION_REASONS: Readonly<Record<string, string>> = {
  room_paused: "the room was paused",
  room_quiet: "only agents talked for a while",
  not_member: "not in the room",
  peer_self: "an agent cannot wake itself",
  peer_off: "an agent was off",
  agent_off: "the agent was off",
  agent_not_found: "the agent no longer exists",
  peer_not_found: "an agent no longer exists",
  peer_not_allowed: "no link from the sender to this agent",
  peer_not_accepted: "this agent does not accept messages of the sender",
  tool_off: "the sender may not message agents",
  peer_rate_limit: "too many messages between the two in one hour",
  budget_spent: "the budget of the agent is spent",
  inbox_full: "the inbox of the agent was full",
  queue_full: "too many messages waited for the agent",
  inbox_removed: "a person removed it from the inbox",
  inbox_stopped: "a person stopped the turn",
  inbox_failed: "the agent did not take it",
  app_restart: "the app stopped before the end",
  app_stopped: "the app stopped before the end",
  harness_unavailable: "machine agents cannot run now",
  machine_not_running: "the machine did not run",
  machine_busy: "the machine did not answer",
  rate_limited: "too many messages for the agent",
  too_large: "the message was too large for the inbox",
  cancelled: "a person or the app stopped it",
  busy: "the agent was busy",
  not_running: "the app was not ready",
  // The app stores these two in place of the first reason.
  fallback_error: "the agent could not answer",
  no_last_result: "the agent could not answer",
  budget: "the budget of the agent is spent",
  provider_unreachable: "the model did not answer",
  tool_call_limit: "the agent used too many tool calls",
  token_limit: "the agent used too many tokens",
  request_limit: "the agent used too many model requests",
  invalid_result: "the answer of the agent was not valid",
  turn_failed: "the turn of the agent failed",
  runtime_unavailable: "the agent could not run",
};

export const AGENTS_TEXT = {
  create: "Create agent",
  kinds: "Agent kinds",
  defaultMark: "Default",
  count: (n: number) => `${n} ${n === 1 ? "agent" : "agents"}`,
  emptyTitle: "No agents yet",
  emptyText:
    "Give an agent a brief and a scope, and it looks after that part of your home.",
  emptyAction: "Create your first agent",
  costNoData: (name: string) => `Cost today of ${name}: no data`,
  noKind: "This install can run no agent kind.",
} as const;

/** The stored agents that hagent cannot run (TASK-292.23). */
export const UNSUPPORTED_TEXT = {
  title: "Agents that hagent cannot run",
  hint: "Each one keeps its name and its skills until you delete it. Export its definition first if you want to keep it.",
  export: "Export",
  exportLabel: (name: string) => `Export ${name}`,
  restore: (version: number) => `Restore version ${version}`,
  restoreLabel: (version: number, name: string) =>
    `Restore version ${version} of ${name}`,
  delete: "Delete",
  deleteLabel: (name: string) => `Delete ${name}`,
  deleteText:
    "Its name is then free, and its skills are no longer in use. You cannot undo this.",
} as const;

/**
 * The creation screen of an agent (TASK-231.3). Each harness folder gives
 * the description line of its own screen.
 */
/** The New machine agent page (TASK-210.30). */
export const NEW_MACHINE_TEXT = {
  create: "Create machine agent",
  namePlaceholder: "Energy planner",
  briefPlaceholder:
    "Plan the dishwasher and washing machine runs for the cheapest hours of the day. Read the tariff sensor; never start an appliance yourself.",
  image: "Machine image",
  imageHint:
    "The https address of a machine image. The image holds the system and the agent program. Its code runs as root in the machine of the agent.",
  check: "Check",
  useDefault: "Use the default image",
  checking: "Reading the release…",
  needCheck: "Check the address before Create.",
  release: (name: string) => `Release ${name}`,
  noRelease: "No release name",
  imported: "already on this host",
  notImported: "hagent downloads it at the create",
  creating: "hagent creates the agent…",
  importing:
    "hagent downloads and imports the image. This can take some minutes. Keep this page open.",
  templateSkills: "Customise skills of the template",
  templateSkillsOn: "Skills of the template that are on",
  noTemplateSkills: "All skills of the template are off.",
  templateSettings: "Customise settings of the template",
  templateSettingsNote: (labels: string) =>
    `The agent starts with the defaults: ${labels}.`,
  skills: "Customise installed skills",
  defaultSkills: "Installed skills that are on",
  noDefaultSkills:
    "No installed skills. Turn on skills for new machine agents in Settings, Machine, Skills.",
  installed: "Installed skills",
  onForAgent: "On for this agent",
  limits: "Customise limits",
  defaultLimits: (l: {
    daily_usd: number;
    memory_mib: number;
    cpus: number;
    disk_gib: number;
  }) =>
    `Default limits: ${l.daily_usd.toFixed(2)} USD per day, ${String(l.memory_mib)} MiB memory, ${String(l.cpus)} CPU${l.cpus === 1 ? "" : "s"}, ${String(l.disk_gib)} GiB disk.`,
  budget: NEW_MACHINE_FIELD_LABELS["budget.daily_usd"],
  memory: NEW_MACHINE_FIELD_LABELS["machine.limits.memory_mib"],
  cpus: NEW_MACHINE_FIELD_LABELS["machine.limits.cpus"],
  disk: NEW_MACHINE_FIELD_LABELS["machine.limits.disk_gib"],
  max: (value: string) => `At most ${value}, the limit of the settings.`,
} as const;

export const NEW_AGENT_TEXT = {
  back: "Agents",
  kind: "Agent kind",
  cancel: "Cancel",
  create: "Create agent",
  namePlaceholder: "Heating",
  machineIntro:
    "An agent that builds and runs its own harness. It has full control of its own Linux machine: it installs what it needs, changes how it works, and keeps itself running. It reaches models and Home Assistant only through hagent.",
  brief: "Brief",
  guideTitle: "What makes a good brief",
  guide: [
    {
      title: "Purpose",
      text: "One or two sentences on the job and the result you want. “Keep the house warm” is too vague; give the rooms, the times and the targets.",
    },
    {
      title: "Scope",
      text: "Name the entities, areas or devices it may read and control.",
    },
    {
      title: "Hard rules",
      text: "What it must never do, and the limits it must keep. For example: no changes between 23:00 and 07:00, never unlock a door.",
    },
    {
      title: "Success",
      text: "How you and the agent can tell that it works: a measurable target, or what you expect to see each day.",
    },
    {
      title: "When to ask you",
      text: "Which decisions need you, and how to reach you: a chat question, a pinned message, or an alert.",
    },
  ],
} as const;

/** The machines that no agent has, on the System health page (TASK-292.8). */
export const UNKNOWN_MACHINES = {
  title: "Machines without an agent",
  status: "Machines without an agent status",
  intro: (count: number) =>
    `${count === 1 ? "One machine has" : `${String(count)} machines have`} no agent here. hagent never deletes such a machine by itself. Adopt it to use it again, or delete it.`,
  state: { running: "Running", stopped: "Stopped" },
  reason: (machine: {
    reason: "no_agent" | "other_installation" | "other_name" | "delete_failed";
    agent: string | null;
    error: string | null;
  }) => {
    if (machine.reason === "delete_failed")
      return `You deleted the agent of this machine, but the delete of the machine failed. hagent tries again. Error: ${machine.error ?? "unknown"}.`;
    if (machine.reason === "other_installation")
      return machine.agent === null
        ? "Another installation of hagent made this machine. hagent does not change it."
        : `Another installation of hagent made this machine. The agent ${machine.agent} here has the same ID and cannot use it before you adopt it.`;
    if (machine.reason === "other_name")
      return `This machine has the ID of an agent${machine.agent === null ? "" : ` (${machine.agent})`}, but another name. hagent does not use it.`;
    return "The database has no agent for this machine, for example after the restore of an older export.";
  },
  versions: (count: number) =>
    count === 1
      ? "It has 1 saved version."
      : `It has ${String(count)} saved versions.`,
  adopt: "Adopt",
  adoptLabel: (name: string) => `Adopt ${name}`,
  adoptText: (machine: { reason: string; agent: string | null }) =>
    (machine.agent === null
      ? "hagent makes a new agent for this machine. The agent is off, and it has no access to Home Assistant or the web. Set its permissions, then turn it on. The files and the versions of the machine stay."
      : `The agent ${machine.agent} gets this machine with its files and versions. When the agent is on, the machine starts.`) +
    (machine.reason === "other_installation"
      ? " Make sure that the other installation does not run any more."
      : ""),
  name: "Name of the agent",
  delete: "Delete",
  deleteLabel: (name: string) => `Delete ${name}`,
  deleteText: (machine: { reason: string }) =>
    "This deletes the machine with all its files and saved versions. You cannot undo it." +
    (machine.reason === "other_installation"
      ? " Another installation of hagent made this machine and can still use it."
      : ""),
  cancel: "Cancel",
};

/** The history of a definition and of the settings (TASK-293.6). */
export const HISTORY_TEXT = {
  current: "Current",
  causes: {
    create: "Created",
    edit: "Edited",
    copy: "Copied",
    restore: "Restored",
  },
  from: (version: number) => ` from version ${String(version)}`,
  actions: {
    change: "Changed",
    reset: "Reset",
    restore: "Restored",
    key_set: "API key saved",
    key_delete: "API key removed",
  },
  actors: { person: "A person", app: "The app", agent: "An agent" },
  keyName: (provider: string) => `API key of ${provider}`,
  compareWith: "Compared with",
  first: "This is the first version.",
  unreadable: "This release cannot read this version.",
  same: "No difference.",
  sameAsNow: "This is the same as now.",
  permission: "Permission",
  back: "Comes back",
  noneBack: "No permission comes back.",
  gone: "Goes away",
  changed: "Changes",
  other: "Also changes",
  order: "The order changed.",
  text: "Show the text",
  before: "Before",
  after: "After",
  movedDefinition: "The definition changed. Check the list again.",
  movedSettings: "The settings changed. Check the list again.",
  restoreVersion: (version: number) => `Restore version ${String(version)}`,
  restoreSettings: "Go back to before this change",
  restoreSettingsTitle: "Restore the settings?",
  restore: "Restore",
  older: "Show older",
  noSettingsChange: "No settings change yet.",
  none: "none",
  on: "On",
  off: "Off",
  noLimit: "No limit",
  settingsDefault: "Settings default",
  machineSettings: "Machine settings",
  default: (value: string) => `Default (${value})`,
} as const;

/** The labels of the definition fields that the definition view does not
 * show (TASK-293.6). */
export const HISTORY_LABELS: Record<string, string> = {
  "machine.egress_ends": "Host end times",
  "machine.egress_standard": "Common developer sites",
  "tools.ha.read.except.entities": "Read exceptions: entities",
  "tools.ha.read.except.devices": "Read exceptions: devices",
  "tools.ha.read.except.labels": "Read exceptions: labels",
  "tools.ha.read.except.domains": "Read exceptions: domains",
  "tools.ha.control.except.entities": "Control exceptions: entities",
  "tools.ha.control.except.devices": "Control exceptions: devices",
  "tools.ha.control.except.labels": "Control exceptions: labels",
  "tools.ha.control.except.domains": "Control exceptions: domains",
  "tools.notes": "Change notes",
  "tools.config_files": "Config files",
  "machine.provider_tools": "Provider tools",
  "machine.effort_caps": "Effort limits",
  "machine.template": "Template choices",
  "machine.template.skills": "Skills of the template",
  "machine.template.settings": "Settings of the template",
};

/** A permission in words: what the agent can do (TASK-293.6). */
export const PERMISSION_TEXT = {
  targets: {
    entities: "entity",
    devices: "device",
    areas: "area",
    floors: "floor",
    labels: "label",
    domains: "domain",
  },
  access: { read: "Read", control: "Control" },
  all: (access: string) => `${access} all of Home Assistant`,
  target: (access: string, kind: string, name: string) =>
    `${access} ${kind} ${name}`,
  exceptionGone: (access: string, kind: string, name: string) =>
    `${access} ${kind} ${name} again (the exception goes)`,
  exceptionNew: (access: string, kind: string, name: string) =>
    `${access} of ${kind} ${name} (new exception)`,
  anyService: "Call each direct service",
  service: (name: string) => `Call service ${name}`,
  viewAutomations: "View automations",
  runAll: "Run each automation",
  run: (name: string) => `Run automation ${name}`,
  propose: "Propose automations",
  changeAutomations: "Change automations with no question",
  admin: "Home Assistant admin",
  input: (kind: string, name: string) => `Read input ${kind} ${name}`,
  self: "Manage its own rules and schedules",
  peer: "Message peer agents",
  radio: "Read the radio store",
  notes: "Change notes",
  configFiles: "Read config files and propose changes",
  assist: "Assist",
  sendTo: (name: string) => `Send messages to ${name}`,
  acceptFrom: (name: string) => `Accept messages from ${name}`,
  host: (name: string) => `Connect to ${name}`,
  standardHosts: "Connect to the common developer sites",
  hostUntil: (name: string, time: string) => `Connect to ${name} until ${time}`,
  hostNoEnd: (name: string) => `Connect to ${name} with no end time`,
  hostAfter: (name: string, time: string) => `Connect to ${name} after ${time}`,
  hostEnd: (name: string) => `End time of ${name}`,
  ends: (name: string, time: string) => `${name} until ${time}`,
  noEnd: (name: string) => `${name} with no end time`,
  critical: "Send critical notices",
  providerTool: (name: string) => `Use the provider tool ${name}`,
  anyOutputKey: "Each output key",
  outputKey: (name: string) => `Output key ${name}`,
  anyPlatform: "Each output platform",
  platform: (name: string) => `Output platform ${name}`,
  remote: (repo: string, url: string) => `Repository ${repo}: push to ${url}`,
  push: (repo: string) => `Repository ${repo}: push to the remote`,
  publicPush: (repo: string) =>
    `Repository ${repo}: push to a public repository`,
  noEffortCap: (model: string, was: string) =>
    `No effort limit for ${model} (was ${was})`,
  effortCap: (model: string, from: string, to: string) =>
    `Effort limit for ${model}: ${from} → ${to}`,
  moved: (label: string, from: string, to: string) =>
    `${label}: ${from} → ${to}`,
  repoField: (repo: string, field: string) => `Repository ${repo}: ${field}`,
  models: (pattern: string) => `Agents use the models ${pattern}`,
  network: (network: string) => `Agents reach the network ${network}`,
  standardHost: (host: string) =>
    `Agents with the common developer sites connect to ${host}`,
} as const;

/** The standard list of developer hosts (TASK-321). */
export const STANDARD_HOSTS_TEXT = {
  name: "Common developer sites",
  allow: "Allow common developer sites",
  note: "Package managers and code hosts, such as PyPI, npm, apt, cargo, NuGet and GitHub. An agent can also send data to these sites.",
  count: (n: number) => (n === 1 ? "Show 1 host" : `Show ${String(n)} hosts`),
  list: "Common developer sites",
  change: "Change the list for all agents",
  source: {
    default: "The built-in list. New versions of hagent can change it.",
    stored: "Your own list. New versions of hagent do not change it.",
  },
} as const;

/** The action that allows a refused host (TASK-293.8). */
export const HOST_TEXT = {
  action: "Allow",
  name: (entry: string) => `Allow ${entry}`,
  title: "Allow this host?",
  what: "The programs of the machine can then reach:",
  address: "An IP address can be a device of your home.",
  confirm: "Add to the list",
  added: "Now on the list",
} as const;
