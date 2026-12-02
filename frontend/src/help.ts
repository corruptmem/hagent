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
 * `src/help.test.tsx` fails when a definition field or a setting has no
 * entry here.
 */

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

/**
 * The reasoning effort of the summary model (task-40). It shows only when
 * the model is set, so it is not in the defaults, and `DEFINITION_FIELDS`
 * cannot hold it.
 */
export const MODEL_EFFORT_FIELDS = {
  "models.summary.reasoning_effort": {
    label: "Summary reasoning effort",
    help: "How much the summary model thinks before it writes a summary: minimal, low, medium or high. A summary usually needs little reasoning. When you set the summary model, this field starts with the chat effort. When it is not set, hagent sends no effort and the provider default applies.",
  },
} satisfies Record<string, FieldText>;

/** The text of one choice in a select. */
export type OptionText = Record<string, string>;

// ------------------------------------------------------------- definition

/**
 * The fields of the agent definition form, keyed by the definition path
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
    help: "pipeline: the agent answers with its pipeline of handlers and with agent turns. code: a code agent keeps its logic as Python code in its own git repository. You select the kind when you make the agent. Later it cannot change. The settings must allow code agents.",
  },
  mode: {
    label: "Mode",
    help: "Only for a code agent. live: the app carries out each write of the code. shadow: the code runs on real invocations, and the app records each HA write, output value and peer message, but carries out none. In shadow, the outputs of the agent are not in HA, and a write to a shared knowledge store fails. A service call runs only for the data-only services of the read allowlist. Warning: a switch from live to shadow removes the output entities from HA, with their names, areas and customisations. Automations and dashboards that use them break. The status sensors and the HA result event of the agent stay. Use shadow to compare a new code agent with an old agent before a switch: make a new agent for this.",
  },
  operator_instructions: {
    label: "Operator instructions",
    help: "Only for a code agent. Rules that the agent must follow. The app writes them to the file OPERATOR.md in the repository of the agent. The agent can read the file and cannot change it. Empty: no operator instructions.",
  },
  instructions: {
    label: "Instructions",
    help: "The fallback instructions: what the agent is for and how it must work, in plain text. The agent reads this text in each agent turn. The agent cannot change it. A change starts a new history epoch and queues one review turn. A history epoch is one part of the agent history. When an epoch starts, the summary model writes a summary of the old history, and that call costs money.",
  },
  "models.chat": {
    label: "Fallback model",
    help: "The model of every agent turn. An invocation that no handler of the pipeline answers goes to this model. Each wake-up goes to this model, and each review that no handler answers. Select the provider and type the model name.",
    example: "openai · gpt-5-mini",
  },
  "models.summary": {
    label: "Summary model",
    help: "The model that writes the summary of the old history when a new epoch starts. A low-cost model is usually sufficient. When it is not set, the agent uses the chat model with the chat reasoning effort.",
  },
  "guardrails.models": {
    label: "Allowed models (JSON)",
    help: "The models that the handlers of the pipeline may use, as a JSON list. For example, the decision model of the decision rules must be in this list. Each item has a provider, a model and optional price limits in USD for one million input and output tokens. hagent refuses a handler call to a model that is not in the list, or that costs more than its limit. When a limit is set and hagent does not know the price of the model, it refuses the call too. The fallback model and the summary model are always allowed. The agent cannot change this list.",
    example:
      '[{"provider": "openai", "model": "gpt-6-luna", "max_input_usd_per_mtok": 2}]',
  },
  "guardrails.max_chain_depth": {
    label: "Maximum handlers per call",
    help: "The most handlers that run in one invocation. A handler whose match is false does not count. When the limit is reached, the next handlers do not run and the fallback gets the invocation, with the reason. 1 to 50.",
  },
  "guardrails.max_model_calls": {
    label: "Maximum handler model calls per call",
    help: "The most model calls that the handlers of the pipeline make in one invocation. Empty (the default): no limit for one invocation. The daily budget and the price limits of the allowed models still limit the cost. Each retry is a call. hagent refuses each call past the limit before it reaches the provider, and the handler fails with the reason. The fallback turn does not count. 0 to 200.",
  },
  "guardrails.max_pipeline_changes_per_day": {
    label: "Maximum pipeline changes per day",
    help: "The most pipeline versions that the agent itself makes in 24 hours, also with its manage tools on itself. hagent refuses a change past the limit, and the change does not happen. Changes by the user, by other agents with the manage tools and by automatic rollbacks do not count. 0 refuses every change by an agent. 0 to 1000.",
  },
  "guardrails.max_outputs": {
    label: "Maximum managed outputs",
    help: "The most managed outputs that the agent defines itself. A managed output is an HA sensor or binary sensor under the device of the agent. The agent creates, changes and deletes it with its self tools, and sets its value. hagent refuses a new output past the limit. 0 refuses every new output. 0 to 500.",
  },
  "guardrails.output_keys": {
    label: "Allowed output keys (JSON)",
    help: "The keys that a new managed output may have, as a JSON list of patterns. * matches any characters and ? one character. An empty list (the default) permits each key. hagent refuses a new output whose key matches no pattern, from the self tools and from agent.toml.",
    example: '["flow_*", "heating_on"]',
  },
  "guardrails.output_platforms": {
    label: "Allowed output platforms (JSON)",
    help: 'The platforms that a new managed output or a declared input of a code agent may have, as a JSON list: "sensor" and "binary_sensor" for outputs, "button", "select", "number", "text" and "switch" for inputs. An empty list (the default) permits each platform. hagent refuses a new output on another platform, from the self tools and from agent.toml, and refuses such an input in agent.toml.',
    example: '["sensor"]',
  },
  "guardrails.rollback.enabled": {
    label: "Roll back bad pipeline changes automatically",
    help: "On: after the agent changes its pipeline, hagent compares the invocations after the change with the invocations before it. When failures, cost or fallback invocations rise past the limits below, hagent makes the last good pipeline version current again and tells the fallback why in its next invocation. Only invocations that pass the handlers count: not chat, Assist, reviews, wake-ups, tests or dry runs. Changes by the user, and manage changes that a person approved, are never rolled back. Off: hagent never rolls back the pipeline.",
  },
  "guardrails.rollback.window_seconds": {
    label: "Watch time after a change (seconds)",
    help: "How long hagent watches a pipeline change. A change that passes this time with no rollback becomes the last good version. 600 to 2592000 (30 days).",
    example: "86400 (one day)",
  },
  "guardrails.rollback.min_invocations": {
    label: "Invocations needed for a comparison",
    help: "The fewest invocations of a changed pipeline version, and before it, that hagent needs before it compares them. hagent also waits a quarter of the watch time, and counts a rise only when it is clear beyond normal variance. A small number reacts fast but can miss a real rise. 1 to 1000.",
  },
  "guardrails.rollback.max_failure_rate_increase": {
    label: "Largest rise in failures",
    help: "The largest rise in the share of invocations with a failed handler, as a fraction. A handler that failed because the budget is spent or a provider is down does not count. 0.2 means 20 percentage points, for example from 5% to 25%. 0 to 1.",
  },
  "guardrails.rollback.max_fallback_rate_increase": {
    label: "Largest rise in fallback invocations",
    help: "The largest rise in the share of invocations that no handler answers, so that they go to the fallback model, as a fraction. 0 to 1.",
  },
  "guardrails.rollback.max_cost_ratio": {
    label: "Largest cost ratio",
    help: "The largest ratio of the mean cost per invocation after the change to the mean cost before it. 2 means that the cost can double. 1 to 100.",
  },
  "guardrails.rollback.min_cost_increase_usd": {
    label: "Smallest cost rise that counts (USD)",
    help: "A rise in the mean cost per invocation that is smaller than this never causes a rollback, also when the cost ratio is high. 0 to 10.",
    example: "0.001",
  },
  "guardrails.rollback.max_new_cost_usd": {
    label: "Largest new cost from zero (USD)",
    help: "When the mean cost per invocation before the change is zero, for example for an agent with rules only, a cost ratio says nothing. hagent then rolls back only when the mean cost per invocation after the change is higher than this value. 0 to 10.",
    example: "0.01",
  },
  "guardrails.sub_agent_depth": {
    label: "Sub-agent depth",
    help: "How deep the agent can nest sub-agents. 0: the agent cannot create sub-agents. 0 to 3. A depth of 1 or more needs a daily budget: the spend of the sub-agents counts toward it.",
  },
  "models.chat.reasoning_effort": {
    label: "Chat reasoning effort",
    help: "How much the chat model thinks before it answers: minimal, low, medium or high. More effort gives more reasoning tokens, which cost the output price. When it is not set, the provider default applies. A code agent with the Thinking capability on sends medium instead. An OpenAI model without reasoning gets no effort. When a model does not accept a level, hagent sends the nearest level. For example, OpenRouter gets minimal as low. An unset summary model uses this effort.",
  },
  "models.cache_lifetime": {
    label: "Prompt cache lifetime",
    help: "How long the provider keeps the prompt cache of the chat model. A longer lifetime keeps the cache warm between runs, but a cache write can cost more. The list shows only the lifetimes that the chat model supports, with the price effect of each. When it is not set, the agent uses the default cache lifetime of the settings, if the chat model supports it. Else the provider default applies. The summary model uses the same lifetime where it supports it.",
  },
  "models.refusal_fallback": {
    label: "Refusal fallback model",
    help: "Only for a code agent. The model that gets a conversation request when the chat model refuses it and the app cannot remove the cause. Settings default: the refusal fallback model of the settings applies. Off: the turn fails with the refusal error. Own model: this agent uses the model that you select. The budgets apply to this model.",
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
  outputs: {
    label: "Output entities (the agent can set them)",
    help: "Entities that the agent can set, with a tool call in a turn or with the writes of a rule. This works at every HA access level, also at none. Each call must use a service of the same domain as the entity, for example light.turn_on for a light. Indirect services such as script services are not permitted. An agent with outputs cannot use the parallel mode. A change starts a new history epoch.",
    example: "light.<room>, climate.<room>",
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
    help: "On: the agent can write, test, turn on and turn off its rules, and set timers, cron schedules and event subscriptions. Off: the agent has none of these tools, but its active rules, schedules and subscriptions continue to run. A change starts a new history epoch.",
  },
  "tools.knowledge": {
    label: "Let the agent use its knowledge stores",
    help: "On: the agent can list, read, search and write the attached stores, with the access of each attachment. Each turn also gets the store descriptions, an index of the store contents and the included MAIN.md files. Off: the attached stores give nothing to the prompt, and the automatic search finds nothing. A change starts a new history epoch.",
  },
  "tools.memory": {
    label: "Let the agent search its history",
    help: "On: the agent can search its full history, read one past turn in full and read its rule statistics. Off: the agent has none of these tools. The history of the current epoch still goes into each turn. A change starts a new history epoch.",
  },
  "tools.manage": {
    label: "Let the agent read and change all hagent data",
    help: "On: the agent can read and change the management data of the whole installation. This covers every agent (also this one), its rules, schedules, history and cost, all knowledge stores, the audit log, approvals, the settings and the HA catalogue. The API keys stay masked, and the tools cannot set them. The HA access level does not limit these tools. A change needs approval only if the approval list names it. Turn it on only for an agent that manages other agents. A change starts a new history epoch.",
  },
  "tools.workspace": {
    label: "Give the agent an analysis workspace",
    help: "On: the agent gets a private folder for data files (the workspace). It can list, read, copy and delete the files, and save a text file to a knowledge store that it can write. The history, statistics, memory and knowledge tools can then write their full result to a CSV or JSON file in the workspace, and return only a short summary to the model. Off: the agent has none of these tools, and the files stay until you delete them. A change starts a new history epoch.",
  },
  "workspace.quota_mb": {
    label: "Workspace quota (MiB)",
    help: "The most data that the workspace of the agent can hold. When a write would pass the quota, the eviction setting decides what happens. Empty: the default workspace quota of the settings. 1 to 100,000.",
  },
  "workspace.eviction": {
    label: "When the workspace is full",
    help: "lru: before a write that would pass the quota or the entry limit, the app deletes the least recently used files until the write fits. It never deletes pinned files, files under keep/ or the file that it writes. The agent gets the list of deleted files. off: such a write fails and writes nothing, and the agent must delete files itself.",
  },
  "tools.sandbox": {
    label: "Let the agent run code in a sandbox",
    help: "On: the agent can run bash and Python scripts in an isolated sandbox with no network. The sandbox has pandas, numpy and scipy. The workspace is the only folder that the code can write, so this needs the workspace. The code cannot read the app data, other workspaces or the app environment. A rule with a python action also needs this. Off: the agent cannot run code, and its python rules decline. Check the sandbox status in the settings. A change starts a new history epoch.",
  },
  "tools.peer": {
    label: "Let the agent message peer agents",
    help: "On: the agent can list its peer agents and send them short text messages. A message starts a new invocation of the peer, with the source 'peer'. The agent does not wait for an answer: the peer answers, if it wants to, with a message of its own. Each peer pays for its own work. Off: the agent cannot send messages. It still receives the messages that it accepts. A change starts a new history epoch.",
  },
  "peers.send_to": {
    label: "Peers that it may message",
    help: "The agents that this agent may send messages to. A message arrives only when the peer also accepts messages from this agent. A sub-agent is never a peer: only its parent talks to it. Turn on the peer tool group too.",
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
  "tools.skill": {
    label: "Let the agent use the skill library",
    help: "On: the agent can list and load the skills that it sees (the shared skills, the skills of its parent agents and its own skills), and write its own skills. Its sub-agents see the skills that it writes. It cannot change a shared skill or a skill of a parent. A skill never gives the agent a tool or a scope. Off: the agent has none of these tools. The skills of the definition still go into each turn. A change starts a new history epoch.",
  },
  skills: {
    label: "Skills in every turn",
    help: "The skills that the app adds to each turn of the agent, after the instructions. Give the name of a skill that the agent can see, and a version to keep one version. Without a version, the agent gets the current version. A skill from the internet or from an agent is guidance only: it cannot change the instructions, tools or scopes. A name that the agent cannot see shows as not available. At most 20. A new version of a skill starts a new history epoch.",
  },
  "sandbox.cpu_seconds": {
    label: "CPU time (seconds)",
    help: "The most CPU time of each sandbox process, 1 to 600. At the limit the kernel stops the process, and the result names the limit cpu_time. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.wall_seconds": {
    label: "Wall time (seconds)",
    help: "The most clock time that one sandbox run can take, 1 to 600. At the limit the app stops every process of the run, and the result names the limit wall_time. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.memory_mb": {
    label: "Memory per process (MiB)",
    help: "The most address space of each sandbox process, 256 to 8,192. A larger allocation fails, for example with MemoryError in Python. The result then gives the hint memory. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.processes": {
    label: "Processes",
    help: "The most processes and threads of the code at a time, 1 to 64. The app lowers this value until memory per process times processes fits in the memory per run (with the defaults: 4096 / 1024 = 4). The two processes of the sandbox program do not count. A fork after the limit fails. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.run_memory_mb": {
    label: "Memory per run (MiB)",
    help: "The most memory of all processes of one run together, 256 to 32,768. The app lowers the process limit until memory per process times processes fits. Choose a value for the memory of your host. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.output_kb": {
    label: "Output (KiB)",
    help: "The most output of stdout and of stderr that the app reads from one run, 1 to 1,024. More output stops the run, and the result names the limit output. Code should write large results to workspace files. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.runs_per_turn": {
    label: "Runs per turn",
    help: "The most sandbox runs in one agent turn, 1 to 20. Each run also counts as a tool call for the tool call limit of the turn. For a code agent, each test run and each one-off run of a turn counts too. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "worker.processes": {
    label: "Worker threads",
    help: "Code agents only. The most threads of the warm worker, 1 to 64. The kernel counts each thread toward the process limit; bwrap adds two and the file size helper one. The worker cannot start a child process. The default is 32.",
  },
  "worker.idle_cpu_seconds": {
    label: "Worker CPU between invocations (s)",
    help: "Code agents only. The most CPU time of the worker while no invocation runs, for each idle period, 1 to 600 seconds. A worker over it stops with the limit idle_cpu. The default is 10.",
  },
  "worker.idle_minutes": {
    label: "Worker idle time (min)",
    help: "Code agents only. A worker with no invocation for this time stops, 1 to 1440 minutes. The next invocation starts a new worker. The default is 30.",
  },
  "worker.life_hours": {
    label: "Worker life (h)",
    help: "Code agents only. The app replaces the worker after this time, at the next idle moment, 1 to 168 hours. The default is 24.",
  },
  "worker.life_invocations": {
    label: "Worker life (invocations)",
    help: "Code agents only. The app replaces the worker after this count of invocations, at the next idle moment, 1 to 1,000,000. The default is 10,000.",
  },
  "worker.output_kb": {
    label: "Worker output per invocation (KiB)",
    help: "Code agents only. The most stdout and stderr of one invocation that the record keeps, 1 to 1024 KiB. The app cuts the rest and records the cut. The default is 64.",
  },
  "worker.tool_calls": {
    label: "Tool calls per invocation",
    help: "Code agents only. The most calls of one invocation through the client library, 1 to 10,000. A call past it fails with tool_call_limit. The default is 500.",
  },
  "worker.model_calls": {
    label: "LLM calls per invocation",
    help: "Code agents only. The most llm.ask and llm.decide calls of one invocation, 0 to 200. A call past it fails with model_call_limit. The max_model_calls guardrail, the price limits and the daily budget also apply. The default is 10.",
  },
  "turns.error_interval_minutes": {
    label: "Minutes between error turns",
    help: "Code agents only. The minimum time between two conversation turns that handle failures, 0 to 1440 minutes. Failures that arrive in between merge by fingerprint into the next turn. The default is 15.",
  },
  "turns.error_turns_per_day": {
    label: "Error turns per day",
    help: "Code agents only. The most conversation turns that handle failures in 24 hours, 0 to 288. The default is 12.",
  },
  "turns.fix_attempts": {
    label: "Fix attempts",
    help: "Code agents only. The most failed fix attempts for one failure fingerprint, 1 to 20. After the last one, the app starts no more error turns for it and raises an HA repair issue. The default is 3.",
  },
  "turns.fix_quiet_hours": {
    label: "Quiet time of a fix (h)",
    help: "Code agents only. A fix attempt with no failure of its fingerprint for this time after the new code took over ends as a success, and the count of failed attempts goes back to 0. 1 to 720 hours. The default is 24.",
  },
  "turns.attention_interval_minutes": {
    label: "Minutes between attention turns",
    help: "Code agents only. The minimum time between two conversation turns that handle attention requests of the code, 0 to 1440 minutes. The same text merges into one entry with a count. The default is 60.",
  },
  "turns.attention_turns_per_day": {
    label: "Attention turns per day",
    help: "Code agents only. The most conversation turns that handle attention requests in 24 hours, 0 to 288. The default is 6.",
  },
  "turns.commit_reminder_hours": {
    label: "Commit reminder (h)",
    help: "Code agents only. A working tree with changes that no commit holds for this time adds a commit reminder to the next conversation turn, 1 to 168 hours. The default is 6.",
  },
  "turns.goal_stall_turns": {
    label: "Goal stall turns",
    help: "Code agents only. The agent distils its goal from the operator instructions. A turn makes progress when it completes a milestone of the plan, or when the verifier accepts the goal. A turn with no progress counts only when the agent had goal work it could do: a turn while each open milestone waits for time or outside data does not count. After this count of turns in a row, the goal escalates: the agent must ask the operator with a request in requests/OPERATOR.md instead of going on. Your decision on a request, or a change of the operator instructions, ends the escalation. 1 to 100. The default is 6.",
  },
  "capabilities.thinking": {
    label: "Thinking",
    help: "Code agents only. The model reasons before it answers. The effort is the reasoning effort of the chat model. With no effort set, the requests carry medium. Reasoning tokens cost as output tokens. On by default.",
  },
  "capabilities.announce_working_directory": {
    label: "Announce the working directory",
    help: "Code agents only. The instructions name the working directory /repo, so the model uses relative paths. On by default.",
  },
  "capabilities.report_stale_files": {
    label: "Report changed files",
    help: "Code agents only. Before each model request, the app tells the model which files that it read or wrote have changed since then, for example because the agent code wrote them. On by default.",
  },
  "capabilities.current_time": {
    label: "Current time",
    help: "Code agents only. The instructions give the current date and hour in the time zone of Home Assistant. On by default.",
  },
  "capabilities.goal": {
    label: "Goal",
    help: "Code agents only. The agent distils a goal from the operator instructions, with done criteria that quote them. It keeps the milestones in the plan. Only a verifier marks the goal done: the summary model checks each criterion against the operator instructions and the evidence. The cost counts against the agent budget. Off: no goal, and a turn ends at its final answer. On by default.",
  },
  "capabilities.report_tool_errors": {
    label: "Report tool errors",
    help: "Code agents only. An exception of a tool goes back to the model as a failed tool result, so the turn continues. The model sees the tool name and the exception type. On by default.",
  },
  "capabilities.handle_deferred_tool_calls": {
    label: "Refuse deferred tool calls",
    help: "Code agents only. A tool call that waits for an approval outside the tool executor is refused, and the turn continues. The approval rules of the agent stay in the tool executor. On by default.",
  },
  "capabilities.planning": {
    label: "Planning",
    help: "Code agents only. The model keeps a task list for the turn with plan tools. The plan stays in the tool results, so the prompt cache stays valid. On by default.",
  },
  "capabilities.smart_search": {
    label: "Smart search",
    help: "Code agents only. A smart_search tool finds code in the working tree by a description. The summary model rates each candidate snippet: one model call for each snippet, up to 128 for each search. The cost counts against the agent budget. On by default.",
  },
  "capabilities.tool_search": {
    label: "Tool search",
    help: "Code agents only. Rarely used tools stay hidden until the model searches for them. This keeps the tool list of each request short. On by default.",
  },
  "capabilities.use_thread_executor": {
    label: "Thread pool for sync tools",
    help: "Code agents only. Synchronous tool functions run in a thread pool of the app, not in the default pool. On by default.",
  },
  "capabilities.native_compaction": {
    label: "Provider compaction",
    help: "Code agents only. When the context is above its target, the provider compacts the history where the model supports it (OpenAI Responses). Other models use the compaction of the app. The compaction call counts against the agent budget. On by default.",
  },
  "capabilities.cache_expiry_compaction": {
    label: "Compaction before the cache expires",
    help: "Code agents only. When no turn is due before the provider prompt cache of the conversation expires, the app compacts the conversation shortly before that time. The compaction reads the history at the cached price, so the next turn starts from a smaller history. The app compacts only when its cost model says that this costs less, and only with provider compaction. The call counts against the agent budget. The chat shows a note on the turn. On by default.",
  },
  "capabilities.memory": {
    label: "Memory notebook",
    help: "Code agents only. Memory tools keep a notebook in knowledge/memory/ of the working tree. Each write goes through the tool executor. A short part of MEMORY.md goes into each turn. On by default.",
  },
  "capabilities.advisor": {
    label: "Advisor",
    help: "Code agents only. The model can ask the summary model for advice, at most 3 times in a turn. The advisor sees the conversation and has no tools. The cost counts against the agent budget. On by default.",
  },
  "capabilities.background_tools": {
    label: "Background tools",
    help: "Code agents only. Slow tools (run_command, which also runs hagent invoke) can run in the background while the model works on. Each call still goes through the tool executor. On by default.",
  },
  "capabilities.file_understanding": {
    label: "File understanding",
    help: "Code agents only. A file that the chat model cannot read (for example a PDF or an image) goes to the summary model, which describes it. The cost counts against the agent budget. On by default.",
  },
  "capabilities.web_search": {
    label: "Web search",
    help: "Code agents only. The provider searches the web for the model, where the model supports it. The search runs at the provider, not in the app. On by default.",
  },
  "capabilities.web_fetch": {
    label: "Web fetch",
    help: "Code agents only. The provider reads a web page for the model, where the model supports it. The fetch runs at the provider, not in the app. On by default.",
  },
  "capabilities.sub_agents": {
    label: "Sub-agents",
    help: "Code agents only. The model can give a self-contained task to a helper agent on the summary model, with the same tools. Each tool call of the helper goes through the tool executor. The cost counts against the agent budget. On by default.",
  },
  "capabilities.dynamic_workflow": {
    label: "Dynamic workflow",
    help: "Code agents only. The model can run a short script that calls helper agents in parallel or in sequence. The script runs in the Monty sandbox. Each tool call of a helper goes through the tool executor. On by default.",
  },
  "capabilities.code_mode": {
    label: "Code mode",
    help: "Code agents only. The model can call several tools from one Python script. The script runs in the Monty sandbox, with no files and no network. Each tool call goes through the tool executor. On by default.",
  },
  "capabilities.trajectory_judge": {
    label: "Trajectory judge",
    help: "Code agents only. Every 10 model requests, the summary model reviews the recent turn and can steer the model back to its goal. The cost counts against the agent budget. On by default.",
  },
  "capabilities.refine_output": {
    label: "Refine the reply",
    help: "Code agents only. Before the turn ends, the model reviews its final text once and gives it again, revised. This adds at least one model request. On by default.",
  },
  "tool_results.summaries": {
    label: "Summarise large tool results",
    help: "On: when a tool result is larger than the threshold, the app saves the full result as a file in the workspace of the agent, under tool-results/. The agent receives a summary with the file path, the size and the structure. The summary model writes the summary, and the cost counts against the agent budget. If the budget does not allow it, the app writes a short structural summary itself. Off: the agent receives each result in full, up to the hard limit of the app options. In both cases a tool call can ask for the full result or for the file only.",
  },
  "tool_results.threshold_chars": {
    label: "Summary threshold (characters)",
    help: "A tool result larger than this many characters gets a summary and a workspace file. Empty: the default threshold of the settings. The hard limit of the app options (8,000 characters by default) caps it. 500 to 1,000,000.",
  },
  "tool_results.retention_days": {
    label: "Keep result files (days)",
    help: "The app deletes the result files of large tool results (tool-results/ in the workspace) after this many days. It also deletes the oldest result files when they would use more than a quarter of the workspace quota. Your own workspace files are never deleted. Empty: the default of the settings. 1 to 365.",
  },
  "tool_results.collapse": {
    label: "Collapse earlier tool results",
    help: "On: inside one turn, each tool result goes in full to the next model request. After that, later requests carry a short fixed form of it: the tool name, the arguments in short, ok or the error code, the summary or the start of the result, and the workspace file of a large result. The agent can read that file again. The short form never changes again, so the provider prompt cache keeps working and each request costs fewer tokens. The trace keeps the full results. Off: each request carries every earlier result in full.",
  },
  "tool_results.keep_full": {
    label: "Tool results kept in full",
    help: "How many of the newest tool results stay in full when collapse is on, 1 to 5. The results of the newest step always stay in full for one request. 1 keeps the cache best: each later request starts with the same text as the request before it. A larger value keeps more detail, but each request sends more tokens and the provider cache writes more, because the cache breakpoint must stay before the oldest result in full.",
  },
  "tool_results.collapse_unverified_providers": {
    label: "Collapse with unverified cache forms",
    help: "The app skips the collapse when the chat model uses a provider prompt cache form that is not verified with it: OpenAI GPT-5.6 and later (direct or through OpenRouter), and OpenRouter routes that keep the cache breakpoint on the newest result (Gemini). There, the collapse could make the cache write the whole turn again on each request. On: collapse there too. Use it only for a live check of the cache reads and writes in the provider calls of the trace.",
  },
  "history.reasoning_turn_max_chars": {
    label: "Carried reasoning per turn (characters)",
    help: "After a turn, the history can keep the final answer of the model with its encrypted reasoning. Later turns of the same history epoch get it again after the entry of that turn, so the model can see why it decided. Only the same provider and model get it, and only a direct OpenAI model that supports reasoning from earlier turns (reasoning.context). A turn with a structured result keeps no reasoning. A turn whose stored answer has more characters than this keeps no reasoning. The count is characters of encrypted text, not tokens. A change of a non-zero value applies to new turns only. 0 also stops the replays that are already stored. If the provider refuses the carried reasoning, the turn runs again without it, and the rest of the epoch sends none. 0 to 1,000,000.",
  },
  "history.reasoning_epoch_max_chars": {
    label: "Carried reasoning per epoch (characters)",
    help: "When the stored reasoning of the current history epoch reaches this many characters, later turns of the epoch keep no reasoning. Stored reasoning stays in each prompt until the epoch ends, so the provider prompt cache keeps working. Each model request of a turn sends it again, mostly from the cache. A new epoch drops all of it. A change of a non-zero value applies to new turns only. 0 also stops the replays that are already stored. 0 to 10,000,000.",
  },
  "tools.ha.level": {
    label: "Home Assistant access",
    help: "none: no HA tools. The agent sees only its inputs, and can set its outputs. read: read the states, history and statistics of the entities in the scope, find entities by description, and call a short list of data-only services (for example weather.get_forecasts) on them. control: read, and call services on the entities in the scope. admin: full access to all of HA, also changes to automations, scripts, helpers, scenes and dashboards. admin has no scope, because an automation runs with full rights. A change starts a new history epoch.",
  },
  "tools.ha.scope.all": {
    label: "All of Home Assistant",
    help: "Only for read and control. On: the scope holds every entity. Off: the scope holds only the entities, devices, areas, floors, labels and domains below. The read and control levels need this box or at least one item in the lists. The app checks each tool call against the scope before it acts. A change starts a new history epoch.",
  },
  "tools.ha.scope.entities": {
    label: "Allowed entities",
    help: "Entities in the scope. Only for read and control. A change starts a new history epoch.",
    example: "light.<room>, sensor.<room>_temperature",
  },
  "tools.ha.scope.devices": {
    label: "Allowed devices",
    help: "Devices in the scope: each entity of each device. Only for read and control. Type a device name, then select it. A change starts a new history epoch.",
    example: "<device name>",
  },
  "tools.ha.scope.areas": {
    label: "Allowed areas",
    help: "Areas in the scope: each entity in each area. Only for read and control. When you move an entity to another area, the scope changes too. HA then gets a notification if the scope grows. A change starts a new history epoch.",
    example: "kitchen, living_room",
  },
  "tools.ha.scope.floors": {
    label: "Allowed floors",
    help: "Floors in the scope: each entity on each floor. Only for read and control. A change starts a new history epoch.",
    example: "ground_floor",
  },
  "tools.ha.scope.labels": {
    label: "Allowed labels",
    help: "HA labels in the scope: each entity with the label. Only for read and control. A label is a quick way to give an agent a set of entities. A change starts a new history epoch.",
    example: "<label>, climate_control",
  },
  "tools.ha.scope.domains": {
    label: "Allowed domains",
    help: "Domains in the scope: each entity of the domain. Only for read and control. A change starts a new history epoch.",
    example: "light, sensor",
  },
  "tools.ha.services": {
    label: "Allowed services (read and control access)",
    help: "The services that the agent can call. For control: empty permits each service that a target in the scope accepts, except the indirect services. Indirect services can run other actions, for example script and automation services. Name each one exactly: a wildcard such as script.* does not permit them. For read: the agent can call weather.get_forecasts, calendar.get_events, todo.get_items and schedule.get_schedule. Name each other response-only service here, exactly, to permit it. Only name a service that only reads data. A change starts a new history epoch.",
    example: "light.turn_on, climate.set_temperature, script.<name>",
  },
  knowledge: {
    label: "Attached stores",
    help: 'The knowledge stores that the agent can use, with the access and the MAIN.md setting of each. The private store of the agent stays attached with read_write access. When you attach or remove a store, or change its access or "Include MAIN.md in every turn", a new history epoch starts.',
  },
  "retrieval.mode": {
    label: "Automatic search before a turn",
    help: "off: the agent searches only when it decides to. assist: the app searches before each Assist and chat turn. all: the app searches before every agent turn. The app searches the attached stores with the text of the invocation, and adds the best results to the prompt. Rules never use this search.",
  },
  "retrieval.result_count": {
    label: "Number of search results",
    help: "The maximum number of results that the automatic search adds to the prompt. 1 to 50.",
  },
  "retrieval.token_limit": {
    label: "Size limit of search results (tokens)",
    help: "The maximum size of the added results. A token is a part of a word: about 4 characters of English text. 100 to 20,000.",
  },
  "approval.tools": {
    label: "Tools that need approval",
    help: "Each call of these tools waits until an approver accepts it. The settings name the approvers. A group name, or the group name with .*, covers each tool of the group. The tool group must be on. No agent can change this list in its own definition: a person owns it. For an agent with the manage tools, approval for manage.update_agent (or manage.*) protects its changes to other agents.",
    example: "ha, self.*, manage.update_agent",
  },
  "approval.services": {
    label: "Services that need approval",
    help: "Each call of these services waits until an approver accepts it. Needs read, control or admin access, or at least one output.",
    example: "lock.unlock, climate.set_temperature",
  },
  "approval.entities": {
    label: "Entities that need approval",
    help: "Each service call on these entities waits until an approver accepts it. Needs read, control or admin access, or at least one output. A rule cannot write an output that needs approval.",
    example: "lock.<door>",
  },
  "assist.enabled": {
    label: "Let people talk to this agent through Assist",
    help: "On: HA lists the agent as an Assist conversation agent. You can then select it in an Assist pipeline or in the HA chat window. Only HA administrators can talk to it. Off: Assist cannot reach the agent. The Chat tab works in both cases.",
  },
  "budget.daily_usd": {
    label: "Daily budget (USD)",
    help: "The maximum cost of the agent in one day. When the agent reaches it, agent turns stop and return the fallback result until the next day. Rules continue. Empty: the default agent budget of the settings. 0 to 1000.",
  },
  "budget.max_tool_calls": {
    label: "Maximum tool calls per turn",
    help: "When a turn reaches this number of tool calls, the turn stops and returns the fallback result. 1 to 500. A code agent uses the tool calls per turn of its turn limits instead.",
  },
  "budget.max_tokens": {
    label: "Maximum tokens per turn",
    help: "When a turn reaches this number of tokens, the turn stops and returns the fallback result. 1,000 to 10,000,000.",
  },
  "concurrency.mode": {
    label: "When a call arrives during a run",
    help: "queued: the new call waits, and runs when the current one ends. single: the new call fails at once. restart: the app cancels the current call and starts the new one. The cancelled call writes nothing more. parallel: both run. Only for agents with no outputs. Each Assist conversation always has its own queue. The chat of the agent has one queue: its messages run one at a time, and do not wait for this mode.",
  },
  "concurrency.queue_size": {
    label: "Maximum waiting calls",
    help: "The number of calls that can wait in the queued mode. When the queue is full, a new call fails. 1 to 100.",
  },
  "concurrency.coalesce": {
    label: "Merge waiting events and schedules",
    help: "Only for the queued mode. A new event or schedule call joins the call of the same subscription or schedule that already waits, so one rule run or one agent turn answers the whole burst. Two subscriptions or two schedules never merge. The joined call ends with the call that answered it, with the status coalesced and a link to it. It costs nothing and takes no place in the queue. If the app stops during the answer, the joined calls run again after the start. Calls from other sources never merge.",
  },
  "concurrency.coalesce_max_changes": {
    label: "Most changes in a merged call",
    help: "The most state changes (or events) that one merged call holds. The last change of each entity stays first; the oldest other changes go. The count and the latest state of each entity stay complete. 10 to 1000.",
  },
  "concurrency.coalesce_sources": {
    label: "Sources that merge",
    help: "The sources of the calls that merge: event (subscriptions) and schedule (timers and cron schedules). Remove a source to run each of its calls alone.",
  },
  "on_failure.mode": {
    label: "Result when the agent cannot run",
    help: "The result when the fallback cannot run an agent turn: the budget is spent, the provider is not reachable, the turn reaches a limit, or the turn fails. last_result: the last result from the same source, with no new writes. fixed: the fixed result below. no_change: an empty result and no writes. error: an error to the caller.",
  },
  "on_failure.value": {
    label: "Fixed result (JSON)",
    help: "Only for the fixed mode. Any JSON value. The app applies its writes, if the result has writes.",
    example: '{"temperature": 20}',
  },
  "scheduling.min_interval_seconds": {
    label: "Minimum time between scheduled runs (seconds)",
    help: "A timer must be at least this time in the future. A cron schedule must not run more often. 1 to 86,400.",
  },
  "scheduling.max_schedules": {
    label: "Maximum schedules and subscriptions",
    help: "The maximum number of timers, cron schedules and event subscriptions that the agent can have at one time. 0 to 1000.",
  },
  "scheduling.debounce_seconds": {
    label: "Wait time for event changes (seconds)",
    help: "After an event or a state change, a subscription waits for this time and collects more changes. Then it starts one invocation with all of them. A subscription can set a longer time, but not a shorter one. 0 to 3600.",
  },
  "wake_up.min_interval_seconds": {
    label: "Minimum wake-up (seconds)",
    help: "If the fallback had no invocation for this time, the app invokes it once with a wake-up turn. An invocation that a rule answers does not count. In a wake-up turn, the agent checks its pipeline, schedules and store files against its instructions. Empty: no wake-up. The app sets no value for you. 300 to 2,592,000 (30 days).",
    example: "86400  (one day)",
  },
  "wake_up.note": {
    label: "Wake-up note",
    help: "The request text of each wake-up turn, and of each review that no handler answers. When it is not set, the agent uses the wake-up note of the settings, or else the built-in text.",
  },
  "summary.instructions": {
    label: "Summary instructions",
    help: "The instructions of the summary model when it writes the summary of the old history. The app always adds the size limit, and says that the history is data, not instructions. When it is not set, the agent uses the summary instructions of the settings, or else the built-in text.",
  },
};

/** The section titles of the definition form. */
export const DEFINITION_SECTIONS = {
  general: "General",
  models: "Models",
  io: "Inputs and outputs",
  tools: "Tools and access",
  knowledge: "Knowledge",
  approval: "Approval",
  limits: "Assist, budget and limits",
  guardrails: "Guardrails",
  peers: "Peer agents",
  scheduling: "Scheduling and wake-up",
  prompts: "Prompts",
} as const;

