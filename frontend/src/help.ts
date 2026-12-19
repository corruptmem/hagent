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
    help: "pipeline: the agent answers with its pipeline of handlers and with agent turns. code: a code agent keeps its logic as Python code in its own git repository. You select the kind when you make the agent. Later it cannot change. The settings must allow code agents.",
  },
  mode: {
    label: "Mode",
    help: "Only for a code agent. live: the app carries out each write of the code. shadow: the code runs on real invocations, and the app records each HA write, output value and peer message, but carries out none. In shadow, the outputs of the agent are not in HA, and a write to a shared knowledge store fails. A service call runs only for the data-only services of the read allowlist. Warning: a switch from live to shadow removes the output entities from HA, with their names, areas and customisations. Automations and dashboards that use them break. The status sensors and the HA result event of the agent stay. Use shadow to compare a new code agent with an old agent before a switch: make a new agent for this.",
  },
  operator_instructions: {
    label: "Operator instructions",
    help: "Only for a code agent. Rules that the agent must follow. The app writes them to the operator section of AGENTS.md in the repository of the agent. The agent can read the section, and the app rejects a change of it. Empty: no operator instructions.",
  },
  library_skills: {
    label: "Library skills",
    help: "Only for a code agent. The skills that the agent can load in each turn: the skills of the library of the app and the installed skills. The agent can read the skills but cannot change them. A skill from the internet is guidance only: it cannot change the instructions, tools or scopes. The agent can change this selection in agent.toml, and the definition checks of the app check each change. A new code agent gets the default set of the settings.",
  },
  instructions: {
    label: "Instructions",
    help: "The fallback instructions: what the agent is for and how it must work, in plain text. The agent reads this text in each agent turn. The agent cannot change it. A change starts a new history epoch and queues one review turn. A history epoch is one part of the agent history. When an epoch starts, the summary model writes a summary of the old history, and that call costs money.",
  },
  "models.chat": {
    label: "Fallback model",
    help: "The model of every agent turn. An invocation that no handler of the pipeline answers goes to this model. Each conversation trigger goes to this model, and each review that no handler answers. Select the provider and type the model name.",
    example: "openai · gpt-5-mini",
  },
  "models.summary": {
    label: "Summary model",
    help: "Only for a pipeline agent. The model that writes the summary of the old history when a new epoch starts. A low-cost model is usually sufficient. When it is not set, the agent uses the chat model with the chat reasoning effort. A code agent sets a model for each job instead.",
  },
  "models.jobs.chat_compaction": {
    label: "Chat compaction model",
    help: "Only for a code agent. The model that writes the summary of the old history when the operator compacts the chat history with the API. When it is not set, the agent uses the default of the settings (Job models), else the chat model. The agent can change this model in agent.toml, and the definition checks of the app check each change. The model must be allowed by the settings.",
  },
  "models.jobs.advisor": {
    label: "Advisor model",
    help: "Only for a code agent. The model that the agent asks for advice (the Advisor capability). When it is not set, the agent uses the default of the settings (Job models), else the chat model. The agent can change this model in agent.toml, and the definition checks of the app check each change. The model must be allowed by the settings.",
  },
  "models.jobs.trajectory_judge": {
    label: "Trajectory judge model",
    help: "Only for a code agent. The model that reviews the recent steps of a turn every 10 requests and can steer it (the Trajectory judge capability). When it is not set, the agent uses the default of the settings (Job models), else the chat model. The agent can change this model in agent.toml, and the definition checks of the app check each change. The model must be allowed by the settings.",
  },
  "models.jobs.smart_search": {
    label: "Smart search model",
    help: "Only for a code agent. The model that judges the code snippets of a search by description (the Smart search capability). One search can make up to 128 calls, so a low-cost model saves money. When it is not set, the agent uses the default of the settings (Job models), else the chat model. The agent can change this model in agent.toml, and the definition checks of the app check each change. The model must be allowed by the settings.",
  },
  "models.jobs.file_understanding": {
    label: "File understanding model",
    help: "Only for a code agent. The model that reads a file that the chat model cannot read, for example an image (the File understanding capability). When it is not set, the agent uses the default of the settings (Job models), else the chat model. The agent can change this model in agent.toml, and the definition checks of the app check each change. The model must be allowed by the settings.",
  },
  "models.jobs.goal_verify": {
    label: "Goal verifier model",
    help: "Only for a code agent. The model that checks a claim that the goal is done (the Goal capability). When it is not set, the agent uses the default of the settings (Job models), else the chat model. The agent can change this model in agent.toml, and the definition checks of the app check each change. The model must be allowed by the settings.",
  },
  "guardrails.max_chain_depth": {
    label: "Maximum handlers per call",
    help: "The most handlers that run in one invocation. A handler whose match is false does not count. When the limit is reached, the next handlers do not run and the fallback gets the invocation, with the reason. 1 to 50.",
  },
  "guardrails.max_model_calls": {
    label: "Maximum handler model calls per call",
    help: "The most model calls that the handlers of the pipeline make in one invocation. Empty (the default): no limit for one invocation. The daily budget and the price limits of the allowed models still limit the cost. Each retry is a call. hagent refuses each call past the limit before it reaches the provider, and the handler fails with the reason. The fallback turn does not count. 0 to 100,000.",
  },
  "guardrails.max_pipeline_changes_per_day": {
    label: "Maximum pipeline changes per day",
    help: "The most pipeline versions that the agent itself makes in 24 hours, also with its manage tools on itself. hagent refuses a change past the limit, and the change does not happen. Changes by the user, by other agents with the manage tools and by automatic rollbacks do not count. 0 refuses every change by an agent. 0 to 1000.",
  },
  "guardrails.max_outputs": {
    label: "Maximum managed outputs",
    help: "The most managed outputs that the agent defines itself. A managed output is an HA sensor or binary sensor under the device of the agent. The agent creates, changes and deletes it with its self tools, and sets its value. hagent refuses a new output past the limit. 0 refuses every new output. 0 to 500.",
  },
  "guardrails.max_output_changes": {
    label: "Maximum output value changes per minute",
    help: "The most managed output values that the agent changes in 60 seconds, from all its write paths together. hagent refuses a write past the limit, and the write stores nothing. A write of an unchanged value does not count. The limit only stops a runaway agent: set it far above the normal rate. 0 refuses every change. 0 to 2000.",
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
    help: "On: after the agent changes its pipeline, hagent compares the invocations after the change with the invocations before it. When failures, cost or fallback invocations rise past the limits below, hagent makes the last good pipeline version current again and tells the fallback why in its next invocation. Only invocations that pass the handlers count: not chat, Assist, reviews, wake-ups, tests or dry runs. Changes by the user, and manage changes of another agent, are never rolled back. Off: hagent never rolls back the pipeline.",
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
    help: "How much the chat model thinks before it answers: minimal, low, medium or high. More effort gives more reasoning tokens, which cost the output price. When it is not set, the provider default applies. A code agent with the Thinking capability on sends medium instead. An OpenAI model without reasoning gets no effort. When a model does not accept a level, hagent sends the nearest level. For example, OpenRouter gets minimal as low. An unset summary model or job model uses the chat model with this effort.",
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
    help: "On: the agent can read and change the management data of the whole installation. This covers every agent (also this one), its rules, schedules, history and cost, all knowledge stores, the audit log, the settings and the HA catalogue. The API keys stay masked, and the tools cannot set them. The HA access level does not limit these tools. Turn it on only for an agent that manages other agents. A change starts a new history epoch.",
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
  "tools.radio": {
    label: "Let the agent read the radio store",
    help: "On: the agent can read the radio store: the Bluetooth scanners of HA, the devices that they hear and the signal history of each device and scanner. Its triggers can also start on radio events, for example a new device or a device that the scanners no longer hear. Off: the agent has none of these tools, and its radio triggers do not start. The setting has no narrower form.",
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
  "machine.notify_critical": {
    label: "Allow critical notices",
    help: "On: a message of the machine agent with the notice level 'critical' goes to the phones as a critical notice, which sounds also in Do Not Disturb. Off: such a message goes out as a normal notice. Critical notices count against the same limit as the other notices.",
  },
  "tools.skill": {
    label: "Let the agent use the skill library",
    help: "On: the agent can list and load the skills that it sees (the shared skills, the skills of its parent agents and its own skills), and write its own skills. Its sub-agents see the skills that it writes. It cannot change a shared skill or a skill of a parent. A skill never gives the agent a tool or a scope. Off: the agent has none of these tools. The skills of the definition still go into each turn. A change starts a new history epoch.",
  },
  skills: {
    label: "Skills in every turn",
    help: "The skills that the app adds to each turn of the agent, after the instructions. Give the name of a skill that the agent can see, and a version to keep one version. Without a version, the agent gets the current version. A skill from the internet or from an agent is guidance only: it cannot change the instructions, tools or scopes. A name that the agent cannot see shows as not available. A skill that is off stays in the list, but the agent does not get it. At most 20. A new version of a skill starts a new history epoch.",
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
    help: "The most tasks of the code at a time, 1 to 1,024. A task is a process or a thread: the kernel counts both. The two processes of the sandbox program do not count. A fork or a new thread after the limit fails, and the result notes the limit processes. The limit catches runaway code, so keep it far above normal use: a test runner or rg starts dozens of threads. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.run_memory_mb": {
    label: "Memory per run (MiB)",
    help: "The most private memory (in RAM and in swap) of all processes of one run together, 256 to 32,768. The app checks the processes every 0.1 s and stops the run above this value. It does not lower the process limit. For a code agent it is also the address space of the worker. Choose a value for the memory of your host. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.output_kb": {
    label: "Output (KiB)",
    help: "The most output of stdout and of stderr that the app reads from one run, 1 to 1,024. More output stops the run, and the result names the limit output. Code should write large results to workspace files. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "sandbox.runs_per_turn": {
    label: "Runs per turn",
    help: "The most sandbox runs in one agent turn, 1 to 10,000. Each run also counts as a tool call for the tool call limit of the turn. For a code agent, each test run and each one-off run of a turn counts too. The value of the settings is a ceiling: a value here can only lower it. Empty: the default sandbox limit of the settings.",
  },
  "turns.commit_reminder_hours": {
    label: "Commit reminder (h)",
    help: "Code agents only. A working tree with changes that no commit holds for this time adds a commit reminder to the next conversation turn, 1 to 168 hours. Empty uses the Code harness setting (6 by default).",
  },
  "turns.goal_stall_turns": {
    label: "Goal stall turns",
    help: "Code agents only. The agent distils its goal from the operator instructions. A turn makes progress when it completes a plan step, or when the verifier accepts the goal. A scheduled or follow-up turn ends only after progress, a mark that each open plan step waits for time or outside data, a pinned question to you, or a judged claim. A turn with no progress counts only when the agent had goal work it could do: a turn while each open plan step waits does not count. A turn that a runaway rule stops while the verifier rejects its answer counts. A turn that answers your message, an error or an attention text ends at its answer and does not count. After this count of turns in a row, the goal escalates: the goal view shows that it needs the operator, with the reason. Resume goal, a reply to the pin of the app, or a change of the operator instructions ends the escalation. 1 to 100. The default is 6.",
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
  "tools.ha.admin": {
    label: "Home Assistant admin",
    help: "Full access to all of HA, also changes to automations, scripts, helpers, scenes and dashboards. Admin has no scope, because an automation runs with full rights. A change starts a new history epoch.",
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
  "assist.enabled": {
    label: "Let people talk to this agent through Assist",
    help: "On: HA lists the agent as an Assist conversation agent. You can then select it in an Assist pipeline or in the HA chat window. Only HA administrators can talk to it. Off: Assist cannot reach the agent. The Chat tab works in both cases.",
  },
  "budget.daily_usd": {
    label: "Daily budget (USD)",
    help: "The maximum cost of the agent in one day. When the agent reaches it, agent turns stop and return the fallback result until the next day. Rules continue. Your chat messages and a manual compaction still run, and their cost counts toward the budget. Empty: the default agent budget of the settings. 0 to 1000.",
  },
  "budget.max_tool_calls": {
    label: "Maximum tool calls per turn",
    help: "Pipeline agents only. When a turn reaches this number of tool calls, the turn stops and returns the fallback result. 1 to 1,000,000.",
  },
  "budget.max_tokens": {
    label: "Maximum tokens per turn",
    help: "Pipeline agents only. When a turn reaches this number of tokens, the turn stops and returns the fallback result. 1,000 to 10,000,000.",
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
    help: "Only for the queued mode. A new event or schedule call joins the call of the same trigger that already waits, so one rule run or one agent turn answers the whole burst. Two triggers never merge. The joined call ends with the call that answered it, with the status coalesced and a link to it. It costs nothing and takes no place in the queue. If the app stops during the answer, the joined calls run again after the start. Calls from other sources never merge.",
  },
  "concurrency.coalesce_max_changes": {
    label: "Most changes in a merged call",
    help: "The most state changes (or events) that one merged call holds. The last change of each entity stays first; the oldest other changes go. The count and the latest state of each entity stay complete. 10 to 1000.",
  },
  "concurrency.coalesce_sources": {
    label: "Sources that merge",
    help: "The sources of the calls that merge: event (event triggers) and schedule (time triggers). Remove a source to run each of its calls alone.",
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
    label: "Maximum triggers",
    help: "The maximum number of time and event triggers that the agent can have at one time. 0 to 1000.",
  },
  "scheduling.debounce_seconds": {
    label: "Wait time for event changes (seconds)",
    help: "After an event or a state change, an event trigger waits for this time and collects more changes. Then it starts one invocation with all of them. A trigger can set a longer time, but not a shorter one. 0 to 3600.",
  },
  "summary.instructions": {
    label: "Summary instructions",
    help: "The instructions of the summary model when it writes the summary of the old history. The app always adds the size limit, and says that the history is data, not instructions. When it is not set, the agent uses the summary instructions of the settings, or else the built-in text.",
  },
};

/** The section titles of the definition view. */
export const DEFINITION_SECTIONS = {
  general: "General",
  models: "Models",
  io: "Inputs and outputs",
  tools: "Tools and access",
  knowledge: "Knowledge",
  limits: "Assist, budget and limits",
  guardrails: "Guardrails",
  peers: "Peer agents",
  notices: "Notices",
  scheduling: "Triggers",
  prompts: "Prompts",
} as const;

/** The labels of the choice values of the definition view. */
export const DEFINITION_OPTIONS = {
  "result.type": {
    none: "none: no result",
    text: "text",
    structured: "structured: JSON object",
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
    help: "The most tasks of the code at a time, 1 to 1,024. A task is a process or a thread: the kernel counts both. The two processes of the sandbox program do not count. A fork or a new thread after the limit fails, and the result notes the limit processes. The limit catches runaway code, so keep it far above normal use: a test runner or rg starts dozens of threads. The kernel also bounds the address space of a run with this value times the memory per process, so do not raise it without need. It is also the ceiling for the value in an agent definition. Empty: 48.",
  },
  "sandbox_limits.run_memory_mb": {
    label: "Default memory per run (MiB)",
    help: "The most private memory (in RAM and in swap) of all processes of one run together, 256 to 32,768. The app checks the processes every 0.1 s and stops the run above this value. It does not lower the process limit. For a code agent it is also the address space of the worker. Choose a value for the memory of your host. It is also the ceiling for the value in an agent definition. Empty: 2,048.",
  },
  "sandbox_limits.output_kb": {
    label: "Default output (KiB)",
    help: "The most output of stdout and of stderr that the app reads from one run, 1 to 1,024. More output stops the run, and the result names the limit output. Code should write large results to workspace files. It is also the ceiling for the value in an agent definition. Empty: 32.",
  },
  "sandbox_limits.runs_per_turn": {
    label: "Default runs per turn",
    help: "The most sandbox runs in one agent turn, 1 to 10,000. Each run also counts as a tool call for the tool call limit of the turn. It is also the ceiling for the value in an agent definition. Empty: 1000.",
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
  low_credit_threshold_usd: {
    label: "Low credit warning (USD)",
    help: "HA shows a repair issue when the credit balance of the OpenRouter account is below this amount. The app reads the balance every 15 minutes. The issue clears after a top-up. 0 turns the warning off.",
  },
  agent_daily_budget_usd: {
    label: "Default agent budget (USD per day)",
    help: "The daily budget of each agent of this harness whose definition sets no budget. Empty: the value of the app options.",
  },
  "code_retention.audit_read_days": {
    label: "Read audit rows (days)",
    help: "How long the app keeps the audit rows of permitted reads from the code of an agent, 1 to 3,660 days. Rows of HA changes, manage tools and refused calls always stay. Empty: 14.",
  },
  "code_retention.audit_reads_per_agent": {
    label: "Read audit rows per agent",
    help: "The most audit rows of permitted reads of one agent, 1,000 to 100,000,000. The oldest rows go first. Empty: 100,000.",
  },
  "code_retention.turn_days": {
    label: "Turn records (days)",
    help: "How long the app keeps the conversation turns of a code agent, 2 to 3,660 days. The cost report looks back up to 366 days, so a shorter time moves old costs to the path none. Empty: 400.",
  },
  "code_retention.turns_per_agent": {
    label: "Turn records per agent",
    help: "The most conversation turns of one agent, 100 to 10,000,000. The oldest turns go first. A value below the turns of one day changes the pacing of turns, which reads the turns of the last day. Empty: 20,000.",
  },
  "code_retention.trace_days": {
    label: "Call traces (days)",
    help: "How long the app keeps the tool call index of a turn, 1 to 3,660 days. Empty: 30.",
  },
  "code_retention.shadow_write_days": {
    label: "Shadow writes (days)",
    help: "How long the app keeps the would-be writes of an agent in shadow mode, 2 to 3,660 days. Empty: 30.",
  },
  "pipeline_retention.turn_days": {
    label: "Turns (days)",
    help: "How long the app keeps the turns of a pipeline agent, with their model messages, tool calls and compactions, 1 to 3,660 days. The history entries, the runs and their cost stay. Backtests read the tool calls of a turn: a backtest case of a pruned turn reads its context live. The cap of turns per agent often deletes turns first. Empty: 30.",
  },
  "pipeline_retention.turns_per_agent": {
    label: "Turns per agent",
    help: "The most turns of one pipeline agent, 10 to 10,000,000. The oldest turns go first. Turns of the last day always stay. One turn can hold about 1 MB. A low cap makes older backtest cases read their context live. Empty: 500.",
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
  egress_refused_networks: {
    label: "Refused networks",
    help: "Networks of your home that no machine agent reaches through the web proxy, also by a listed name. One on each line, for example the public address of your router. A listed IP address of an agent still works.",
  },
  database_warning_mb: {
    label: "Warn when the database is larger than (MiB)",
    help: "HA shows a repair issue when the database uses more than this size. The used size is the file less its free space: it falls when the app deletes rows, but the file keeps its size. The app reads the size every 15 minutes. 0 turns the warning off.",
  },
  "sandbox_memory_guard.min_available_mb": {
    label: "Reserved memory (MiB)",
    help: "Memory kept free on the host. Below it, the app stops the largest one-off sandbox run. 0 turns this off.",
  },
  "sandbox_memory_guard.pressure_percent": {
    label: "Memory pressure limit (%)",
    help: "The part of the last 10 s in which the host waited for memory. Above it, the app stops the largest one-off sandbox run. 0 turns this off.",
  },
  stall_threshold_ms: {
    label: "Report a stall after (ms)",
    help: "The app logs a stall when it does not answer for this long, with the stack of the blocked call. 500 to 60,000.",
  },
  "pin_notify.users": {
    label: "",
    name: "Pin notices to users",
    help: "The people who get a phone notification when a code agent pins a chat message for the operator. The app sends to the mobile app phones of the person of each user. The notification holds the agent name and the pin title. The title is text of the agent model.",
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
  commit_reminder_hours: {
    label: "Commit reminder (h)",
    help: "A working tree with changes that no commit holds for this time adds a commit reminder to the next conversation turn, 1 to 168 hours. An agent can set its own value in turns.commit_reminder_hours. Empty: 6.",
  },
  repo_git_warning_mb: {
    label: "Git size warning (MiB)",
    help: "The Code tab of a code agent shows a warning when the git directory of its repository holds more than this many MiB, 1 to 1000000. The git directory holds the full history, and each HA backup holds it. The app repacks it once a day, but it never deletes history. The default is 8192.",
  },
  refusal_fallback_model: {
    label: "Refusal fallback model",
    help: 'The model that gets a conversation request of a code agent when the provider refuses it, for example with "This request was blocked by our safety systems". First the app finds the message that causes the refusal with at most about log2(n) + 2 short probe requests (n: the count of messages), replaces its content with a note and sends the request again. When the provider refuses again, or no single message causes it, the request goes to this model. The conversation stays on this model while its prompt cache is warm (5 minutes for an Anthropic model through OpenRouter, or 1 hour with the default cache lifetime 1h; 5 minutes for a model with no known cache lifetime). After that, the chat model gets the requests again. When it refuses again, the recovery runs again. When this model fails in a later turn, the request goes back to the chat model. Each turn on this model shows a note. Off: the turn fails with the refusal error. The budgets apply to each probe and to this model. An agent can name its own model, or off, in models.refusal_fallback of its definition. The default is OpenRouter anthropic/claude-opus-5.5.',
    example: "OpenRouter · anthropic/claude-opus-5.5",
  },
  job_models: {
    label: "Job models",
    help: "The default model of each job of a code agent. A job is a part of a code turn that sends model calls of its own, for example the turn compaction or the trajectory judge. An agent that sets a model for a job in models.jobs of its definition uses that model. The sub-agent model is the model of a delegated task when the agent names no model. Chat model: the job uses the chat model of the agent. A change replaces the whole stored setting: a job that the change does not name gets its built-in default. A default model that the app does not know, that the allowed models do not allow, or whose provider has no API key, falls back to the chat model, and the app logs a warning. The defaults: OpenAI gpt-6-luna with reasoning effort low for the light jobs and for sub-agents, and OpenRouter anthropic/claude-opus-5.5 with reasoning effort high for the advisor, the stronger model that the agent asks before a risky change. The goal verifier keeps the chat model, because it judges if the work of the agent is correct.",
    example: "OpenAI · gpt-6-luna · low",
  },
  allowed_models: {
    label: "Allowed models",
    help: "The models that agents may use. Each entry is a pattern of <provider>/<model>. * matches any text, for example openai/* or openrouter/anthropic/claude-*. * alone allows each model. An agent can choose its own models only inside this list. A save of an agent definition with another model fails, and the app refuses a model call of an agent with another model. The list has no price limits: the harness daily budget limits cost. It applies to the agents of this harness only. Only a person can change this setting.",
    example: "openai/* or openrouter/anthropic/claude-*",
  },
  library_skills_default: {
    label: "Default library skills",
    help: "The skills that a new code agent gets: skills of the library of the app and installed skills. A change applies only to new agents. An agent that exists keeps its selection, and you change it in the Definition tab of the agent. Only a person can install a skill or change this setting. The default is each skill of the library.",
  },
  genai_prices_auto_update: {
    label: "Automatically update from GitHub",
    help: "On: the app downloads the newest price data of the genai-prices project from GitHub each hour. Off: the app uses the genai-prices data that came with it. In both cases, the daily OpenRouter price list and your overrides also apply. The model list of the app also comes from this data, so with this off a new OpenAI model is known only after an app update.",
  },
  decision_models: {
    label: "",
    name: "Decision models",
    help: "Decision models return typed answers with probabilities. The list has the built-in models, with a lock, and your own models. Add a model that the providers offer and the built-in list does not hold. The agent form does not check the decision model of an agent against this list.",
    example: "openrouter:typesafe/jev-1.14",
  },
  review_prompt: {
    label: "Wake-up note",
    help: "The request text of each conversation trigger without instructions, and of each review that no handler answers, of all agents. The instructions of a trigger replace it for that trigger.",
  },
  summary_instructions: {
    label: "Summary instructions",
    help: "The instructions of the summary model when it writes the summary of the old history of an agent. The app always adds the size limit. An agent definition can replace it for one agent.",
  },
  default_cache_lifetime: {
    label: "Default cache lifetime",
    help: "For agents whose definition sets no cache lifetime. It applies only to the models that support it. Other models use the provider default.",
  },
  "api_key.openai": {
    label: "OpenAI",
    help: "The key for chat, decision and embedding calls to OpenAI.",
  },
  "api_key.openrouter": {
    label: "OpenRouter",
    help: "The key for chat, decision and embedding calls through OpenRouter.",
  },
  "api_key.anthropic": {
    label: "Anthropic",
    help: "The key for chat calls to Claude models through the Anthropic API. Claude models there compact the history at the provider, where the agent allows it. Anthropic has no decision models and no embeddings, and the app reads no credit balance for it.",
  },
  "embedding.provider": {
    label: "Embedding provider",
    help: "The provider of the embedding model.",
  },
  "embedding.model": {
    label: "Embedding model",
    help: "The name of the embedding model at the provider.",
    example: "text-embedding-3-small",
  },
  "embedding.dimensions": {
    label: "Dimensions",
    help: "The length of each vector. Empty: the model default.",
  },
};

/** The section titles and introductions of the settings screen. */
export const SETTINGS_SECTIONS = {
  github: {
    title: "GitHub",
    intro:
      "A GitHub App is an integration that GitHub owns, not a user account. The app pushes the repository of each code agent with a remote to GitHub with a private GitHub App. The App has one permission: repository contents, read and write. It has no webhook. You install it only on the repositories of your agents. The app keeps the private key of the App in its data folder and never shows it.",
  },
  keys: {
    title: "Providers and API keys",
    intro:
      "The app shows a key only in masked form. It never sends keys to HA and never writes them to the log. A key set here wins over the app options and the environment.",
  },
  embedding: {
    title: "Knowledge search",
    intro:
      "The embedding model turns text into vectors, lists of numbers that represent the meaning of the text. Each agent type has its own model. Without a model, search uses keywords only.",
  },
  budgets: {
    title: "Budgets",
    intro:
      "Daily cost limits in USD. They start again at local midnight. Each harness has its own budget.",
  },
  pinNotify: {
    title: "Pin notices",
    intro:
      "A code agent pins a chat message when it needs a response from you. These people and services get a notification for each new pin.",
  },
  creditWarning: {
    title: "Credit warning",
    intro:
      "The app reads the credit balance of the OpenRouter account. A low balance gives a repair issue in HA.",
  },
  models: {
    title: "Models",
    intro:
      "The models that agents of this type can use. The app refuses a definition or a model call with another model.",
  },
  skills: { title: "Skills" },
  repository: {
    title: "Repository",
    intro:
      "Each code agent keeps its code and its memory in its own git repository. These values warn about a large or uncommitted repository.",
  },
  jobModels: {
    title: "Job models",
    intro:
      "A code agent sends some model calls outside its conversation, for example for the turn compaction or the trajectory judge. Here you choose the default model of each such job.",
  },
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
  decisionModels: {
    title: "Decision models",
  },
  prompts: {
    title: "Prompts",
    intro:
      "Each text replaces the built-in text for all agents of this harness. An empty text gives the built-in text.",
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
  retention: {
    title: "Retention",
    intro:
      "The app deletes old audit rows, call traces and turn records of code agents every hour. A row goes when it is older than the days or past the count of its agent. Only you can change these values, so that an agent cannot shorten its own audit trail.",
  },
  pipelineRetention: {
    title: "Retention",
    intro:
      "The app deletes old turns of pipeline agents every hour, in small batches. A turn goes when it is older than the days or past the count of its agent. The app also deletes the turns, history and records of a deleted agent soon after the delete. Only you can change these values.",
  },
  network: {
    title: "Network",
    intro:
      "The web proxy of machine agents refuses private addresses and the networks of the sandbox host. Add the other networks of your home here. Only you can change this value.",
  },
  traceLimits: {
    title: "Traces",
    intro:
      "A machine agent can send traces: the steps of its work, as the agent reports them. These limits only stop a runaway. The app deletes old traces every hour. Only you can change these values.",
  },
  memoryGuard: {
    title: "Memory",
    intro: "",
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
  sandbox: {
    title: "Code sandbox",
    intro:
      "Agents with the sandbox tool group run bash and Python code in an isolated sandbox. The sandbox has no network, sees only the workspace of its agent, and runs as a separate user for each workspace. These limits apply to each agent whose definition sets none.",
  },
  diagnostics: {
    title: "Troubleshooting",
    intro:
      "Use these tools when the app is slow or stops. A stall goes to the app log. A memory snapshot shows here.",
  },
} as const;

/** The jobs of the job models table, each with what the model does. */
export const JOB_TEXT = {
  chat_compaction: {
    label: "Chat compaction",
    help: "Shortens old chat turns when you compact the history.",
  },
  advisor: {
    label: "Advisor",
    help: "Gives a second opinion on hard steps.",
  },
  trajectory_judge: {
    label: "Trajectory judge",
    help: "Reviews the recent steps of a turn and can steer it.",
  },
  smart_search: {
    label: "Smart search",
    help: "Judges the code that a search by description finds.",
  },
  file_understanding: {
    label: "File understanding",
    help: "Reads files that the chat model cannot read, for example images.",
  },
  goal_verify: {
    label: "Goal verifier",
    help: "Checks that a goal is really met.",
  },
  sub_agent: {
    label: "Sub-agent",
    help: "Runs delegated tasks.",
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
  agent_kind: {
    label: "Agent type",
    help: "The agents that can use the store. Agents of two types never share a store. You can change the type while no agent attaches the store.",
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
  unchanged: "The source has the same content.",
  usedBy: "Used by:",
  noSkills: "No skills yet.",
  files: "Files",
} as const;

/** The finder of skills (TASK-230). */
export const SKILL_FINDER = {
  label: "Find a skill",
  placeholder: "Find a skill to install, or paste a GitHub URL",
  footer:
    "Searches the hagent skill library and public GitHub skill repositories.",
  searching: "Searching…",
  none: "No skill found.",
  install: "Install",
  installed: "Installed",
  nameTaken: "Name in use",
  nameTakenHelp: "The app has another skill with this name.",
  retry: "Search again after",
  update: "Update",
  loading: "Loading the skill…",
  trust: "Read the text first: agents use it as guidance.",
  commitLink:
    "The link names a commit. It can come from a fork, not from this owner.",
  warning: "This text looks like an attack on an agent:",
  notInvocable:
    "No code agent can load this skill: it sets disable-model-invocation.",
  installedDone: "is installed. Turn it on for new agents below.",
  installedInLibrary: "is installed in the skill library.",
  notInstalled: "The app did not install the skill.",
  addSkill: "Add skill",
  add: "Add",
  added: "Added",
  installAndAdd: "Install and add",
  codeAgentsOnly: "Only for code agents",
  existing:
    "An agent that exists keeps its skills: change them in its Definition tab.",
} as const;

/** The skills of a machine agent (TASK-210.29). */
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
    "The agent cannot change the core: the fallback instructions and model and the guardrails.",
  editCore: "See the definition",
  current: "Current version",
  noVersion:
    "The pipeline has no version yet. The agent makes the first version when it adds a handler.",
  handlers: "Handlers",
  noHandlers:
    "The pipeline has no handlers. The fallback answers each invocation.",
  scheduler: "Triggers",
  schedulerNote: "Triggers are live scheduler state, with no versions.",
  outputs: "Managed outputs",
  outputsNote:
    "HA entities that the agent defines and sets: a delete here removes the entity from HA.",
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

/** The pins of code agents (TASK-158). Titles and messages are agent text. */
export const PIN_TEXT = {
  bar: "Pinned messages",
  list: "Pinned",
  none: "No agent waits for a response.",
  pinned: "Pinned",
  jump: "Show the pinned message.",
  notLoaded: "The message is in older turns. Its text:",
  notShown: "The chat does not show the message.",
  more: "Show all",
  less: "Show less",
  post: "Message of the agent",
  action: (action: string, title: string) => `${action}: ${title}`,
  reply: "Reply",
  replyUnpin: "Reply and unpin",
  unpin: "Unpin",
  cancel: "Cancel",
  replyTo: (title: string) => `Reply to: ${title}`,
  replying: (title: string) => `Reply to the pin "${title}".`,
  replyingUnpin: (title: string) => `Reply to the pin "${title}" and unpin it.`,
  replyMode: "Reply to a pin",
  replyingTo: "Replying to pin",
  replyLine: "Reply to pin",
  waitingForYou: "Waiting for you",
  pinnedWaiting: "Pinned · Waiting for you",
  ofCount: (n: number, total: number) => `${String(n)} of ${String(total)}`,
  next: "Next pin",
  previous: "Previous pin",
  unpinAfter: "Unpin after sending",
  marker: (count: number) => `${String(count)} pinned`,
  waiting: (count: number) =>
    count === 1
      ? "1 pinned message waits for you"
      : `${String(count)} pinned messages wait for you`,
};

export const GUARD_TEXT = {
  list: "Guarded changes",
  none: "The agent changed no guarded file.",
  applied: "Applied",
  answers: "Answers of the judge (older records)",
  diff: "Diff",
  failed: "failed",
  operatorChanged: "operator section changed",
  operatorChangedHelp:
    "The agent changed the operator section, and the app accepted it. Read the marked change.",
  flags: {
    reach: "wider reach",
    operator_section: "operator section",
    judge: "judge table",
    core: "core",
    goal: "goal",
  },
  sources: {
    tool: "file tool",
    command: "after a command",
    commit: "before a commit",
    turn_start: "at the turn start",
    reload: "before a reload",
  },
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

/**
 * The introduction of one screen or tab: one short sentence (TASK-105).
 * `agent` is the text in the agent view.
 */
export interface IntroText {
  all: string;
  agent?: string;
}

/** The title of the runtime settings on the definition tab (TASK-82.2). */
export const RUNTIME_TITLE = "Runtime (set by the agent in agent.toml)";

/**
 * Runtime rows whose label differs from the definition field of the same
 * path: a code agent has no pipeline, so its chat model is no fallback.
 */
export const RUNTIME_FIELDS: Record<string, FieldText> = {
  "models.chat": {
    label: "Chat model",
    help: "The model of each turn of the code agent. Until agent.toml names a model, the agent uses the model of its definition.",
  },
};

/** A runtime setting that takes the default of the installation. */
export const INSTALLATION_DEFAULT = "Installation default";

export const INTROS = {
  definition: {
    all: "Here you change only the on/off state and the operator settings.",
  },
  versions: {
    all: "Each change of the definition makes a version.",
  },
  pipeline: {
    all: "The handlers that the agent tries in order before an agent turn.",
  },
  test: {
    all: "Run one agent turn with sample data and no writes to HA.",
  },
  chat: {
    all: "Talk to the agent.",
  },
  skills: {
    all: "Instruction documents that agents load for one kind of task.",
  },
  skill: {
    all: "One skill with its source and its versions.",
  },
  knowledge: {
    all: "Stores of notes and documents that agents read and write.",
  },
  store: {
    all: "The settings, the agents and the items of this store.",
  },
  inspect: {
    all: "What the agents did and what it cost.",
  },
  invocations: {
    all: "Each call to an agent, with its trace.",
    agent: "Each call to this agent, with its trace.",
  },
  trace: {
    all: "The full record of one invocation.",
  },
  rules: {
    all: "Fast paths that agents write to answer without an agent turn.",
    agent: "Fast paths that this agent wrote.",
  },
  rule: {
    all: "One rule with its versions, statistics and tests.",
  },
  triggers: {
    all: "The time and event triggers of the agents, and where each one delivers.",
    agent:
      "The time and event triggers of this agent, and where each one delivers.",
  },
  permissions: {
    all: "The effective scope, the tools and the denied calls of an agent.",
    agent: "The effective scope, the tools and the denied calls of this agent.",
  },
  changes: {
    all: "The changes of the agents to HA, and the denied calls.",
    agent: "The changes of this agent to HA, and the denied calls.",
  },
  outputs: {
    all: "The HA entities that this agent writes, and its other HA actions.",
  },
  cost: {
    all: "The cost by agent, day, path and call type.",
    agent: "The cost of this agent by day, path and call type.",
  },
  workspace: {
    all: "The private data files of this agent.",
  },
  code: {
    all: "The git repository of this code agent, read-only.",
  },
  goal: {
    all: "The goal of this code agent, its done criteria and its status.",
  },
  plan: {
    all: "The plan of this code agent: its plan steps and their waits.",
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
    text: "What started the invocation. invoke: an automation called hagent.invoke. ai_task and ai_task_evaluate: an HA AI Task action. schedule: a time trigger of the agent that delivers to the code. event: an event trigger of the agent that delivers to the code. review: a trigger that delivers to the conversation, which always goes to the fallback (before TASK-160, the minimum wake-up). Older invocations use it for every review. system: an invocation that the app makes, such as the review after a change of instructions or a manual review. A review is a convention: its caller data has review.reason, and the handlers see it first. assist: an Assist conversation. chat: the Chat tab. test: the Test tab. parent: a message of a parent agent to its sub-agent. wake: a conversation turn of a code agent, with its wake reasons, for example wake:chat+trigger.",
  },
  "invocation.path": {
    name: "Path",
    text: "How the agent answered. rule: a rule answered, with no agent turn. agent_turn: the model answered in an agent turn. fallback: the fallback could not run a turn, so the on-failure result of the definition applied. code: the entry function of a code agent answered. conversation: a conversation turn of a code agent, or a chat message that one answered. machine: a machine agent answered. A chat message shows the cost of the turns that answered it.",
  },
  "invocation.result": {
    name: "Result",
    text: "queued: the invocation waits. running: it runs now. ok: it finished. fallback: the fallback result applied; the reason follows. error: it failed; the error code follows. cancelled: it stopped before the end and wrote nothing more. coalesced: it merged into another waiting invocation of the same trigger; that invocation answered both, and this one cost nothing.",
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
  "change.status": {
    name: "Status",
    text: "pending: the call runs. ok: the change succeeded. error: HA refused the call. denied: the scope check refused the call before it reached HA. dry_run: a test invocation planned the call, and the app did not send it. shadow: a shadow agent planned the call, and the app did not send it.",
  },
  "output.freshness": {
    name: "State",
    text: "fresh: the required output got a write or a confirmation within its staleness duration. stale: it did not. missing: the agent did not write the output yet. unavailable: HA shows no value, because the value is empty or the link to HA is down. An optional output shows only the age of its value. A shadow agent sets its outputs in HA too, so the same rule applies.",
  },
  "output.required": {
    name: "Required",
    text: "Each output of a code agent is required, unless agent.toml sets required = false. The agent must write or confirm a required output within its staleness duration (stale_after_seconds, default 5 min). Else its next turn gets a stale outputs error. no: the output is optional.",
  },
  "output.mode": {
    name: "Mode",
    text: "live: the value went to HA. A shadow agent sets its outputs in HA too. shadow: an older write that the app recorded and did not send to HA.",
  },
  "change.previous": {
    name: "Previous version",
    text: "For an admin change, the app saves the item before the change. Use it to restore the item in HA.",
  },
  "pipeline.handler_type": {
    name: "Type",
    text: "rule: a rule with a template or python action. It answers with no model call. decision: a rule that asks the decision model of the pipeline a fixed set of questions. model: a model-call handler. It runs one model turn with a model that the app knows and allows. The action of the current version sets the type.",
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
  "trigger.type": {
    name: "Type",
    text: "time: a cron expression, an interval or one run at a time. event: a state change of the named entities, or another HA event type. Active says whether the trigger is on.",
  },
  "trigger.deliver": {
    name: "Delivery",
    text: "code: the trigger starts an invocation of the code: the handlers of a pipeline agent, or handle() of a code agent. conversation: the trigger starts a turn of the agent model with the instructions of the trigger, and the code does not run. A conversation trigger with no instructions uses the wake-up note.",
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
/**
 * The operator switch of the trajectory judge of a code agent (TASK-242,
 * the definition field `trajectory_judge.enabled`). It has its own control,
 * not a row of the definition view.
 */
export const JUDGE_SWITCH: FieldText = {
  label: "Trajectory judge",
  help: "The trajectory judge is a second model that reviews each turn and can steer the agent. On: the judge reviews and steers. Off: no review and no steer. Only you change this switch: the agent cannot.",
};

/**
 * The remote of a code agent (TASK-66.11.1, the definition field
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
  intro:
    "The git repositories that the machine registered. The app copies the commits of main from the machine and pushes them to the GitHub repository that you set. The machine never gets the GitHub token.",
  empty:
    "The machine registered no git repository. The runner registers the git repository of each agent folder when it starts.",
  remoteHelp:
    "Use https://github.com/<owner>/<repository>. Install the GitHub App on it. The app pushes main after each new commit. Only you change the remote: the agent cannot.",
  allowPublicHelp:
    "The repository can hold notes and data of your home. The app pushes to a public repository only when this is on.",
  diverged:
    "The machine rewrote main. The app keeps the old commits and does not push the new history: it never forces. Restore the old history in the machine.",
} as const;

export const NOTES = {
  operatorConflict:
    "The agent saved a newer version. Your text stays here. Save again.",
  librarySkillsConflict:
    "The agent saved a newer version. Your selection stays here. Save again.",
  judgeConflict:
    "The agent saved a newer version. The switch did not change. Try again.",
  remoteConflict:
    "The agent saved a newer version. Your remote stays here. Save again.",
  shadowMode:
    "Shadow mode: the app records each write of this code agent to HA or to other agents and carries out none. The agent still sets its own outputs.",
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
    `The git directory is above the warning limit of ${limit}: only a change of the history outside the app makes it smaller.`,
  codeTooManyFiles: (count: number | string) =>
    `The working tree has ${count} changed files: the view lists the names only and shows no diff.`,
  codeRefused:
    "The app does not read these entries (links, special files, files above 4 MiB, embedded repositories):",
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
    `The table shows only the first ${limit} entries, in no fixed order.`,
  workspaceTotalsPartial:
    "The workspace has more entries than the entry limit, so the folder sizes and entry counts are the least values.",
  workspaceUsagePartial:
    "The workspace has more entries than the entry limit, so the space in use is the least value. Delete files or clear the workspace.",
  workspaceNotAddressable: (name: string) =>
    `The app cannot open or delete ${name}: clear the workspace, or let the agent remove it.`,
  storeEmpty: "The store has no items. Upload a document or create a file.",
  storeNewFileFolder: (folder: string) =>
    `The path starts with the open folder ${folder}/. Change it to put the file in another folder.`,
  storeUpload: "Upload a PDF, Markdown, text or HTML file to the open folder.",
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
    "A save writes LF line ends in place of the CRLF or CR line ends of this file.",
  storeWholeLoaded: (parts: string) =>
    `The editor shows the whole file, joined from ${parts} parts. A save replaces the whole file.`,
  storeBuiltin:
    "The app writes this store itself, so you can read it but not change it.",
  storeChangedWhileEditing: (version: string) =>
    `Another change saved version ${version} while you edit. A save of your draft fails with a version conflict. Copy your text, then load the current version.`,
  storeHistory: "Each version of this path, newest first.",
  explorerTreeMore:
    "This folder has more sub-folders. Open the folder to see all of them.",
  chatComposer:
    "The agent answers with its own tools and scopes. Enter sends. Shift+Enter or Alt+Enter starts a new line.",
  chatComposerTouch:
    "The agent answers with its own tools and scopes. Enter starts a new line. The Send button sends.",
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
    "The tree keeps the history of the newest turns (at most 50, and at most 192 MiB), and git keeps the older ones. A turn that stopped before its first model call keeps no history. The tree has no history of this turn, so the chat shows only its wake reasons, its status and its reply.",
  transcriptUnreadable:
    "The app cannot read the history of this turn now. The chat shows only its wake reasons, its status and its reply.",
  transcriptStartLost:
    "A compaction replaced the start of this turn. The summary holds the earlier steps.",
  transcriptOlder: "Load the older turns of the conversation.",
  contextGauge:
    "How full the context of the model was at its newest request. 100% is the context limit, where the app compacts it: 80% of the window, or lower when a longer context costs more. The agent can compact it earlier, at a break in its work, from 20% of the limit.",
  contextGuess:
    "The app does not know the context window of this model, so it assumes 200,000 tokens.",
  goalPanel:
    "The agent distils its goal from the operator instructions. Each done criterion quotes the part of the operator instructions that it serves. Only the verifier marks the goal done: it checks each criterion against the operator instructions and the evidence. The /plan view shows the plan.",
  goalNone:
    "The agent has no goal yet. The next turn distils it from the operator instructions.",
  goalStale:
    "The operator instructions changed after the agent set this goal. The next turn distils the goal again.",
  goalEscalated:
    "The goal made no progress in too many turns, so it needs you. The agent says in its report what blocks the goal. Resume goal, or a change of the operator instructions, ends this state.",
  goalDone: "The verifier accepted the goal as met.",
  goalBlocked: "The agent cannot go on without you",
  goalOff: "The goal capability of this agent is off.",
  planPanel:
    "The plan of the agent: a list of plan steps, each with a status. The plan persists across turns. A plan step can wait for time or outside data: the note says since when, and for what.",
  planNone: "The agent has no plan steps.",
  planArchived:
    "At the start of each turn, the app moves the completed and cancelled plan steps to the plan archive. The agent does not see them in its plan.",
  planOff:
    "The Planning capability of this agent is off. The turns do not load or change the plan.",
  turnModel: "The model of this turn",
  stepModel: "This step ran on another model",
  transcriptReplyCut: "The chat shows only the start of this reply",
  requestId: "Provider request ID",
  requestIdHelp: "Give this ID to the support of the provider.",
  requestIdCopied: "Copied the request ID.",
  requestIdCopyFailed:
    "The browser did not copy the request ID. Select the ID and copy it.",
  transcriptWaiting:
    "The message waits for a turn. A turn starts when no other turn runs and the budget of the agent allows it.",
  chatActions:
    "A review runs the wake-up note now. A compaction starts a new history epoch: the summary model replaces the history with a summary, and keeps the latest conversation messages in full. Both count against the budget of the agent.",
  embeddingReset:
    "The search of this agent type then uses keywords only. The app keeps the vectors, so you can turn it on again.",
  embeddingCostChanged: (seen: string) =>
    `The estimate changed after you confirmed ${seen}. Check the new amount.`,
  embeddingSends: (provider: string) =>
    `This model sends store texts, the agent history and HA entity names to ${provider}, at a cost.`,
  dimensionsInvalid: "Dimensions must be a whole number of 1 or more.",
  modelAdd: "Add a model or pattern, then Enter",
  decisionAdd: "Add a model",
  modelListed: "The list already has this entry.",
  patternInvalid:
    "Write <provider>/<model>, for example openai/gpt-6-*, or a pattern that starts with *, for example *claude*.",
  decisionModelInvalid:
    "Write <provider>:<model>, for example openrouter:typesafe/jev-1.14. The provider is openai or openrouter.",
  notifyTargets: "Notification targets",
  notifySearch: "Add a person or notify service",
  notifyEmpty:
    "Nobody gets pin notices. Add a person or a notify service below.",
  notifyNoMatch: "No person or notify service matches.",
  notifyNoLists: "HA does not give its people or notify services now.",
  notifyNoPeople: "HA does not give its people now.",
  notifyNoServices: "HA does not give its notify services now.",
  rowNoModel: (row: string) => `Row ${row} has no model.`,
  rowSameModel: (model: string) =>
    `Two rows have the model ${model}. Remove one.`,
  rowNoLabel: (row: string) => `Row ${row} needs a tier or a note.`,
  rowLifetime: (row: string) => `Row ${row}: write each lifetime as 12h=5.`,
} as const;

/** Sub-agents (task-51.5): agents that a parent agent created. */
export const SUB_AGENTS = {
  mark: "Sub-agent",
  title:
    "A parent agent created this sub-agent and controls it with its tools. The sub-agent has its own core, pipeline and history, under the guardrails of its parent: its core stays inside the parent's core, its spend counts toward the parent's budget, and its model calls count toward the parent's limits. It has no HA entities.",
  treeLabel: (name: string) => `Sub-agents of ${name}`,
  off: "Off",
} as const;

/** The budget column of the agent list (TASK-182). */
export const BUDGET_TEXT = {
  header: "Budget today",
  title:
    "The spend of today against the daily budget of the agent. The spend includes the sub-agents and the calls that run now. The day is the local day of HA.",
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
  week: "The agent with its sub-agents. /report shows the agent alone.",
  daily:
    "The budget of this agent for each local day, in USD. An empty field gives the default budget of the settings.",
} as const;

/** The status of a chat message that a daily budget blocks (TASK-199). */
export const BUDGET_WAIT_TEXT = {
  agent: "Waiting for more agent budget",
  installation: "Waiting for more harness budget",
  needs: (amount: string) => `The next call needs ${amount}.`,
  spent: (spent: string, limit: string) => `Spent today: ${spent} of ${limit}.`,
  changeAgent: "Change the agent budget",
  changeInstallation: "Change the harness budget",
} as const;

/** Built-in items: the reference store (task-31.3). */
export const BUILTIN = {
  mark: "Built-in",
  store:
    "The app writes this store on each start, from the documents of the installed app version. Agents can read and search it. Nobody can change it.",
} as const;

/**
 * The texts of the turn start, the notes in the steps, the stop box and
 * the status next to Send (TASK-162). Each word comes from docs/api.md:
 * "Wake reasons of a code agent" and "Conversation of a code agent".
 */
export const TURN_TEXT = {
  startTitle: "Show what started this turn",
  startCard: "What started this turn",
  responding: "Responding to operator",
  resumed: "Resumed",
  resumeLabel: {
    goal: "goal follow-up",
    budget: "after a budget stop",
    interrupted: "after a restart",
  },
  resumeChip: {
    goal: "Goal follow-up",
    budget: "After a budget stop",
    interrupted: "After a restart",
  },
  resumeWhy: {
    goal: "The goal has work left, so the app started a follow-up turn.",
    budget:
      "The turn stopped when the daily budget was spent. The app resumed it when the budget allowed.",
    interrupted:
      "An app stop cut the turn. The app resumed it after the restart.",
  },
  oldSchedule: "From before triggers",
  oldScheduleNote:
    "The app replaced the schedules with triggers. This turn has the schedule of that time.",
  commitAfter: (hours: number) =>
    `the reminder comes after ${String(hours)} h (turns.commit_reminder_hours)`,
  missed: (n: number) =>
    `${String(n)} ${n === 1 ? "run" : "runs"} missed while the agent was busy or stopped`,
  dropped: (n: number) =>
    `${String(n)} more failures and texts did not fit into this turn. The Report lists them.`,
  clientUpdated:
    "The app updated the hagent client library in env/uv.lock to the version of the app.",
  applyFailed: "The app keeps the last accepted agent.toml.",
  /** The head of each note kind inside the steps. */
  note: {
    progress: "Progress note",
    judge: "Reviewer: course correction",
    reminder: "App reminder",
    stale: "App: files changed since read",
    app: "App note",
  },
  /** The head of a note of the app with a known name. */
  appNote: {
    refusal_recovery: "App: refusal recovery",
    cache_compaction: "App: compaction before the cache expired",
    goal_write_failed: "App: the goal file was not saved",
    "planning.plan_reminder": "App: plan reminder",
    "memory.snapshot": "App: memory snapshot",
    "detect_loops.nudge": "App: repeated tool call",
    user: "App: new wake reasons",
    retry: "App: answer sent back to the agent",
  } as Record<string, string>,
  staleText: "changed after the agent last read it.",
  stopped: "Stopped",
  failed: "Failed",
  /** The plain sentence of each known end of a turn. */
  stop: {
    budgetAgent:
      "The daily budget of this agent is spent. The app resumes the turn when the budget allows.",
    budgetParent:
      "The daily budget of the parent agent is spent. The app resumes the turn when the budget allows.",
    budgetInstallation:
      "The daily budget of the harness of this agent is spent. Raise it in Settings, or the app resumes the turn tomorrow.",
    refusal:
      "The model provider refused the request. Start a new conversation when this repeats.",
    operator: "You stopped the turn.",
    disabled: "The agent was turned off.",
    deleted: "The agent was deleted.",
    codeAgentsOff: "The setting Code agents was turned off.",
    interrupted:
      "An app stop cut the turn. The app resumes it after the restart.",
    loop: "The agent repeated the same step too often, so the app stopped the turn.",
    limit: "The turn reached a run limit of the app.",
    outage: "Home Assistant was not available, so the turn stopped.",
    other: "The turn ended with an error. The trace has the details.",
  },
  /** The status next to Send. */
  status: {
    title: "Status",
    context: "Context",
    budget: "Budget",
    agent: "Agent",
    used: "Used",
    agentBudget: "Agent",
    harness: "Harness",
    calls: "Model calls",
    input: "Input tokens",
    output: "Output tokens",
    reasoning: "Reasoning tokens",
    fromCache: "from cache",
    compact: "/compact",
    change: "Change",
    changeAgent: "Change the agent budget in the definition",
    changeInstallation: "Change the harness budget in Settings",
    report: "Report",
    noReading: "No reading yet",
    help: "The context of the newest turn, and the spend of today against the daily budgets. The day is the local day of HA.",
  },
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
  reason: (text: string) => `Reason: ${text}`,
  /** The plain words of a denial code. Another code shows as it is. */
  codes: {
    out_of_scope: "an entity is outside the scope",
    level: "the agent has no read access to Home Assistant",
    event_not_permitted: "the agent cannot use this event type",
  } as Record<string, string>,
} as const;

/** The agents list and the Create agent menu (TASK-231.2). */
export const AGENTS_TEXT = {
  create: "Create agent",
  kinds: "Agent kinds",
  defaultMark: "Default",
  count: (n: number) => `${n} ${n === 1 ? "agent" : "agents"}`,
  emptyTitle: "No agents yet",
  emptyText:
    "Give an agent a brief and a scope, and it looks after that part of your home.",
  emptyAction: "Create your first agent",
  noKind: "This install can run no agent kind.",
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
  base: "Machine base",
  defaultTitle: "Default machine",
  defaultText:
    "Debian with Python and the hagent default agent. It chats, runs shell commands and keeps timers.",
  templateTitle: "Template repository",
  templateText:
    "A git repository with a setup script and your own agent code. hagent builds the machine from it.",
  repository: "Repository",
  repositoryPlaceholder: "https://github.com/example/energy-planner-machine",
  ref: "Branch or tag",
  check: "Check",
  checking: "Reading the template…",
  found: "Template found at",
  setup: "setup script",
  noSetup: "no setup script",
  port: (n: number, mode: string) =>
    `${String(n)} ${mode} port${n === 1 ? "" : "s"}`,
  needCheck: "Check the repository before Create.",
  hostKey: (host: string, type: string) =>
    `First connection to ${host}. Compare this ${type} host key fingerprint with the one that the host publishes:`,
  privateRepo: "Private repository",
  deployKey: "Deploy key",
  deployKeyHint:
    "An SSH private key with read access to this repository only. Use an ssh URL (git@host:owner/repo.git). hagent stores the key and never shows it again.",
  skills: "Customise skills",
  defaultSkills: "Default skills",
  noDefaultSkills:
    "No default skills. Turn on skills for new machine agents in Settings, Machine, Skills.",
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
  budget: "Budget (USD per day)",
  memory: "Memory (MiB)",
  cpus: "CPUs",
  disk: "Disk (GiB)",
  max: (value: string) => `At most ${value}, the limit of the settings.`,
} as const;

export const NEW_AGENT_TEXT = {
  back: "Agents",
  kind: "Agent kind",
  cancel: "Cancel",
  create: "Create agent",
  namePlaceholder: "Heating",
  codeIntro:
    "An agent with its own git repository. It writes Python, keeps notes and works towards the brief you give it.",
  pipelineIntro:
    "An agent that tries a pipeline of handlers in order before each agent turn.",
  machineIntro:
    "An agent that builds and runs its own harness. It has full control of its own Linux machine: it installs what it needs, changes how it works, and keeps itself running. It reaches models and Home Assistant only through hagent.",
  brief: "Brief",
  briefHint:
    "Tell the agent what to do, what it may touch and what it must never do. Or skip this and chat instead.",
  briefPlaceholder:
    "Keep the living room between 19 and 21 °C while someone is home. Use only the living room climate entity and its window sensor. Never change the boiler schedule. Tell me in chat when a window stays open for more than 15 minutes while heating.",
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