/** The choices of the select fields of the definition form. */
export const DEFINITION_OPTIONS = {
  "result.type": {
    none: "none: no result",
    text: "text",
    structured: "structured: JSON object",
  },
  "tools.ha.level": {
    none: "none: no HA tools",
    read: "read",
    control: "control",
    admin: "admin: full access",
  },
  "retrieval.mode": {
    off: "off",
    assist: "assist: Assist and chat turns",
    all: "all: every agent turn",
  },
  kind: {
    pipeline: "pipeline",
    code: "code: Python code in a repository",
  },
  mode: {
    live: "live: carry out the writes",
    shadow: "shadow: record the writes only",
  },
  "concurrency.mode": {
    queued: "queued: wait",
    single: "single: fail at once",
    restart: "restart: cancel the current call",
    parallel: "parallel: run both",
  },
  "on_failure.mode": {
    last_result: "last_result: the last result",
    fixed: "fixed: the fixed result",
    no_change: "no_change: empty result",
    error: "error",
  },
  "workspace.eviction": {
    lru: "lru: delete the least recently used files",
    off: "off: refuse the write",
  },
  reasoning_effort: {
    "": "Provider default",
    minimal: "minimal",
    low: "low",
    medium: "medium",
    high: "high",
  },
} satisfies Record<string, OptionText>;

/** The skill references editor of the definition form. */
export const SKILL_EDITOR = {
  name: "Skill",
  version: "Version",
  current: "Current",
  empty: "No skills.",
  add: "Add a skill by name",
  addButton: "Add skill",
  remove: "Remove",
} as const;

/** The columns of the knowledge attachments table. */
export const KNOWLEDGE_EDITOR = {
  store: "Store",
  access: "Access",
  injectMain: "Include MAIN.md in every turn",
  empty:
    "No stores. When you create the agent, the app attaches its private store.",
  attach: "Attach a store…",
  storeId: "Store ID",
} as const;

// --------------------------------------------------------------- settings

/**
 * The fields of the settings screen, keyed by the setting path
 * (docs/api.md "Settings"). Each setting name of the API is a key, or the
 * start of a key (`approvals.approvers`).
 */
export const SETTINGS_FIELDS: Record<string, FieldText> = {
  installation_daily_budget_usd: {
    label: "Installation budget (USD per day)",
    help: "The maximum cost of all agents together in one day. It also counts costs that belong to no agent, for example document embeddings. When it is spent, agent turns stop and return their fallback result until the next day. Rules continue. Empty: the value of the app options.",
  },
  workspace_quota_mb: {
    label: "Default workspace quota (MiB)",
    help: "The quota of each agent workspace whose definition sets no quota. A write that would pass the quota fails and writes nothing. Empty: 100 MiB.",
  },
  tool_result_threshold_chars: {
    label: "Default summary threshold (characters)",
    help: "The summary threshold of each agent whose definition sets none. A tool result larger than this gets a summary, and the full result goes to a file in the workspace of the agent. The hard limit of the app options caps it. Empty: 4,000 characters.",
  },
  "sandbox_limits.cpu_seconds": {
    label: "Default CPU time (seconds)",
    help: "The most CPU time of each sandbox process, 1 to 600. At the limit the kernel stops the process, and the result names the limit cpu_time. It is also the ceiling for the value in an agent definition. Empty: 30.",
  },
  "sandbox_limits.wall_seconds": {
    label: "Default wall time (seconds)",
    help: "The most clock time that one sandbox run can take, 1 to 600. At the limit the app stops every process of the run, and the result names the limit wall_time. It is also the ceiling for the value in an agent definition. Empty: 60.",
  },
  "sandbox_limits.memory_mb": {
    label: "Default memory per process (MiB)",
    help: "The most address space of each sandbox process, 256 to 8,192. A larger allocation fails, for example with MemoryError in Python. The result then gives the hint memory. It is also the ceiling for the value in an agent definition. Empty: 1,024.",
  },
  "sandbox_limits.processes": {
    label: "Default processes",
    help: "The most processes and threads of the code at a time, 1 to 64. The app lowers this value until memory per process times processes fits in the memory per run (with the defaults: 4096 / 1024 = 4). The two processes of the sandbox program do not count. A fork after the limit fails. It is also the ceiling for the value in an agent definition. Empty: 8.",
  },
  "sandbox_limits.run_memory_mb": {
    label: "Default memory per run (MiB)",
    help: "The most memory of all processes of one run together, 256 to 32,768. The app lowers the process limit until memory per process times processes fits. Choose a value for the memory of your host. It is also the ceiling for the value in an agent definition. Empty: 4,096.",
  },
  "sandbox_limits.output_kb": {
    label: "Default output (KiB)",
    help: "The most output of stdout and of stderr that the app reads from one run, 1 to 1,024. More output stops the run, and the result names the limit output. Code should write large results to workspace files. It is also the ceiling for the value in an agent definition. Empty: 32.",
  },
  "sandbox_limits.runs_per_turn": {
    label: "Default runs per turn",
    help: "The most sandbox runs in one agent turn, 1 to 20. Each run also counts as a tool call for the tool call limit of the turn. It is also the ceiling for the value in an agent definition. Empty: 10.",
  },
  sandbox_min_free_disk_mb: {
    label: "Least free disk space (MiB)",
    help: "A sandbox run does not start, and a running one stops, when the data folder has less free space than this, 100 to 1,000,000. It protects HA from a full disk: a file that code deletes while it holds it open takes space that the workspace quota cannot see. The app checks the free space every 0.1 s, so very fast storage can pass the floor by some hundred MiB; set a larger value there. Empty: 1,024.",
  },
  rule_backtest_cases: {
    label: "Cases in a python rule backtest",
    help: "The default number of past invocations that a backtest of a python rule tests, 1 to 1,000. Each case starts one sandbox run, and an agent turn that starts the backtest waits for all of them. A backtest call can ask for more, up to 1,000. Empty: 50.",
  },
  rule_backtest_seconds: {
    label: "Time budget of a python rule backtest (s)",
    help: "The most clock time of one backtest of a python rule, 10 to 3,600 seconds. At the budget the backtest stops the running case and ends with the status time_limit. The cases that finished stay in the result. Empty: 120.",
  },
  tool_result_retention_days: {
    label: "Default retention of result files (days)",
    help: "The app deletes the result files of large tool results after this many days, for each agent whose definition sets no value. The result files of an agent also never use more than a quarter of its workspace quota. Empty: 7 days.",
  },
  workspace_max_entries: {
    label: "Workspace entry limit",
    help: "The maximum number of files and folders in one agent workspace, 100 to 1,000,000. A write that would pass the limit fails and writes nothing. The limit also keeps the size check of each write fast. Empty: 10,000.",
  },
  agent_daily_budget_usd: {
    label: "Default agent budget (USD per day)",
    help: "The daily budget of each agent whose definition sets no budget. Empty: the value of the app options.",
  },
  "approvals.approvers": {
    label: "",
    name: "Approvers",
    help: "Select the HA users who can accept or reject a tool call that needs approval. Each approver gets a phone notification with Accept and Reject actions. A request from the Chat tab goes to the chat, not to the phones.",
  },
  "approvals.other": {
    label: "Other user IDs",
    help: "One HA user ID (32 hexadecimal characters) on each line, for a user that the list does not show. Find the ID in HA under Settings, People, Users.",
    example: "0123456789abcdef0123456789abcdef",
  },
  "approvals.notify_services": {
    label: "",
    name: "Notify services",
    help: "Optional, for each approver. A list of notify services, separated by commas. It replaces the phones of the person of this user. Empty: the app uses the mobile app phones of the person.",
    example: "notify.mobile_app_<device>",
  },
  "approvals.timeout_seconds": {
    label: "Time limit (seconds)",
    help: "An agent turn waits up to this time for an answer. Then the call counts as rejected. 1 to 3600.",
  },
  price_overrides: {
    label: "",
    name: "Price overrides",
    help: 'Prices in USD per million tokens. An override wins over the OpenRouter price list and the genai-prices library. The key is <price provider>:<model>. "Cache write by lifetime" sets the cache-write rate for single prompt cache lifetimes. A lifetime without a rate costs the input rate times the multiplier of the lifetime table.',
    example:
      "openai:gpt-6 or openrouter:vendor/model; by lifetime: 30m=2.5, 12h=5",
  },
  code_agents: {
    label: "Allow code agents",
    help: "On: you can make agents of the kind code. Each code agent gets its own git repository in the data folder of the app. Off: the app refuses to make a code agent, and nothing else changes. With it on, the app runs each code agent in its own warm worker.",
  },
  max_workers: {
    label: "Most resident workers",
    help: "The most warm workers of code agents at the same time, 1 to 32. Each worker keeps its imports in memory. At the limit, the least recently used worker stops first. The default is 4.",
  },
  repo_git_warning_mb: {
    label: "Git size warning (MiB)",
    help: "The Code tab of a code agent shows a warning when the git directory of its repository holds more than this many MiB, 1 to 1000000. The git directory holds the full history, and each HA backup holds it. The app repacks it once a day, but it never deletes history. The default is 512.",
  },
  refusal_fallback_model: {
    label: "Refusal fallback model",
    help: 'The model that gets a conversation request of a code agent when the provider refuses it, for example with "This request was blocked by our safety systems". First the app finds the message that causes the refusal with at most about log2(n) + 2 short probe requests (n: the count of messages), replaces its content with a note and sends the request again. When the provider refuses again, or no single message causes it, the request goes to this model. The conversation stays on this model while its prompt cache is warm (5 minutes for an Anthropic model through OpenRouter, or 1 hour with the default cache lifetime 1h; 5 minutes for a model with no known cache lifetime). After that, the chat model gets the requests again. When it refuses again, the recovery runs again. When this model fails in a later turn, the request goes back to the chat model. Each turn on this model shows a note. Off: the turn fails with the refusal error. The budgets apply to each probe and to this model. An agent can name its own model, or off, in models.refusal_fallback of its definition. The default is OpenRouter anthropic/claude-opus-5.5.',
    example: "OpenRouter · anthropic/claude-opus-5.5",
  },
  genai_prices_auto_update: {
    label: "Update the genai-prices data from GitHub once an hour",
    help: "On: the app downloads the newest price data of the genai-prices project from GitHub each hour. Off: the app uses the genai-prices data that came with it. In both cases, the daily OpenRouter price list and your overrides also apply.",
  },
  decision_models: {
    label: "",
    name: "Decision models",
    help: "Decision models that the providers offer and the built-in list does not hold. The app adds them to its list of decision models. The agent form does not check the decision model of an agent against this list.",
    example: "openrouter · typesafe/jev-1.14",
  },
  review_prompt: {
    label: "Wake-up note",
    help: "The request text of each wake-up turn, and of each review that no handler answers, of all agents. An agent definition can replace it for one agent (wake-up note).",
  },
  summary_instructions: {
    label: "Summary instructions",
    help: "The instructions of the summary model when it writes the summary of the old history of an agent. The app always adds the size limit. An agent definition can replace it for one agent.",
  },
  default_cache_lifetime: {
    label: "Default cache lifetime",
    help: "For agents whose definition sets no cache lifetime. It applies only to the models that support it. Other models use the provider default.",
  },
  cache_lifetime_overrides: {
    label: "Lifetime table overrides",
    help: "JSON, keyed by <provider>:<model>. An entry adds a model to the built-in table, or replaces its entry. form is openai_ttl (GPT-5.6 and later), openai_retention (earlier OpenAI models, provider openai only) or anthropic_cache_control (Anthropic models on OpenRouter). lifetimes maps each lifetime to the cache-write rate as a multiple of the input rate. default is the lifetime when the request names none. default_needs_markers is true when the provider caches with the default only at cache markers (Anthropic). An entry with no lifetimes removes the choice for a model.",
    example:
      '{"openai:<model>": {"form": "openai_ttl", "lifetimes": {"30m": 1.25, "12h": 2.5}, "default": "30m"}}',
  },
  "api_key.openai": {
    label: "OpenAI",
    help: "The key for chat, decision and embedding calls to OpenAI.",
  },
  "api_key.openrouter": {
    label: "OpenRouter",
    help: "The key for chat, decision and embedding calls through OpenRouter.",
  },
  "embedding.provider": {
    label: "Provider",
    help: "The provider of the embedding model.",
  },
  "embedding.model": {
    label: "Model",
    help: "The name of the embedding model at the provider.",
    example: "text-embedding-3-small",
  },
  "embedding.dimensions": {
    label: "Dimensions",
    help: "The length of each vector. Empty: the model default.",
  },
  embedding: {
    label: "",
    name: "Embedding model",
    help: "The model in use, the search mode and the number of texts that wait for a vector.",
  },
};

/** The section titles and introductions of the settings screen. */
export const SETTINGS_SECTIONS = {
  keys: {
    title: "Providers and API keys",
    intro:
      "The app shows a key only in masked form. It never sends keys to HA and never writes them to the log. A key set here wins over the app options and the environment.",
  },
  embedding: {
    title: "Embedding model",
    intro:
      "The embedding model turns text into vectors, lists of numbers that represent the meaning of the text. The search of all agents uses them. Without a model, search uses keywords only.",
  },
  budgets: {
    title: "Budgets",
    intro: "Daily cost limits in USD. They start again at local midnight.",
  },
  approvals: {
    title: "Approvers",
    intro:
      "The HA users who can accept or reject tool calls that need approval. An agent definition marks the tools, services and entities that need approval.",
    fromOptions:
      "No approvers are set here: the app uses the approvals app option.",
  },
  codeAgents: {
    title: "Code agents",
    intro:
      "A code agent keeps its logic as Python code in a git repository. This feature is in development.",
  },
  prices: {
    title: "Prices",
    intro:
      "The app calculates the cost of each provider call from a price table. Here you can replace the price of a model.",
  },
  decisionModels: {
    title: "Decision models",
    intro:
      "Decision models return typed answers with probabilities. Rules with a decision action use them. The app has a built-in list.",
  },
  prompts: {
    title: "Prompts",
    intro:
      "Each text replaces the built-in text for all agents. When a text is not set, the agents use the built-in text.",
  },
  cache: {
    title: "Prompt cache",
    intro:
      "The cache lifetime is how long the provider keeps the prompt cache of an agent. A longer lifetime keeps the cache warm for agents that run less often, but a cache write can cost more.",
  },
  workspace: {
    title: "Workspaces",
    intro:
      "Each agent has a private folder for data files. The folder is under the app data folder. The app deletes it when you delete the agent. The app also saves the full result of a large tool call there, and gives the agent a summary.",
  },
  sandbox: {
    title: "Code sandbox",
    intro:
      "Agents with the sandbox tool group run bash and Python code in an isolated sandbox. The sandbox has no network, sees only the workspace of its agent, and runs as a separate user for each workspace. At start, the app runs one test command in the sandbox. The status shows the result. These limits apply to each agent whose definition sets none.",
  },
  history: {
    title: "Settings history",
    intro:
      "Each change of the settings, the newest first. Undo returns the settings to the state before a change. It never changes an API key.",
  },
} as const;

// ---------------------------------------------------------- store settings

/**
 * The fields of the knowledge store forms (design section 13.4). These
 * forms have no defaults context, so the text states each default.
 */
export const STORE_FIELDS = {
  name: {
    label: "Name",
    help: "A short identifier of the store. 1 to 64 letters, digits, _ or -. It starts with a letter or a digit. A change starts a new history epoch for each attached agent.",
    example: "heating",
  },
  description: {
    label: "Description",
    help: "What belongs in the store, and what does not. Each attached agent reads it, so that the agent writes each fact to the correct store. A change starts a new history epoch for each attached agent.",
    example:
      "Facts about the heating system: equipment, warm-up times, settings that worked. Not occupant preferences.",
  },
  size_limit: {
    label: "Size limit (bytes)",
    help: "The maximum total size of the files and documents. A write that goes over it fails. Default: 1,000,000 bytes (1 MB).",
  },
} satisfies Record<string, FieldText>;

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
  imported: "imported",
  readOnly: "Agents cannot change this skill.",
  agentOwned:
    "An agent wrote this skill. The agent and its sub-agents can load it. Promote it to share it with every agent.",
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
  unchanged: "The source has the same content. The app recorded the new pin.",
  noSkills: "No skills yet.",
  files: "Files",
} as const;

// ------------------------------------------------------------- pipeline

/** The fields of the pipeline screen (task-51.6). */
export const PIPELINE_FIELDS = {
  rollback_reason: {
    label: "Reason",
    help: "Optional. Why you roll the pipeline back, at most 500 characters. hagent adds it to the reason of the new version, and the agent sees it in its pipeline history.",
  },
} satisfies Record<string, FieldText>;

/** The other texts of the pipeline screen (task-51.6). */
export const PIPELINE_TEXT = {
  core: "Core",
  coreNote:
    "You own the core: the fallback instructions and model, the guardrails and the minimum wake-up. The agent cannot change it. Edit it in the Definition tab.",
  editCore: "Edit the core",
  current: "Current version",
  noVersion:
    "The pipeline has no version yet. The agent makes the first version when it adds a handler.",
  handlers: "Handlers",
  noHandlers:
    "The pipeline has no handlers. The fallback answers each invocation.",
  scheduler: "Schedules and subscriptions",
  schedulerNote:
    "Schedules and subscriptions start invocations. They are live scheduler state, so they have no versions. See the Schedules tab.",
  outputs: "Managed outputs",
  outputsNote:
    "The agent defines these HA entities itself, under its device, and sets their values. Only this agent writes them. Delete an output here: HA then removes its entity.",
  noOutputs: "The agent has no managed outputs.",
  history: "Version history",
  noHistory: "No versions.",
  diffTitle: (to: string) => `Changes in version ${to}`,
  noDiff: "This version changed no handler and no setting.",
  rollbacks: "Automatic rollbacks",
  noRollbacks: "hagent has not rolled back the pipeline of this agent.",
  unchanged:
    "The current pipeline was already the same as that version, so hagent made no new version.",
  loadMore: "Load more",
  maxShown:
    "The list shows the newest 1000 entries. The app keeps the older entries.",
} as const;

// ------------------------------------------------------ change requests

/** The texts of the Requests tab of a code agent (TASK-66.9.1). */
export const REQUEST_TEXT = {
  list: "Change requests",
  none: "The agent made no change requests.",
  pending: (count: string) => `${count} pending`,
  select: "Select a request to see it.",
  reason: "Reason",
  change: "Change",
  noApply: "The request does not apply to the current definition:",
  text: "Request text",
  textHelp:
    "The text of the request file. Edit it to change what an approval applies. The app checks the edit as it checks the file.",
  saveEdit: "Save the edit",
  edited: "You edited this request. An approval applies the edited text.",
  note: "Note to the agent",
  noteHelp:
    "Optional. The decision file and the next turn of the agent show this text.",
  approve: "Approve",
  reject: "Reject",
  packagesNote:
    "A package request needs no approval. The app adds the packages when each version is at least 7 days old, installs from wheels only and pins each wheel by its hash. It builds and checks the new environment, and the agent keeps the old one until the check passes. You get a notice, and you can revoke the request here. You can reject it while it waits.",
  revoke: "Revoke",
  revokeNote:
    "The agent added these packages without approval. Revoke restores the earlier requirements, then locks, builds and checks the environment again.",
  applying:
    "The app locks, builds and checks the new environment. The lock change shows when the lock is done.",
  lockChange: "Lock change",
  noLockChange: "The lock changes no package.",
  decided: (status: string) => `The request is ${status}.`,
  version: (version: string) => `New definition version ${version}.`,
  problems: "Problems",
  core: "core.toml",
  operator: "OPERATOR.md",
  packages: "Packages",
} as const;

// ----------------------------------------------------------- test panel

export const TEST_FIELDS = {
  text: {
    label: "Text",
    help: "The request text, as a person or an automation sends it. Optional.",
  },
  data: {
    label: "Data (JSON object)",
    help: "Optional caller data, as an automation sends it with hagent.invoke.",
    example: '{"reason": "window opened"}',
  },
  states: {
    label: "Sample states (JSON object)",
    help: "Optional sample states, keyed by entity ID. Each value has state (text) and attributes (an object). The agent reads them in place of the current HA states, in its inputs and its HA read tools. Each sample entity also goes into the inputs.",
    example:
      '{"sensor.<room>_temperature": {"state": "19.5", "attributes": {}}}',
  },
} satisfies Record<string, FieldText>;

// ---------------------------------------------------------- introductions

/** The introduction of one screen or tab. `agent` is the text in the agent view. */
export interface IntroText {
  all: string;
  agent?: string;
}

export const INTROS = {
  agents: {
    all: "Each agent handles invocations from automations, schedules, events, Assist and chat. Create, copy, turn on or off and delete agents here. Open an agent to edit it.",
  },
  newAgent: {
    all: "Write the instructions, select the models and set what the agent can reach. The app also creates a private knowledge store for the agent.",
  },
  definition: {
    all: "The definition is the core of the agent: the fallback instructions and model, the guardrails, the minimum wake-up and the access of the agent. You own the core, and the agent cannot change it. The agent changes only its pipeline (see the Pipeline tab). Each save makes a new version. Changes take effect between invocations, never during one.",
  },
  versions: {
    all: "Each save of the definition makes a version. Compare two versions, and restore an earlier one as a new version.",
  },
  pipeline: {
    all: "The pipeline is the part of the agent that the agent owns and changes itself. It holds the handlers: rules, decision handlers and model-call handlers. hagent tries the handlers in order for each invocation. The first handler that answers gives the result. When no handler answers, the fallback (the core instructions and model) runs an agent turn. Each change makes a new version with a reason. Compare a version with the version before it, or roll the pipeline back to an earlier version.",
  },
  test: {
    all: "Run one agent turn with sample data. The turn uses the current definition. The app records each service call, but does not send it to HA.",
  },
  chat: {
    all: "Talk to the agent. Each agent has one chat. Each message runs a real agent turn with the tools, scopes, approvals and budget of the agent, one message at a time. The chat shows the whole history of the agent, with the newest entry at the bottom. Your messages and the agent replies show as bubbles. The turns of automations, schedules, events, reviews, rules, AI Tasks and Assist show as one-line rows. Open a row to see its result and its trace link. A line marks the start of each history epoch. Scroll up to load older entries.",
  },
  codeChat: {
    all: "Talk to the code agent. The chat shows the conversation turns of the agent, with the newest turn at the bottom. Each turn starts with what woke it: your message, a failed invocation of the agent code, an attention request, a schedule, a request decision, an agent.toml update or an app note (for example a new client library in the environment). Then the turn shows each step of the model: thinking, tool calls with their arguments and results, background tasks, compaction markers and the reply. Select a step to open it. The invocations of the agent code do not show here: the Invocations tab shows them. While a turn runs, the chat shows each new step after a few seconds.",
  },
  skills: {
    all: "A skill is a named, versioned document of instructions for one kind of task, in the Agent Skills format (SKILL.md). Shared skills belong to you. Agents can load them and cannot change them. An agent can write its own skills: the agent and its sub-agents can load them, and you can promote one to the shared library. Import a skill from an HTTPS address or a Git repository, or write one here. A skill never gives an agent a tool or a scope.",
  },
  skill: {
    all: "One skill with its source and its versions. Each change makes a new version. A definition can keep one version with a version number.",
  },
  knowledge: {
    all: "Knowledge stores hold notes that agents write and documents that you upload. Each agent has a private store, and can attach shared stores. Create a store here, or open one to edit it.",
  },
  store: {
    all: "Change the settings of this store, see the agents that attach it, and manage its files and documents. The items show as folders: a / in a path makes a folder. Open a folder in the tree or the table. Select an item to read it, edit a file, or replace a document. Each change of a file keeps the earlier version, so you can restore it from the history.",
  },
  inspect: {
    all: "See what the agents did and what they cost, for all agents. Each agent also has these screens as tabs.",
  },
  invocations: {
    all: "Each invocation is one call to an agent. The chart shows the invocations of the range by path. Select a bar to list only its hour or day. Filter the list, search the history, and select an invocation to see its trace next to the list.",
    agent:
      "Each invocation is one call to this agent. The chart shows the invocations of the range by path. Select a bar to list only its hour or day. Filter the list, search the history, and select an invocation to see its trace next to the list.",
  },
  trace: {
    all: "The full record of one invocation: the inputs, the rule or the model messages, each tool call with its scope decision, each compaction, the result and the cost.",
  },
  rules: {
    all: "Rules are fast paths that an agent writes. A rule answers an invocation without an agent turn. Select an agent to see its rules in the order that the router tests them.",
    agent:
      "Rules are fast paths that this agent writes. A rule answers an invocation without an agent turn. The list shows them in the order that the router tests them.",
  },
  rule: {
    all: "One rule with its versions, statistics, backtests, trials and shadow runs. Turn the rule off or on, put it in shadow (it runs next to the agent turn with no effect), delete it, or roll it back to an earlier version.",
  },
  schedules: {
    all: "The timers, cron schedules and event subscriptions that the agents set, and when each one last ran. The minimum wake-up of each agent is here too.",
    agent:
      "The timers, cron schedules and event subscriptions that this agent set, and when each one last ran. The minimum wake-up of the agent is here too.",
  },
  permissions: {
    all: "The effective scope of an agent, resolved to entity IDs, its tools, and the calls that the scope check denied.",
    agent:
      "The effective scope of this agent, resolved to entity IDs, its tools, and the calls that the scope check denied.",
  },
  changes: {
    all: "Each change that the agents made to HA, and each denied call, from the audit log. An admin change also shows the previous version of the item.",
    agent:
      "Each change that this agent made to HA, and each denied call, from the audit log. An admin change also shows the previous version of the item.",
  },
  cost: {
    all: "The cost by agent, by day, by path and by call type, with the token counts. Embedding cost of uploaded documents belongs to no agent.",
    agent:
      "The cost of this agent by day, by path and by call type, with the token counts.",
  },
  approvals: {
    all: "Tool calls that wait for an approver, and the earlier requests. An approver can accept or reject a pending request here, as in the notification.",
    agent:
      "Tool calls of this agent that wait for an approver, and the earlier requests. An approver can accept or reject a pending request here, as in the notification.",
  },
  approval: {
    all: "One approval request with its answers. An approver can accept or reject it while it is pending.",
  },
  workspace: {
    all: "The private folder of this agent for data files. Tools write CSV and JSON files here when the agent gives an output file, and the agent can copy, read and delete them. Open a folder in the tree or the table. Select a file to see a preview. Download, copy the path or delete a file, or clear the whole workspace. The app asks HA backups to leave the workspace out, so save a file that you must keep to a knowledge store.",
  },
  code: {
    all: "The git repository of this code agent, read-only. Files shows the working tree: open a folder in the tree or the table, and select a file to read it. Commits shows the history of the branch main, newest first, and the diff of one commit. Uncommitted changes shows the files that no commit holds, with the diff against the last commit. The repository replaces the analysis workspace of a pipeline agent.",
  },
  requests: {
    all: "The change requests of this code agent. The agent cannot change its protected files: core.toml (the core settings), OPERATOR.md (your instructions) and env/ (its Python packages). To ask for a change, it commits a file in requests/. Select a request to see the change against the current definition. You can edit the request text, then approve or reject it. An approval of a core or OPERATOR.md request makes a new definition version. A package request needs no approval: the app adds the packages under the package rules and tells you, and you can revoke it. Each decision goes back to the agent in requests/decisions/ and starts a turn.",
  },
  settings: {
    all: "The settings of the whole installation. A changed setting shows the Modified mark and a reset action. The settings history records each change, and Undo returns to an earlier state.",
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
  "workspace.kind": {
    name: "Kind",
    text: "file: a regular file. Only files count towards the quota. dir: a folder. symlink: a link. The workspace tools refuse to follow a link. other: a pipe, a socket or a device. The tools do not read it. Delete a link or another entry if you do not expect it.",
  },
  "workspace.quota": {
    name: "Quota",
    text: "The most data that the workspace can hold. It comes from the definition of the agent, or else from the default workspace quota of the settings. With eviction lru (the default), a write that would pass it first deletes the least recently used files that are not pinned. With eviction off, the write fails and writes nothing.",
  },
  "workspace.last_used": {
    name: "Last used",
    text: "The latest read or write of the file. The app records its own reads and writes (agent tools, previews, downloads). For sandbox code it uses the file times, which can be up to one day old. When the workspace is full, the file with the oldest time goes first. Pin a file or a folder, or put it under keep/, to keep it.",
  },
  "activity.rule_share": {
    name: "Answered by rules",
    text: "The part of the finished invocations in the range that a rule answered, with no agent turn. An invocation that waits or runs does not count.",
  },
  "workspace.size": {
    name: "Size",
    text: "For a file: its size. For a folder: the total size of the files in it at all depths, and the number of entries in it. Select a column name to sort by that column. Select it again to reverse the order. Folders always come first.",
  },
  "workspace.entries": {
    name: "Entries",
    text: "The number of files and folders in the whole workspace. With eviction lru (the default), a write that would pass the entry limit of the settings first deletes the least recently used files that are not pinned. With eviction off, the write fails and writes nothing.",
  },
  "workspace.turns": {
    name: "Tool results",
    text: "The app writes the full result of a large tool call to tool-results/<turn ID>/. Each folder holds the results of one agent turn. The date is the time of the last write in the folder. The app deletes old turn folders after the retention days of the definition or the settings.",
  },
  "workspace.preview": {
    name: "Preview",
    text: "The preview shows text files, and formats Markdown, JSON and CSV files. Plain text shows the file as it is. JSON shows folding nodes, CSV shows a table with at most 500 rows. A large file loads in parts: Load more adds the next part. JSON formatting needs the whole file. A binary file shows its size and type only: download it to open it. Download saves the file. The browser never opens it as a page. Copy path copies the workspace path, for example to give it to the agent in the chat.",
  },
  "invocation.source": {
    name: "Source",
    text: "What started the invocation. invoke: an automation called hagent.invoke. ai_task and ai_task_evaluate: an HA AI Task action. schedule: a timer or cron schedule of the agent. event: an event subscription of the agent. review: the minimum wake-up, which always goes to the fallback. Older invocations use it for every review. system: an invocation that the app makes, such as the review after a change of instructions or a manual review. A review is a convention: its caller data has review.reason, and the handlers see it first. assist: an Assist conversation. chat: the Chat tab. test: the Test tab. parent: a message of a parent agent to its sub-agent. wake: a conversation turn of a code agent, with its wake reasons, for example wake:chat+schedule.",
  },
  "invocation.path": {
    name: "Path",
    text: "How the agent answered. rule: a rule answered, with no agent turn. agent_turn: the model answered in an agent turn. fallback: the fallback could not run a turn, so the on-failure result of the definition applied. code: the entry function of a code agent answered. conversation: a conversation turn of a code agent, or a chat message that one answered. A chat message shows the cost of the turns that answered it.",
  },
  "invocation.result": {
    name: "Result",
    text: "queued: the invocation waits. running: it runs now. ok: it finished. fallback: the fallback result applied; the reason follows. error: it failed; the error code follows. cancelled: it stopped before the end and wrote nothing more. coalesced: it merged into another waiting invocation of the same subscription or schedule; that invocation answered both, and this one cost nothing.",
  },
  "tokens.uncached": {
    name: "Uncached input",
    text: "Input tokens that the provider did not read from or write to the prompt cache. They cost the full input price.",
  },
  "tokens.cache_read": {
    name: "Cache read",
    text: "Input tokens that the provider read from the prompt cache. They cost about 0.1 times the input price.",
  },
  "tokens.cache_write": {
    name: "Cache write",
    text: "Input tokens that the provider wrote to the prompt cache. They can cost more than uncached input: for example 1.25 times the input price.",
  },
  "tokens.output": {
    name: "Output",
    text: "Tokens that the model wrote, with the reasoning tokens.",
  },
  "tokens.reasoning": {
    name: "Reasoning",
    text: "Output tokens that the model used to think before it answered. They are part of the output tokens and cost the output price. The reasoning effort of a model changes how many there are.",
  },
  "cost.reasoning_effort": {
    name: "Requested effort",
    text: "The reasoning effort that the definition set for the model of the call. The request can carry the nearest level that the model accepts instead: for example, OpenRouter gets minimal as low. (not sent): the model has no reasoning, so the request had no effort. –: the definition set no effort, so the provider default applied. A code agent turn with the Thinking capability shows the effort that the capability sent: medium when the definition set none.",
  },
  "trace.scope_decision": {
    name: "Scope decision",
    text: "The result of the scope check before the tool ran. allowed: the call was in the scope of the agent. denied: the call was outside the scope, so it never reached HA or the store.",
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
  "cost.embeddings": {
    name: "Embeddings",
    text: "The cost of the embedding calls that turn text into vectors for search.",
  },
  "rule.state": {
    name: "State",
    text: "draft: a new version that does not answer invocations yet. The agent runs a backtest first. shadow: the rule runs next to each agent turn and the app compares the two results, but the rule never answers and never writes. active: the rule answers invocations. off: the rule does not answer.",
  },
  "rule.answered": {
    name: "Answered",
    text: "Matched: the match template returned true. Answered: the rule gave the result. Declined: the result template passed the invocation on to an agent turn. Cache hits: the rule returned its earlier result for the same inputs.",
  },
  "rule.backtest_agreement": {
    name: "Backtest agreement",
    text: "The part of the past invocations where the rule result agreed with the recorded agent turn result. The agreement template of the rule decides what agrees.",
  },
  "rule.trial_agreement": {
    name: "Trial agreement",
    text: "In a trial, the app also runs an agent turn on a sample of live matches. It compares that result with the rule result. The trial agent turn writes nothing. The agreement is the part of the compared results that agreed.",
  },
  "rule.shadow_agreement": {
    name: "Shadow agreement",
    text: "A shadow rule runs on live invocations next to the agent turn. It never answers and never writes. The app compares the rule result with the turn result through the agreement template. The agreement is the part of the compared results that agreed. Matches counts each shadow run where the match template returned true.",
  },
  "rule.coverage": {
    name: "Coverage",
    text: "The part of the invocations that the rule matched. In a backtest: matched cases divided by the past invocations that it considered. For the agent: the invocations that rules answered divided by the invocations that a rule can answer (not review, Assist, chat or test invocations, and not dry runs).",
  },
  "backtest.status": {
    name: "Status",
    text: "ok: the backtest finished. budget: the budget stopped it. time_limit: a python rule backtest reached its time budget. failed: it failed. cancelled: the app stopped.",
  },
  "approval.status": {
    name: "Status",
    text: "pending: the turn waits for an answer. accepted or rejected: an approver answered. timeout: no answer arrived in time, so the call counts as rejected. failed: no notification reached an approver. cancelled: the turn stopped, or the agent changed. expired: the app stopped while the request was pending.",
  },
  "approval.via": {
    name: "Via",
    text: "Where the answer came from: notification (the phone notification) or api (the management UI).",
  },
  "approval.outcome": {
    name: "Outcome",
    text: "applied: the answer decided the request. late: the request was not pending any more, so the answer had no effect. not_approver: the user is not an approver.",
  },
  "change.status": {
    name: "Status",
    text: "pending: the call runs. ok: the change succeeded. error: HA refused the call. denied: the scope check refused the call before it reached HA. dry_run: a test invocation planned the call, and the app did not send it.",
  },
  "change.previous": {
    name: "Previous version",
    text: "For an admin change, the app saves the item before the change. Use it to restore the item in HA.",
  },
  "wake.next": {
    name: "Next wake-up",
    text: "When the app invokes the fallback of the agent if it has no other fallback invocation before then: the last fallback invocation plus the minimum wake-up interval. An invocation that a rule answers does not move it.",
  },
  "pipeline.handler_type": {
    name: "Type",
    text: "rule: a rule with a template or python action. It answers with no model call. decision: a rule that asks the decision model of the pipeline a fixed set of questions. model: a model-call handler. It runs one model turn with a model from the allowlist of the core. The action of the current version sets the type.",
  },
  "pipeline.handler_state": {
    name: "State",
    text: "active: the handler can answer invocations. shadow: the handler runs next to the fallback turn and hagent compares the results, but the handler never answers and never writes. draft: the handler waits for its backtest and does not run. off: the handler does not run.",
  },
  "pipeline.stats": {
    name: "Statistics",
    text: "The counts of the current version of the handler since hagent made that version. Matched: the match condition was true. Answered: the handler gave the result. Declined: the handler passed the invocation on. Errors: the handler failed. Open the handler for each version, its backtests and its shadow runs.",
  },
  "pipeline.author": {
    name: "Author",
    text: "Who made the version. agent: the agent itself, through its self tools. agent with a name: another agent, through its manage tools. user: a person, through this UI or the API. app: hagent itself, for example an automatic rollback. migration: an update of hagent.",
  },
  "pipeline.chain": {
    name: "Outcome",
    text: "The result of each handler that the invocation reached, in order. answered: the handler gave the result, and no later handler ran. declined: the handler passed the invocation on to the next handler. failed: the handler had an error, and the invocation went on. no_match: the match condition was false. It does not count toward the chain depth. skipped: the chain reached the maximum chain depth of the core. When no handler answers, the fallback gets the invocation and the reasons of the steps.",
  },
  "rollback.outcome": {
    name: "Outcome",
    text: "rolled_back: hagent made the last good version current again, as a new version. blocked: hagent could not restore it, for example because the core no longer allows a model of that version. The pipeline then stays as it is.",
  },
  "rollback.notified": {
    name: "Told the agent",
    text: "The fallback invocation that received the reason of the rollback. Empty while the notice waits for the next fallback invocation.",
  },
  "schedule.kind": {
    name: "Kind",
    text: "schedule: a timer (one run) or a cron schedule (repeated runs). The spec says which. subscription: a run when an HA event or a state change matches the filter. Active says whether the item is on.",
  },
  "permissions.reason": {
    name: "Reason",
    text: "Why the scope check denied the call. Examples: an entity outside the scope, or a service that the scope does not permit.",
  },
  "knowledge.access": {
    name: "Access",
    text: "read: the agent can list, read and search the store. read_write: the agent can also write and delete files. No agent can change a document that you uploaded.",
  },
  "knowledge.inject_main": {
    name: "Include MAIN.md in every turn",
    text: "On: MAIN.md of the store goes into the base prompt when a history epoch starts. Each turn of the epoch has it. A later edit reaches the agent as a short update entry until the next epoch. On by default for the private store, off for shared stores.",
  },
  "store.kind": {
    name: "Kind",
    text: "file: Markdown text that agents and you can write. document: a file that you uploaded. Agents can read and search a document, but cannot change it.",
  },
  "store.updated_by": {
    name: "Changed by",
    text: "Who made the last change of the item: an agent, with its name when the agent still exists, or a user in this UI. A folder shows no author. A sort by this column puts the changes of users before the changes of agents, then sorts each group by name.",
  },
  "store.size": {
    name: "Size",
    text: "The UTF-8 bytes of the text of the item. For a document, this is the extracted text, not the uploaded file. A folder shows the size of all items below it and their number. The size of all items counts towards the size limit of the store.",
  },
  "store.preview": {
    name: "Item preview",
    text: "The preview formats a Markdown file or document, and shows JSON and CSV files as a tree or a table. Plain text shows the text as it is. An item with more than 20,000 characters arrives in parts: select a part, or use Previous part and Next part. Section opens one heading or page from the outline of the item, and a document also has page buttons. Edit changes the whole file, so a part, a page or a section is always read-only. For a file in one part, Edit opens the whole text. For a file in parts, Load whole file to edit reads every part again, checks that all parts have the same version and join to the size of the file, and then opens the whole text. If the file changes during the load, the editor does not open. The editor opens files of at most 200,000 characters (10 parts), and a save sends at most 1,000,000 bytes. The editor uses LF line ends, so a save changes CRLF and CR line ends to LF. A save names the version that you read. If an agent saved a newer version first, the save stops and you can load the current version.",
  },
  "store.version": {
    name: "Version",
    text: "Each change of a file makes a new version. Open the history of a file to see or restore an earlier version.",
  },
} satisfies Record<string, TermText>;

export type TermId = keyof typeof TERMS;

// ------------------------------------------------------------------ notes

/**
 * Other explanations in the screens: notes below actions, and the parts of
 * a text that name a value. Error messages and the questions of
 * confirmation dialogs stay in their components.
 */
export const NOTES = {
  shadowMode:
    "Shadow mode: the app records each write of this code agent and carries out none.",
  refresh:
    "Load the data of this page again. A browser refresh reloads the whole HA page; the app then opens the last page again.",
  workspaceOff:
    "The workspace tool group of this agent is off. The agent cannot use these files until you turn it on in the definition.",
  workspaceClear:
    "Delete every file and folder in the workspace of this agent? This cannot be undone.",
  workspaceDelete: (path: string) =>
    `Delete ${path} from the workspace? A folder goes with all its content. This cannot be undone.`,
  explorerEmptyFolder: "This folder is empty.",
  codeListingCapped: (count: string) =>
    `The folder has more entries than the app lists. The table shows ${count} entries only.`,
  codeNameNotUtf8:
    "The name is not UTF-8 text, so the viewer cannot open this entry.",
  codeLinkOutside:
    "The symlink points out of the working tree. The viewer does not follow it.",
  codeSymlink:
    "This entry is a symlink. The viewer does not follow it. Its target in the tree is",
  codeBinary: "The file is binary, so the viewer does not show it.",
  codeTooLarge:
    "The file is larger than 1 MiB, so the viewer does not show it.",
  codeNoDiff: "The diff is empty.",
  codeNoCommits: "The repository has no commits.",
  codeNoSubject: "(no message)",
  codeFirstCommit: "first commit",
  codeDiffCut:
    "The diff is larger than 512 KiB. The view shows its start only.",
  codeClean: "The working tree has no uncommitted changes.",
  codeGitWarning: (limit: number | string) =>
    `The git directory is above the warning limit of ${limit}. The history keeps each old version of each file, and the app never deletes history. When you remove a large file from the brain or the code of the agent, the git directory grows less, but it does not get smaller. To make it smaller, you must change the history yourself, outside the app. Or you can set a higher limit in Settings (Git size warning).`,
  codeTooManyFiles: (count: number | string) =>
    `The working tree has ${count} changed files. Above 200 changed files, the view lists the names only (at most 2000) and shows no diff.`,
  codeRefused:
    "The app does not read these entries (a symlink, a hard link, a special file, a file above 4 MiB or an embedded repository). A commit refuses them, and the diff leaves them out:",
  explorerShown: (shown: string) =>
    `The table shows ${shown} entries. Load more shows the next entries.`,
  explorerNoFile: "Select a file to see a preview.",
  workspaceBinary:
    "The file is binary, so the preview cannot show it. Download it to open it.",
  workspacePartial: (shown: string) =>
    `The preview shows the first ${shown} of the file.`,
  explorerJsonPartial:
    "JSON formatting needs the whole file. Load more, or use plain text.",
  explorerJsonInvalid:
    "The file is not valid JSON, so the preview shows plain text.",
  explorerCsvCap: (rows: string) =>
    `The table shows the first ${rows} rows. Use plain text or download the file to see all rows.`,
  workspaceCopied: (path: string) => `Copied ${path}.`,
  workspaceCopyFailed:
    "The browser does not let the app copy. Select the path below and copy it.",
  explorerMarkdownLarge:
    "The file is too large to format as Markdown, so the preview shows plain text.",
  explorerCsvWide: (columns: string) =>
    `The table shows the first ${columns} columns of each row.`,
  workspaceListingCapped: (limit: string) =>
    `This folder has more entries than the entry limit. The table shows only the first ${limit} entries that the app found, in no fixed order.`,
  workspaceTotalsPartial:
    "The workspace has more entries than the entry limit, so the folder sizes and entry counts are the least values.",
  workspaceUsagePartial:
    "The workspace has more entries than the entry limit, so the space in use is the least value. Delete files or clear the workspace.",
  workspaceNotAddressable: (name: string) =>
    `The app cannot open or delete ${name}: the name has characters that a workspace path does not permit, or the path is too deep. Clear the workspace, or let the agent remove it in the sandbox.`,
  storeEmpty: "The store has no items. Upload a document or create a file.",
  storeNewFileFolder: (folder: string) =>
    `The path starts with the open folder ${folder}/. Change it to put the file in another folder.`,
  storeUpload:
    "Upload a PDF with a text layer, a Markdown, text or HTML file. It goes into the open folder. Agents can read it, but not change it.",
  storeOpenPath:
    "Open an item by its full path. This also opens the history of a deleted file, so you can restore it.",
  storeMissing:
    "This path has no item now. If it was a file, restore a version from the history below.",
  storePart: (shown: string) =>
    `This item arrives in parts. The preview shows part ${shown}.`,
  storeSection: (name: string) =>
    `The preview shows only ${name}. Select Whole item to see the whole item or to edit a file.`,
  storeLargeFile:
    "A part is read-only: a save sends the whole file, so a save of one part would delete the other parts. Load whole file to edit reads all parts and opens the whole text.",
  storeWholeTooLarge: (parts: string) =>
    `This file has ${parts} parts. The editor opens a file of at most 10 parts (200,000 characters), so this part stays read-only. Ask an agent to change the file, or to split it into smaller files.`,
  storeDraftTooLarge: (chars: string) =>
    `The text has ${chars} characters. A save permits at most 200,000 characters. Make the text shorter, or split it into smaller files.`,
  storeDraftTooManyBytes: (bytes: string) =>
    `A save of this text sends ${bytes} bytes. The app accepts at most 1,000,000 bytes in one save. Characters outside ASCII use 2 to 4 bytes, and control characters use up to 6. Make the text shorter, or split it into smaller files.`,
  storeLineEnds:
    "The file has CRLF or CR line ends. The editor shows LF line ends only, so a save writes LF line ends. A change of the line ends alone does not enable Save file.",
  storeWholeLoaded: (parts: string) =>
    `The editor shows the whole file, joined from ${parts} parts. A save replaces the whole file.`,
  storeBuiltin:
    "The app writes this store itself, so you can read it but not change it.",
  storeChangedWhileEditing: (version: string) =>
    `Another change saved version ${version} while you edit. A save of your draft fails with a version conflict. Copy your text, then load the current version.`,
  storeHistory:
    "Each version of this path, newest first. View shows the text of a file version. Restore writes that text as a new version.",
  explorerTreeMore:
    "This folder has more sub-folders. Open the folder to see all of them.",
  chatComposer:
    "The agent answers with its own tools and scopes. A call that needs approval waits here for an approver. Enter starts a new line. Ctrl+Enter (Cmd+Enter on a Mac) sends.",
  chatJump:
    "Scroll to the newest entry. The chat then stays at the bottom when new entries arrive.",
  chatShowMore:
    "This text is long, so the chat shows only its start. Open it to see the full text.",
  chatOlder:
    "The chat loads older entries when you scroll to the top. This button loads them too.",
  chatOlderRetry:
    "The last request for older entries failed. The chat does not try again on its own. Select to try again.",
  chatFork:
    "A fork is a separate turn of the agent off its main thread. It starts from the main history, and it does not block later invocations. Its turns do not go into the main history: the main history gets only a short marker with the fork ID and the outcome. The agent can find the fork with memory.search and memory.read_turn.",
  chatMoreTools:
    "This turn made more tool calls. Show them all. Each tool call opens to show its arguments and its result.",
  transcriptPrompt:
    "The full prompt of the turn as the model got it: the agent.toml update entries, the state of the agent and the wake reasons.",
  transcriptFull:
    "The chat shows only the start of this text. Select to load the full text.",
  transcriptMissing:
    "The tree keeps the history of the newest 50 turns, and git keeps the older ones. The tree has no history of this turn, so the chat shows only its wake reasons, its status and its reply.",
  transcriptUnreadable:
    "The app cannot read the history of this turn now. The chat shows only its wake reasons, its status and its reply.",
  transcriptEmpty: "The turn started. The history has no step of it yet.",
  transcriptStartLost:
    "A compaction replaced the start of this turn. The summary holds the earlier steps.",
  transcriptOlder: "Load the older turns of the conversation.",
  goalPanel:
    "The agent distils its goal from the operator instructions. Each done criterion quotes the part of the operator instructions that it serves. The milestones are the steps of the plan of the agent. Only the verifier marks the goal done: it checks each criterion against the operator instructions and the evidence.",
  goalNone:
    "The agent has no goal yet. The next turn distils it from the operator instructions.",
  goalStale:
    "The operator instructions changed after the agent set this goal. The next turn distils the goal again.",
  goalEscalated:
    "The goal made no progress in too many turns. The agent must ask you with a request. Your decision, or a change of the operator instructions, ends this state.",
  goalDone: "The verifier accepted the goal as met.",
  goalOff: "The goal capability of this agent is off.",
  newConversation:
    "The next turn starts with no earlier messages. It keeps the instructions, AGENTS.md, the plan, knowledge/ and state/. The old turns stay in git, in this chat and in the conversation search of the agent.",
  transcriptReplyCut: "The chat shows only the start of this reply",
  requestId: "Provider request ID",
  requestIdHelp:
    "The provider sent this ID with the failed request. Give it to the support of the provider, so that it can find the request.",
  requestIdCopied: "Copied the request ID.",
  requestIdCopyFailed:
    "The browser did not copy the request ID. Select the ID and copy it.",
  transcriptWaiting:
    "The message waits for a turn. A turn starts when no other turn runs and the budget of the agent allows it.",
  chatActions:
    "A review runs the wake-up note of the agent now. A compaction starts a new history epoch: the summary model replaces the history with a summary, and keeps the latest conversation messages in full. Both count against the budget of the agent.",
  resetKeep:
    "The private store always stays attached. The reset never deletes a store or its items.",
  resetRules:
    "The reset keeps the rules unless you select this. A version restore does not turn rules on again. Turn them on in Inspect, Rules.",
  settingsUndo:
    "The reset is a settings change. Undo it with the Undo action in the settings history below.",
  embeddingReset:
    "Search then uses keywords only. Choose the model again to undo it.",
  embeddingSends: (provider: string) =>
    `With this model, the app sends text to ${provider}: the text of documents and files in all stores, the agent history and the names of HA entities. The provider charges for it.`,
  embeddingReindex:
    "A change of model starts a full re-index in the background. Search uses keywords for texts that wait for a new vector.",
  notifyPlaceholder: "Empty: the phones of the person of this user",
  promptOwn: "Own text.",
  promptInherited: (source: string) =>
    `Not set: the text comes from ${source}.`,
  promptLevels: {
    agent: "the agent definition",
    settings: "the installation settings",
    default: "the built-in default",
  },
  promptNextLevel: "the next level",
} as const;

/** Sub-agents (task-51.5): agents that a parent agent created. */
export const SUB_AGENTS = {
  mark: "Sub-agent",
  title:
    "A parent agent created this sub-agent and controls it with its tools. The sub-agent has its own core, pipeline and history, under the guardrails of its parent: its core stays inside the parent's core, its spend counts toward the parent's budget, and its model calls count toward the parent's limits. It has no HA entities.",
  treeLabel: (name: string) => `Sub-agents of ${name}`,
  off: "Off",
} as const;

/** Built-in items: the reference store (task-31.3). */
export const BUILTIN = {
  mark: "Built-in",
  store:
    "The app writes this store on each start, from the documents of the installed app version. Agents can read and search it. Nobody can change it.",
} as const;
