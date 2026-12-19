# hagent management API

This document is the contract between the hagent app and the management UI.
It describes the JSON API and the change-event WebSocket. Design section 22
sets the UI stack. Design section 7 sets the data that the API manages.

## Terms

- **Management API**: the JSON API that the app serves for the management
  UI. Only the UI uses it.
- **Agent definition**: the configuration of one agent that the user owns
  (design section 7.1).
- **Version**: one saved state of an agent definition. A version never
  changes. Each change to a definition adds a new version (design section
  10.6).
- **Current version**: the newest version of an agent. The runtime uses it
  for new invocations.
- **Private store**: the knowledge store that hagent creates with each agent
  (design section 13.4).
- **Live agent**: an agent that the user did not delete.
- **Change event**: a short message that says that a record changed.

## General rules

- The app serves the API on its HTTP port: 8099, or the port in the app
  options. Ingress forwards requests from
  `/api/hassio_ingress/<token>/` to the app. The UI must use relative URLs,
  for example `api/agents`, not `/api/agents`.
- The app accepts connections only from the Supervisor address,
  `172.30.32.2` (design section 6.1). It refuses other addresses with 403
  `forbidden`. It uses the address of the TCP peer, not a header. Before the
  app is ready, it refuses all requests with 503 `not_ready`. See "Ingress
  options". One path is exempt: the integration link, `api/link/ws`. HA
  Core connects to it directly, and the link checks a shared secret
  instead (see "Integration link").
- The API does not ask for a login. HA authenticates the user before
  Ingress forwards a request (design section 6.1).
- The **Origin check** (TASK-210.5) protects the API of a standalone
  install. A standalone install has no login, so a hostile page in a
  browser on the LAN could otherwise send requests to the API. The check
  applies to each `api/` path except `api/link/ws`:
  - The `Host` header must be a **UI host**: `localhost`, `127.0.0.1` or
    `[::1]` on any port, `link.host` with the app port or with no port,
    or the host and port of an origin in `ingress.ui_origins` (see
    "Ingress options"). Else the API answers 403 `foreign_host`, also for
    a `GET`. This stops DNS rebinding: a rebound host name is not a UI
    host.
  - An `Origin` header must have the same host and port as `Host`, else
    403 `foreign_origin`. The sandbox origins of machine agents use other
    ports, so the API refuses them (see "Views of a machine agent").
  - A request that can change data (not `GET`, `HEAD` or `OPTIONS`) must
    have an `Origin` header or the header `X-Hagent-UI: 1`, else 403
    `origin_required`. The UI sends `X-Hagent-UI: 1` with each request.
    A script or `curl` call must send it too.
  - On an HA app install, the check does not apply to a request from the
    Supervisor address. Ingress forwards the `Origin` and `Host` of the
    browser, which name the HA host, and the HA login protects Ingress.
  - Before the app is ready, the check refuses each request with 503
    `not_ready`.
- Request and response bodies are JSON objects, with the content type
  `application/json`.
- IDs are 32 lower-case hexadecimal characters.
- Times are ISO 8601 text in UTC, for example
  `2026-11-14T23:03:00.123456+00:00`.
- A field name in this document uses dots for nested fields. For example,
  `tools.ha.level` is the field `level` in the object `ha` in the object
  `tools`.
- JSON has no `NaN`, `Infinity` or `-Infinity`. The API refuses a body
  with these tokens (`invalid_json`). A response never holds them: the app
  writes a number that is not finite as `null`.

## Errors

Each error response has this body:

```json
{"error": {"code": "version_conflict", "message": "...", "details": {}}}
```

- `code` is a stable identifier. The UI uses it to select a behaviour.
- `message` is English text for a person.
- `details` is optional. Its content depends on the code.

| Status | Code | Cause |
|---|---|---|
| 400 | `invalid_json` | The body is not JSON, or it holds `NaN`, `Infinity` or `-Infinity`. |
| 400 | `invalid_body` | The body is JSON, but a field is missing or has the wrong type. |
| 400 | `invalid_query` | A query parameter is missing or is not valid. |
| 400 | `private_store_choice_required` | A delete request did not say what to do with the private store. `details.choices` lists the values. |
| 403 | `forbidden` | The connection does not come from an allowed address. |
| 404 | `not_found` | The path does not exist. |
| 404 | `agent_not_found` | The agent does not exist, or the user deleted it. |
| 404 | `version_not_found` | The agent has no version with this number. |
| 405 | `method_not_allowed` | The path does not accept this method. |
| 409 | `name_conflict` | Another live agent has the same name. Names are not case-sensitive. |
| 409 | `version_conflict` | The `base_version` is not the current version. `details.current_version` gives the current version. |
| 409 | `private_store_in_use` | Other agents attach the private store, so the app cannot delete it. `details.agent_ids` lists them. |
| 409 | `sub_agent_limit` | The parent has 20 live sub-agents, or the tree below its top agent has 50 (a create or a copy of a sub-agent). |
| 409 | `builtin_store` | The store is a built-in store. The app writes it, and nobody can change it. |
| 422 | `definition_invalid` | The definition is not valid. `details` lists the errors. |
| 503 | `not_ready` | The app is starting or stopping. Try again later. |

For `definition_invalid`, each item of `details` has these fields:

| Field | Content |
|---|---|
| `loc` | The path of the field, as a list. For example, `["tools", "ha", "level"]`. An empty list means the whole definition. |
| `msg` | English text for a person. |
| `type` | A stable identifier of the error kind. |

The app checks the knowledge stores of a definition against its database.
These checks use the `type` values `store_not_found`, `store_type`,
`stores_not_supported`,
`private_store_missing`, `private_store_access` and
`builtin_store_access`. A sub-agent core that passes the core of an
ancestor (design section 7.6) gives one item for each part, with the
`type` `exceeds_parent`. A change of `kind` gives the `type` `kind_fixed`.
A sub-agent with the kind `code` gives the `type` `kind_not_allowed`.

## Agent definition

The definition holds the fields of design section 7.1. The definition is
the **core** of the agent: the part that the user owns and the agent cannot
change through any tool (ADR 2026-11-22). The agent owns its **pipeline**
apart from it (see "Pipeline"). The app rejects unknown fields. The types are strict: for example, the app rejects the text
`"0.5"` where it expects a number.

`GET api/agents/schema` returns the JSON schema of the definition. The UI can
build its forms from it. `GET api/agents/defaults` returns a definition with
every default value.

| Field | Type | Default | Rules |
|---|---|---|---|
| `name` | text | (needed) | 1 to 64 characters. Unique among live agents. |
| `kind` | `pipeline` or `code` | `pipeline` | The kind of agent (see "Code agents"). The kind is fixed when the agent is made: an edit, a restore or a reset cannot change it. A definition without this field is a `pipeline` agent. |
| `mode` | `live` or `shadow` | `live` | `shadow` only for the kind `code`, else `definition_invalid`. In `live` mode the app carries out each write of the code. In `shadow` mode the code runs on real invocations, and the app records each write but carries out none (see "Shadow mode"). A definition from before this field loads with `live`, and a save of it adds no version. The mode is an operator record of the app database only (TASK-147). It is not in `[core]` of `agent.toml`, so no file of the agent repository holds it, and a change of the mode makes no commit in the repository. A core request or an accepted `[core]` cannot change it. |
| `instructions` | text | (needed) | 1 to 100,000 characters. The fallback instructions. For a code agent, the first text of `AGENTS.md` in its repository. A machine agent does not read it: use `operator_instructions`. |
| `operator_instructions` | text or `null` | `null` | 1 to 100,000 characters, not blank. Only for the kind `code`, else `definition_invalid`. The text of the operator section of `AGENTS.md` (see "Code agents"). |
| `library_skills` | list of skill names or `null` | `null` | TASK-115. Only for the kind `code`, else `definition_invalid`. The **library skills** of the agent: names of skills in the skill library of the app and of shared skills (see "Library skills"). At most 50, each name once. A save refuses a name that the app does not have, with the error type `unknown_library_skill` at `["library_skills", <index>]`. `null` at a create or a reset: the app sets the installation setting `library_skills_default`. `null` after that, or `[]`: no library skill. A restore of a version from before migration `20261202120832` gives `null`. A save of an older definition without the field adds no version. The field is in `[core]` of `agent.toml`, so the agent can change it, and the guard checks each change (see "List the guarded changes"). |
| `models.chat` | model | (needed) | The **fallback model**: the model of each agent turn. |
| `models.summary` | model or `null` | `null` | Only for the kind `pipeline`: a code agent with a summary model fails with `definition_invalid`. `null` means: use `models.chat`, with its `reasoning_effort`. Migration `20261204124430` sets it to `null` in each stored version of each code agent (TASK-143). |
| `models.cache_lifetime` | cache lifetime or `null` | `null` | The prompt cache lifetime of the chat model. `null` uses `default_cache_lifetime` of the settings where the model supports it, else the provider default. A save refuses a lifetime that the lifetime table does not list for `models.chat` (see "Cache lifetimes"). |
| `models.refusal_fallback` | model, `"off"` or `null` | `null` | Only for the kind `code`. The **refusal fallback model**: the model that gets a request of a conversation turn that `models.chat` refuses, after the automatic recovery (see "Refusal recovery"). `null` uses the setting `refusal_fallback_model`. `"off"` turns it off for this agent. It is not the fallback model of the pipeline (`models.chat`). |
| `models.jobs` | table of job models | each `null` | TASK-143. Only for the kind `code`: a pipeline agent with a job model fails with `definition_invalid` (an empty table or a table of `null` is valid). The model of each **job**: a part of a code turn that makes model calls of its own. The keys: `chat_compaction` (the epoch summary of `POST /api/agents/{id}/chat/compact`; purpose `summary`), `advisor` (`code_advisor`), `trajectory_judge` (`code_judge`), `smart_search` (`code_smart_search`), `file_understanding` (`code_file_understanding`) and `goal_verify` (`code_goal_verify`). Each value is a model or `null`. `null` uses the setting `job_models` (TASK-168), else `models.chat` with its `reasoning_effort`. A job model passes the same checks as each model: the app must know it, and the setting `allowed_models` must allow it. The field is in `[core]` of `agent.toml`, so the agent can change it, and the guard checks each change (see "List the guarded changes"). TASK-174 removed the key `compaction`: since TASK-167 the turn compaction makes no model call. The app drops the key from an old request, an old definition version and an old `agent.toml`. |
| `guardrails.models` | removed | | TASK-157 removed the model allowlist and its price limits. A definition, a PUT or an `agent.toml` that still has the field is valid: the app drops the field, and logs it once for each process. The definition never returns it. |
| `guardrails.max_chain_depth` | integer | 10 | 1 to 50. The most handlers that run in one invocation. A handler whose match is false does not count. The next handler gets the step outcome `skipped`, and the fallback gets the invocation. |
| `guardrails.max_model_calls` | integer or null | null | 0 to 100000, or null. The most model calls of handlers in one invocation. null sets no limit for one invocation: the daily budget still applies. Each retry is a call. The fallback turn does not count. Migration 1350 changes a stored value of exactly 10 (the old default) to null. |
| `guardrails.max_pipeline_changes_per_day` | integer | 50 | 0 to 1000. The most pipeline versions that the agent itself makes in the last 24 hours: author `agent`, and `agent:<its own ID>` for its `manage` item tools on itself. Changes by other agents through the `manage` tools, by the user and by the app do not count. |
| `guardrails.max_outputs` | integer | 100 | 0 to 500. The most managed outputs that the agent defines with its `self` tools or in `agent.toml` (see "Managed outputs"). The declared inputs of a code agent count too: the outputs and the inputs together have at most this number (see "agent.toml"). 0 refuses each new output and each input. |
| `guardrails.max_output_changes` | integer | 120 | 0 to 2000. TASK-241.5. The most output values that the agent changes in 60 s, with each write path together: the `self` tools, `output.set`, rule writes, the code library and the machine `/outputs` routes. A write past the bound fails with `rate_limited` and stores nothing. A confirmation of an unchanged value does not count. 0 refuses each change. The bound is a runaway guard only: set it far above the legitimate rate. A machine agent that runs more than one code-agent repository has one bound for all of them. |
| `guardrails.output_keys` | list of key patterns | `[]` | The **outputs allowlist** of keys: at most 50 patterns of the characters `a-z`, `0-9`, `_`, `*` and `?` (shell patterns). A new output or a declared input needs a key that matches one pattern. `[]` permits each key. The outputs store refuses another key with `not_allowed`, and the check of `agent.toml` refuses another input key. |
| `guardrails.output_platforms` | list of platforms | `[]` | The outputs allowlist of platforms: `sensor` and `binary_sensor` for outputs, `button`, `select`, `number`, `text` and `switch` for the declared inputs of a code agent. `[]` permits each platform. The outputs store refuses another platform with `not_allowed`, and the check of `agent.toml` refuses an input on another platform. |
| `guardrails.sub_agent_depth` | integer | 0 | 0 to 3. The nesting depth of sub-agents. 0: no sub-agents. A value of 1 or more needs `budget.daily_usd`: the spend of the sub-agents counts toward it. |
| `guardrails.rollback.enabled` | boolean | `true` | The automatic pipeline rollback (see "Automatic rollback"). |
| `guardrails.rollback.window_seconds` | integer | 86400 | 600 to 2592000. How long the app watches an agent change of the pipeline. |
| `guardrails.rollback.min_invocations` | integer | 30 | 1 to 1000. The fewest invocations of a changed version, and before it, that a comparison needs. The app also waits a quarter of `window_seconds`, and a rise counts only when its lower confidence bound passes the limit (design section 7.5). |
| `guardrails.rollback.max_failure_rate_increase` | number | 0.2 | 0 to 1. The largest rise in the share of invocations with a failed handler step. Steps that failed for a budget, provider or database error do not count. |
| `guardrails.rollback.max_fallback_rate_increase` | number | 0.3 | 0 to 1. The largest rise in the share of invocations that go to the fallback. |
| `guardrails.rollback.max_cost_ratio` | number | 2.0 | 1 to 100. The largest ratio of the mean cost per invocation after the change to the mean cost before it. |
| `guardrails.rollback.min_cost_increase_usd` | number | 0.001 | 0 to 10. A rise of the mean cost per invocation below this never causes a rollback. |
| `guardrails.rollback.max_new_cost_usd` | number | 0.01 | 0 to 10. When the mean cost before the change is zero, the ratio does not apply: the mean cost per invocation after the change must pass this value. |
| `inputs.entities` | list of entity IDs | `[]` | |
| `inputs.devices` | list of device IDs | `[]` | |
| `result.type` | `none`, `text` or `structured` | `text` | |
| `result.schema` | object or `null` | `null` | Needed for `structured`, with `"type": "object"`. Not permitted for the other types. A create or a save runs the safe validator on it (`docs/design-code-first.md`, section 11.4). A schema that it refuses gives `definition_invalid` with one item: `loc` `["result", "schema"]`, the reason in `msg` and the type `invalid_schema`. |
| `tools.self` | true or false | `false` | |
| `tools.knowledge` | true or false | `true` | |
| `tools.memory` | true or false | `true` | |
| `tools.manage` | true or false | `false` | Read and change the management data of the whole installation (design section 8): other agents (no agent changes its own core), rules and triggers of any agent, knowledge stores and files, and the settings except API keys. The `ha` level does not limit it. |
| `tools.workspace` | true or false | `false` | The workspace tools and the `output_file` argument of the data tools (see "Workspaces"). |
| `tools.sandbox` | true or false | `false` | `sandbox.run`: bash and Python code in the isolated sandbox (see "Code sandbox"). It needs `tools.workspace`. |
| `tools.skill` | true or false | `false` | `skill.list`, `skill.load` and `skill.write`: the skills that the agent sees, and its own skills (see "Skills"). |
| `tools.peer` | true or false | `false` | `peer.list` and `peer.send`: messages to the peer agents of `peers.send_to` (see "Peer tools"). An agent receives messages without it. A sub-agent never has it. |
| `tools.radio` | true or false | `false` | TASK-254.3. The `radio` tools and the `/radio` paths of the machine channel: the scanners, the devices and the RSSI history of the radio store, and the event triggers with `radio_events` (design section 8 and section 12). A machine agent reads it (`docs/design-machine.md` section 5.12). |
| `tools.ha.read` | scope | empty | TASK-248. The entities that the agent can read. See "HA scope". |
| `tools.ha.control` | scope | empty | TASK-248. The entities that the agent can control. Control implies read. See "HA scope". |
| `tools.ha.services.any` | true or false | `false` | TASK-248. True permits each service that is not indirect. It never permits an indirect service. |
| `tools.ha.services.allow` | list of service names | `[]` | TASK-248. The services that the agent can call in addition to `any`. Each indirect service must be named here. At most 50. |
| `tools.ha.admin` | true or false | `false` | TASK-248. Each entity and service, and the admin tools. Then `read`, `control` and `services` must be empty. |
| `knowledge` | list of attachments | the private store | See "Knowledge attachments". At most 100. |
| `retrieval.mode` | `off`, `assist` or `all` | `off` | |
| `retrieval.result_count` | integer | 5 | 1 to 50. |
| `retrieval.token_limit` | integer | 1000 | 100 to 20,000. |
| `assist.enabled` | true or false | `false` | |
| `budget.daily_usd` | number or `null` | `null` | 0 to 1000. The daily budget of the agent in USD. `null` uses the default agent budget of the settings (see "Settings"). |
| `budget.max_tool_calls` | integer | 10000 | 1 to 1000000. Pipeline agents only: the limit for one agent turn. A code agent definition does not hold it (TASK-82.1). |
| `budget.max_tokens` | integer | 200,000 | 1000 to 10,000,000. Pipeline agents only: the limit for one agent turn. A code agent definition does not hold it (TASK-82.1). |
| `concurrency.mode` | `queued`, `single`, `restart` or `parallel` | `queued` | |
| `concurrency.queue_size` | integer | 10 | 1 to 100. |
| `concurrency.coalesce` | true or false | `true` | Only for mode `queued`. Merge waiting invocations of `concurrency.coalesce_sources` into one invocation (see "Event and schedule data"). `false` turns the merge off. |
| `concurrency.coalesce_sources` | list of `event` and `schedule` | `["event", "schedule"]` | The sources that merge. No other source is permitted. An empty list turns the merge off. |
| `concurrency.coalesce_max_changes` | integer | 100 | 10 to 1000. The most `changes` (or `events`) entries of one merged invocation. |
| `on_failure.mode` | `last_result`, `fixed`, `no_change` or `error` | `last_result` | The result when the fallback cannot give one (design section 9.7). The response path of this result stays `fallback`. |
| `on_failure.value` | any JSON value | `null` | Needed for `fixed`. Not permitted for the other modes. |
| `scheduling.min_interval_seconds` | integer | 60 | 1 to 86,400. |
| `scheduling.max_schedules` | integer | 20 | 0 to 1000. The most triggers of the agent (time and event triggers together). |
| `scheduling.debounce_seconds` | number | 5 | 0 to 3600. The default for each subscription. |
| `summary.instructions` | text or `null` | `null` | 1 to 20,000 characters, not blank. The instructions of the summary model. `null` uses the summary instructions of the settings, or else the built-in default (see "Prompts"). |
| `history.reasoning_turn_max_chars` | integer | `20000` | 0 to 1,000,000. The carried reasoning (design section 13.1): a turn whose stored final response (JSON with the encrypted reasoning) has more characters keeps no reasoning. `0` turns the carried reasoning off, also for the reasoning that is already stored. Characters, not tokens. The app checks a non-zero value when it writes the entry. |
| `history.reasoning_epoch_max_chars` | integer | `100000` | 0 to 10,000,000. When the stored reasoning of the current epoch would go over this many characters, later turns of the epoch keep none. Stored reasoning stays until the epoch ends. `0` turns the carried reasoning off, also for the reasoning that is already stored. |
| `workspace.quota_mb` | integer or `null` | `null` | 1 to 100,000. The quota of the agent workspace in MiB. `null` uses `workspace_quota_mb` of the settings (see "Workspaces"). |
| `workspace.eviction` | `lru` or `off` | `lru` | `lru`: a write that would pass the quota or the entry limit first evicts the least recently used files that are not pinned (see "Eviction"). `off`: such a write fails and writes nothing. |
| `tool_results.summaries` | true or false | `true` | Automatic summaries of large tool results (see "Large tool results"). `false`: the model receives each result in full, up to the hard limit. |
| `tool_results.threshold_chars` | integer or `null` | `null` | 500 to 1,000,000. A tool result larger than this many characters gets a summary and a result file. `null` uses `tool_result_threshold_chars` of the settings. The hard limit caps it. |
| `tool_results.retention_days` | integer or `null` | `null` | 1 to 365. The app deletes result files of turns older than this. `null` uses `tool_result_retention_days` of the settings. |
| `tool_results.collapse` | true or false | `true` | Early collapse of tool results inside a turn (see "Large tool results"). Each result goes in full to the next model request. Later requests carry a fixed compact form. `false`: each request carries every earlier result in full. |
| `tool_results.collapse_unverified_providers` | true or false | `false` | `true` forces the early collapse also for a chat model whose prompt cache form is not verified with it: the `openai_ttl` form (OpenAI GPT-5.6 and later, direct or through OpenRouter) and OpenRouter routes without trailing breakpoints (Gemini). Without it, the app skips the collapse for such a model and logs this once for each agent. For a live check only. |
| `tool_results.keep_full` | integer | `1` | 1 to 5. The newest tool results that stay in full when `collapse` is on. The results of the newest step always stay in full for one request. A larger value sends more tokens and writes more to the provider cache. |
| `sandbox.cpu_seconds` | integer or `null` | `null` | 1 to 600. The CPU time of each sandbox process. |
| `sandbox.wall_seconds` | integer or `null` | `null` | 1 to 600. The clock time of one sandbox run. |
| `sandbox.memory_mb` | integer or `null` | `null` | 256 to 8192. The address space of each sandbox process in MiB. |
| `sandbox.processes` | integer or `null` | `null` | 1 to 1024. The tasks of the code at one time. A task is a process or a thread: RLIMIT_NPROC counts both. The app adds 2 for bwrap itself. A command of a code agent also gets room for its worker (see "Code sandbox"). |
| `sandbox.run_memory_mb` | integer or `null` | `null` | 256 to 32,768. The private memory (RssAnon + VmSwap: in RAM and in swap) of all processes of one run in MiB. The app samples it every 0.1 s and stops the run above it (`limit` `memory`). It does not lower the process limit. For a code agent it is also the address space of the worker. |
| `sandbox.output_kb` | integer or `null` | `null` | 1 to 1024. The output of stdout and of stderr that the app reads, in KiB. |
| `sandbox.runs_per_turn` | integer or `null` | `null` | 1 to 10000. The sandbox runs in one agent turn. For a code agent, each test run and each one-off run of a turn counts too. The `sandbox_limits` setting, or else the built-in default, is a ceiling for each `sandbox` value: a definition value can only lower it. `null` uses the ceiling (see "Code sandbox"). |
| `turns.commit_reminder_hours` | integer | `6` | 1 to 168. Code agents only. A working tree that stays dirty for this time adds the wake reason `commit_reminder`. |
| `turns.goal_stall_turns` | integer | `6` | 1 to 100. Code agents only. The agent distils its goal from the operator instructions (design-code-first section 11.2). After this count of idle turns in a row, the goal escalates. An idle turn is an ok turn in which the goal loop ran, the agent had goal work that it could do (not every open milestone waits for time or outside data), and no milestone progressed. A turn that a runaway limit ends while the goal verifier rejects its answer also counts (TASK-118): the verifier accepts the answer of a scheduled or goal follow-up turn only after progress, a wait mark on each open milestone, an open pin (TASK-158) or a judged claim. A turn that ends only on an open request still counts. A turn that a chat message, a request decision, an error or an attention text woke ends at its answer and does not count. Then no follow-up turn comes, the goal panel shows "needs operator" with the reason (TASK-109), and the app pins one chat message about the stall (TASK-159). A reply of the operator to that pin, "Resume goal" (`POST .../goal/resume`), or a change of the operator instructions ends the escalation. "Resume goal" unpins the open stall pin. TASK-100 removed `turns.goal`: an old definition with it still loads, and the next save leaves it out. |
| `peers.send_to` | list of agent IDs | `[]` | At most 50, each once. The peer agents that the agent may send messages to. Each ID names an agent that is not this agent and not a sub-agent: else `definition_invalid` with the type `peer_not_found`, `peer_self` or `peer_sub_agent`. The ID of a deleted agent passes, so that a restore works; a message to it fails. A sub-agent has an empty list. |
| `peers.accept_from` | list of agent IDs | `[]` | As `peers.send_to`. The peer agents whose messages the agent accepts. |
| `peers.max_depth` | integer | 3 | 1 to 10. The most messages in one chain (see "Peer tools"). The app uses the lower value of the sender and the receiver. |
| `peers.max_per_hour` | integer | 12 | 1 to 120. The most messages from one sender to one receiver in one hour. The app uses the lower value of the sender and the receiver. |
| `machine.egress` | list of text | `[]` | Only for the kind `machine`, else `definition_invalid`; the data of another kind does not have the key. At most 200 entries. The hosts that the machine can reach: `host:port` or `*.domain:port`. `*.domain` covers the names below `domain`, not `domain`. The host is an ASCII name (`xn--...` for an international name), an IPv4 address or an IPv6 address in brackets. A save writes lower case, removes a dot at the end and removes a repeated entry. A private address works only as an IP address on the list. On the main HTTP port of hagent and on the ports of the sandbox origins, an IP address on the list opens nothing: the machine cannot reach hagent itself. Only a person changes the list: a `manage` tool gets `person_only_field`. Design-machine section 10 has the rules. |
| `machine.limits` | object | `{}` | Only for the kind `machine`, else `definition_invalid`. The fields `memory_mib` (128 to 1048576), `cpus` (0.1 to 256) and `disk_gib` (1 to 65536); each is null or absent for the machine setting. A save above the machine setting (`memory_mib`, `cpu_percent` / 100, `disk_gib`) gives `definition_invalid` with the error type `limit_above_setting`. The app applies the values to the machine and to its disk at the next converge, with no restart. Only a person changes the limits: a `manage` tool gets `person_only_field`. Design-machine section 19 has the rules. |
| `machine.repos` | object | `{}` | TASK-241.7. Only for the kind `machine`, else `definition_invalid`. The settings of each git repository that the machine registers (`PUT /self/repos/{name}` of the channel), by its name (a-z, 0-9, `_` and `-`, at most 64 characters). At most 16 entries. Each entry holds `remote`: an object with the fields of `remote` (a GitHub repository over HTTPS, `push`, `allow_public`), or missing. The app pushes `main` of the mirror of the repository there (design-machine section 21). The data of an agent with no entry does not have the key. Only a person changes it: a `manage` tool gets `person_only_field`, and the channel has no route that sets it. A copy of an agent has none. |
| `trajectory_judge.enabled` | boolean | `true` | TASK-242. Only for the kind `code`: another kind with `false` gives `definition_invalid`, and the data of another kind does not have the key. The operator switch of the **trajectory judge**: the harness `TrajectoryJudge`, a second model that reviews each turn and can steer the agent (design-code-first sections 11.2 and 19.1). `false` turns the judge off for this agent. Only a person changes the switch. The field is not in `[core]` of `agent.toml`, so a change of that file never changes it. A `manage` tool that changes it, makes a new agent with it off, or copies an agent with it off gets `person_only_field`. The definition model maps the old flag `capabilities.trajectory_judge` to nothing: migration `20261212045621_trajectory_judge_switch` mapped it once (see below). |
| `remote` | object or missing | missing | TASK-66.11.1. Only for the kind `code`: another kind with a remote gives `definition_invalid`. The GitHub repository that gets the push of the agent repository (design-code-first section 21): `url` (`https://github.com/<owner>/<repository>`, optional `.git`; each other address gives `definition_invalid`), `push` (default `true`) and `allow_public` (default `false`: the second confirmation of the operator for a public repository, which then gets the code and the run history). Missing: no push. The data of an agent with no remote does not have the key. The field is in `[core.remote]` of `agent.toml`, but only a person changes it: the guard rejects each change of `[core.remote]` by the agent, its removal included. A `manage` tool that sets, changes or removes it, or makes a new agent with it, gets `person_only_field`. A copy of an agent has no remote. |
| `skills` | list of skill references | `[]` | At most 20, each name once. A **skill reference** is `{"name": "<skill name>", "version": <integer> | null, "enabled": true | false}`. A `version` of `null` loads the current version. `enabled` is optional, with the default `true`. `false` keeps the skill in the list, but the agent does not get it (TASK-210.29). The app returns `enabled` only when it is `false`. The runtime loads each skill into every turn of the agent, after the instructions (see "Skills"). A save does not check that the skill exists: a reference that the agent cannot see gives a "Not available" line in the prompt. |

TASK-82.1 removed `worker.*` and `capabilities.*` from the definition. A
code agent now gets fixed internal worker limits and fixed capabilities
(`app/src/hagent_app/code/fixed.py`). The limits protect the host: only a
runaway worker reaches them. Each capability of design-code-first section
19.1 is on, except `refine_output` (TASK-114). A definition that holds
`worker` or `capabilities` still loads. The next save leaves them out. A
code agent definition also leaves out `budget.max_tool_calls` and
`budget.max_tokens`.

TASK-242 gave the trajectory judge an operator switch again:
`trajectory_judge.enabled`. Release 0.6.0 had the flag
`capabilities.trajectory_judge`. The migration
`20261212045621_trajectory_judge_switch` maps it once: each code agent
definition version with the old flag `false` and no switch gets
`trajectory_judge.enabled` `false`. The other old flags keep the TASK-82.1
behaviour. After the migration, the app ignores the old flag in each
source: a request, a `manage` patch and the `[core]` table of
`agent.toml`. An agent can write these, so the old flag must not change
the switch.

TASK-82.2 moved the **runtime settings** of a code agent to the
`[runtime]` table of its `agent.toml` (design-code-first section 6):
`models.cache_lifetime`, `concurrency.*`, `on_failure.*`, `scheduling.*`
and `tool_results.*`. A code agent definition does not hold them. A
definition that holds them still loads: the fields take their defaults,
and the next save leaves them out. `models.chat` stays: it is the chat
model of a new code agent until its `agent.toml` sets
`runtime.models.chat`. The first repository sync of an older agent moves
the values of its `[core]` table into `[runtime]` once. Pipeline and
machine agents keep these fields in the definition.

Formats:

- A **model** is `{"provider": "openai" | "openrouter" | "anthropic", "model": "<name>",
  "reasoning_effort": "minimal" | "low" | "medium" | "high" | null}`.
  `reasoning_effort` is optional, and `null` is the default. A **reasoning
  effort** tells a reasoning model how much to think before it answers.
  For a pipeline agent, `null` sends nothing, so the provider default
  applies. For the conversation turns of a code agent with
  `capabilities.thinking` on (the default), `null` sends `medium`, and the
  meter records `medium` (`docs/design-code-first.md` section 19.1). The
  app sends the
  effort in the form of each provider (design section 16): `reasoning.effort`
  to OpenAI, `reasoning: {"effort": ..., "enabled": true}` to
  OpenRouter, and the thinking settings of the Messages API to Anthropic.
  It sends no effort to an OpenAI model without reasoning. An
  allowed model and the decision model of the pipeline take no
  `reasoning_effort`: the app rejects it there. The provider `anthropic`
  is the direct Anthropic Messages API (TASK-195). It serves chat models
  only: a decision model, the refusal fallback model and the embedding
  model take only `openai` or `openrouter`. A definition from before
  this field loads with `null`, and a save of it adds no version.
- A **cache lifetime** is `in_memory`, `5m`, `30m`, `1h`, `12h` or `24h`.
- An **entity ID** is `<domain>.<object ID>`, in lower-case letters, digits
  and underscores. For example, `climate.<room>`.
- A **service name** is `<domain>.<service>`. The service can be `*` for
  all services of the domain.
- A list must not contain the same item twice. A list holds at most 500
  items.

The design gives no default for `budget.max_tokens` and
`scheduling.debounce_seconds`. Task-7 chose the defaults above.

### Migration of older definitions

Migration 1300 (task-51.1) converts each stored definition: each version
and the stored built-in definition of the admin agent of earlier versions.

| Before | After |
|---|---|
| `models.decision` | An entry of `guardrails.models` (migration 20261205011930 of TASK-157 removes the list), and the decision model of the pipeline (pipeline version 1). |
| `models.review` | An entry of `guardrails.models` (removed later, as above). Every agent turn uses the fallback model. When it differed from `models.chat`, the reason of pipeline version 1 says that review turns now use the fallback model until a scheduled model-call handler (task-51.3) takes them over, and the app log says it once on the next start. |
| `review.enabled` `false` | `wake_up.min_interval_seconds` `null`. |
| `review.mode` `cron` (any cron) | `wake_up.min_interval_seconds` 86,400. |
| `review.mode` `flexible` | `wake_up.min_interval_seconds` = `review.max_interval_seconds`. This keeps the old guarantee of one review in each maximum interval. |
| `review.prompt` | `wake_up.note`. |
| `fallback` | `on_failure`. |
| the rules of the agent | The rule handlers of pipeline version 1, in their order, versions and states. |
| reviews on (a live agent) | Also a cron schedule item with `review: true` at the old cadence, owned by the agent: mode `cron` keeps its expression; mode `flexible` gets a cron expression for `review.default_interval_seconds`, rounded to the nearest minute, hour or day, and moved up a unit at 60 minutes or 24 hours: under an hour, every n minutes; under a day, every n hours (21,600 gives `0 */6 * * *`); else daily at 04:00 or every n days. The cron form is an approximation: a step that does not divide 60 minutes or 24 hours restarts at the full hour or at midnight, and "every n days" restarts on the first day of each month. The migration makes it, so it works without `tools.self`. The agent can change or delete it with the `self` tools. Its review turns get the wake-up note. |

TASK-160 changes the result of this migration again: each
`wake_up.min_interval_seconds` becomes a conversation trigger, and each
schedule item with `review: true` becomes a time trigger with
`deliver = "code"` and `review: true` (the review mark, see "Event and
schedule data"). Its review handler therefore still answers it.

The table `review_next` and the tools `self.get_next_review` and
`self.set_next_review` are gone. An agent whose instructions still name one
of these tools sees it in its tool list, and each call fails with
`tool_removed` and a text that names `self.create` with a time trigger.

A definition from before task-57 has no `concurrency.coalesce`,
`concurrency.coalesce_sources` and `concurrency.coalesce_max_changes`. It loads with the defaults, so the merge
is on for each agent in mode `queued`. Set `concurrency.coalesce` to
`false` to keep the earlier behaviour.

### Event and schedule data

A **trigger** (TASK-160, design section 12) has `type` `time` or `event`,
and `deliver` `code` (the default) or `conversation`. A trigger that
delivers to the code makes an invocation with the source `event` (an event
trigger) or `schedule` (a time trigger). Rules, pipeline handlers and
agent turns receive this caller data as `data`. A trigger that delivers to
the conversation makes a turn without the code (see "Conversation
triggers").

Each code delivery has the block `trigger`:

```json
{"trigger": {"id": "<declared ID or item ID>", "item_id": "<item ID>",
             "type": "time", "deliver": "code", "due_at": "...",
             "missed_count": 1, "note": "...",
             "instructions": "the instructions of the trigger, or absent",
             "every_seconds": 300, "data": {"purpose": "control step"}}}
```

The block also repeats the spec of the trigger, so that a receiver (and
the trigger card of the chat) needs no other request. Each field is absent
when the spec does not set it:

- A time trigger: `cron`, `every_seconds`, or `at` (the run time of a
  one-run trigger, ISO 8601).
- An event trigger: `entity_ids` or `event_type`, and `debounce_seconds`
  (the effective debounce period: the spec value, at least the
  `scheduling.debounce_seconds` of the definition).
- Each trigger: `data`, the spec data.
- A time trigger with the review mark: `review: true`.

`due_at` and `missed_count` belong to a time trigger. An event trigger
has no `due_at` in a code delivery.

The blocks `subscription` and `schedule` below are the forms before
TASK-160. They stay, so a rule that matches on them still matches. The
client library gives `invocation.trigger` and `invocation.instructions`.

An `event` invocation of a state change trigger:

```json
{"subscription": {"id": "<item ID>", "event_type": "state_changed"},
 "count": 2,
 "changes": [{"origin": "external", "own": false, "time": "...",
   "entity_id": "light.<room>",
   "old_state": {"state": "off", "attributes": {}, "last_changed": "...",
                 "last_updated": "...", "last_reported": "..."},
   "new_state": {"state": "on", "attributes": {}, "last_changed": "...",
                 "last_updated": "...", "last_reported": "..."}}]}
```

- `count` is the number of changes in the debounce period. `changes` holds
  the last `scheduler.max_changes_per_delivery` of them, in order.
- `old_state` and `new_state` each have `state`, `attributes` and the three
  times of a state read: `last_changed`, `last_updated` and
  `last_reported` ("HA state times"). An attribute-only update moves
  `last_updated`, but not `last_changed`. HA before 2024.3 sends no
  `last_reported`. The delivery then gives `last_updated` in its place, as
  the state cache does. `old_state` is null for a new entity. `new_state`
  is null for a removed entity.
- A backtest replays stored invocations. An invocation stored before
  0.5.38 has only `last_changed`. Read `last_updated` and `last_reported`
  with `.get()`.
- An event trigger of another event type gives `events` in place of
  `changes`. Each entry has `origin`, `own`, `time` and `data`.
- An event trigger with `radio_events` (TASK-254.3) gives `events` too.
  `subscription.event_type` is `hagent.radio`, and the trigger block holds
  `radio_events`, `identity`, `address`, `first` and `reasons` when the
  spec has them. The `data` of each entry holds the radio event: `kind`
  (`device_new`, `device_gone`, `identity_seen` or `identity_gone`), `at`
  (seconds since the epoch), `address`, `identity_id`, `identity_name`,
  `first`, `reason` and `last_seen`. `origin` is `external` and `own` is
  false. The debounce of a radio trigger is a quiet period with a maximum
  wait (design section 12).

A `schedule` invocation:

```json
{"schedule": {"id": "<item ID>", "type": "cron", "due_at": "...",
              "missed_count": 1, "cron": "*/5 * * * *", "note": "..."},
 "data": {"...": "the data of the schedule item"}}
```

**Review mark.** A time trigger with `deliver = "code"` can set
`review: true`. Then the app marks each invocation of the trigger as a
review for handlers that match `data.review`. The invocation keeps the source
`schedule` and goes through the handlers. The app adds
`"review": {"reason": "schedule"}` to the caller data, as for a schedule
with `review: true` before TASK-160. A trigger with `deliver =
"conversation"` cannot set `review: true`: a conversation delivery is a
review already. `review: false` is the same as no field. Migration
`20261205122555_triggers` changes each schedule item with `review: true`
into a time trigger with `deliver = "code"` and `review: true`.

**Reviews (task-59).** A **review** is a convention, not a source. A
review is an invocation whose caller data has `review.reason`. Only the
app writes this key, and only for these sources:

| Trigger | Source | `review.reason` | Handlers |
|---|---|---|---|
| Trigger with `deliver = "conversation"` | `review` | `trigger` | Skipped: always the fallback |
| Time trigger with `review: true` (code delivery) | `schedule` | `schedule` | Yes |
| Change of instructions | `system` | `instructions_changed` | Yes |
| "Run a review now" | `system` | `manual` | Yes |

The link refuses the sources `review` and `system`. Invocations from
before TASK-160 can also have the reason `wake_up` (the minimum wake-up). The app drops a `data.review` key from the caller data of every other
invocation, for example from `hagent.invoke`, an AI Task or a parent agent,
as it does for `data.peer` and `data.fork`. So such a caller cannot make a
review, and a handler guard `data.review is not defined` holds. When no handler answers a review, the fallback
gets the effective wake-up note as the request text, and the provider
calls of the turn have the purpose `review`. When a handler answers the
review after a change of instructions, that review ends, as after a review
turn. A fork handler ends it only when its fork answers. The router keeps
one queued instruction-change review for each epoch. A fork that a review
turn starts with `self.fork` has the purpose `turn`. The automatic rollback
(design section 7.5) counts every review in the failure and fallback
rates. Its mean cost leaves out the reviews with the source `system`.
Invocations from before task-59 keep the source `review` for every review.

**Coalesced invocations (task-57).** In mode `queued`, the router merges
waiting invocations of one agent that have the same **merge key**. The
merge key is the source and the trigger that made the invocation (`event`
or `schedule`). Only a source
in `concurrency.coalesce_sources` merges. A follow-up (for example a review
after a change of instructions), a review (`data.review`) and an Assist or chat message never merge.
The rules:

- A new invocation merges into the waiting invocation with the same merge
  key. It takes no queue slot, so the queue limit never refuses it. Each
  merge key thus holds at most one waiting invocation. A new invocation
  with a merge key that has no waiting invocation needs a free slot, as
  before.
- When an invocation starts, every other waiting invocation with its merge
  key merges into it. This finds the rows of the last app run after a
  restart.
- The invocation that runs is the **head**. A merged invocation is a
  **part**. Its row stays `queued` until the head ends. Then:
  - The head ended (`ok`, `fallback` or `error`): the part ends with the
    status `coalesced`, no path, no result, no cost and `coalesced_into`
    (the ID of the head).
  - The head was cancelled: the part ends `cancelled` with
    `coalesced_into`.
  - The app stopped while the head waited or ran: the part stays `queued`
    and runs again after the next start. The parts of one merge key merge
    again then.
- No model call and no rule run happens for a part, and the integration
  gets no result event for it.
- Two triggers, or an event and a schedule, never merge.
  Invocations of other sources never merge and keep their places in the
  queue. A head runs at its own place, so it can run before a
  non-mergeable invocation that arrived after the head and before a part.
- Merges never cross agents. Peer messages never merge, so the peer rate
  limit counts as before.

The head keeps its source, its caller metadata and its own keys
(`subscription` or `schedule`). The merge changes or adds these keys:

| Key | Content |
|---|---|
| `changes` | `event`: the state changes of every part, in the order of arrival. Each entry also has `latest`: `true` for the last change of its entity. |
| `events` | `event` of another event type: the events of every part, in order. |
| `count` | `event`: the sum of `count` of the parts. |
| `latest` | `event`: `{"<entity ID>": <new state>}`, the new state of each entity from its last change. |
| `schedules` | `schedule`: each fire, in order, with the keys of `schedule` and the `data` of the item. At most the newest 20. |
| `coalesced` | `{"count": <parts>, "omitted": <entries>}`: the number of parts, and the number of entries that a limit dropped. |

`changes` and `events` hold at most `concurrency.coalesce_max_changes`
entries each (default 100). The limit keeps the last change of each
entity first, then the newest other entries. `count` and `latest` stay
complete. The trace of the head lists the parts (see "Read an invocation
trace").

Migration path for rules. A merged invocation has the source and the
trigger of each of its parts, so a rule that matches on `source`,
`data.trigger`, `data.subscription` or `data.schedule` still matches. A rule
that reads `data.changes` sees every change of the burst, so a match on
any change still works. A rule that reads only the first or the last entry
of `changes` reads `data.latest` instead. A rule that must see each event
alone needs an agent with `concurrency.coalesce` set to `false`, or a
`coalesce_sources` list without its source.

### Conversation triggers

A trigger with `deliver = "conversation"` (TASK-160) starts a turn of the
agent model. The code does not run.

- A pipeline agent gets one invocation with the source `review`. It skips
  every handler and always goes to the fallback. Its caller data holds
  `{"review": {"reason": "trigger", "trigger": <the trigger block>}}`.
  Its request text is the instructions of the trigger, else the effective
  wake-up note (see "Prompts").
- A code agent gets a turn with the wake reason `trigger`. The
  instructions of the trigger are the request of the turn.
- The trigger block is the block of "Event and schedule data", with the
  time or the event of the trigger and its `data`. A fire of an event
  trigger adds `count` and `changes` (state changes) or `events` (another
  event type), and `due_at` is the time of the delivery.
- The minimum interval and the skip of a turned-off agent apply as for a
  code delivery, to time and event triggers. A fire of an event trigger
  that comes too soon waits in the buffer of the trigger; further events
  join it, and one turn gets them when the slot is free. `count` counts
  all changes, and `changes` holds the newest
  `scheduler.max_changes_per_delivery`. `scheduler_runs` records each run
  with the source `review`: `deferred` for the first wait, `submitted`
  for a delivered fire, `skipped_unavailable` when the delivery failed.
- Missed runs: a conversation trigger that was due while the app was
  stopped runs once when the app starts, whatever the delay. Its
  `missed_count` counts the missed due times. A code delivery keeps the
  grace period of 10 minutes.
- A further fire of the same trigger joins its review that still waits in
  the queue of a pipeline agent: its changes join the trigger block (the
  newest 10 stay), `count` and `missed_count` add up, and the first
  `due_at` stays. The run row names the same invocation. The join is in
  memory only: after a restart the waiting review has the first block. A
  fire while that review runs waits for its own turn. A code agent merges
  the fires of one trigger in its pending wake in the same way.

**Minimum wake-up (removed).** Before TASK-160, the core field
`wake_up.min_interval_seconds` invoked the fallback when it had no
invocation for the interval. Migration `20261205122555_triggers` gives
each live pipeline agent with this field the trigger
`wakeup-<agent ID>`: a time trigger with `every_seconds` of the interval
and `deliver = "conversation"`, with `wake_up.note` as its instructions
when the core set one (cut to 4,000 characters). A schedule with
`review: true` gets no instructions: its invocation goes to the
handlers, and the fallback gets the effective wake-up note of the
settings or the default. A definition that still holds `wake_up` loads, and
the app drops the field. The interval now counts from the start of the
app and from each fire, not from the last fallback invocation.

### HA scope

TASK-248. `tools.ha` gives the HA access of the agent per target:

- `read` and `control` are scopes. A **scope** has these fields: `all`
  (true or false), `entities`, `devices`, `areas`, `floors`, `labels` and
  `domains` (lists). `entities` has at most 400 entries; each other list
  has at most 200.
- Control implies read. The read scope of the agent is `read`, `control`
  and the inputs together.
- `services` is `{"any": true | false, "allow": [...]}`.
- `admin: true` gives each entity and service. It has no narrower form
  (design section 8).

The rules of the fields:

- A scope with `all` set to true must have empty lists.
- With `admin`, `read`, `control` and `services` must be empty.
- `services` needs a target in `read` or `control`.
- `devices`, `areas`, `floors` and `labels` resolve with the HA target
  rules (TASK-133): they leave out hidden entities, disabled entities and
  entities with an entity category (config or diagnostic). To permit such
  an entity, list it in `entities`. A read of such an entity outside the
  scope fails with `out_of_scope`, and the message says that the entity
  is hidden or has an entity category, and that the operator can add it by
  its entity ID. Only an entity that a scoped device, area, floor or label
  holds gets this text. Each other denial has the plain message, so it
  tells nothing about entities outside the scope.
- An entry of `allow` is an exact name (`light.turn_on`) or a domain
  wildcard (`light.*`).
- Indirect services must be named one by one in `allow`. A wildcard such
  as `script.*` is not permitted, and `any` never covers them. The
  indirect domains are `script`, `automation`, `scene`, `homeassistant`,
  `shell_command`, `rest_command`, `python_script`, `pyscript`, `hassio`,
  `notify`, `recorder`, `zwave_js`, `zha`, `matter`, `knx`, `mqtt`,
  `group`, `logger`, `system_log`, `backup` and `hagent`.

`ha.call_service` is available to an agent with a read or a control
target, and to `admin`. The **control path** permits a call when each
entity that it names is in `control`, and `services` permits the
service. A call with no target, or with an entity of another domain,
needs the exact name of the service in `allow`.

The **read path** permits only response-only services: HA declares the
response as required (`"response": {"optional": false}`), for example
`weather.get_forecasts`. The service must also be on the built-in
allowlist (`weather.get_forecasts`, `calendar.get_events`,
`todo.get_items` and `schedule.get_schedule`), or `allow` must name it
exactly. The call must set `return_response` to true. It must name at least
one target entity, each with the service domain. Each entity that it names
must be in the read scope. An agent with no control target always has the
read path. An agent with a control target has it only when `services`
permits the service too.

A call that names an entity outside the control scope never gets the
control path. Any call on such an entity other than the read path fails
with `out_of_scope`.

#### The old form

Before TASK-248, `tools.ha` had `level` (`none`, `read`, `control` or
`admin`), one `scope` and a `services` list, and the definition had the
field `outputs` (entities that the agent controls at each level). The app
converts the old form to the new form each time it loads a definition: a
stored version, an API body and `agent.toml`. New saves store the new
form. For a transition, `POST api/agents` and `PUT api/agents/{id}`
accept the old form, convert it and return the new form. TASK-248.4
removes the old form from the API. A body with fields of both forms fails
with `definition_invalid` (type `legacy_ha`, `loc` `["tools", "ha"]`).
An empty top-level `outputs` list adds no access, so the app drops it,
also next to `tools.ha` in the new form. A non-empty `outputs` list next
to the new form fails as above. A malformed old field (for example a
`level` that is not a string) fails with `definition_invalid` too.

| Old form | New form |
|---|---|
| level `none` | empty |
| level `read`, scope S | `read` S |
| level `control`, scope S | `control` S |
| level `admin` | `admin: true` |
| `outputs` O | `control.entities` gets O. An output of an indirect domain goes to `read.entities` (at `none`, it goes away): an output never permitted an indirect service. |
| level `control`, `services: []` | `any: true` |
| level `control`, `services` L | `allow` L, `any: false` |
| level `read`, `services` L | `allow` L, `any: true`: the list keeps its meaning (response-only services of the read path). |

The conversion gives the same decision for each call, except with direct
outputs (design section 8, "The old form", lists the cases). One wider
case uses a service that the old model refused: an indirect service that
an old control list names exactly now also acts on each former output.

The denial codes of the read path:

| Code | Reason |
|---|---|
| `not_response_only` | With no control target: the service can change HA. |
| `not_allowlisted` | The service is response-only, but it is not on the allowlist and `services` does not name it. |
| `return_response_required` | The call does not set `return_response`. |
| `service_metadata` | With no control target: HA declares no metadata for the service. |
| `cross_domain` | A target entity has a domain other than the service domain. |
| `no_target` | The call names no target entity, and `allow` does not name the service. |
| `indirect_service` | The service is indirect, and `allow` does not name it. |
| `out_of_scope` | An entity is outside the read scope, or the call names `all` or `none`. |
| `registry_unavailable` | The registry data is not current. |

A call fails with `too_large` when its JSON text for HA has 4 MiB or more.
The app does not send it: HA would close the connection of all agents. Each
tool that sends a command to HA has this code.

The declared target and field checks (`target_not_declared`,
`unknown_field`) and the template check (`template`) apply too.

A permitted call on the read path is a read. The audit log does not record
it as a change, and a dry run performs it. For an `ha.call_service` call that
passes the scope check, the audit log records the path as its level:
`read`, `control` or `admin`. The rule context item `action_response` uses the same check
(design section 8).

The app does not check that HA entities, devices, areas or labels exist. HA
can be offline, and entities change. The tool executor resolves the scope
at run time.

### Knowledge attachments

Each attachment is
`{"store_id": "<ID>", "access": "read" | "read_write", "inject_main": true | false}`.
The defaults are `read` and `false`.

- The store must exist.
- The store must have the type of the agent: `agent_kind` of the store is the
  kind of the agent. Another type fails with `store_type` (TASK-231.6).
- A machine agent has no knowledge stores. Each attachment fails with
  `stores_not_supported`.
- A store can be attached only once.
- The private store of the agent must stay attached, with `read_write`
  access.
- A built-in store (see "Store object") takes `read` access only.
- On create, the app adds the private store as the first attachment, with
  `read_write` access and `inject_main` set to true. The request does not
  need to name it.

### Code agents

A **code agent** is an agent with the kind `code`. It keeps its logic as
Python code in its own git repository (`docs/design-code-first.md`). The
app makes the repository, keeps its protected files, builds the Python
environment of the agent, and runs each invocation in a warm worker (see
"Code agent invocations").

- Code agents are always on. TASK-82.1 removed the setting `code_agents`
  (the feature flag) and the error `code_agents_off`. A stored value of
  the setting has no effect.
- A code agent cannot be a sub-agent.
- A code agent has no private store and no analysis workspace
  (`docs/design-code-first.md` section 18). `knowledge/` and `workspace/`
  in its working tree replace them. The memory, workspace and sandbox
  tools are not in the tool set of a code agent. A data tool refuses
  `output_file` (see "Output files of the data tools").
- An earlier version made a private store for each code agent. At each
  start, the app removes the private
  store of each live code agent:
  - The store is empty and no other live agent attaches it: the app
    deletes the store and its attachment.
  - Else the app keeps the data. The store becomes a shared store with no
    owner, and the agent attaches it with `read` access.

  Each changed definition gets a new version with the change `edit`. The
  app logs each store with a warning. A second start finds nothing to do.
- With the flag off, an invocation of a code agent, also a test
  invocation, ends with the status `error` and the router code
  `code_runtime_missing`. A code agent never runs as a pipeline agent.
- A code agent cannot use the concurrency mode `parallel`. Since TASK-82.2
  the definition holds no concurrency: the reload check of `[runtime]`
  refuses the mode.
- The app makes the repository when it makes the agent. The **working
  tree** is `<data folder>/agents/<agent ID>/tree/`. The **git
  directory**, which holds the history, is
  `<data folder>/agents/<agent ID>/git/`. The repository has the one
  branch `main`. The first commit has the author `app`. The **brain
  repository** `<data folder>/agents/<agent ID>/brain/` is a second, bare
  repository. Only the app writes it. Its one branch `brain` holds the
  brain folder (TASK-200).
- TASK-109 replaced the protected files `core.toml` and `OPERATOR.md`.
  The definition without the two instruction texts is the `[core]` table
  of `agent.toml`, and `operator_instructions` is the operator section of
  `AGENTS.md`, between two marker lines. Fixed rules of the app check
  each change of the agent to these files (see "List the guarded
  changes"). After each
  change of the definition, the app renders the `[core]` table and the
  operator section again and commits each changed file with the author
  `operator`. The commit holds no other file. The app makes
  this commit from the accepted content, not from the bytes in the tree.
  Git reads no attribute from the tree, so a `.gitattributes` file in the
  tree does not change the stored bytes.
- Before TASK-109, when a protected file in the tree differed from the
  approved content, or its mode was not 0600, the app wrote the approved
  content back with mode 0600. No file of the tree is protected now. Old events `protected_file_restored` hold the path
  and a reason: `changed`, `missing`, `symlink`, `hard_link`,
  `not_a_file`, `too_large`, `other_device` or `mode`. The event never
  holds the content of the file in the tree.
- The **brain folder** `.hagent/` of the tree holds the conversation
  history of the agent (`.hagent/history/`, one folder for each turn) and
  the chat transcript (`.hagent/chat.jsonl`). Only the app writes it. At
  the end of each conversation turn, the app commits the folder with the
  author `app` to the branch `brain` of the brain repository. Since
  TASK-200, `main` gets no commit of the app for the brain folder. Each
  commit of the agent (`git.commit`) carries the brain folder of that
  moment. Earlier brain commits of the app on `main` stay. The tree keeps
  the newest 50 turns, and git keeps the older ones. The app also removes the oldest turns until
  the folder holds at most 192 MiB. The newest turn and the turn that the
  next turn continues from stay. A turn that
  fails before its first provider call (for example when the daily budget
  is spent) keeps no history in the tree. The agent reads the folder, but its tools
  cannot write it (`protected_file`). The tree quota does not count it.
  Operational records (audit rows, shadow writes, invocation records,
  cost, error fingerprints, fix attempts and blocks) stay in the app
  database.
- An earlier version kept the conversation history in the app database.
  At each start, and before the first turn of an
  agent, the app copies the history of each code agent into the tree once.
  It then records the event `history_migrated` with the count of copied
  turns (`detail.runs`). Then it commits the old runs to git in batches,
  oldest first, removes the oldest runs past the newest 50 or past the
  size limit, and commits the brain folder. Each copied run reaches the git history. A failed copy records no event: the app
  logs it and starts, and each turn of that agent fails with an error that
  starts with `history:` until a copy works. A failed commit is only
  logged: the next turn commits again.
- When the brain commit skips a file of `.hagent/` (for example a file
  above 16 MiB, or a conversation snapshot file
  `.hagent/history/<run>/snapshots/<file>` above 64 MiB), the app records the event `brain_file_skipped` with the
  path and `detail.reason`. The branch keeps the old bytes of that path.
- The app removes an old turn from the tree only when `main` or the
  branch `brain` holds each file of the turn. A turn with a file that the commit skipped stays in
  the tree, up to the newest 3 such turns. When the app removes an older
  one, it records the event `brain_run_dropped`. `path` is the run folder.
  `detail.missing` lists the files that git lacks (at most 100), and
  `detail.limit_runs` is the bound of such turns.
- When the brain commit cannot read the brain folder (more than 2,000
  files or more than 256 MiB in all), the app commits nothing and records
  the event `brain_commit_failed`. `detail` holds `commit` (the commit
  message), `error`, `limit_bytes` and `limit_files`. The tree keeps the
  history, and the next commit tries again. Before each commit, the app
  first commits the old turns to git in batches and then removes them
  from the tree, so a folder above the limit comes back below it. A
  commit of the agent that cannot read the brain folder leaves it out,
  commits the changes of the agent, and records the same event.
- The brain repository gets a repack after 100 new brain commits and once
  a day at the quiet hour. Above 2 GiB, the app replaces the branch
  `brain` with one commit of its last tree, removes the old objects, and
  records the event `brain_squashed`. `detail` holds `commits`,
  `before_bytes`, `after_bytes`, `limit_bytes` and `unpushed` (events
  before TASK-228 also hold `limit_commits`). A turn that only the old
  commits held is then lost on this host; a remote keeps it when the app
  pushed it (see the push state). With a remote that has push on, the
  squash waits while the remote has not got the brain head, up to 3 GiB.
  Above that cap it runs anyway, and `unpushed` is `true`: the remote did
  not get all of the history. No
  commit count starts a squash. The squash has a time limit of 600
  seconds. A failed squash records no event. The next try waits one hour,
  and the wait doubles with each failure in a row up to 7 days.
- Each turn fails with an error that holds `diverged` when the history in
  the tree holds a run of that turn or of a later turn. The app database
  and the tree then diverged, for example after a restore of only one of
  them.
- The `[core]` table holds no `null`: a field with the value `null` is not in the
  file. `result.schema` and `on_failure.value` hold JSON text.
- The **environment files** are `env/pyproject.toml` and `env/uv.lock`.
  The agent changes only `[project].dependencies` of `env/pyproject.toml`
  (TASK-159, see "List the guarded changes"). The app writes `uv.lock`.
  The app database holds the accepted copy, and
  the two files in the tree are a rendering of it. A new code agent gets
  a copy of the base template of the app, once. A later app update does
  not change this copy, except for the hash of the client wheel (see
  below). A code agent that an earlier version made has a
  placeholder environment in its tree. Its next sync commits the
  template with the author `operator`.
- The **client wheel** is the wheel of the client library `hagent` at
  `/opt/hagent/wheels/`. It belongs to the app. At each start, with the
  flag on, the app compares the `hagent` wheel entry of each accepted
  lock with the entry of the base template (TASK-93). When only the hash
  differs, the app writes the new hash into that entry. The other pins do
  not change. Then the app builds the environment from the new copy. A
  good build stores the copy, records `env_built` and `client_updated`,
  reloads the worker and commits `env/uv.lock` with the author
  `operator`. A failed build keeps the old copy and the old environment,
  records `env_build_failed`, and the next start tries again. The update
  holds the build lock of the agent. A lock with no single entry for the
  file name of
  the template wheel (another client version) stays as it is.
- With the flag on, the app builds the **environment** of each code agent
  from the accepted copy, never from the files in the tree. The
  environment is at `<data folder>/envs/<agent ID>/`. uv installs wheels
  only (`--no-build`), with the CPython 3.14 of the sandbox root. Then the
  app compiles each file with `compileall` and the base interpreter of the
  sandbox root. uv does not compile (`--compile-bytecode`), because then
  uv starts the interpreter of the new environment, and that interpreter
  runs the `.pth` files of the packages in the app. One uv cache at `<data folder>/uv-cache/` serves all
  agents. After the build, the app imports each top-level module of the
  direct dependencies in the sandbox. Only then does the new environment
  come into force. A failed build or import check keeps the old
  environment. The app builds again only when the accepted copy changes,
  and once more for a failed build at each app start. With the flag off,
  the app builds nothing.
- The app records the event `env_built` with the digest (the SHA-256 of
  the two files) and the build folder, and the event `env_build_failed`
  with the digest, the failed step (`files`, `interpreter`, `uv`, `sync`,
  `verify`, `compile` or `check`) and the error text. The event
  `client_updated` has `digest`, `build`, `wheel` (the file name),
  `old_hash`, `hash` and `changes` (one line for the agent). It is an
  update entry, as `agent_toml_applied` is: the next turn prompt holds its
  line, and the chat shows it as an app note.
- The import check runs as an outer UID of its own, not as the UID of the
  worker of the agent. So the check does not use the thread limit of a
  running worker. The app keeps each build that a live worker uses, also
  when the build is no longer `current` or `previous`.

### Code agent invocations

With the flag on, the router sends each invocation of a code agent to the
code runtime. A **worker** is one long-lived Python process in the code
sandbox. It imports the **entry function** once, and then runs one
invocation at a time. `entry` in `agent.toml` names it (see "agent.toml";
default `agent:handle`, the function `handle` of the module `agent` in
`src/`). The function gets the invocation and returns a result. The
function is `def` or `async def`.

- The runtime runs the sources `event`, `schedule`, `invoke`, `ai_task`,
  `ai_task_evaluate`, `assist`, `peer`, `input` and `operator`. The
  invocation kind is `event`, `schedule`, `call` (the four call sources),
  `peer`, `input` (a change of a declared input, see "Input invocations")
  or `operator` (the decision of an operator request of the handler code;
  TASK-159 removed the operator requests, so only old records have it). A
  chat
  message (source `chat`) goes to the conversation of the agent (see
  "Chat"). A test invocation runs on a one-off worker as a dry run (see
  "Test invocation"). Each other source (`review`, `system`, `fork`,
  `parent`) ends with the status `error` and the router code
  `code_source_unsupported`.
- The **invocation data** is a JSON object: `id`, `agent_id`, `kind`,
  `now` (an ISO time in the HA time zone), `mode` (`live` or `shadow`, from
  the definition), `commit`
  (`sha` and `dirty` of the run tree), `text`, `data` (the caller data of
  the router), `caller`, `result_schema` and `inputs` (the current value
  of each declared input, by key; see "Input invocations"). With
  `invocation = "typed"`
  in `agent.toml`, the entry function gets the typed `hagent.Invocation`
  instead: a union on `kind` (`EventInvocation`, `ScheduleInvocation`,
  `CallInvocation`, `PeerInvocation`, `InputInvocation`,
  `TestInvocation`). The typed form
  needs the client library in the environment; without it the import of
  the worker fails. Without the line, the function gets the JSON object,
  and `hagent.parse_invocation(invocation)` gives the typed value.
  `hagent.Invocation` is a union, not a model: code that calls
  `Invocation.model_validate(...)` (the TASK-66.5 text) fails. Call
  `hagent.parse_invocation(...)`, or set `invocation = "typed"`.
- For a declared schedule, `data.schedule.id` is its ID in `agent.toml`
  and `data.schedule.item_id` the ID of the scheduler item. For a declared
  subscription, `data.subscription.id` and `data.subscription.item_id`
  are the same pair.
- The **result** is an object, or `None` for an empty result. It can have
  `outputs` (values of managed outputs, by key), `response` (the answer of
  a call), `attention` (a text of at most 2000 characters) and `log`. The
  app checks each result: each output key names an output of the agent,
  each value fits its output, a call of an agent with the result type
  `text` or `structured` has a `response` of that type, and the result
  has at most 1 MiB. A number that is NaN or infinite makes the result
  invalid (code `non_finite`). A raw frame with such a number stops the
  worker (`frame_invalid`). The app sets the outputs of a valid result.
- A valid result ends the invocation with the status `ok` and the path
  `code`. Its `result` is the `response`. If the app cannot set the
  outputs, the status stays `ok`, the record gets the failure `outputs`
  with the fingerprint `outputs:<exception type>`, and the app logs a
  warning.
- An exception, a limit or a worker that does not start ends the
  invocation with the on-failure result of the definition and the
  fallback reason `code_failed`. An invalid result gets the fallback
  reason `invalid_result`. `error` says why.
- A handler failure or an invalid result during an HA outage or in its
  grace time (design section 9.7) gets the fallback reason
  `ha_unavailable` and the record failure `ha_unavailable`. An `event`,
  `schedule` or `input` invocation waits for the end of an HA outage, at
  most 5 minutes. After that it ends with the fallback reason
  `ha_unavailable`, and the handler does not run. After an outage episode
  of 15 minutes (design section 9.7) no invocation waits, and a failure
  gets `code_failed` again.
- The worker runs at nice 10, without SCHED_IDLE. It cannot start a child
  process: `fork`, `vfork` and `clone` without `CLONE_THREAD` fail. It
  sees the run tree at `/code` (read-only), the working tree at `/repo`
  (read-write, the protected files read-only), and the environment at
  `/env` (read-only). Its working folder is `/repo`.
- The limits of one invocation: `sandbox.wall_seconds` (default 60) and
  `sandbox.cpu_seconds` (default 30) of the definition, under the
  `sandbox_limits` ceiling. The app reads the CPU clock of the worker
  process. Past a limit the app stops the worker, and the next invocation
  starts a new worker. The address space of the worker is
  `sandbox.run_memory_mb` (default 2048). The `worker` fields of the
  definition set the other limits.
- The app also checks the worker while it starts and between
  invocations: the CPU time of an idle period (`worker.idle_cpu_seconds`),
  the CPU time of the start (`sandbox.cpu_seconds`, limit `start_cpu`),
  the free disk space, and the quota of the working tree
  (`workspace.quota_mb`). The file size limit of the worker falls with the
  free quota. It does not rise again until the next worker start. A limit
  during the start fails the start. The process limit of the worker is
  `worker.processes` plus 3: 2 for bwrap and 1 for the helper that lowers
  the file size limit.
- A **reload** copies the files of `src/` and `agent.toml` that git
  tracks or does not ignore into a new **run tree**, and starts a new
  worker on it. The copy follows no symlink and refuses a file with more
  than one link. An edit of the working tree changes the running code
  only at a reload. The reload points of this version: an app start, a
  change of the definition, a new environment build, and each other start
  of a worker (the first invocation, and the start after a stop). If the
  new worker cannot import the entry function, the old worker stays, and
  the app records the event `import_failed` with the fingerprint and the
  traceback. A worker that does not start for another reason gives the
  event `worker_start_failed`. Each start also checks and syncs
  `agent.toml` (see "agent.toml").
- At app start, after the HA connection is up, the app starts the workers
  of the most recently invoked code agents, one at a time, at most
  4 (a fixed value; TASK-82.1 removed the setting `max_workers`). Each
  other agent starts its worker on its first invocation. A worker with no invocation for `worker.idle_minutes` stops. The
  app replaces a worker after `worker.life_hours` or
  `worker.life_invocations`.
- The app records each invocation of a code agent: the kind, the commit
  SHA and the dirty flag of the run tree, the environment build, the
  times, the CPU time, stdout and stderr (cut at `worker.output_kb`), the
  checked result, and the failure with its **fingerprint**: a short key
  that names one kind of failure, for example
  `exception:ValueError:agent/__init__.py:handle`, `limit:timeout:event`,
  `limit:thread_start:event` (a timeout after a failed thread start),
  `invalid_result:unknown_output:outputs.flow`. A record from before
  TASK-126 can hold the failure `missing_output` (the old check of
  required outputs). No new record gets it.
  A failure during an HA outage gets the failure `ha_unavailable`
  (TASK-136); its record keeps the fingerprint.

### Input invocations

A **declared input** is an HA entity that a code agent declares in
`[inputs]` of `agent.toml` (see "agent.toml"). The integration creates it
on the agent device (`docs/link.md`, "Declared inputs"). A press, a
selection, a new number or text, and a toggle in HA each start one
invocation with the source `input` and the kind `input`. The router does
not merge input invocations.

The app checks each change against the declaration, stores the value, and
then starts the invocation. `data.input` of the invocation data holds the
change:

| Field | Content |
|---|---|
| `id` | The key of the input in `agent.toml`. |
| `platform` | `button`, `select`, `number`, `text` or `switch`. |
| `value` | The new value: `null` for a button, an option for a select, a number for a number (an integer when it has no fraction), a text for a text, `true` or `false` for a switch. |
| `user_id` | The HA user who acted, or `null` for a change without a user (an automation). |
| `context_id` | The HA context ID of the change, or `null`. |
| `at` | The time when the app stored the change. |

Only the app sets `data.input`: the router drops the key from the caller
data of each other source. `caller` holds `input`, `user_id` and
`context_id` too.

The value stays readable. Each invocation of the agent (each kind, also a
test invocation and `python.run`) has `inputs`: the current value of each
declared input except the buttons, by key. Before the first change, the
value is `initial` of the declaration, or `null`. In the client library,
`invocation.inputs` holds the map, and `InputInvocation.input` gives the
change as `hagent.InputRef`.

A shadow agent keeps its inputs, and their invocations run in shadow mode.
A disabled agent keeps the value of a change, but the router refuses the
invocation (`agent_off`).

### agent.toml

`agent.toml` at the top of the working tree holds the **declarations** of a
code agent (design-code-first section 6). The agent owns the file. The app
reads the copy in the run tree at each worker start, never the working
tree directly. The copy follows no symlink and refuses a file with more
than one link, so a link never reaches the parser.

```toml
entry = "agent:handle"          # module:function in src/
invocation = "typed"            # "typed" or "dict" (the default)

[[triggers]]
id = "wake"
type = "time"
every_seconds = 86400           # or cron = "0 5 * * *"
deliver = "conversation"        # a turn of the model; handle() does not run
instructions = "Check and improve the code. Report what you changed."

[[triggers]]
id = "rooms"
type = "event"
entities = ["sensor.room_a_temperature"]
debounce_seconds = 30
include_own_writes = false      # deliver = "code" is the default

[[triggers]]
id = "door"
type = "event"
event_type = "door_opened"      # admin level only

[[triggers]]
id = "tick"
type = "time"
every_seconds = 300             # or cron = "*/5 * * * *", or at = "..."
note = "control step"
instructions = "Run one control step."
data = { purpose = "control step" }

[outputs.flow_target]           # the table name is the output key
platform = "sensor"
name = "Flow target"
unit = "°C"
device_class = "temperature"
required = false                # optional: true (the default) or false
stale_after_seconds = 900       # optional: this output only
device = "boiler"               # optional: a key of [devices]

[devices.boiler]                # the table name is the device key
name = "Boiler control"         # no room: suggested_area gives it
suggested_area = "utility"      # optional: an HA area ID or name
model = "Flow control"          # optional

[freshness]
stale_after_seconds = 300       # optional: each required output (default)

[tools]
llm_hidden = ["ha.get_history"]

[index]
exclude = ["workspace/raw/**"]

[inputs.too_cold]               # the table name is the input key
platform = "button"             # button | select | number | text | switch
name = "Too cold"
icon = "mdi:snowflake"

[inputs.mode]
platform = "select"
name = "Mode"
options = ["eco", "comfort"]
initial = "eco"
```

- **Form.** Unknown keys fail. An `id` is 1 to 64 characters of `a-z`,
  `0-9` and `_`, and starts with a letter. Each `id` is unique within
  `triggers`. `type` is `time` or `event`. `deliver` is `code` (the
  default) or `conversation`. `instructions` holds 1 to 4,000 characters.
  `entities` holds exact entity IDs: a pattern such as `sensor.room_*`
  fails, and each ID occurs once. `event_type = "state_changed"` fails:
  set `entities`. A time trigger sets exactly one of `cron` (5 fields,
  local time zone), `every_seconds` (1 to 31622400) and `at` (a time with
  a time zone). A time trigger has no event field, and an event trigger
  has no time field. A time trigger with `deliver = "code"` can set
  `review = true`, the review mark (see "Event and schedule data"). An
  output has the fields of the `self.create` output spec
  without `key`, and the optional field `required` (see "Required
  outputs" below). An output `device` names a `[devices]` table of the
  same file (location `outputs.<key>.device`). A device has the fields of
  the `self.create` device spec without `key`, and the file has at most 50
  devices. HA makes an entity ID from the area, the device name and the
  output name, so a device name does not repeat the room, and an output
  name does not repeat the room or the device name. The HA integration
  removes such a leading name (TASK-154). An input has the fields of its platform (see the table
  below) and no `key`. `[tools].llm_hidden` and `[index].exclude` hold at
  most 200 entries each. An old `[goal]` table (TASK-80.1) is ignored:
  the file stays valid, and the `agent_toml_applied` event of the new file
  hash has a note line. The file has at most 64 KiB, is UTF-8, nests arrays
  and tables at most 32 levels deep, and holds no NaN, no infinite number
  and no TOML date or time.
- **Core.** The declarations stay inside the core of the agent. A
  event trigger passes the scope check of `self.create` (the read scope;
  another event type only at the `admin` level; never `call_service`).
  The triggers count toward `scheduling.max_schedules`. A time trigger
  fires at most each `scheduling.min_interval_seconds`. `scheduling.debounce_seconds` is the
  floor of each debounce. The outputs count toward
  `guardrails.max_outputs` and pass the outputs allowlist
  (`guardrails.output_keys`, `guardrails.output_platforms`). The platform
  of an existing output cannot change. The declared inputs count toward
  `guardrails.max_outputs` together with the outputs, and pass the same
  allowlist. The link form of the inputs has at most 1 MiB
  (`inputs_too_large`). Each name in `llm_hidden` is a tool that the core
  turns on.
- **Sync.** A valid file starts the worker with its entry function. After
  the new worker imported the entry function, the app deletes, then
  changes, then creates each trigger and managed output that differs from
  the file. The managed devices (TASK-137) wrap this
  step: first the app deletes each device that the file does not declare
  and no output names, then it creates and changes the declared devices,
  and after the outputs it deletes the other devices that the file does
  not declare. So no output names a missing device, and no delete fails
  with `device_in_use`. A start with no change writes nothing. The
  file owns each trigger, output and device of a code agent: an item that
  the file does not declare goes. `self.create` refuses the kinds
  `trigger`, `output` and `device` for a code agent with
  `declared_in_agent_toml`. `[devices]` and `[outputs]` are not in
  `[core]`, so a new device sets no `reach` flag. The app stores the file as the
  **last valid version**. The declared inputs have no store of their own:
  the last valid version holds them. When it adds, changes or removes an
  input, the app deletes the stored value of each removed input and each
  value that the new declaration refuses, and sends the agent snapshot to
  the integration. The integration then adds or removes the entities. `llm_hidden` and `exclude` are stored
  only; the conversation and the index use them in later versions.
- **Invalid file.** A file that fails a check, a missing file and a file
  that the copy refused change nothing. The worker starts with the entry
  function of the last valid version (else `agent:handle` and the dict
  form). If the import fails, the old worker and the old declarations
  stay. An unexpected error of the check counts as an invalid file with
  the message "the app cannot check the file (internal error)".
- **Waiting check.** When the HA registry or states are not ready, the app
  applies nothing and records no event. The worker starts with the entry
  function of the last valid version, or of the file for a new agent.
- **Old names.** TASK-160. `[[schedules]]`, `[[subscriptions]]` (with
  `kind`) and `[wake]` read as triggers with the same IDs, and the
  `agent_toml_applied` event has a note line. A file of an earlier
  release (its `[core]` has the table `wake_up`) with no `[wake]` gets the
  wake trigger (`every_seconds = 86400`, `deliver = "conversation"`), so
  the default wake of 24 hours stays. The core sync removes `wake_up`, so
  this happens once. A subscription whose ID is also a schedule ID gets the suffix
  `_event`. At the next repository sync, the app writes the file again
  with `[[triggers]]` tables, in the app commit of the sync. A new
  repository has the wake trigger.
- **Required outputs.** TASK-126. A **required output** is a managed
  output that the agent must keep up to date. Each output in `[outputs]`
  is required. `required = false` makes it **optional**. `required = true`
  is the default. The old list of invocation kinds (TASK-108) loads as
  `true`, and the check of the file gives a note. Another value makes the
  file invalid (location `outputs.<key>.required`), and the last valid
  version stays. A last valid version from before TASK-126 makes each
  output required. The next reload reads the file again and stores its
  rule, also when the file did not change.
- **Staleness duration.** The most seconds that a required output can go
  without a write. `stale_after_seconds` in `[freshness]` sets it for
  each required output (default 300). `stale_after_seconds` in an output
  table sets it for that output. The value is a whole number from 10 to
  604800 (7 days). Another value makes the file invalid (location
  `freshness.stale_after_seconds` or
  `outputs.<key>.stale_after_seconds`), and the last valid version stays.
  Both fields belong to the app: the output spec in HA does not have them.
- **Stale output.** A required output is **stale** when the time since
  its newest write is longer than its staleness duration. A write is a
  value in `outputs` of a result or an `output.set` call. A confirmation
  (the same value sent again) counts. A shadow agent sets its outputs for
  real (TASK-150), so the rule is the same in live and in shadow mode. A
  shadow write from before TASK-150 also counts as a write. The count
  starts at the latest of the newest write and the creation of the
  output. A switch between live and shadow mode does not change the
  count. Every 60 seconds, the app checks the stale
  outputs of each code agent that is on, in live and in shadow mode. It
  adds an `error` reason to the pending wake (see "Wake reasons of a code
  agent"). The fingerprint is `stale_outputs:<keys>` (the keys, sorted and
  joined with commas), and the source is `stale_outputs`. The text names
  each key, the time since its last write and its duration. It also tells
  the agent to write or confirm each required output within its duration,
  or to set `required = false`. The app stores the reported set of each
  agent (table `code_stale_outputs`), so an app restart adds no second
  reason. The rules:
  - A set with a key that the last reported set does not have adds a
    reason at once. A reason of the old set that still waits goes.
  - Another set with no new key adds no reason while the warning is open.
  - When no output is stale, the warning clears, and its waiting reason
    goes. A set with no new key adds a reason again only after the warning
    stayed clear for one hour (`STALE_REWARN_HOLD`). So an output that
    goes stale and fresh again and again starts at most one turn an hour.
  - The fix-attempt rule applies. When a reload opens a fix attempt on the
    reason, and the same set is still stale one staleness duration (the
    longest of the set) after the new worker took over, the app reports
    the set once more. That report fails the attempt.

The fields of a declared input. Each input has `platform`, `name` (1 to
64 characters, no control or format characters) and an optional `icon`
(`mdi:<name>`). The key is 1 to 48 characters of `a-z`, `0-9` and `_`, and
starts with a letter.

| Platform | Fields | Value |
|---|---|---|
| `button` | `device_class`: `identify`, `restart` or `update`. | None. Each press starts an invocation. |
| `select` | `options` (required): 1 to 100 unique texts of at most 100 characters, at most 4096 bytes together. `initial`: one of the options. | One of the options. |
| `number` | `min` and `max` (required, `min` < `max`), `step` (default 1, more than 0), `unit`, `mode` (`auto`, `box` or `slider`), `initial`. Each number is finite and at most 10^15 in size. | A number from `min` to `max`. |
| `text` | `min` (default 0) and `max` (default 100, at most 255): the length range. `initial`. There is no pattern: HA Core would run the pattern of agent code. | A text with a length from `min` to `max`. |
| `switch` | `device_class`: `outlet` or `switch`. `initial`. | `true` or `false`. |

A change line of an input has the form `- input added: mode (select
'Mode')`, `- input changed: ...` or `- input removed: mode`.

The repository events of `agent.toml`, with the path `agent.toml`:

| Kind | `detail` |
|---|---|
| `agent_toml_applied` | `sha256` of the file, `changes` (one line for each change, for example `- schedule added: tick (every 300 s)`), `items` (each change as fields), `notes` (the notes of the file, only when it has notes), `commit` and `dirty` of the run tree. |
| `agent_toml_invalid` | `fingerprint` (`agent_toml:invalid`), `sha256` (`null` for a missing or refused file), `errors` (each with `loc`, at most 200 characters, and `msg`, at most 300; at most 20 messages and 4000 characters in total), `kept_sha256` (the last valid version, or `null`), `commit`, `dirty`. The app records it once for each file and messages. A message never holds the content of a refused file. |
| `agent_toml_apply_failed` | `sha256`, `changes` before the failure, `error`, `commit`. A store refused a change after the check. The next start tries again. |
| `library_shadowed` | `paths` and `message`. The run tree holds `src/hagent/` or `src/hagent.*`: it shadows the client library in the worker. Recorded once for each set of paths. |

### Client library

The code of a code agent calls its tools with the client library `hagent`
(design-code-first section 10). The image ships its wheel at
`/opt/hagent/wheels/hagent-0.0.0-py3-none-any.whl`. The base template of
the agent environments names this path and pins the hash of the wheel.

- The module `hagent.self` (TASK-158) has `pin`, `unpin` and
  `list_pins` (see "Pins").
- The modules `hagent.ha`, `hagent.knowledge`, `hagent.llm`,
  `hagent.output` and `hagent.peer` have one function for each **code
  tool**: `ha.get_state`, `ha.find_entities`, `ha.get_history`,
  `ha.get_statistics`, `ha.call_service`, `ha.admin_read`,
  `ha.admin_change`, `knowledge.list`, `knowledge.read`,
  `knowledge.search`, `knowledge.write`, `knowledge.delete`, `llm.ask`,
  `llm.decide`, `llm.list_models`, `output.set`, `peer.list` and `peer.send`. The arguments
  are the arguments of the tool, as keywords. The function returns the
  `data` of the tool result.
- `llm.ask`, `llm.decide` and `llm.list_models` are `self.ask_model`,
  `self.decide` and `self.list_models` for code agents. They are on for
  each code agent and off for each pipeline agent. The other tools need their tool group, as for a turn.
- Each function validates the JSON types of its arguments, then sends the
  call on the channel of the worker. The app runs the call through the
  tool executor: the scope check and the audit log.
  An error raises `hagent.ToolError` with `code` and `message`.
- The agent ID and the invocation ID come from the channel. A call frame
  has only a sequence number, the tool name and the arguments. A call
  with an `agent_id` or `invocation_id` argument fails with
  `invalid_arguments`.
- A call works only while an invocation runs. Else it fails with
  `no_invocation`, also a call from a thread after the function returned.
  A raw call frame between invocations stops the worker (`protocol`).
- A thread that the function starts can call while a later invocation
  runs. The call then acts for that later invocation: it gets its
  invocation ID, its agent snapshot, its guard and its limits. It cannot
  act for another agent, because each worker has its own channel and the
  frame has no identity field. Its audit row has the invocation ID of the
  later invocation.
- A retired tool (`operator.ask`, `operator.request_call`) fails with
  `tool_removed`.
- A tool that is not a code tool fails with `unknown_tool`, also when the
  definition turns on its group.
- One invocation makes at most `worker.tool_calls` calls
  (`tool_call_limit`) and at most `worker.model_calls` LLM and decision
  calls (`model_call_limit`). The model check (TASK-157),
  `guardrails.max_model_calls` of the invocation and the daily budget
  apply to each LLM and decision call (error `model_unknown`,
  `model_not_allowed`, `guardrail` or `budget`).
- The audit log records each call from code, also a read, with the origin
  `code` and the invocation ID. Past a call limit, only the first refused
  call of each limit in an invocation gets a row.
- A command of a code turn (`run_command`) calls the same tools over the
  channel of the command: the `hagent` program and the client library
  (TASK-84).
  These calls have the origin `code` and the turn as their invocation ID.
  Their audit request also holds `live`: `false` for a dry run (the
  default) and `true` when the command asked for real writes (`--live` or
  `HAGENT_LIVE=1`). The channel also knows `logs.invocations`, `logs.read`,
  `logs.errors` and `code.test_invoke`.
- A worker that does not read its replies stops when more than 8 MiB of
  replies wait in the app (`reply_buffer`). A frame with a number that is
  NaN or infinite stops the worker (`frame_invalid`).
- A result of more than 4 MiB fails with `result_too_large`. A failure
  inside the app fails with `call_failed`; the invocation goes on.
  Outside the worker, each call fails with `no_channel`.
- `hagent.Result` is the result type, and `hagent.files.write_atomic`
  writes a file atomically.

### Shadow mode

A code agent with `mode` `shadow` in its definition runs in **shadow
mode** (design-code-first section 16). The code runs on real invocations.
The app records each write of the code to an external entity, but carries
out none. An **external entity** is an HA entity or other data that is not
the agent's own: an entity that `ha.call_service` or `ha.admin_change`
changes, a peer, or a shared store. The managed outputs and managed
devices of the agent are its own entities (TASK-150). A **would-be write**
is one write that the app recorded and did not carry out. Shadow
mode lets a new code agent run beside an old agent before a switch.

**Shadow mode is invisible to the agent** (TASK-146). The agent must act as
in live mode, so the operator can trust a shadow trial. No prompt, skill,
tool description, tool result, error, log or status that the agent or its
code can read names the mode. Only the management API and the UI show it:
`mode` of the definition, `mode` of the invocation records, the audit
status `dry_run` and `GET api/agents/{id}/shadow/writes`. The invocation
data of the code says `mode` `live`. The logs tools of the agent show a
shadow invocation as `live`, and a recorded write with the status `ok`.
The mode is not in `agent.toml` (TASK-147).
Design-code-first section 16 lists the differences that stay: for
example, a recorded peer message gets no answer, and a write to a shared
store fails with `read_only`.

- **Checks.** Each call takes the same checks as in live mode: the tool
  group, the arguments and the scope check of the tool. A refused call
  writes no would-be write.
- **HA writes.** `ha.call_service` and `ha.admin_change` do not reach HA.
  The result has the keys of a live result: `ha.call_service` gives
  `{"context_id": <a new context ID>, "response": null}`, and
  `ha.admin_change` gives `{"result": null}`. A call
  of `ha.call_service` runs for real only if the service is in the read
  allowlist (`weather.get_forecasts`, `calendar.get_events`,
  `todo.get_items`, `schedule.get_schedule`), HA declares it
  response-only, and the call sets `return_response`. A response-only
  service that only `tools.ha.services` permits is recorded.
- **Outputs and managed devices** (TASK-150). They are the agent's own
  entities, so they work as in live mode. `output.set` and the outputs of
  a valid result set the values for real: the values reach HA, and the
  write history gets live writes. The link sends the outputs and devices
  of a shadow agent as for a live agent (link revision 8). A switch
  between live and shadow mode removes no entity and no device. The
  entity IDs, names, areas and the HA history stay. Only the default call
  of a conversation command (a dry run) records an output value as a
  would-be write.
- **Peer messages.** `peer.send` checks the peer as in live mode, and then
  records the message with its text. The peer gets no invocation. The
  result has the keys of a live result, with a new `invocation_id` and the
  `status` `queued`.
- **Knowledge.** `knowledge.write` and `knowledge.delete` run for real on a
  private store that the agent owns. On another store they fail with
  `read_only`, the error of a store with read access only. The files of the agent repository are not tool
  writes: the code writes them for real.
- **Reads and LLM calls** run for real. LLM calls cost money under the
  budget of the agent.
- **Shadow overlay.** A shadow agent reads its own would-be writes. The
  **shadow overlay** is the set of values that the would-be calls of
  `ha.call_service` of one agent would set in HA. `ha.get_state` (one
  entity and a list) and `ha.find_entities` show the overlay value in
  place of the live HA value, for the entities that the agent wrote. The
  `latest` map of the invocation data of an event shows the same values.
  `data.changes` stays the record of the real HA events. `ha.get_history`
  and `ha.get_statistics` read the real HA data. The scope check reads the
  real states.
  - The overlay uses only the would-be writes since the last change of the
    definition to `shadow`, and of the last 24 hours. A change to live
    ends it at once: the first live invocation reads the real HA value. A
    change back to shadow starts an empty overlay.
  - These services set a value: `input_number.set_value`, `increment` and
    `decrement` (the state, as HA writes it, for example `"62.0"`);
    `input_select.select_option`, `select_first`, `select_last`,
    `select_next` and `select_previous`; `input_text.set_value`;
    `turn_on`, `turn_off` and `toggle` of `input_boolean`, `switch`,
    `light` and `fan` (the state `on` or `off`); `climate.set_temperature`
    (the attributes `temperature`, `target_temp_high` and
    `target_temp_low`, and the state from `hvac_mode`);
    `climate.set_hvac_mode` (the state). A temperature is a float.
    `homeassistant.turn_on`, `turn_off` and `toggle` act as the service of
    the entity domain, for `input_boolean`, `switch`, `light` and `fan`.
    Only these entities get a value. Every other entity that a would-be
    write names, for example a group, keeps its live HA value. HA refuses an `input_number` value out of `min` and `max` and
    an option that is not in `options`, and keeps its value. A would-be
    write with such a value keeps the earlier overlay value. With no
    earlier overlay value, the state is the live HA value.
  - A relative service (`toggle`, `increment`, `decrement`, `select_next`,
    `select_previous`) gets its value when the app records the call, from
    the overlay and live value of that moment. A later real HA change does
    not move it.
  - The overlay value stays after a later real HA change, by a person or
    by another agent, for up to 24 hours.
  - A state with an overlay has the keys of a live state, with no marker
    (TASK-146). `last_changed` and `last_updated` get the time of the
    would-be write. `last_reported` gets the same time, but a later live
    report stays. So `last_reported` is never before `last_updated`.
  - Only the agent that wrote sees its overlay. A live agent, another
    shadow agent and a test invocation read the live HA values.
- **Other write tools.** A write tool that the list above does not name is
  recorded and does not run.
- **Audit.** Each recorded call has an audit row with the status
  `dry_run`. When the app cannot record the call, it fails with
  `write_unavailable` and does not run.
- The invocation record has `mode` `shadow`. The invocation data of the
  code has `mode` `live`.
- **Mode switch.** A call is a shadow call if the definition at the start
  of the invocation or the current definition says `shadow`. A switch to
  shadow thus takes effect at the next call, and a switch to live at the
  next invocation.
- **Warning: status in HA.** The agent device, its status sensors and its
  last result stay in HA. The integration fires the HA result event as in
  live mode, so an HA automation that listens to every hagent result sees
  the results of a shadow agent.

#### List the would-be writes

`GET api/agents/{id}/shadow/writes` returns
`{"writes": [<would-be write>, ...]}`, newest first. A **would-be write**
is one row for each target:

| Field | Meaning |
|---|---|
| `id` | The row ID. |
| `agent_id` | The agent. |
| `invocation_id` | The invocation that made the write. |
| `created_at` | The ISO time in UTC when the app recorded the write. |
| `kind` | `ha_write`, `output`, `peer_message` or `write`. |
| `tool` | The tool name, or `result` for the outputs of a result (rows from before TASK-150 only). |
| `target` | The service (`climate.set_temperature`), the admin command type, the output key, or the peer agent ID. `null` when a call names no single target. |
| `entities` | The HA entities that the call names, sorted. |
| `arguments` | The call in the form of its audit request. A peer message also has `text`. An output has `key` and `value`. A call with more than 64 KiB of arguments has `{"cut": true, "chars": <length>}`. |
| `value` | The value of an output. For a would-be call of a relative service (`toggle`, `increment`, `decrement`, `select_next`, `select_previous`), `{"resolved": {"<entity_id>": {"state", "attributes"} or null}}`: the value that the shadow overlay uses. Else `null`. |
| `audit_id` | The audit row of the call, or `null` for the outputs of a result (rows from before TASK-150 only). |

The query parameters are optional:

| Parameter | Meaning |
|---|---|
| `since` | An ISO time with a time zone offset. Only writes at or after it. |
| `until` | An ISO time with a time zone offset. Only writes before it. |
| `kind` | One kind. |
| `invocation_id` | One invocation. |
| `before` | A row ID. Only older rows: the next page. |
| `limit` | 1 to 1000, default 200. |

An unknown agent gives 404 `agent_not_found`. A bad parameter gives 400
`invalid_query`.

### Wake reasons of a code agent

TASK-66.8.1, design-code-first 11.1, 12 and 13. A **wake reason** is a
cause for a conversation turn of a code agent. The kinds are `schedule`,
`error`, `invalid_result`, `attention`, `warning`, `commit_reminder`,
`chat` and `resume`. TASK-159 removed the kind `request_decision`
together with the change requests. The app ignores the
`request_decisions` of a wake that it stored before. No invocation starts a turn. The app merges
the wake reasons of one agent into one **pending wake**:

- A failure merges by its **fingerprint** (the failure class): a count,
  the first and the last time, the latest case, and the IDs of the 5
  newest invocations. A stale-outputs warning (TASK-126, fingerprint
  `stale_outputs:...`, see "agent.toml") is an `error` reason: it merges,
  counts and starts a turn by the same rules as an exception.
- An attention request merges by its text, with a count.
- A **warning** (TASK-82.4) is a record of the `logging` module at level
  WARNING or higher, or a warning of the `warnings` module, that the code
  made during an invocation. It merges by its fingerprint: the module, the
  logger name and level or the warning category, the file and the
  function. The entry keeps a count, the first and the last time, and the
  newest text. The worker sends at most 20 warning items for each
  invocation. The warnings still go to stderr.
- A schedule, a commit reminder, a request decision and a chat message
  merge into any turn.

An **issues turn** is a turn that takes `error`, `invalid_result` or
`attention` reasons, or a turn of `warning` reasons alone. Its prompt shows
all these items as one digest, with their counts. The pacing has fixed
values (TASK-82.4). TASK-82.4 removed the settings
`turns.error_interval_minutes`, `turns.error_turns_per_day`,
`turns.fix_attempts`, `turns.fix_quiet_hours`,
`turns.attention_interval_minutes` and `turns.attention_turns_per_day`. An
old definition with them still loads: the app ignores them, and the next
save drops them.

- At most one issues turn starts in 10 minutes.
- A **delivery** is an issues turn that takes the entry of a fingerprint
  (for an attention request: of its text). A fingerprint with no delivery
  goes into the next issues turn. A fingerprint with `n` deliveries waits
  10 minutes x 1.5^(n - 1) after its last delivery, at most 2 hours. Only
  that fingerprint waits: the others go into the turn.
- Warnings join any turn. A turn of warnings alone starts at most once in
  24 hours.
- A fingerprint with no failure for 24 hours starts again at 0
  deliveries.

A chat message passes the pacing: a person waits. The app binds the
conversation runner (TASK-66.8.2) at start. Without a runner, the wakes
stay pending, and no turn counts. A wake reason that arrives while a turn
runs joins that turn before its next model request (TASK-80.3), under the
same pacing. The
turn record (`reasons`, `wake`) and the source of its invocation row then
hold it, and a chat message that joins gets the final text of the turn as
its reply. The chat waits for the end of the turn. With a goal
(design-code-first 11.2), a turn can run long, so the reply can come late.
A cancel of the wait drops the message from later turns. A turn that the
message already joined still acts on it. While a daily budget that the agent pays from is spent (its own budget or
the budget of the installation), no turn starts: the pending wake stays,
and the next check (every 30 seconds) tries again. A budget is spent while
its rest is 0 or less. After a refusal of a model call, it stays spent
while its rest is smaller than the refused call (TASK-131). Each 30
minutes, a budget check estimates the next call of the agent with no turn
and no provider call, with the model that the next turn uses (the model of
the oldest chat message, else the model of the agent). On a shared budget
(the installation or an ancestor), the estimates of all agents that can
start on that check add up, because their turns start together. When the
estimate fits the rest, the check ends the hold, and the next check of the
wake starts the turn. Else the hold stays, with no turn row and no chat message.
After an app start, an agent has no estimate until its first turn: a hold
that only such agents wait on ends at its check. An app start deletes all
refusals (TASK-164). A turn that
the budget stops during the run fails with an `error` that starts with
`budget: `. It keeps its wake reasons by the restore rule of the
`resume` section, without a count toward the limit of failed turns. No other turn row starts while the budget stays
spent. A new budget day, a higher budget (`PUT api/agents/{id}` or a
settings change) or the end of other calls makes it free. A change of an
agent or of the settings checks the pending wakes at once. The link
raises an HA repair issue for each spent budget (`docs/link.md`, "Spent
budgets").

**Operator turns (TASK-142).** An operator turn is a turn that a person
starts from the management UI or API: a chat message ("Send a chat
message") or a manual compaction ("Compact now"). While only the daily
budget of the agent (or of a parent agent that pays for it) is spent, the
chat messages still start a turn. The chat route sets the typed flag
`operator` of the invocation, and the chat message keeps it. Only a
flagged message starts or joins that turn. That turn holds the flagged
chat messages only.
Each other wake reason (an event, a schedule, an error, a request
decision, a `resume`, a goal follow-up) stays pending until the budget is
free, also when it arrives during the operator turn. The provider calls of
an operator turn skip the budget of the agent and of its parent agents.
The meter still reserves and records each call, so its cost counts toward
the spend of the agent and of its harness. The harness budget
still stops an operator turn: it is the global limit of the operator, and
the operator can raise it in the settings. The budget stays spent, so the
link status stays `budget_spent` and the repair issue stays. A turn that
follows an operator turn is an operator turn only if it is one of its own.

A turn that something outside the agent stopped gets the wake reason
`resume` (TASK-80.4): an app stop or crash (`cause` `interrupted`) or the
daily budget of the agent or of the installation (`cause` `budget`), or a
spent provider quota or spend limit or a provider rate limit (`cause`
`provider`, TASK-169). The
next turn continues the work of the stopped turn from its last safe step:
the newest complete snapshot of its run in the history. Its prompt lists
each tool call of the stopped turn that started and did not end
(`unresolved`: the tool, the call with its arguments, an idempotency key
and the start time). It also lists each write call of the stopped turn
that ended after that snapshot (`ran`: the same fields and the `status`
`completed` or `failed`): the history does not hold its result. The
`earlier` field holds the IDs of the stopped turns before it in a row,
and both lists cover these turns too. The agent must check the state
before it repeats such a call. A budget stop resumes with one turn when the budget is free again. After 20
app stops in a row of the same work, the app adds no more `resume`
reason.

A provider stop (`cause` `provider`) and a budget stop keep the wake
reasons of the turn by the restore rule:

- When the run of the stopped turn left a complete snapshot of the
  history, the next turn continues from it. That history holds the prompt
  of the stopped turn, so only its chat messages go back.
- When the run left no complete snapshot (its first model request
  failed), each wake reason goes back into the pending wake: its
  triggers, failures, attention texts, warnings, commit reminder and chat
  messages.

The provider `resume` reason also has
`retries` (the provider stops in a row) and `retry_at` (the earliest
start of the next turn). The wait is 1 minute after the first stop and
doubles after each stop in a row, up to 1 hour. A longer `retry_after` of
the provider sets the wait, also at most 1 hour. No turn starts before
`retry_at`, also not for a new reason. A pending chat message then has
the `reason` "the provider refuses the calls of the agent". The stored
`error` of such a turn starts with `provider: `, and the turn does not
count toward the 20 failed turns that drop a chat message. An app stop
during the next turn replaces the `provider` resume with an
`interrupted` resume, so `retries` starts at 1 again.

A turn that fails for another reason does not resume.

A turn that ends ok with its goal open and with milestone progress gets
the `resume` reason with `cause` `goal`: the next turn continues the goal,
at most 100 times in a row, a runaway detector only (the cost budget is
the real limit). This limit is fixed. It is not
`turns.goal_stall_turns`, which counts the idle turns.

When the operator turns an agent off or deletes it, the app stops the
running turn of the agent. The turn ends `interrupted` with the `error`
`stopped: disabled` or `stopped: deleted`. It puts its chat messages and
request decisions back, and it gets no `resume` reason. Each write call
of a turned-off agent is a shadow call.

A **chat message** of a code agent (TASK-68) is a `chat` wake reason with
the invocation ID and the text. The prompt shows the text as the message
of the operator in the chat, not in a data frame. Each message is in its
own `<hagent_chat>` element, with framing tags in the text escaped. The
final text of the turn is the reply, and `code_turns.reply` keeps it.
The app also appends the message and its reply to the chat transcript
`.hagent/chat.jsonl` in the tree (see "Code agents"). A turn that fails puts the message back into the
pending wake. After 4 failed turns in a row, the app drops the message, and
the chat message ends with the error `turn_failed`.

A **conversation turn** is one model run with the chat model of the core.
Its prompt holds the agent.toml changes since the last turn as update
entries, the state of the agent (mode, commit, dirty files, invocations of
the last 24 hours) and the wake reasons. The model calls count toward the
daily budget of the agent, with the purpose `code_turn`. Each tool call
goes through the tool executor (the scope check and the shadow mode). A call that changes HA, a call of an audited tool and a
denied call have an audit row with the invocation ID
`code-<agent ID>-<turn ID>`. A read has no audit row. A turn has no stop
limit of its own: no wall time, token or tool call limit (TASK-80.2). The
daily budget of the agent and the budget of the installation stop it, and
`DetectLoops` stops a loop of the same tool call. An old definition with
`turns.max_tokens`, `turns.max_minutes`, `turns.max_tool_calls` or
`turns.turns_per_day` still loads: the app ignores these fields, and the
next save drops them. A turn that ends ok, or that made a tool call, ends with
a reload point (`turn_end`). A turn with no `error` or `invalid_result`
wake reason makes the reload point only when the code identity changed
during the turn.

A **fix attempt** starts at a reload point that a turn makes after it
handled a fingerprint (the tool `code.reload`, or the reload at the end of
the turn). A reload at the end of the worker life, at app start, or after a
core or environment change starts no attempt. The same fingerprint from
the reload itself fails the attempt. The same fingerprint from an
invocation fails it only when the invocation started after the new worker
took over. One turn fails at most one attempt of a fingerprint. An attempt
with no such failure for 24 hours after the new worker took over ends as a
success, and the count of failed attempts goes back to 0.
`failed_attempts` counts each issues turn that took the fingerprint and
after which the fingerprint failed again. A failed fix attempt counts. With
no open attempt, any failure after the delivery counts, so an issues turn
that does not change the code counts too. Each turn counts once. After 3
such turns, the fingerprint is **blocked**: the app raises one HA repair issue for it, and the agent
status in HA is `error`. This is a notification only: the failures of the
fingerprint still wake the agent under the pacing. The issue clears when
the fingerprint has no failure for 24 hours, or when the operator clears
it. The fix attempt row keeps the **code identity**: one git object ID for
each of `src`, `agent.toml` and `env`, with the changes that no commit
holds.

Agent code that changes its failure fingerprint after each reload never
reaches the count `failed_attempts` of one fingerprint. So after 3 issues
turns in a row that reloaded the code, while the next issues turn had at
least as many failure fingerprints and at least one new fingerprint, the
app raises the repair issue for the agent (TASK-202). The reserved fingerprint
`churn:issues_turns` is then blocked, with `failed_attempts` 3. It clears
after 24 hours with no issues turn, or when the operator clears it with
that fingerprint. After a clear, the count starts again after the turn
that raised the issue, so 4 more issues turns of that kind raise it again.

A turn that fails, or that an app stop interrupts, puts its request
decisions and chat messages back into the pending wake. The next timer
check (each 30 s) retries them. After 20 failed retries in a row, the app
drops them and logs a warning. Failed turns of other reasons do not count.

#### Show the wake state

`GET api/agents/{id}/wakes` returns:

| Field | Meaning |
|---|---|
| `pending` | The pending wake. `schedule`, `failures` (one object for each fingerprint: `fingerprint`, `kind`, `count`, `first_at`, `last_at`, `source`, `commit`, `dirty`, `case`, `validation_errors`, `result`, `invocation_ids`), `attention` (one object for each text: `text`, `count`, `first_at`, `last_at`, `invocation_ids`), `warnings` (one object for each fingerprint: `fingerprint`, `kind` (`log` or `warning`), `source`, `level`, `file`, `function`, `text`, `count`, `first_at`, `last_at`, `invocation_ids`), `commit_reminder` (`dirty_since`, `count`, `files`), `chat`, `resume` (`turn_id`, `cause`: `interrupted`, `budget`, `provider` or `goal`, `at`, `attempt`; `provider` also has `retries` and `retry_at`) and `dropped` (the failures and texts past the limit of 50 entries). A field with no content is left out. |
| `reasons` | The wake reason kinds of `pending`. |
| `dirty_since` | The first time when the 15-minute check saw a dirty tree, or `null`. |
| `fingerprints` | The fix attempts of each blocked fingerprint, then of the 100 other fingerprints with the newest `last_at`: `fingerprint`, `failed_attempts`, `attempt_at`, `attempt_turn`, `adopted_at` (the time when the new worker of the attempt took over), `blocked_at`, `blocked_count`, `last_at`, `attempt_code` (the code identity at the reload point of the open attempt), `failed_code` (the code identity of the last failed attempt), `shown_count` (the count of deliveries) and `shown_at` (the start of the last delivery). A code identity is one git object ID for each of `src`, `agent.toml` and `env`, with the changes that no commit holds. A fingerprint has a row only from its first delivery on. The row of an attention text has the fingerprint `attention:<hash of the text>`. `blocked_at` is the time of the repair issue. Each part of a fingerprint (a class, file or function name, a result path) has at most 120 characters: a longer part ends with `~` and a hash. |
| `turns` | The 20 newest turns: `id`, `number` (the number of the turn within its agent, TASK-119), `started_at`, `ended_at`, `reasons`, `status` (`running`, `ok`, `failed` or `interrupted`), `reloaded`, `error`. The list leaves out the wake of each turn. |
| `running` | True while a turn runs. |
| `runner` | True when a conversation runner is bound. |

An unknown agent gives 404 `agent_not_found`. A pipeline agent gives 409
`not_code_agent`.

#### Show one turn

`GET api/agents/{id}/wakes/turns/{turn_id}` returns one turn with the
fields of `turns` above and `wake`: the merged wake of the turn, in the
form of `pending`. A turn of another agent, or an unknown turn, gives 404
`turn_not_found`.

#### Clear a block

`POST api/agents/{id}/wakes/unblock` with `{"fingerprint": "<text>"}`
clears the repair issue and the fix attempts of one fingerprint. It returns
`{"fingerprint": "<text>", "blocked": false}`. A fingerprint that is not
blocked gives 404 `not_blocked`. A body without a text `fingerprint` gives
400 `invalid_body`.

### Conversation of a code agent

TASK-72. These routes show the conversation turns of a code agent as a
transcript, for the chat screen. They are read-only, except "Start a new
conversation" below. A **conversation
turn** is as in "Code agents". The routes read the `code_turns` row of
each turn and the history of the turn in the tree (`.hagent/history/`).
The app keeps no second copy. The routes never prepare, migrate or commit
the history.

A **part** is one step of a turn, in the order of the model run. The
history snapshot of a turn holds the whole conversation, so the app keeps
only the messages of the model run of the turn. A **model run ID** is the
ID that Pydantic AI writes on each message of one run.

| Route | Result |
|---|---|
| `GET api/agents/{id}/conversation?before=<turn ID>&limit=<n>&parts=brief` | One page of turns, oldest first. Without `before`, the page ends at the newest turn. With `before`, it ends at the turn before that one. `limit` is 1 to 30, default 10. `parts=brief` gives the **brief form** of the parts (TASK-185, see below). |
| `GET api/agents/{id}/conversation/turns/{turn_id}` | One turn, in the form of `turns` below. |
| `GET api/agents/{id}/conversation/turns/{turn_id}/parts/{index}` | One part with each text up to 1,000,000 characters: `{"turn_id", "part"}`. |
| `GET api/agents/{id}/conversation/goal` | The goal of the agent (TASK-100). See "The goal" below. |
| `GET api/agents/{id}/conversation/plan` | The plan of the agent: its plan steps and their waits (TASK-166). Query `archived=1` adds the archived plan steps (TASK-170). See "The plan" below. |
| `POST api/agents/{id}/conversation/goal/resume` | End the escalation of the goal (TASK-109): the operator answers "needs operator". The app records the repository event `goal_resumed` and wakes the agent. The next turn makes the goal active again. Response `{"agent_id", "resumed_at"}`. Error 409 `goal_not_escalated` when the goal is not escalated. |

The page:

```json
{
  "agent_id": "<agent ID>",
  "running": false,
  "pending_chat": [{"invocation_id": "<32 hex>", "text": "...", "at": "..."}],
  "posts": [{"message_id": "post-<32 hex>", "text": "...", "at": "..."}],
  "next_before": 12,
  "turns": [
    {
      "id": 13,
      "number": 4,
      "run_id": "code-<agent ID>-13",
      "started_at": "...", "ended_at": "...",
      "reasons": ["chat"], "status": "ok", "reloaded": false,
      "error": null, "request_id": null,
      "reply": "...", "reply_size": 120, "reply_cut": false,
      "cost": {"cost_usd": 0.012, "model_calls": 2, "input_tokens": 5100,
               "output_tokens": 240},
      "model": "provider-model-a",
      "models": [{"purpose": "code_turn", "model": "chat-model-a",
                  "calls": 2, "cost_usd": 0.012}],
      "history": "ok", "start_lost": false, "parts_brief": false,
      "context": {"used_tokens": 190000, "limit_tokens": 260000,
                  "fraction": 0.7308, "resolved": true},
      "sources": [{"kind": "chat", "text": "...", "at": "...",
                   "invocation_id": "<32 hex>"}],
      "reply_message_id": "turn-13",
      "posts": [{"message_id": "post-<32 hex>", "text": "...",
                 "at": "..."}],
      "parts": [
        {"kind": "prompt", "index": 0, "name": "user", "text": "...",
         "text_cut": false, "text_size": 812},
        {"kind": "tool_call", "index": 1, "tool_call_id": "c1",
         "tool": "read_file", "category": "tool", "arguments": "{...}",
         "status": "ok", "result": "...", "result_cut": true,
         "result_size": 9000, "model": "provider-model-a"},
        {"kind": "text", "index": 2, "final": true, "text": "...",
         "model": "provider-model-a"}
      ]
    }
  ]
}
```

- `running` is true while a turn of the agent runs.
- `id` is the **turn ID**: one counter for all code agents, so the turns
  of one agent have gaps in their IDs. The routes, the links, the run IDs,
  the traces and the commit messages use the turn ID.
- `number` is the number of the turn within its agent (TASK-119): 1, 2,
  3, in the order of the turn IDs. A new conversation does not start the
  count again. The chat shows `number`. It is `null` for a turn that an
  older release stored: the chat then shows the turn ID.
- `pending_chat` lists the chat messages that wait for a turn. While a
  spent daily budget blocks the turn of a message, the message has
  `budget` (TASK-199), as `code_turn.budget` of the chat timeline
  describes it. With no spent budget, the field is absent.
- `posts` lists the chat messages of the agent with no turn (TASK-158),
  oldest first. Handler code posts them with `self.pin`, and the migration
  of TASK-158 makes them from the open operator questions. A page holds
  each post from the start of its oldest turn to the start of the turn
  `before`. The oldest page has no start, and the newest page has no end.
  So each post is on one page. The chat shows each post before the first
  turn that started after it. A post of a turn is in `posts` of the turn.
- `next_before` is the `before` value of the next (older) page, or null
  on the oldest page.
- `conversation_start` is the turn after which the current conversation
  starts (see "Start a new conversation"), or null.
- `new_conversation_hint` is true when the two newest ended turns of the
  current conversation failed with a provider content refusal. The error
  of such a turn starts with `refusal: `. A **content refusal** is a
  `ContentFilterError` of Pydantic AI, or a provider error with a refusal
  text, for example "This request was blocked by our safety systems".
- `request_id` is the provider request ID of the provider error that
  ended a failed turn (see "List invocations"), or `null`.
- `reply_message_id` is the message ID of the reply, `turn-<turn ID>`
  (TASK-158). A pin can name it. `posts` lists the chat messages that the
  turn posted with `self.pin`, oldest first, each with its message ID (see
  "Pins").
- `reply` is the final text of a turn that ended ok, at most 16,000
  characters. `reply_size` is the length of the full reply (null with no
  reply). `reply_cut` is true when `reply` holds only its start.
- `run_id` is the run of the turn in the step store. It is also the
  invocation ID of the turn (TASK-71), so the trace of the turn is at
  `GET api/inspect/invocations/{run_id}`.
- `cost` is the sum of the provider calls of the turn: the cost in US
  dollars, the count of model calls and the input and output tokens. A
  running turn shows the calls so far. `cost` is null when the turn made
  no provider call.
- `model` is the model of the turn: the model of most of its parts that
  have a model (see the part field `model` below). It is null when no part
  has a model.
- `models` lists the provider calls of the turn and of its compaction
  before the cache expires (TASK-99), by purpose and model, in the order
  of the first call: `purpose` (the meter purpose, for example
  `code_turn`, `code_sub_agent`, `code_judge` or `code_compaction`),
  `model` (the model ID that the app sent), `calls` and `cost_usd`. A
  turn with no provider call has an empty list. The name of `model` comes
  from the provider. It can differ from the model ID of `models`.
- `history`: `ok`, `empty` (the run of the turn has no saved step yet),
  `missing` (the tree holds no run of the turn: the turn ended before its
  model run or before its first provider call, or the tree removed its
  run, see "Code agents") or
  `unreadable`. A turn without its history keeps its row fields.
- `start_lost` is true when a compaction replaced the start of the turn
  and the steps file of the run does not hold its prompt.
- `context` is the newest context reading of the turn (TASK-121), or null
  for a turn with no reading. The app measures the context before each
  model request of the turn: `used_tokens` (the history, the instructions
  and the tool definitions of the request), `limit_tokens` (the effective
  limit of the turn: the automatic compaction starts there, see "Code
  agents" in the design), `fraction` (`used_tokens` / `limit_tokens`, so 1
  is the compaction point) and `resolved` (false when the model and the
  price registry state no window for the chat model, so the limit comes
  from the fallback window of 200,000 tokens). A running turn shows the
  reading so far.
- A compaction during a turn removes its older steps from the snapshot.
  The app keeps these steps in the steps file of the run (TASK-116), and
  `parts` shows them first. So a part can come before a `compaction`
  marker.

A **source** is one wake reason of the turn. `kind` is one of:

| `kind` | Fields |
|---|---|
| `chat` | `text` (at most 16,000 characters), `at`, `invocation_id`: a message of the operator. A reply to a pin (TASK-158) also has `reply_to`: `pin_id`, `message_id`, `title`, `quote` (the start of the pinned message), `at` (the time of the pinned message, or null) and `unpinned` (true when the reply closed the pin, or the pin was closed already). The title and the quote are text of the agent. A message with a model choice (TASK-161) also has `model`: `provider`, `model` and `reasoning_effort`. |
| `error`, `invalid_result` | `fingerprint`, `count`, `first_at`, `last_at`, `source`, `case` (at most 4000 characters), `validation_errors`, `invocation_ids`. |
| `attention` | `text` (at most 4000 characters), `count`, `last_at`, `invocation_ids`. |
| `warning` | `fingerprint`, `text` (at most 4000 characters), `count`, `first_at`, `last_at`, `invocation_ids`: warnings that the code logged (TASK-82.4). |
| `trigger` | `data`: the trigger block of one fire (see "Conversation triggers"). A wake from before TASK-160 can hold a block with the ID `schedule` and no `type`: the schedule of that time. |
| `schedule`, `commit_reminder`, `resume` | `data`: the reason as in "Show the wake state". A `commit_reminder` also has `prompt`: the request text that the prompt gives with it (TASK-162). |
| `agent_toml` | `events`: the update entries of the prompt, each `{"id", "kind", "at", "lines", "error"}`. `kind` is `agent_toml_applied`, `agent_toml_apply_failed` or `client_updated` (an app note about a new client wheel, TASK-93). An event of an apply also has `items` and `commit` (TASK-162). `items` holds each change of `lines` as fields, in the same order: `op` (`added`, `changed`, `removed`, `turned on` or `turned off`), `kind` (`trigger`, `output`, `device` or `input`), `name` (the key in `agent.toml`), and for an added or changed entry `detail` (a short text, for example `cron 0 * * * *, to the conversation` or `sensor 'Flow target'`). A trigger item also has `trigger_type` (`time` or `event`), and an event trigger has `entity_ids` (the watched entities). A note of the file (a line with no change) has no item. An applied event with notes also has `notes`: the note texts, without the `- ` of the line. `commit` is the commit of the applied tree. An event from before TASK-162 has only `lines`. |
| `dropped` | `count`: the failures and texts that did not fit. |

A **part** has `kind` and `index`, and the fields of its kind:

| `kind` | Fields |
|---|---|
| `prompt` | `text`: the prompt of the turn as the model got it. |
| `thinking` | `text`, `hidden` (true when the provider sent no text). |
| `text` | `text`, `final` (true for the texts after the last tool call). |
| `tool_call` | `tool_call_id`, `tool`, `category` (`tool`, `sub_agent`, `workflow` or `code`), `arguments` (JSON text), `status`, `result` (null before the result). For a call with the status `ok` whose result in the history was cleared, pruned or cut, `result` is the full result that the work log of the run recorded when the tool returned (TASK-167), at most 256 Ki characters. A full result keeps the form of the history. When two calls of a run share a tool call ID and a tool name, each keeps the result of the history. |
| `background_result` | `tool_call_id`, `tool`, `failed`, `text`: the result of a call that ran in the background. |
| `compaction` | `source` (`summary`, `provider` or `reset`), `text`: the summary. For `reset` (TASK-167), `text` is the notice that the app gave the model: the history before it was cleared, and the earlier work is in the work log. |
| `note` | `name`, `text`: a message of a capability, for example a reminder. The name `refusal_recovery` marks a step of the refusal recovery (see "Refusal recovery"). The name `cache_compaction` marks a compaction before the prompt cache expired (see "Compaction before the cache expires"). The name `goal_write_failed` marks a write of `.hagent/goal.json` that failed in the turn (TASK-148). `text` gives the error. These notes come after the other parts of the turn. The name `focus` marks the focus that the model gave `compact_context`: the reset keeps it after its notice (TASK-167). |
| `other` | `name`: a part of another type. |

The parts `thinking`, `text` and `tool_call` also have `model`: the model
name of the response that holds the part, as the provider gave it. It is
null when the response had no model name, and for a tool call that only
the events of a running turn show.

The parts of a model response also have `at`: the time of that response
(TASK-161). A running tool call has the start time of the call in `at`.
A `tool_call` with a result also has `ended_at`: the time of its result.
The chat shows the duration of a group of steps from these times. A turn
stored by a release before TASK-161 has neither field.

#### Refusal recovery

A provider can refuse each request of a stored conversation (a **content
refusal**, see above). When a request of a turn fails with a content
refusal, the app recovers the turn (TASK-90):

1. The app sends **probe requests** to the same model: prefixes of the
   message history with an output limit of 16 tokens. A prefix ends only
   after a request message whose tool calls all have their returns. A
   bisection finds the shortest refused prefix. The bound is about
   log2(n) + 2 probes for n messages. Each probe is a metered provider
   call with the purpose `refusal_probe`, so the budgets apply. A spent
   budget ends the turn. A probe gets the retries of the app and sends no
   thinking. A retried probe counts as one probe, and the meter records
   each attempt. When a probe still fails with a temporary error (a rate
   limit, a server error), the turn ends with the refusal error and no
   fallback. The next turn searches again.
2. The app replaces the content of the trigger message with a short note
   in the stored history. A tool call keeps its ID with empty arguments,
   and a tool return keeps its ID. So the later turns do not send the
   message. The app sends the request once more on the same model.
3. When the provider refuses again, or the probes find no single trigger,
   the request goes to the refusal fallback model (`models.refusal_fallback`
   of the definition, else the setting `refusal_fallback_model`). The
   request then holds no encrypted reasoning or compaction item of the
   other provider.
4. The conversation stays on the refusal fallback model only while its
   prompt cache is warm: the time since the last request to it is less
   than the cache lifetime that the app uses for it (5 minutes for an
   Anthropic model through OpenRouter, or 1 hour when the setting
   `default_cache_lifetime` is `1h`). A model with no known lifetime gets
   5 minutes, the shortest common provider cache lifetime. After that, the next request goes to `models.chat`. When it
   refuses again, the recovery runs again. A new conversation also starts
   on `models.chat`. In a turn that starts on the refusal fallback model,
   a refusal or another provider error of that model (not a spent budget)
   sends the request back to `models.chat`.
   Without a refusal fallback model, or when it refuses too, the turn fails
   with the `refusal: ` error, and the hint of a new conversation applies.

The app records each step as the repository event `refusal_recovery`
(`detail`: `turn_id`, `action`, `probes`, `model`, and for `removed` the
`messages`, each with `index`,
`kind` and the part kinds, never their text). The actions: `removed` and
`no_trigger` (the result of a search), `stopped` (a probe failed with a
temporary error), `fallback` (to the refusal fallback model), `sticky` (a
turn starts on the refusal fallback model; once in each such turn) and
`returned` (back to `models.chat`, with `reason`). `model` names the model
that the request went to, or the model of the probes. The turn shows each step as
a `note` part with the name `refusal_recovery`. A code turn streams its
requests: only a refusal that arrives as an error starts the recovery. A
streamed response that ends with the finish reason `content_filter` ends
the turn with the refusal error.

**Compaction before the cache expires (TASK-99).** When no turn is due
before the provider prompt cache of the conversation expires, the app can
compact the conversation shortly before that time. The repository event
`cache_compaction` records each compaction (`detail`: `turn_id`, the turn
that the compaction follows; `action`: `compacted`, `unchanged` or
`failed`; `context_tokens`, `compacted_tokens`, `expires_at`, `cost_usd`,
`error` for `failed`, and the numbers of the cost model: `nothing_usd`,
`compact_usd`, `longer_usd` and `longer_lifetime`). The turn shows it as a
`note` part with the name `cache_compaction`. The compaction is no turn:
the list of turns does not show it, and its calls are not in the `cost` of
the turn.

`status` of a tool call is `ok`, `failed`, `denied`, `interrupted`,
`retried`, `background` (the call runs in the background; a
`background_result` part follows), `running` (the call started and did not
end) or `no_result`. A page cuts each text at 2000 characters, the final
text at 16,000. Each cut field `<field>` has `<field>_cut` and
`<field>_size`. A cut `result` also has `result_end`: the last 200
characters of the result (TASK-185). A shell command writes its exit code
there.

The **brief form** (`parts=brief`, TASK-185) is a page for the first view
of the chat. It cuts the texts of the parts `prompt`, `thinking`,
`tool_call`, `background_result`, `compaction` and `other` at 200
characters. The final text, the other `text` parts and the `note` parts
keep the limits above. Each turn has `parts_brief`: true in the brief
form, else false. The chat loads the turn (`GET .../turns/{turn_id}`) or
one part when the operator opens the steps. A page of 10 busy turns is
about 25 percent of the size of the full page.

A running turn shows the steps that the step store saved. The store saves
after each step, so a poll of `GET .../turns/{turn_id}` every few seconds
shows the turn as it runs. The `code_wakes` change events (`turn_started`,
`turn_ended`) mark the start and the end of a turn: a client refetches the
page on these events, and does not poll the page while a turn runs.

The app replaces each API key and the link secret with `[redacted]`. It
does this in each text before it cuts the text, so a cut text never holds
the start of a secret.

The app parses the history in a worker thread. It keeps the parts of an
ended turn in a cache (at most 64 turns and 8,000,000 characters). The
key is the run of the turn and the sequence, change time and size of its
newest snapshot file. The app reads no history folder that is a symlink.

Errors: 400 `invalid_query`; 404 `agent_not_found`, `turn_not_found` (also
for a turn of another agent) or `part_not_found`; 409 `not_code_agent`; 503 `not_ready`.

#### Start a new conversation

TASK-88. `POST api/agents/{id}/conversation/new` (no body) starts a new
conversation of a code agent. It returns
`{"agent_id": "<agent ID>", "after_turn": <turn ID>}`. `after_turn` is the
newest turn of the agent, or 0 with no turn.

- The app records the repository event `conversation_new` with
  `{"after_turn": <turn ID>}`. It moves and deletes no file.
- The next turn sends no message of a turn up to `after_turn`. It keeps
  the instructions, the operator section of `AGENTS.md`, the plan, `knowledge/`,
  `state/` and the wake reasons. Its prompt starts with a note: a new
  conversation started, `knowledge/` holds the notes of the agent, and
  `search_conversation_history` finds the earlier turns.
- The old turns stay in `.hagent/history/`, in git, in the conversation
  page and in `search_conversation_history`.
- The update entries of the old conversation do not show again.
- A pending `resume` reason goes, because it continues the old
  conversation.

Errors: 404 `agent_not_found`; 409 `not_code_agent` or `turn_running`
(wait for the end of the turn); 503 `not_ready`.

#### The goal

TASK-100, design-code-first section 11.2. The agent distils its goal from
the operator instructions. The app keeps it in `.hagent/goal.json` and the
milestones in `.hagent/plan.json`. The route reads both files. It never
changes them.

```json
{
  "agent_id": "<agent ID>",
  "enabled": true,
  "stall_turns": 6,
  "goal": {
    "text": "Keep the rooms warm",
    "criteria": [{"id": "c1", "text": "...", "cites": "<quote of the operator instructions>"}],
    "operator_sha": "<sha256>",
    "status": "active",
    "set_at": "...",
    "idle_turns": 2,
    "requests_at_escalation": null,
    "escalation_reason": "",
    "needs_operator": false,
    "claim": null,
    "first_criteria": [{"id": "c1", "text": "...", "cites": "..."}],
    "rejected": null,
    "waits": [{"milestone": "...", "reason": "a week of readings", "at": "...", "turn": 5}],
    "blocked": {"reason": "no permission for the boiler", "at": "...", "turn": 6},
    "verdicts": [
      {"at": "...", "turn": 4, "accepted": false, "faithful": true,
       "summary": "...", "criteria": [{"id": "c1", "met": false, "reason": "..."}]}
    ],
    "history": [{"at": "...", "turn": 3, "event": "set", "detail": "..."}]
  },
  "milestones": [{"content": "...", "status": "completed"}],
  "progress": {"total": 2, "completed": 1, "pending": 1},
  "turn_numbers": {"3": 1, "4": 2, "5": 3, "6": 4}
}
```

- The goal file names each turn by its turn ID (`turn`). `turn_numbers`
  gives the number within the agent of each turn ID in the goal
  (TASK-119), so the goal panel shows the same number as the chat. A turn
  with no number is left out.

- `enabled` is `capabilities.goal`. `goal` is `null` when the agent has
  no valid goal file.
- `status` is `active`, `stale`, `done` or `escalated`. The route shows
  `stale` for a goal of older operator instructions before the next turn
  marks it.
- An `escalated` goal waits for the operator (TASK-109). The app
  escalates a goal with no milestone progress in `turns.goal_stall_turns`
  turns. `escalation_reason` says why, and `needs_operator` is `true`.
  The route shows the old reason "no milestone progress in N turns" of a
  goal file from before TASK-166 as "no plan step completed in N turns".
  `escalation_request` is the ID of the stall pin: the pinned chat
  message of the app about the stall (TASK-159), or an empty text. A
  reply of the operator to that pin, "Resume goal" (`POST
  .../goal/resume`) or a change of the operator instructions ends it. A
  goal file from before TASK-159 can hold the ID of an old question; the
  migration moved a pending one to a pin with the same ID. `requests_at_escalation` is not used since
  TASK-109.
- The operator instructions are the operator section of `AGENTS.md`
  (TASK-109). The route compares the goal with the section that the app
  wrote last.
- `history[].event` is `set`, `distilled`, `revised`, `stale`, `claimed`,
  `done`, `rejected`, `verify_failed`, `waiting`, `wait_ended`,
  `escalation`, `runaway`, `escalated` or `resumed`. `escalation` holds
  the reason of a blocker in an old goal file. `runaway`: a runaway
  limit (the output retries or the loop stop) ended a turn while the
  verifier rejected its answer.
- A goal with an empty `text` is a placeholder (TASK-118): no goal is
  distilled yet, but a distil turn recorded an idle turn or a runaway. Its
  status is `stale` or `escalated`. `distil_pending` is true when an
  escalation began in a distil turn: its end asks for a distil again.
- `blocked` is the last blocker of the old `report_blocked` tool
  (TASK-118): the reason, and when. TASK-86 removed the tool, so only an
  older file holds it. The next milestone progress, a new distil or the
  end of an escalation clears it.
- `waits` holds the open milestones that wait for time or outside data.
  `at` and `turn` tell when the first mark was set. A new reason keeps
  them.
- `first_criteria` holds the criteria of the last distil. `rejected` is
  the last rejected claim since then: `at`, `turn`, `criteria` (the
  criteria that the verifier judged) and `verdict`. The goal judge gets
  both, so that a criterion that was weakened after a rejection is not
  faithful.
- The detail of a `revised` event that changed the criteria holds the old
  criteria. A revision keeps the `waits` of open milestones and drops
  an open `claim`. The detail of the `revised` event then says so.
- `milestones` and `progress` are the plan steps and the count of each
  status. They stay for compatibility. The UI reads the plan from the plan
  route (see "The plan"), and the goal view shows no plan steps.

#### The plan

TASK-166. A **plan** is the list of plan steps of the agent. The harness
`Planning` capability (`capabilities.planning`) gives the agent the plan
tools. A **plan step** is one item of the plan: a text (`content`) and a
status. The app keeps the plan in `.hagent/plan.json`. The plan persists
across turns. The agent tools and the goal file call a plan step a
"milestone". The route reads the plan file, the plan archive and the goal
file. It never changes them. It works with the goal capability off.

TASK-170. A **finished plan step** has the status `completed` or
`cancelled`. At the start of each turn, the app moves the finished plan
steps out of the plan to the **plan archive**,
`.hagent/plan-archive.jsonl`. So `steps` holds the open plan steps and the
plan steps that the last turn finished. Query `archived=1` adds
`archived`: the archived plan steps, newest first. The route identifies an
archived plan step by its ID and its content. A plan step with the ID of
an archived plan step and other content is a different step.

TASK-177. When the plan archive has 4 MiB or more, the next append moves
it to `.hagent/plan-archive.1.jsonl` and starts a new file. This move
replaces the older rotated file. The route reads both files. So
`progress.archived` and `archived` leave out the steps of the older rotated
file after a second rotation. When the app cannot read an archive file, it
logs a warning with the agent ID, and the route leaves out the steps of
that file.

```json
{
  "agent_id": "<agent ID>",
  "enabled": true,
  "steps": [
    {"id": "a1b2c3d4", "content": "Fit the model", "status": "completed", "wait": null},
    {"id": "e5f6a7b8", "content": "Check a week", "status": "pending",
     "wait": {"reason": "a week of readings", "at": "...", "turn": 5}}
  ],
  "progress": {"total": 2, "completed": 1, "pending": 1, "archived": 1},
  "archived": [
    {"id": "c9d0e1f2", "content": "Read the sensors", "status": "completed",
     "archived_at": "...", "turn": 4}
  ],
  "turn_numbers": {"4": 2, "5": 3}
}
```

- `enabled` is `capabilities.planning`. With it off, the turns load no
  plan, but the route still shows the plan file.
- `status` is `pending`, `in_progress`, `completed`, `cancelled` or
  `blocked`, as the harness writes it.
- `wait` is the wait mark of an open plan step (`wait_for_milestone`): the
  reason, and when the first mark was set. The marks are in `waits` of the
  goal file, so a step has a wait only when the goal file has a mark for
  its exact text. A `completed` or `cancelled` step has no wait. With no
  goal file, or with `capabilities.goal` off, each `wait` is `null`: only
  the goal removes old marks, so the marks of a goal that is off can be
  stale.
- `progress` counts the plan steps of each status, and `total` counts all
  of them. `archived` counts the archived plan steps that are not in the
  plan now. `total` does not include them.
- `archived` is only in the response with `archived=1`. It holds at most
  500 steps. A step has one entry: its newest archive entry. A step that
  the agent brought back to the plan is not in it. `archived_at` is the
  time of the archive, and `turn` is the turn ID of the archive, or `null`.
  Another `archived` value than `0` or `1` gives 400 `invalid_query`.
- `turn_numbers` gives the number within the agent of each turn ID of a
  wait, and with `archived=1` of each archived step, as on the goal route.

### Repository of a code agent

TASK-66.13.1. These routes show the repository of a code agent to the
operator. They are read-only: no route writes to the working tree, moves a
ref or makes the repository. The **working tree** and **git directory**
are as in "Code agents". A **tree path** is a path relative to the working
tree, with `/` between its parts.

| Route | Result |
|---|---|
| `GET api/agents/{id}/code/folder?path=<tree path>` | One folder of the working tree. An empty `path` is the tree root. |
| `GET api/agents/{id}/code/file?path=<tree path>` | One file of the working tree. |
| `GET api/agents/{id}/code/commits?skip=<n>&limit=<n>` | One page of the commits of `main`, newest first. |
| `GET api/agents/{id}/code/commits/{sha}` | One commit with its diff. `sha` is the full commit SHA (40 or 64 hexadecimal characters). |
| `GET api/agents/{id}/code/changes` | The changes that no commit holds, with the diff against HEAD. |
| `GET api/agents/{id}/code/storage` | The git size of the repository, its warning and the last repack. |
| `GET api/agents/{id}/code/guarded?limit=<n>` | The changes of the guarded paths with their verdicts, newest first. |

The folder and file routes show the brain folder `.hagent/` (see "Code
agents") as other files of the tree. The changes route leaves out the
brain paths and the protected files: the app writes and commits them.

Common errors:

- An unknown agent gives 404 `agent_not_found`. A pipeline agent gives
  409 `not_code_agent`.
- A code agent without a repository gives 404 `no_repository`.
- A failed git command gives 500 with its stable code, 504
  `git_timeout`, or 409 `invalid_tree` (a `.gitignore` that is not a
  regular file).

**Path rules.** The code of the agent controls the working tree, and the
app reads it as root. So:

- A path that is absolute, has an empty, `.` or `..` part, holds a NUL
  byte, has more than 4096 characters, or has a `.git` part (in any case)
  gives 400 `invalid_path`.
- The app opens each folder from the tree root with `O_NOFOLLOW`. It never
  reads through a symlink.
- A symlink whose target leaves the tree, or points into `.git`, gives
  403 `outside_tree`. The app resolves the target as text against the
  folder of the link. It never looks at a path outside the tree.
- A path through a symlink in the tree gives 409 `symlink`, with
  `details.target`: the tree path of the target. Ask for that path
  instead.
- A file with more than one hard link, a file on another file system, and
  an entry that is not a regular file give 409 `refused_file`, with
  `details.reason` (`hard_link`, `other_device` or `not_a_file`). A folder
  gives 409 `not_a_file`, and a missing entry 404 `not_found`.

#### List one folder

The listing has the entries of the folder only, folders first, then by
name (no case). It leaves out each `.git` entry and the temporary files of
a write.

```json
{
  "path": "src",
  "entries": [
    {"name": "agent", "path": "src/agent", "kind": "dir", "size": 0, "entries": 2},
    {"name": "main.py", "path": "src/main.py", "kind": "file", "size": 120, "links": 1},
    {"name": "out", "path": "src/out", "kind": "symlink", "size": 0, "target": null, "outside": true}
  ],
  "count": 3,
  "offset": 0,
  "limit": 200,
  "truncated": false,
  "next_offset": null,
  "listing_truncated": false
}
```

- `kind` is `file`, `dir`, `symlink` or `other`.
- `entries` of a folder counts the entries in it, up to 1000.
- `target` of a symlink is the tree path of its target, or `null` when the
  target is out of the tree. `outside` is then `true`.
- `path` is `null` for a name that is not UTF-8. No route can name such an
  entry.
- `offset` (0 to 10000) and `limit` (1 to 1000, default 200) page the
  listing. `next_offset` is the `offset` of the next page, or `null`.
- `listing_truncated` is `true` when the folder has more than 10000
  entries. The listing then holds the first 10000 entries only.

#### Read one file

A text file gives `{"path", "kind": "file", "size", "content"}`. The app
reads at most 1 MiB:

- A file that holds a NUL byte in its first 8000 bytes, or that is not
  UTF-8, gives `"binary": true` and no `content`.
- A file above 1 MiB gives `"too_large": true` and no `content`.
- A symlink in the tree gives `{"path", "kind": "symlink", "target"}`
  with no content.

#### List the commits

```json
{
  "commits": [
    {"id": "<sha>", "time": "2026-11-28T10:00:00+00:00",
     "author": {"name": "<agent ID>", "email": "<agent ID>@hagent.invalid"},
     "subject": "Fix the handler", "message": "Fix the handler\n\nMore text."}
  ],
  "skip": 0,
  "limit": 50,
  "next_skip": null
}
```

`skip` (default 0) and `limit` (1 to 200, default 50) page the log.
`next_skip` is the `skip` of the next page, or `null`. `subject` is the
first line of the message, at most 200 characters. `message` has at most
10000 characters.

The app reads at most 4 MiB of git output for one page. Then it stops git.
`truncated` is then `true`, and the page holds fewer than `limit` commits.
`next_skip` continues after the last commit of the page.

#### Show one commit

The fields of a commit in the log, and:

| Field | Meaning |
|---|---|
| `parents` | The SHAs of the parent commits. The first commit has none. |
| `files` | One object for each changed file: `status` (`A`, `M`, `D` or `T`) and `path`. |
| `diff` | The unified diff against the parent. |
| `truncated` | `true` when the diff is above 512 KiB. `diff` then holds its start, cut at a line end. |

The app reads at most 512 KiB of the diff from git. Then it stops git.

An unknown commit gives 404 `commit_not_found`.

#### Show the uncommitted changes

| Field | Meaning |
|---|---|
| `head` | The SHA of `main`, or `null` before the first commit. |
| `dirty` | `true` when `files` or `refused` is not empty. |
| `files` | Each changed file, as in a commit. |
| `refused` | Each entry that the app does not read: `path` and `reason` (as in the reasons of `protected_file_restored`, or `embedded_repository`). A commit of the agent refuses them too. |
| `diff` | The unified diff of HEAD against the vetted snapshot, at most 512 KiB. |
| `truncated` | `true` when the diff is cut. |
| `file_count` | The number of changed files. |
| `too_many_files` | `true` above 200 changed files. `files` then holds the first 2000 names by path, with the status `A`, `M` or `D`. `diff` is empty. |

Above 200 changed files, the app makes no diff. It stores no blob and runs
no git process for each file. It holds the repository lock while it
reads, and the turn of the agent waits for that lock.

The diff uses the **vetted snapshot** of `git.commit` and `git.diff`
(design-code-first 5.4): the app reads each file with the path rules, and
git compares the stored bytes only. Git never reads a file of the working
tree for this diff. The snapshot leaves out the protected files: the app
restores them at each sync. The snapshot stores its blobs and its tree in
the git directory. No ref names them, and `gc.auto` is off. The repack
(see "Show the git size") keeps them too: the app never removes an object
from the git directory.

Git runs only with the hardened options of the repository (see "Code
agents"), never with a pager. Each diff and show has `--no-ext-diff`,
`--no-textconv` and `--no-color`, and git reads no attribute from the tree.

#### Show the git size

TASK-66.20. The **git size** is the sum of the sizes of the regular files
of the git directory and of the brain repository (TASK-200), in bytes. The
route runs no git. `repack` is the last repack of the git directory.

```json
{
  "git_bytes": 2500000,
  "warning_bytes": 536870912,
  "warning": false,
  "repack": {"time": "2026-11-29T03:00:12+00:00", "head": "<sha>",
             "before_bytes": 9000000, "after_bytes": 2500000, "error": null},
  "push": null
}
```

| Field | Meaning |
|---|---|
| `git_bytes` | The git size now. |
| `warning_bytes` | The setting `repo_git_warning_mb` in bytes. |
| `warning` | `true` when `git_bytes` is above `warning_bytes`. The Code tab then shows a warning. |
| `repack` | The last repack, or `null` before the first one. `time` is when it ran, `head` the commit of `main` then, `before_bytes` and `after_bytes` the git size before and after. A failed repack has `after_bytes` `null` and the error text in `error`. |
| `push` | The state of the push to the remote (TASK-66.11), or `null` when the repository never had a remote. See below. |

The **push state** has these fields. Each time is ISO 8601 text, or `null`.

| Field | Meaning |
|---|---|
| `url` | The remote of the last attempt. A new URL starts a new state. |
| `pushed`, `pushed_at` | The commit of `main` that the remote holds, and the time of that push. |
| `attempt_at` | The time of the last push attempt. |
| `error` | The error of the last attempt, or `null` after a push that worked. It holds no secret. `public_remote: ...`: the remote is public and the operator did not set `allow_public`. `allow_public` covers the code and the run history (the brain branch). `no_push_secret: ...`: the agent has no push secret. Else the error text of git. |
| `failures`, `retry_at` | The failed attempts in a row, and the time of the next one. The delay doubles from 60 seconds to at most one hour. |
| `visibility`, `checked_at` | `public` or `private`: the result of the last public check, and its time. |
| `changed_at` | The time of the last change of `visibility`. |
| `brain_ref` | The branch of the remote that gets the brain branch (TASK-228): `refs/heads/brain-<first 12 hex of the root commit>`. A squash makes a new root, so it starts a new branch, and the remote keeps the old branch with its full history. After a push that the remote refused as no fast-forward (for example after a restore), the name also has the first 12 hex of the head. |
| `brain_pushed`, `brain_pushed_at` | The commit of the brain branch that the remote holds, and the time of that push. |
| `brain_error` | The error of the last push of the brain branch, or `null` after a push that worked. It holds no secret. A failure of the brain push does not change `error`, `failures` or `retry_at`. The Code tab footer shows it. |
| `brain_failures`, `brain_retry_at` | The failed brain pushes in a row, and the earliest time of the next one. The delay doubles as for `main`. The next push of `main` or the hourly pass after that time tries again. |

The remote comes from the definition field `remote` (TASK-66.11.1). The
push secret is an installation token of the GitHub App (see "GitHub
connection"). Two more errors: `public_check_failed: ...`: the public
check gave no result, so the app does not push (it fails closed) and
tries again with backoff. `push_secret_failed: ...`: the app could not
make an installation token; the text names the GitHub call and its HTTP
status only.

A **repack** puts each object of the git directory into one new pack, with
the delta compression of git, and deletes the old packs and the loose
objects. It removes no object. Each object that no ref names stays in the
pack. The app runs it under the repository lock, at most once a day at
03:00 local time, and also after 100 new commits of `main`. Each repack
has a time limit of 120 seconds. A failed repack waits for the next day.
The Code tab footer shows the error text of a failed repack.

#### List the guarded changes

TASK-109, TASK-159. A **guarded path** is a path of the working tree that
the app checks before it accepts a change: `agent.toml`, `AGENTS.md`,
`env/**` and `.agents/skills/**`. The agent cannot change this list. An
old `[judge]` table of `agent.toml` has no effect.

Fixed rules of the app accept or reject each change (TASK-159 removed the
judge model). The app checks a call of a file tool before the tool runs.
The **diff check** compares the tree with the accepted bytes after each
command, before each commit, at the start of each turn and before each
reload at the end of a turn. A rejected change goes back to the accepted
bytes.

`limit` is 1 to 200. The default is 50.

```json
{
  "changes": [
    {"id": 12, "path": "agent.toml", "source": "command",
     "verdict": "rejected", "flags": ["core", "reach"],
     "reason": "the operator section of AGENTS.md ... belongs to the operator",
     "answers": [],
     "diff": "--- a/agent.toml\n+++ b/agent.toml\n...", "turn_id": 40,
     "created_at": "2026-12-02T08:00:00+00:00"}
  ]
}
```

| Field | Meaning |
|---|---|
| `source` | `tool` (a checked file tool call), `command`, `commit`, `turn_start` or `reload`. |
| `verdict` | `accepted` or `rejected`. |
| `flags` | Facts that the app finds in the change itself, with no model: `reach` (a wider reach of the parsed core, where a missing key takes its default: `mode` set to `live`, a tool group or an outside capability turned on, a higher HA level, a wider HA scope or more services, a new peer, input or allowed model, a new output key or platform in a list with entries, a list of output keys or platforms that becomes empty (an empty list allows each one), a larger or removed limit of `peers`, `budget` or `guardrails`, a new knowledge store or write access to one), `core` (another `[core]` table) and `operator_section` (another operator section of `AGENTS.md`). Older records can also have `judge` and `goal`. The flags do not decide the verdict: the operator reads them. |
| `reason` | Why the change was rejected, or an empty text. |
| `answers` | Empty. A record from before TASK-159 holds the answers of the removed judge: `yes`, `no`, `unsure`, or `null` for a failed call. |
| `diff` | The unified diff of the change, cut at 40,000 characters. A file that the read rules refuse (for example a symlink) has no diff. |
| `applied` | What the app did with an accepted change, for example `definition version 7`, or an empty text. |
| `operator_sha` | The SHA-256 of the operator instructions in effect after the decision, or `null` for a record from before this field. An accepted change with the flag `operator_section` changed the section: the UI shows the marker "operator section changed" first. An edit of the operator through the UI never marks an agent change. |

The rules reject:

- a file that the read rules refuse (for example a symlink);
- a removed `agent.toml` or `AGENTS.md`;
- an `agent.toml` that is not valid TOML, or a `[core]` table that is not
  a valid definition or that the definition checks refuse;
- a change of the operator section of `AGENTS.md` (the text between the
  operator markers), or a removed marker;
- a change of `env/uv.lock`, and a change of `env/pyproject.toml` outside
  `[project].dependencies`;
- an added, removed or changed entry of `hagent`, `pip` or `uv` in
  `[project].dependencies`: the app sets these entries;
- a private skill with the name of a library skill or an app skill.

When the guarded paths hold more than 2,000 files, the diff check accepts
no change: it writes each changed file back. For a file tool call, the
rules run before the tool, and the tool does not run.

The app applies an accepted change:

- Another `[core]` table of `agent.toml` is a new definition version.
- Another `[project].dependencies` list of `env/pyproject.toml` goes
  through these steps: the rules of each requirement, `uv lock` with the
  minimum package age, the lock guard, the build and its import check.
  The app writes `uv.lock`.

A failure takes the change back, and the record is `rejected` with the
error. The writes of the app (the sync of the definition and of the
accepted environment files) become the accepted bytes at once, so the
check never sees them as a change of the agent.

The worker can write the tree while a check runs. So each consumer of a
guarded path reads the accepted bytes, never the tree: a commit
(`git.commit` puts the accepted bytes in place of each guarded path), the
run tree of a reload, the copies of `code.test_invoke`, the `AGENTS.md`
of the instructions and the private skills of a turn. A change during the
check is written back and recorded as `rejected` with the reason "the
file changed during the check". When a check fails, `git.commit`
and `code.test_invoke` refuse with `Error (guard)`, and a reload keeps
the old worker (outcome `guard_blocked`).

## Agent object

The API returns an agent as this object:

```json
{
  "id": "<agent ID>",
  "name": "Heating",
  "enabled": true,
  "version": 3,
  "created_at": "<time>",
  "updated_at": "<time>",
  "changed_at": "<time>",
  "code_commit": {"sha": "<commit SHA>", "at": "<time>"},
  "private_store": {"id": "<store ID>", "name": "heating_private"},
  "definition": {"name": "Heating", "...": "..."},
  "pipeline_version": 4,
  "parent_agent_id": null,
  "prompts": {
    "review_prompt": {"text": "<effective text>", "level": "default"},
    "summary_instructions": {"text": "<effective text>", "level": "agent"}
  },
  "runtime": {
    "values": {"concurrency.queue_size": 4},
    "effective": {
      "models.chat": {"provider": "openai", "model": "gpt-5-mini"},
      "models.cache_lifetime": null,
      "concurrency.mode": "queued",
      "concurrency.queue_size": 4,
      "...": "..."
    }
  }
}
```

- `version` is the current version.
- `enabled` is not part of the definition. A change to it adds no version.
- `private_store` is `null` only if the store is missing.
- `updated_at` moves when the definition, the name or `enabled` changes.
- `code_commit` is the last commit by a code agent to its repository: the
  full SHA and the time. A commit of the app (the brain) or of the
  operator (the rendered protected files) does not set it. It is `null`
  until the first commit by the agent, and for a pipeline agent.
- `changed_at` is the later of `updated_at` and `code_commit.at`. The
  agents list shows it in the column Changed.
- `pipeline_version` is the current version of the pipeline of the agent
  (see "Pipeline"). 0 means that the agent has no pipeline version yet.
- `parent_agent_id` names the parent agent of a **sub-agent**: an agent
  that another agent created with its sub-agent tools (design section
  7.6). It is `null` for every other agent. The list returns sub-agents
  too; the UI shows them as a tree under their parent. Every write of a
  sub-agent definition (edit, restore, reset, copy) must stay inside the
  core of each ancestor, else 422 `definition_invalid` with items of the
  type `exceeds_parent`. A copy of a sub-agent is a sub-agent of the same
  parent.
- `prompts` holds the effective text of each prompt and the level that
  supplied it (see "Prompts").
- `runtime` (TASK-82.2) holds the runtime settings of a code agent: the
  `[runtime]` table of its last valid `agent.toml` (design-code-first
  section 6). `values` holds each field that the agent set. `effective`
  holds each field that the app uses: the value of the agent, else the
  definition value (`models.chat`), else the default of the app. `null`
  in `effective` is the installation default (the cache lifetime of the
  settings, the tool-result threshold of the code turns). `runtime` is
  `null` for an agent with no declarations (pipeline and machine).

A list returns the same object without `definition`, `prompts` and
`runtime`.

### Prompts

The summary instructions have three levels, and the wake-up note has two
(design section 7.1). The wake-up note keeps the name `review_prompt` in
the API and the settings. The first level that sets a text supplies the
**effective text**. The `level` names that level:

1. `agent`: `summary.instructions` of the definition. The wake-up note has
   no agent level since TASK-160: the instructions of a conversation
   trigger take its place.
2. `settings`: `review_prompt` or `summary_instructions` of the settings.
3. `default`: the built-in text of the app.

`null` at a level means "not set". The next level then supplies the text.
The runtime always adds the size limit of the summary and the rule that the
history is data after the summary instructions, also after a custom text.

## Endpoints

All paths are relative to the Ingress base path.

### List agents

`GET api/agents`

Returns `{"agents": [<agent without definition>, ...]}`, sorted by name.
An agent in the list has no `definition` and no `prompts`. It has two
fields of its definition: `kind` (`pipeline` or `code`) and `mode` (`live`
or `shadow`).

### Create an agent

`POST api/agents`

Body: `{"definition": <definition>}`.

The app creates the agent and version 1. It returns the agent with status
201.
A model of the definition (chat, summary, job or refusal fallback) that
the app does not know fails with 422 `definition_invalid`, with the error
type `model_unknown` at the field (TASK-157). The same check applies to
each save of a definition: an update, a test invocation with a draft, and
a change of `[core]` in `agent.toml`.

- A pipeline agent also gets a private store. The store gets the name
  `<agent name as identifier>_private`, with a number suffix if the name
  is in use. The app attaches it first, with `read_write` access.
- A code agent gets no private store: `private_store` is `null`.
  `knowledge/` in its working tree replaces the store
  (`docs/design-code-first.md` section 18). A code agent can attach
  shared stores, under the same store checks.

### Read an agent

`GET api/agents/{id}`

Returns the agent.

### Edit an agent

`PUT api/agents/{id}`

Body: `{"definition": <definition>, "base_version": <integer>}`.

- The body holds the full definition, not only the changed fields.
- `base_version` is optional. Send the version that the user edited. If it
  is not the current version, the app returns `version_conflict` and saves
  nothing. The UI then loads the agent again.
- If the definition is equal to the current definition, the app adds no
  version and returns the agent.
- Otherwise the app adds a version and returns the agent.

### Turn an agent on or off

`PUT api/agents/{id}/enabled`

Body: `{"enabled": true | false}`. Returns the agent. The app adds no version.

### Copy an agent

`POST api/agents/{id}/copy`

Body: `{"name": "<name>"}`, or no body. Without a name, the app uses
`<name> (copy)`, with a number suffix if the name is in use.

The copy starts at version 1, with the current definition of the source.
The copy of a pipeline agent gets its own new private store. Its
private-store attachment points to the new store, with the same
`inject_main` value. The copy of a code agent gets no private store. If the
source has a private store from an earlier version, the copy does not
attach it. The other attachments stay. The app returns the copy with
status 201.

### Delete an agent

`DELETE api/agents/{id}?private_store=keep|delete`

The `private_store` parameter is needed, also for an agent with no private
store (a code agent). Then the choice has no effect. Without it, the app returns
`private_store_choice_required` and deletes nothing. The UI asks the user,
then sends the request again.

- `keep`: the store stays as a normal shared store. Its `private` flag is
  cleared and it has no owner.
- `delete`: the app deletes the store, as `DELETE
  api/knowledge/stores/{store_id}` does: the store is gone at once, and a
  background prune removes its rows. If other live agents attach it, the
  app returns `private_store_in_use` and deletes nothing.

The delete also deletes the sub-agents below the agent, at every depth.
Their private stores get the same choice. Each deleted agent sends its own
`deleted` change event.

Returns `{"deleted": true, "private_store": "keep" | "delete"}`.

The app keeps the versions of a deleted agent, because history records
refer to them. The name of a deleted agent is free again.

### List versions

`GET api/agents/{id}/versions`

Returns `{"versions": [<version without definition>, ...]}`, newest first.
A version object has these fields:

| Field | Content |
|---|---|
| `version` | The version number. Version 1 is the first. |
| `change` | `create`, `edit`, `copy` or `restore`. |
| `source_agent_id` | For `copy`: the source agent. For `restore`: the same agent. Otherwise `null`. |
| `source_version` | For `copy`: the version of the source agent. For `restore`: the restored version. Otherwise `null`. |
| `created_at` | The time of the change. |
| `note` | Why the version exists, at most 2000 characters, or `null`. Only the approval of a harness request sets it (see "Harness requests"). |
| `request_id` | The ID of the approved harness request, or `null`. |
| `definition` | The definition. Only in "Read a version". |

### Read a version

`GET api/agents/{id}/versions/{version}`

Returns the version with its definition.

### Compare two versions

`GET api/agents/{id}/diff?from=<version>&to=<version>`

Returns this object:

```json
{"from": 1, "to": 2, "changes": [
  {"path": "budget.daily_usd", "old": null, "new": 2},
  {"path": "outputs", "old": [], "new": ["climate.<room>"]}
]}
```

- `changes` is sorted by `path`.
- A list is one value. The app does not compare list items one by one.

### Restore a version

`POST api/agents/{id}/versions/{version}/restore`

Body: `{"base_version": <integer>}`, or no body.

The app adds a new version with the definition of the earlier version. It
does not remove the versions after it. The app validates the old definition
again, because a store can be gone. For example, the start-up migration
of TASK-66.17 deletes the empty private store of a code agent. A restore of
a version that attaches that store then fails with `definition_invalid`
and the type `store_not_found`. If the old definition is equal to the
current definition, the app adds no version. `base_version` works as in
"Edit an agent". Returns the agent.

### Definition schema and defaults

- `GET api/agents/schema` returns the JSON schema of a definition.
- `GET api/agents/defaults?kind=<kind>` returns `{"definition":
  <definition>, "prompts": <prompts>}` with every default value, for a
  new-agent form. Without `kind`, the route uses the default harness.
  `budget.daily_usd` is the setting `agent_daily_budget_usd` of that
  harness.
  `summary.instructions` stays `null`. `prompts` holds
  the texts that apply when a definition sets none: the settings text
  (`level` `settings`) or the built-in default (`level` `default`).
- `GET api/agents/{id}/defaults` returns
  `{"definition": <definition>}`: the **default
  definition** of one agent. It is the definition that "Reset to default"
  saves with the default choices. The UI marks each field that differs
  from it.

### Harness descriptors

`GET api/harnesses` returns the descriptor of each harness (TASK-208.3,
design section 6.3). A **harness** is the code that runs one agent kind.
A **harness field** is a definition field that only some harnesses take:
`operator_instructions`, `library_skills`, `models.jobs` and
`models.summary`. The UI builds the agent screens, the New agent button and
the definition view from the descriptors. It never compares a kind with a
kind name.

```json
{"default_kind": "code",
 "harnesses": [
  {"kind": "code", "title": "Code",
   "features": ["conversation", "repository", "shadow_mode", "..."],
   "definition_fields": ["library_skills", "models.jobs",
                         "operator_instructions"],
   "other_fields": ["models.summary"],
   "hidden_fields": ["history", "retrieval", "..."],
   "shown_fields": null,
   "tabs": ["repository"],
   "commands": ["goal", "plan", "shadow", "live"],
   "new_agent_order": 1,
   "settings": ["daily_budget_usd", "agent_daily_budget_usd",
                "allowed_models", "job_models", "..."],
   "available": true, "unavailable_reason": null,
   "schema": {"...": "..."}}]}
```

| Field | Meaning |
|---|---|
| `kind` | The value of `kind` in a definition of the harness. |
| `title` | A short name for people. |
| `features` | The features of the harness (`harness/descriptor.py` lists each one). |
| `definition_fields` | The harness fields that the kind takes. A definition of the kind cannot set another harness field (422 `definition_invalid`). |
| `other_fields` | The harness fields of other harnesses. The definition view hides them. |
| `hidden_fields` | The common fields (paths or path prefixes) that the harness does not read. The definition view hides them. |
| `shown_fields` | The whitelist of the definition view (TASK-210.13), or `null`. When it is a list, the definition view shows only the rows whose path is in the list. Each entry is one exact row path, not a prefix, and `hidden_fields` is empty. The machine harness has a list: the fields that the machine path reads. The code and pipeline harnesses have `null`. |
| `tabs` | The screens of the harness below the Code tab, the first one first: `repository`, or `pipeline`, `rules`, `versions` and `workspace`. |
| `commands` | The chat commands that only this harness has. |
| `new_agent_order` | The order of the harness for the New agent button. A lower number comes first. |
| `settings` | The harness settings of the harness, by plain name (TASK-208.4, see "Settings scopes"). Each harness has `daily_budget_usd` and `agent_daily_budget_usd`. |
| `available` | `false` when this install cannot run the harness. |
| `unavailable_reason` | One sentence for the operator when `available` is `false`, else `null`. |
| `schema` | The JSON schema of a definition of the kind: the schema of `GET api/agents/schema` with `kind` fixed to the kind and with no harness field of another harness. |

The list keeps the order of registration. `default_kind` is the kind of
the harness with the lowest `new_agent_order`. A tie goes to the harness
that registered first. The main part of the New agent button makes an
agent of the available harness with the lowest `new_agent_order`. The
menu lists the other harnesses in the same order.

The app runs the **prerequisite check** of each harness at start. A
harness with a failed check stays in the list with `available: false`. The
router refuses each invocation of an agent of that harness with the error
`harness_unavailable` and the reason. The agents of the harness stay in
the agent list.

The prerequisite check is the only way for a harness to report that this
install cannot run it. The app binds a runtime for each registered
harness, so `available` comes only from the check. A check that raises an
exception makes its harness unavailable with the reason "The prerequisite
check failed. See the app log.". The other harnesses do not change.

#### Check again

`POST api/harnesses/{kind}/check` runs the prerequisite check of one
harness again (TASK-210.10). The Settings page of an unavailable agent
type shows this action as "Check again". The request has no body. The
check runs in a thread, and one check runs at a time. The answer is the
descriptor of the harness, as in `GET api/harnesses`, with the new
result.

- A failed check makes the harness unavailable with its reason.
- A passing check makes the harness available, but only when its runtime
  runs. Only an app start binds a runtime. A harness that was unavailable
  at start stays unavailable with the reason `restart_needed: The check
  passes now. Restart the app to start the harness.`
- The check of one harness does not change the other harnesses.

| Status | Code | When |
|---|---|---|
| 200 | | The check ran. |
| 400 | `bad_request` | The harness has no prerequisite check. |
| 404 | `not_found` | No harness has this kind. |
| 503 | `not_ready` | The app has not started. |

### Reset to default

`POST api/agents/{id}/reset`

Body (each field is optional):

```json
{"keep": {"name": true, "knowledge": true}, "preview": false,
 "base_version": 4}
```

The reset target:

- The agent returns to the definition of `GET api/agents/defaults`,
  but `budget.daily_usd` is `null`: the agent then follows the default
  agent budget of the settings, also after a later change. `keep.name`
  (default `true`) keeps the agent name. `keep.knowledge`
  (default `true`) keeps every knowledge attachment. With `false`, only
  the private store stays attached, with the default attachment settings.
- The private store always stays attached. A reset never deletes a store
  or its items, and never changes rules. The UI turns rules off through
  "Turn a rule off or on" when the person selects that.

With `"preview": true`, the app saves nothing and returns:

```json
{"preview": true, "version": 4,
 "definition": {"...": "..."},
 "changes": [{"path": "retrieval.mode", "old": "all", "new": "off"}]}
```

`changes` has the format of "Compare two versions".

Without `preview`, the app adds a normal new version (`change` is `edit`)
and returns the agent. A restore of the previous version undoes the reset.
`base_version` works as in "Edit an agent". If the target is equal to the
current definition, the app adds no version.

Errors: 400 `invalid_body` (an unknown field, or a `keep` or `preview`
value that is not `true` or `false`), 404 `agent_not_found`, 409
`name_conflict` (`keep.name` is `false` and another agent has the default
name), 409 `version_conflict`, 422 `definition_invalid`.

### Cache lifetimes

A **cache lifetime** is how long the provider keeps a prompt cache entry.
The **lifetime table** says which models support which lifetimes, and what
a cache write costs for each lifetime. Family rules give the entry of a
model from its model ID (TASK-156):

| Models | Request form | Lifetimes |
|---|---|---|
| OpenAI GPT-5.6 and later (`gpt-6`, `gpt-6.2-sol`, `gpt-7-nova`), directly or through OpenRouter (`openai/<model>`) | `openai_ttl` | `30m`, `12h` |
| OpenAI GPT-5 to GPT-5.4, only directly | `openai_retention` | `in_memory`, `24h` |
| OpenAI GPT-5.5 (`gpt-5.5`, `gpt-5.5-mini`), only directly | `openai_retention` | `24h` |
| Anthropic Claude 3 and later through OpenRouter (`anthropic/claude-*`) | `anthropic_cache_control` | `5m`, `1h` |

An OpenAI rule covers only these shapes of a model ID: the base model
(`gpt-6`), the sizes `-mini` and `-nano`, a named tier of GPT-5.6 and later
(one word, for example `-sol`, `-luna`, `-terra` or `-astra`), and a dated
snapshot of each (`-2026-01-01`). Other variants get no entry, because they
can refuse the cache field: for example `-pro`, `-codex`, `-search-api`,
`-chat-latest`, `-realtime`, `-audio` and `-image`.

A rule applies only to a model of the model catalogue (see "Models"), or
to a model whose twin, undated ID or ID without its OpenRouter variant is
in the catalogue. So a typing error in a model ID gets no entry.

The app compares the version as integers, so GPT-5.10 is after GPT-5.6. An
OpenRouter variant suffix (`:free`) does not change the rule. A model that
no rule covers has no lifetime choice. The `cache_lifetime_overrides`
setting adds or replaces entries, and an override wins over a rule.

`GET api/agents/cache-lifetimes` returns the effective table:

```json
{
  "lifetimes": [{"id": "30m", "label": "30 minutes"}],
  "models": {
    "openai:gpt-6-luna": {
      "form": "openai_ttl",
      "default": "30m",
      "default_needs_markers": false,
      "lifetimes": [
        {"id": "30m", "write_multiplier": 1.25,
         "effect": "30 minutes: cache writes cost 1.25x input"},
        {"id": "12h", "write_multiplier": 2.5,
         "effect": "12 hours: cache writes cost 2.5x input"}
      ]
    }
  },
  "default_cache_lifetime": null,
  "default_cache_lifetimes": {"pipeline": null, "code": "1h"}
}
```

- `default_cache_lifetimes` holds the setting `default_cache_lifetime` of
  each harness, by kind (TASK-208.4). `default_cache_lifetime` is the
  value of the default harness.
- `lifetimes` lists every lifetime with its label, in display order.
- `models` is keyed by `"<provider>:<model>"`. It lists each model of the
  model catalogue (see "Models") that a rule covers, and each override. A
  model that the catalogue does not list still gets the entry of its rule.
  A model that no rule and no override covers has no lifetime choice: its
  calls use the provider default.
- `form` is the **request form**, the way that a request names the
  lifetime: `openai_ttl` (`prompt_cache_options.ttl`, OpenAI GPT-5.6 and
  later), `openai_retention` (`prompt_cache_retention`, earlier OpenAI
  models, provider `openai` only) or `anthropic_cache_control`
  (`cache_control` with a `ttl`, Anthropic models on OpenRouter).
- `default` is the lifetime that the provider uses when the request names
  none, or `null` when it is not known.
- `default_needs_markers` is `true` when the provider caches with the
  default only if the request has cache markers. Anthropic models cache at
  5 minutes only at `cache_control` breakpoints, for example from the
  `Caching` capability of an agent turn. An epoch summary has no markers, so
  it does not cache there.
- `write_multiplier` is the cache-write rate as a multiple of the input
  rate. `effect` is the same fact as text.
- `default_cache_lifetime` is the setting of the same name.

A save (create, edit, restore) refuses a `models.cache_lifetime` that the
table does not list for `models.chat`. The error is `definition_invalid`
with a detail at `["models", "cache_lifetime"]` and the type
`cache_lifetime_unsupported`. A change of `models.chat` that makes the
lifetime unsupported fails in the same way. A test invocation with a draft
definition (`POST api/agents/{id}/test`) refuses it in the same way.

### Library skills

The **skill library** is a set of skills in the Agent Skills format that
ships with the app (`skills-library/` in the repository, TASK-115). A
**library skill** is advice on how to build and run an agent. A code agent
selects library skills with the definition field `library_skills`. Each
turn loads the selected skills after the private skills and the app
skills. A private skill of the same name wins. The skills are read-only:
they are outside the repository of the agent.

A code agent can also select a shared skill (see "Skills"): one that the
operator installed or wrote (TASK-230).

`GET api/agents/library-skills` returns each skill of the library and each
shared skill, sorted by name:

```json
{
  "skills": [
    {"name": "agent-notes",
     "description": "Keep AGENTS.md short ...",
     "license": null, "id": null, "source": null},
    {"name": "charts",
     "description": "Draw charts.",
     "license": null, "id": "<32 hex>",
     "source": {"kind": "git", "url": "https://github.com/example/skills",
                "ref": "HEAD", "path": "skills/charts", "pin": "<commit>"}}
  ]
}
```

- `id` and `source`: the ID and the source of a shared skill (see "Skill
  object"). `null` for a skill of the library.

- `description` is the `description` field of the frontmatter.
- `license` is the `license` field of the frontmatter, or `null` for a
  skill of this repository. `skills-library/README.md` gives the source
  and the attribution of each adapted skill.

### Test invocation

`POST api/agents/{id}/test`

A **test invocation** runs one agent turn with sample data. It makes no
change to HA, to knowledge stores or to agent state. The router (task-12)
runs it outside the queue of the agent. A test therefore never waits for
real work, and never cancels real work in `restart` mode. The app also
tests an agent that is turned off.

Body:

```json
{
  "definition": {"name": "Heating", "...": "..."},
  "input": {"text": "Is the room warm enough?", "data": {"reason": "test"}},
  "states": {"sensor.<room>_temperature": {"state": "19.5", "attributes": {}}}
}
```

| Field | Content |
|---|---|
| `definition` | Optional. A definition to test before the user saves it. Without it, the app uses the current version. The app validates it as in "Edit an agent", with the knowledge-store checks. It does not save it. |
| `input.text` | Optional text for the agent. The agent receives it as `text` in the caller data. |
| `input.data` | Optional JSON object for the agent, as in `hagent.invoke`. |
| `states` | Optional sample states. Each key is an entity ID. The value has `state` (text) and `attributes` (object). The agent reads these values in place of the state cache: in its inputs and in its HA read tools. Each sample entity also goes into the inputs. |

Rules for the runtime:

- The tool executor checks the scope of each call as usual.
- The executor does not send a service call to HA. It records the call in
  the audit log with status `dry_run` and returns a success result to the
  agent.
- Tools that write to stores, memory, rules and schedules check their
  arguments, but do not write.
- The turn counts against the budget of the agent. The response shows the
  cost.
- Rules do not answer a test invocation.
- The invocation history keeps the test with `dry_run` set. A test result
  is never a `last_result` fallback.

Response (status 200):

```json
{
  "invocation_id": "<32 hex>",
  "status": "ok",
  "path": "agent_turn",
  "result": "The room is warm enough.",
  "planned_calls": [
    {"domain": "climate", "service": "set_temperature",
     "target": {"entity_id": ["climate.<room>"]}, "data": {"temperature": 20},
     "return_response": false}
  ],
  "denied_calls": [],
  "tool_calls": 3,
  "tokens": 1200,
  "cost_usd": 0.0012
}
```

- `result` matches `result.type` of the definition.
- `status` and `path` are as in the invocation result (design section
  9.2): `ok` with `agent_turn`, or `fallback` or `error` with `fallback`.
  For `fallback` and `error`, `fallback_reason` says why. For `error`,
  `error` has `code` and `message`.
- `planned_calls` lists the service calls that a real turn would send,
  after the scope check. A planned admin command has a `tool` field.
- `denied_calls` lists the tool calls that failed, each with the tool
  arguments, `tool`, `code` (the error code of the executor) and
  `reason`.

Errors: `agent_not_found`, `definition_invalid`, `invalid_body`, and 503
`not_ready` when the runtime is not running.

#### Test invocation of a code agent

TASK-68. A test invocation of a code agent runs its
entry function once on a **one-off worker**: a new sandbox process on a
copy of the working tree, as `hagent invoke` in a command of the conversation
does. It never uses the warm worker of the agent.

- The invocation has the kind `call` and the mode `test`. `input.text` and
  `input.data` are its `text` and `data`.
- Each call of the code is a dry run. The scope check runs, and no call
  reaches HA. LLM calls do not run. No output is
  set, and no shadow write is stored.
- The code reads `states` in place of the state cache.
- `definition` applies as for a pipeline agent: the run uses its limits,
  scopes and result type.

The response has the fields above. `path` is `code`, `result` is the
`response` of the result, and `tokens` is 0. `tool_calls` is the count of
calls of the code. A run that fails or returns a result that is not valid
gives the fallback with `code_failed` or `invalid_result`. A run that
cannot start (for example no environment build) ends with the status
`error` and the code of the one-off runner (`unavailable`,
`environment_missing`). At most 2 test invocations of one agent run at the
same time: a third one ends with the status `error` and the code
`test_busy`. `code` holds the run:

```json
{
  "code": {
    "status": "ok",
    "wall_ms": 41.2,
    "cpu_ms": 30.1,
    "stdout": "...",
    "stderr": "...",
    "output_cut": false,
    "notes": [],
    "result": {"outputs": {}, "response": "done", "attention": null, "log": null},
    "calls": [{"tool": "ha.call_service", "ok": true, "error": null}]
  }
}
```

- `status` is `ok`, `failed` (an exception or a limit), `invalid` (the
  result is not valid) or `start_failed`.
- A failed run also has `exception` and `traceback`, or `limit`. An
  invalid run has `validation_errors`. A run that did not start has
  `kind`, `error` and `stderr`.
- `stdout` and `stderr` hold the last 3000 characters of each.
  `output_cut` is then true.

### Chat

Each agent has one **chat**: the chat messages from the management UI to
the agent. Each message runs one real agent turn. The invocation has the
source `chat` and the fixed conversation ID `chat` (design section 9.1).
The turn has the tools, scopes, budget, history and knowledge
stores of the agent. Rules do not answer a chat message. The integration
link refuses the source `chat`, so only these routes make chat turns.

The chat messages of one agent run one at a time in one **chat queue**.
The chat queue is outside the concurrency mode of the agent, so a chat
message does not wait for an invocation from another source (design
section 9.6). The queue holds at most `router.assist_queue_size` messages.

The turn of each message goes into the one history of the agent (design
section 13.1). In the history, the chat counts as one conversation, so a
new epoch keeps the latest chat messages in full.

The **timeline** of an agent is the list that the chat screen shows: the
invocations of the agent from all sources, newest first, and a marker at
the start of each history epoch. Chat messages from an earlier version
can have other conversation IDs. The timeline shows them as chat messages
too.

A chat message to a **code agent** (TASK-68) does
not run an agent turn. The chat screen of a code agent shows its
conversation turns instead of the timeline (see "Conversation of a code
agent"). It goes to the conversation of the code agent as a
`chat` wake reason (see "Wake reasons of a code agent"). The invocation
stays `running` until a conversation turn that holds the message ends. The
final text of that turn is the `reply`, with the path `conversation`
(TASK-71; earlier versions wrote `code`, and migration 1480 changes those
rows). The trace of the invocation names the turns that held the message
and the sum of their cost (see "Conversation turns in the inspect
routes"). A message
that waits for a turn has the timeline status `pending`, and `code_turn`
says why. A message that waits when the app stops runs again after the
restart, and its turn answers it once. When a turn answered the message
before the app stopped, the invocation ends with the reply of that turn,
and no second turn runs. With no chat model, the message ends at once with
the error `code_chat_unavailable`.

A waiting message ends with the status `error` when no turn can come:

- The agent is turned off or deleted: `agent_off`.

The message then leaves the pending wake. A cancel of the invocation also
removes the message from the pending wake.

The chat, review and compaction actions refuse an agent that is turned
off with 409 `agent_off`. The read routes also work for an agent that is
turned off. An unknown agent gets 404 `agent_not_found`.

#### Read the timeline

`GET api/agents/{id}/chat/timeline?limit=<n>&before=<cursor>`

Returns one page of the timeline, newest first. `limit` is the most
invocations on the page, 1 to 100. The default is 30. Without `before`,
the page starts at the newest invocation. With `before`, the page starts
after that cursor. `next_cursor` is the cursor of the next (older) page,
or null on the oldest page.

```json
{
  "agent_id": "<agent ID>",
  "agent_enabled": true,
  "next_cursor": "<cursor or null>",
  "entries": [
    {
      "type": "turn",
      "invocation_id": "<32 hex>",
      "source": "chat",
      "text": "Turn on the <room> light",
      "created_at": "2026-11-21T10:00:00+00:00",
      "finished_at": null,
      "status": "running",
      "invocation_status": "running",
      "path": null,
      "fallback_reason": null,
      "error": null,
      "reply": null,
      "turn_id": "<32 hex>",
      "stop_reason": null,
      "tool_calls": [
        {"seq": 1, "tool": "ha.call_service", "arguments": {"...": "..."},
         "ok": false, "error_code": null, "result": "...", "result_cut": false}
      ],
      "cost_usd": 0.0011,
      "model_calls": null,
      "peer": null,
      "fork": null
    },
    {
      "type": "epoch",
      "epoch": 2,
      "created_at": "2026-11-21T09:00:00+00:00",
      "anchor": "2026-11-21T09:00:00+00:00",
      "reasons": ["manual"],
      "summary": "<summary>",
      "model": "openai/<model>",
      "summary_error": null,
      "trace_invocation_id": "<32 hex or null>"
    }
  ]
}
```

An entry with `type` `turn` is one invocation of any source. An entry
with `type` `epoch` marks the start of a history epoch.

| `status` | Meaning |
|---|---|
| `queued` | The invocation waits in its queue. |
| `pending` | A chat message of a code agent waits for a conversation turn. `code_turn.reason` says why. |
| `running` | The invocation runs. |
| `ok` | The invocation ended with a result. `reply` holds it. |
| `budget` | The budget blocked the turn. The fallback of the definition answered (`fallback_reason` is `budget`). |
| `failed` | The invocation failed. `fallback_reason` and `error` say why. |
| `cancelled` | The invocation was cancelled. |

- `text` is the text of the request, or null if the request has no text
  (for example an automation).
- `reply` is the result of the invocation. Its type follows `result.type`
  of the definition. A fallback result also shows here.
- `tool_calls` lists the tool calls of the turn in order. `result` holds
  at most 2000 characters. `result_cut` is then true. The trace holds the
  full result.
- `cost_usd` is the cost of the provider calls of the invocation. While
  the invocation runs, it is the cost so far. For a machine agent, it is
  the cost of the trace of the inbox item, as in "Turns and traces".
- `model_calls` is the count of the model calls of a machine turn, from the
  same records. It is null for an invocation with no inbox item: each
  invocation of another harness, and a trigger that merged into a waiting
  item.
- Some turns of a machine agent have no entry in the timeline. The app puts
  a request decision (`request_decision`), an expired question
  (`question_expired`) and a wake after a definition change or a revert
  into the inbox with no invocation, and the timeline lists only
  invocations. `GET api/agents/{id}/machine/turns` lists these turns with
  their cost and model calls.
- `peer` names the sender of a message from a peer agent (source
  `peer`): `{"agent_id", "agent_name", "depth"}`. It is null for the
  other sources. A message that an invocation sent is a `peer.send` tool
  call in `tool_calls`; its `result` holds the receiver as
  `data.to.name`.
- `fork` describes a fork (source `fork`, see "Fork tool"): `{"task",
  "origin", "started_by", "handler"}`. `origin` is `tool` (`self.fork`) or
  `handler` (a model-call handler with `fork: true`). `started_by` is the
  invocation that started the fork. `handler` is `{"id", "version"}` for a
  handler fork, else null. `fork` is null for the other sources. The UI
  shows a fork as its own thread, closed by default. A fork always shows
  in the timeline.
- `review` is the review reason of a review (task-59, see "Event and
  schedule data"): `trigger`, `instructions_changed` or `manual`, and
  for an old row also `wake_up` or `schedule`. It is null for every other invocation. The UI labels the
  row with it, so an old row with the source `review` shows its real
  reason.
- `trigger` is the trigger block of a review with the reason `trigger`
  (TASK-161): `data.review.trigger` of the request, as "Conversation
  triggers" describes it. It is null for every other invocation. The UI
  shows it as the trigger card.
- `code_turn` is set only on a chat message of a code agent that has not
  ended: `{"state", "reason", "turn_id"}`. `state` is `pending` (the
  message waits; `reason` says why, for example another turn runs or the
  daily budget is spent) or `running` (`turn_id` is the conversation turn,
  see "Code agents"). A `running` message has a `reason` only in an
  operator turn while the daily budget of the agent is spent (TASK-142):
  the message runs because a person sent it, and its cost still counts.
  The UI shows that text.
- `code_turn.budget` is set on a `pending` message while a spent daily
  budget blocks its turn (TASK-199). It names one budget:
  `{"scope", "agent_id", "budget_usd", "spent_usd", "needed_usd",
  "resets_at", "harness"}`. `scope` is `agent` or `installation`. The
  `installation` scope is the harness budget: the daily budget of all
  agents of the harness of the agent (TASK-208.4). When both are spent,
  the harness budget wins. An operator message skips the agent budgets
  (TASK-142), so only the harness budget blocks it. An agent budget can be
  the budget of an ancestor: `agent_id` names the agent that owns it. The
  harness budget has no `agent_id`. `harness` names the kind of the
  harness, for example `code`. An agent budget has no `harness`.
  `needed_usd` is the
  amount that the next call needs. It is absent when the app does not
  know it. `spent_usd` holds the recorded cost of the day only. It
  leaves out open reservations (the amounts that running calls hold), so
  the text can read "Spent today: $3.10 of $5.00" while the message
  waits. This is a decision: reservations last only for one call, and a
  hold shows `needed_usd`. When the budget is free again, the field goes
  away. The UI
  then shows "Waiting for more agent budget" or "Waiting for more
  harness budget", the amounts, and a link to the budget setting. For
  the harness budget, the link opens the Budget page of the harness in Settings.
- `invocation_id` opens the trace ("Read an invocation trace").
- The timeline leaves out an invocation of another source that the router
  refused at once (for example `busy`). That invocation never reached the
  history. A refused chat message and a refused peer message show.
- `anchor` is the place of an epoch marker. It is the time of the oldest
  invocation whose turn wrote into the epoch, or `created_at` if that is
  earlier. A turn can start an epoch, so `created_at` can be later than
  that invocation. The marker stays before the turn. The marker shows on
  the page whose invocations span its anchor.
- `trace_invocation_id` is the invocation whose trace shows the start of a
  manual epoch, as in "Read an epoch".
- The app replaces each API key and the link secret with `[redacted]`.

Errors: 400 `invalid_query` when `limit` or `before` is not valid, or
when the cursor names no invocation of the agent; 404 `agent_not_found`.

#### Chat of a machine agent

A machine agent has no AG-UI chat (ADR 2026-12-10, TASK-210.16). Its
chat is **messages** and an **inbox** (`design-machine.md` sections 5.7,
7.1 and 18):

- A **message** is a text that the agent posts through its channel. A
  message can be a **draft** (its text grows until the agent makes it
  final), a **step** (one line of progress), or a **question** (a pin
  with 2 to 6 choices).
- The **inbox** holds the work for the agent: operator messages, answers,
  triggers, peer messages, invocations and wakes. Each one is an **inbox
  item**. The agent reads items with a lease and acks them.

A chat message to a machine agent (`POST api/agents/{id}/chat/messages`)
becomes a `message` item. The invocation of the message ends when the
item ends. Its result is the text of the last agent message in reply to
the item, or null. The timeline route still lists the invocation; the
chat view reads `GET api/agents/{id}/machine/chat` instead.

The routes in this section answer 404 `agent_not_found` for an unknown
agent and 404 `not_found` for an agent of another harness.

##### Send a message to a machine agent

`POST api/agents/{id}/chat/messages`

```json
{"text": "Check the hall.", "in_reply_to": "post-<32 hex>",
 "options": {"depth": "deep"}, "attachments": ["file-<32 hex>"]}
```

- `in_reply_to`: optional, a message of the agent. The item quotes it.
- `options`: optional, values of the message options that the agent
  declared (see "Message options"). The app adds the default of each
  missing key.
- `attachments`: optional, at most 10 operator files from
  `POST .../machine/files` that no message uses yet.
- `model` and `reasoning_effort`: refused with 400 `bad_request`.

The answer (202):

```json
{"invocation_id": "<32 hex>", "item_id": "inbox-1234",
 "options": {"depth": "deep", "dry": false}}
```

`item_id` is null when the invocation ended before the item was put, for
example when the app refused it.

Errors: 400 `invalid_body`, `bad_request` or `invalid_options`; 404
`agent_not_found`; 409 `agent_off`; 409 `inbox_full` (the inbox holds
1000 waiting items); 429 `queue_full`; 503 `not_ready`.

##### Read the chat

`GET api/agents/{id}/machine/chat?before=<cursor>&limit=<n>`

Returns one page of entries, newest first. `limit` is 1 to 200 (default
50). `next_cursor` is the `cursor` of the oldest entry of the page when
older entries exist, else null.

```json
{"agent_id": "<agent ID>",
 "entries": [
   {"type": "message", "cursor": "<time>~post-<32 hex>", "id": "post-<32 hex>",
    "role": "agent", "kind": "text", "text": "The hall is at 19.5 °C.",
    "state": "final", "title": null, "in_reply_to": "inbox-1234",
    "started_by": "inbox-1234", "choices": null, "question": null,
    "pin": null, "notify": null, "notice": "none", "expires_at": null,
    "trace": {"trace_id": "<32 hex>", "span_id": "<16 hex>"},
    "attachments": [], "created_at": "...", "updated_at": "...",
    "turn": {"trace_id": "<32 hex>", "item_id": "inbox-1234",
             "cause": "operator", "cause_text": "Operator message",
             "started_at": "...", "ended_at": "...",
             "cost_usd": null, "model_calls": null}},
   {"type": "step", "cursor": "...", "id": "post-<32 hex>",
    "text": "Read 3 sensors", "at": "...", "trace": null, "turn": {...}},
   {"type": "divider", "cause": "schedule",
    "cause_text": "Schedule 'Morning check'", "at": "...",
    "item_id": "inbox-1200"},
   {"type": "message", "cursor": "<time>~inbox-<20 digits>",
    "id": "inbox-1234", "role": "operator", "kind": "message",
    "text": "Check the hall.", "options": {"depth": "deep"},
    "chips": [{"key": "depth", "label": "Depth", "value_label": "Deep"}],
    "failed": false, "created_at": "..."}],
 "next_cursor": null}
```

- An agent message has `role` `agent`. `state` is `draft`, `final` or
  `cut` (the draft stopped: the machine stopped, or the agent did not
  extend it for 10 minutes).
- A question has `choices` (`[{"id", "label"}]`) and `question`:
  `{"state", "answer"}`. `state` is `open`, `answered`, `expired` or
  `withdrawn`.
- `notice` is `none`, `sent` (the notice goes to the targets of
  `pin_notify`; a later send problem is only in the log), `no_target`
  (`pin_notify` names no user and no service, so nothing went out),
  `limited` (the runaway limit of the pin notices held it back) or
  `downgraded` (`notify: "critical"` went out as a normal notice: the
  definition has no `machine.notify_critical`).
- An operator message has `role` `operator` and `kind` `message` or
  `answer`. `failed` is true when its item failed (the agent did not
  take it).
- A `divider` marks the start of a turn that an operator message did not
  cause, after a gap of more than 30 minutes.
- An entry of the type `request` is a harness request (see "Harness
  requests"). It has `cursor`, `turn` and the fields of the request.
- `turn.cost_usd` and `turn.model_calls` are the sums of the metered
  model calls of the trace (TASK-210.18). They are null when the message
  has no trace. `started_at` and `ended_at` come from the inbox item, or
  from the first and the last app record of the trace. No value of a turn
  comes from a span.

Errors: 400 `invalid_query`.

##### Answer a question

`POST api/agents/{id}/machine/messages/{message_id}/answer`

```json
{"choice": "yes", "text": "For 1 hour."}
```

`choice` is the `id` of a choice. `text` is optional, at most 2000
characters. The app puts an `answer` item into the inbox, marks the
question `answered`, and unpins its pin. It returns the message (200).

Errors: 400 `bad_request` (no such choice); 404 `not_found`; 409
`conflict` (answered or withdrawn); 409 `expired`.

An operator unpin of the pin of an open question (`POST
api/agents/{id}/pins/{pin_id}/unpin`, or a pin reply with `unpin`)
withdraws the question. A pin reply to a message of a machine agent is
an operator message with `in_reply_to`.

##### Inbox items

`GET api/agents/{id}/machine/inbox?state=<state>&before=<item ID>&limit=<n>`

Returns `{"items": [<item>], "next_cursor": <item ID or null>}`, newest
first. `state` is optional: `queued`, `leased`, `acked`, `expired` or
`failed`, or a group: `waiting` (`queued` and `leased`) or `ended` (the other
three). `limit` is 1 to 200 (default 50). `before` is the `next_cursor` of the
page before. An operator cancel of an invocation ends its queued item as
`expired`, with `"ended_by": "cancel"` in `data`.

```json
{"id": "inbox-1234", "kind": "message", "cause": "operator",
 "cause_text": "Operator message", "created_at": "...", "state": "leased",
 "attempt": 1, "lease_until": "...", "deadline": null,
 "invocation_id": "<32 hex>", "traceparent": "00-<32 hex>-<16 hex>-01",
 "data": {"text": "Check the hall.", "options": {}, "options_version": 0,
          "attachments": [], "in_reply_to": null, "user_id": null},
 "ended_at": null, "removable": false, "removed": false}
```

- `ended_at` is the time of the end, else null.
- `removable` is true when the operator can remove the item now.
- `removed` is true when the operator removed the item.

The channel of the agent does not send these three fields.

`kind` is `message`, `answer`, `trigger`, `peer`, `invocation`,
`question_expired`, `request_decision` or `wake`. The Inspect trace of an invocation of a
machine agent (`GET api/inspect/invocations/{id}`) has the field
`inbox_items`: the item of the invocation, or an empty list.

`POST api/agents/{id}/machine/inbox/{item_id}/remove`

The operator removes an item that waits (TASK-210.26). The request has no
body. The agent never gets the item. The answer is the item, with the state
`expired`. `data` then has `"ended_by": "operator"` and `ended_by_user` (the HA
user, or null). The row stays as the record.

- Only a `queued` item of the kind `message`, `trigger`, `peer` or
  `invocation` can go. `design-machine.md` section 18.9 gives the reason.
- Before its first lease, the agent cannot read the item on any route of the
  channel. After it, the item cannot go.
- A `message` that closed a question cannot go. Its `data` has
  `answers_question`, the ID of the question. A pin reply with `"unpin": true`
  on an open question makes such a message.
- The invocation of a `message`, `trigger` or `peer` ends as `cancelled` with
  the error code `inbox_removed`. An `invocation` ends with the fallback result
  of its definition.
- The message stays in the chat of the operator with `"removed": true`.

Only the management API has this route. The channel of the agent has none.

Errors: 404 `not_found`; 409 `not_removable` (the agent needs this item); 409
`conflict` (the agent has the item already, or the item ended).

##### Problems of a machine agent

`GET api/agents/{id}/machine/problems`

Returns what stops the work of the agent now (TASK-210.33, TASK-210.36,
TASK-210.38, `design-machine.md` section 18.8): a full disk, an inbox that the
agent does not read, or a cause of no model call.
The list is empty when the agent can work.

```json
{"problems": [{"code": "model_call_refused",
               "message": "The provider refused the call of openai/gpt-5.2 (HTTP 400): ...",
               "since": "2026-12-10T10:00:00+00:00", "until": null}],
 "waiting": 10, "last_read": "2026-12-10T10:05:00+00:00"}
```

- `code` is `disk_start_failed`, `disk_full`, `image_outdated`,
  `inbox_not_read`, `model_not_callable`, `budget_spent` or
  `model_call_refused`. A problem of the disk comes first, then
  `image_outdated`, then `inbox_not_read`.
- `image_outdated` (TASK-256): the machine has an image before version 11, so
  it keeps the layout with `/opt/hagent`. The machine still works. `message`
  names the version and the next step. The availability check does not make
  the harness unavailable for an old image. Only the create of a new machine
  fails, with an error that starts with `image_outdated`.
- `inbox_not_read`: the machine runs, an item waits, and the agent did not read
  its inbox for 5 minutes. It does not come with `budget_spent`. `message` names
  the time with no read and the possible causes. It holds no next step: the UI
  adds it.
- `budget_spent`: the budget has no rest, or it refused a call of this agent in
  the last 30 minutes. A refused call of another agent does not count.
- `message` is text for a person, at most 500 characters for a refused call.
  It can hold a text of the provider.
- `since` is the time of the last refused call. For `inbox_not_read` it is
  `last_read`. Else it is `null`.
- With `waiting` above 0, `model_call_refused` is a refusal of the last 30
  minutes. With `waiting` 0, it is the last model call of the agent, and the
  cause can be gone.
- A switched-off agent has no `model_call_refused`.
- `until` is the start of the next budget day for `budget_spent`, else `null`.
- `waiting` counts the inbox items that are `queued` or `leased`.
- `last_read` is the time of the last read of the inbox by the agent. It is the
  time of now while a long poll is open, and `null` when no read came since the
  app started.

An agent of another harness gives 404 `not_found`.

##### State of the machine pool

`GET api/machine/pool`

Returns the faults of the quotas of the **machine pool** now: the btrfs file
system that holds the disks of all machines (TASK-210.32, `design-machine.md`
decision D3). The System health page shows them.

```json
{"available": true,
 "problems": [{"code": "override_off", "message": "The switch ..."}]}
```

- `available` is false while the machine harness does not run. The list is
  then empty.
- `code` is `pool_unknown`, `quota_off`, `quota_inconsistent` (no disk limit
  holds), `override_off` (a machine with a full disk cannot always start) or
  `service` (the quota service of the host does not run, or could not repair
  the pool).
- `message` is text for a person. It names the effect and the next step.

##### Harness requests

A **harness request** is a request of a machine agent for more HA access
(`design-machine.md` section 5.10, TASK-210.17). The agent makes it on
its channel. Only the routes of this section decide it.

`GET api/agents/{id}/machine/requests?state=<open or all>`

Returns `{"requests": [<request>]}`, newest first, at most 100. The default
of `state` is `open`.

```json
{"id": "req-<32 hex>", "kind": "ha_scope", "state": "open",
 "reason": "I need the hall light for the night mode.",
 "ha": {"read": {"entities": [], "domains": []},
        "control": {"entities": ["light.<room>"], "domains": []},
        "services": {"any": false, "allow": ["light.turn_on"]}},
 "message_id": "post-<32 hex>", "created_at": "...", "expires_at": "...",
 "decision": null,
 "entities": [{"entity_id": "light.<room>", "name": "Hall", "known": true}],
 "grant": {"base_version": 3,
           "read_add": {"entities": [], "domains": []},
           "control_add": {"entities": ["light.<room>"], "domains": []},
           "services_add": ["light.turn_on"],
           "services_any": {"from": false, "to": false},
           "changes": ["Control: 1 entity", "Services: light.turn_on"]},
 "grant_problem": null}
```

- `state` is `open`, `approved`, `partially_approved`, `denied`,
  `expired`, `withdrawn` or `revoked`. An open request expires after 7
  days. `revoked` means that the operator undid a grant after the expiry.
- `reason` is text of the agent. Show it as text, not as a fact.
- `ha` holds what the agent asks for (TASK-248.2). `read` and `control`
  hold entities and domains. `services.allow` holds exact service names,
  and `services.any` asks for each service that is not indirect. A request
  has no level. A request from before TASK-248.2 had `level` and a list of
  services. The app returns it in this shape: the list becomes
  `services.allow`, and the level goes. The level never gives control or
  `any`.
- `entities` gives the friendly name of each requested entity. `known` is
  false when HA has no such entity, and null while the states are not
  loaded.
- `grant` is what an approval of the whole request changes now. An
  approval adds exactly the parts of the grant to the definition:
  `read_add` to `tools.ha.read`, `control_add` to `tools.ha.control`,
  `services_add` to `tools.ha.services.allow`. `services_any` gives
  `tools.ha.services.any` before (`from`) and after (`to`). An approval
  takes no part away, with two effects of a first control target. First,
  `any` goes off unless the operator approves it: `any` has no effect with
  no control target, and an old read agent has it on after the conversion
  of TASK-248.1. Second, the read path then needs `services` too, so
  without `any` a data service on a read target (for example
  `weather.get_forecasts`) needs a listed name. The card says both.
- `changes` is app text for the card, one line for each change, for
  example `Control: 4 entities` and `Services: input_number.set_value`.
  A line says which services the agent can call on new control
  targets: `Any service stays on: ...` when `any` is already on,
  `Any service: on (now counts for the new control targets ...)` when
  the operator approves a latent `any` at a first control target, `No
  service: ...` when the services are empty, or `No service on <targets>:
  ...` when `any` is off and `allow` names no service of the domain of a
  new target. `Any service: off ...` and `Read data services: ...` name
  the effects of a first control target. `Read: the <n> inputs become
  readable too` names the inputs that a first HA access makes readable.
  `Indirect services: ...` names each new indirect service, which can run
  with no target. The list is empty when the approval changes nothing
  now.
- `grant` is null for a decided request, and when the app cannot approve
  the whole request now. `grant_problem` then gives `code` and `message`.
  The app runs the checks of a definition edit for it. So it also shows a
  problem of another field, for example a chat model that is not allowed.
- `decision` is null, or `{"by", "at", "note", "version", "granted",
  "not_granted"}`. `version` is the new definition version, or null.
  `granted` and `not_granted` have the shape of `ha`. Both are null for a
  denied or expired request. For a full approval, `not_granted` has empty
  lists and `services.any` false. An old decision comes back in the
  current shape, as `ha` does.
- `undos` lists the undos of the decisions on the request, oldest first
  (TASK-210.42). Each entry is `{"by", "at", "decision", "decided",
  "version", "taken_back", "kept"}`. `decision` is the undone state
  (`approved`, `partially_approved` or `denied`), and `decided` is the
  undone `decision` object. `version` is the definition version of the
  undo, or null when it changed nothing. `taken_back` lists the parts that
  the undo took back, as text (for example `light.<room>`, `light.*`,
  `light.<room> (read only)`, `any service`, or `light.<room> (control
  back to read only)` for an old level rise). An undo before TASK-248.2
  can name `control level`. `kept` lists `{"part", "reason"}` for each
  part of the grant that the undo kept.

`POST api/agents/{id}/machine/requests/{request_id}/approve`

```json
{"note": "Only at night.", "base_version": 3, "dry_run": false,
 "subset": {"read": {"entities": ["light.<room>"]}}}
```

`base_version` is required, except with `dry_run: true`. The other fields
are optional. The app saves the grant as a new definition version, and puts
a `request_decision` item into the inbox.

- `subset` is the part that the operator approves, in the shape of `ha`.
  Without it, the app grants the whole request. A requested control entity
  can be in `subset.read`: the agent then gets read access only.
  `subset.services.any` can be true only when the request asks for it. The
  app checks an old `level` field and ignores it.
- The app refuses a subset that opens a part that the subset leaves out.
  The result must not give control of a requested entity or domain that
  the subset does not control, unless the agent controlled it before. The
  result must not give read access to a requested entity or domain that the
  subset leaves out, unless the agent could read it before. The result must
  not permit a requested service that the subset leaves out on a part
  that the approval adds: a new control target of the domain of the
  service with `services.any` or a wildcard, a new read target of the
  domain with a data-only service, or a permission that is new for the
  targets of the domain.
- `dry_run: true` saves nothing. It returns `{"grant": <grant or null>,
  "grant_problem": <problem or null>}` for the subset. `grant_problem` has
  the code `definition_invalid`. Each other error is an error response, as
  for an approval.
- `base_version` is the `base_version` of the grant that the operator saw.
- `note` is at most 2000 characters. The agent gets it.

Returns the request (200). Errors: 400 `bad_request` (a wrong body, no
`base_version`, a subset that is not a part of the request, or a subset
that opens a part that it leaves out); 404 `not_found`; 409
`conflict` (the request is not open); 409 `version_conflict` (the
definition changed after `base_version`); 422 `definition_invalid` (the
definition has no place for a part); 503 `ha_unavailable` (the app has no
current list of the HA entities). After an error, the request stays open.

`POST api/agents/{id}/machine/requests/{request_id}/deny`

The body is empty or `{"note": "Not now."}`. The definition does not
change. Returns the request (200). Errors: 400 `bad_request`; 404
`not_found`; 409 `conflict`.

`POST api/agents/{id}/machine/requests/{request_id}/undo`

The body is `{"decided_at": "<decision.at>"}`. `decided_at` is the
`decision.at` that the operator saw. It is required. Each decision
(approve, deny, and each new decision after an undo) writes a new
`decision.at`, also a denial. When the decision of the request has another
`at` now, the undo fails with 409 `conflict`. So a card in an old tab
cannot undo a later decision. Undo the decision on an `approved`,
`partially_approved` or `denied` request (TASK-210.42). Only this route
undoes a decision. The channel of the agent has no such route.

- An undo of a grant saves a new definition version that takes back each
  part that is still from the grant. A part is still from the grant when it
  is in each version since the grant, and no later grant of another request
  names it. A later grant is a grant that still holds and has a higher
  definition version, or no version. The app keeps each other part and
  gives the reason in `kept`. The note of the version names the request.
  The version has no `request_id`, so the agent gets a `definition_changed`
  wake.
- Each entity that a later grant names keeps its current read and control
  access. The app keeps the part (an entity, a domain or `any`) that
  the entity needs, and gives the reason in `kept`.
- A grant from before TASK-248 could raise the level from read to
  control. Such a grant moved the read scope into `tools.ha.control`. The
  undo moves each such target back to `tools.ha.read`, with the same rules
  as each other part.
- The result never gives the agent an access that it does not have now,
  and it keeps the access of each entity and service that the grant did not
  change. The app compares each pair of a service and an entity, by the
  control path and by the read path of the service check. An agent with
  no control target has the read path with no services limit: the
  data-only services of `READ_ALLOWLIST` and each exact name of `allow`.
  When the earlier `any` value would break this rule, the app keeps
  `any`. When the undo would take the last control target away and that
  breaks the rule, the app keeps the control parts, if it can still take
  back another part. When the services without the parts of the grant
  would break it, the app keeps these services. When the result still
  breaks the rule, or the undo would take nothing back, the undo fails
  with 409 `conflict` and the reason.
- Before `expires_at`, the request is `open` again: `decision` is null,
  and the card is pinned again. The operator can decide it again.
- After `expires_at`, an undo of a grant still takes the scope back. The
  state is then `revoked`, and `decision` stays. An undo of a denial after
  `expires_at` fails with 409 `conflict`.
- When another open request of the agent asks for the same access, the
  request cannot open again: an undo of a grant gives `revoked`, and an
  undo of a denial fails with 409 `conflict`.

Returns the request (200). Errors: 400 `bad_request` (no `decided_at`, a
value that is not a text, or another field); 404 `not_found`; 409
`conflict` (no decision to undo, another decision, the request cannot open
again, or the undo would break a rule); 422 `definition_invalid` (the definition without the grant is not
valid); 503 `ha_unavailable` (the app has no current HA registry for an
undo of a grant). After an error, nothing
changes.

An unpin of the pin of a request removes only the pin.

##### Turns and traces

TASK-210.18 (`design-machine.md` sections 5.11 and 18). Terms:

- A **trace** is a tree of steps with one trace ID. A **span** is one step
  of a trace. The agent sends the spans to its channel.
- A **turn** is the work under one trace ID of one agent.
- An **app record** is a row that the app wrote itself: a model call, an HA
  call, a message or a harness request.

The spans are text of the agent, and nobody checked them. Show them as
text only, with the label "reported by the agent". The app records are
the source of the cost, the budget and the audit.

`GET api/agents/{id}/machine/turns?type=&q=&since=&until=&before=&limit=`

Returns one page of the turns, newest first.

- `type`: `message` (operator messages, answers and peer messages),
  `trigger` (triggers and invocations with another cause than a
  schedule), `schedule`, or `error` (the item failed or expired, or a
  model call, an HA call or a span has an error). Without it: each turn.
- `q`: at most 200 characters and no control character (else 400
  `invalid_query`). The case of ASCII letters does not matter. It finds the trace ID, or a part of one of
  these texts: the cause, the item text and the trigger data, the agent
  messages, the HA calls (tool, request, reason and error), the model calls
  (model and error), and the spans (the name, and the status message of a span
  with an error). It does not read the attributes of the spans.
- `since` and `until`: ISO times with a time zone. `since` is inclusive.
- `before`: the `next_cursor` of the page before. `limit`: 1 to 200
  (default 50).

```json
{"agent_id": "<agent ID>",
 "turns": [
   {"trace_id": "<32 hex>", "item_id": "inbox-1234",
    "cause": "operator", "cause_text": "Operator message",
    "started_at": "...", "ended_at": "...",
    "cost_usd": 0.0123, "model_calls": 3,
    "kind": "message", "state": "acked", "text": "Check the hall.",
    "removed": false, "ha_calls": 2, "errors": 0,
    "spans": 14, "reported_errors": 1, "dropped": 0}],
 "next_cursor": null, "older": 0, "searched_to": null,
 "dropped_spans": [
   {"hour": "2026-12-10T07:00:00Z", "reason": "hourly_limit", "count": 12}],
 "outside": [
   {"hour": "2026-12-10T07:00:00Z", "model_calls": 1, "cost_usd": 0.001,
    "ha_calls": 4}]}
```

- A turn with spans only has the times at which the app got its spans as
  `started_at` and `ended_at`.
- `kind`, `state` and `text` come from the inbox item. They are null for
  a turn that the agent started. `text` has at most 200 characters.
- `removed` is true when the operator removed the item of the turn.
- `older` is the number of turns after this page in the time window. It is
  null for a page with `type` or `q` that has a next page.
- `searched_to` is null, or the time of the last turn that the app read. One
  request searches for at most 2 seconds. The page can then have fewer turns
  than `limit`, or none. `next_cursor` goes on with the search.
- `errors` counts the app records with an error or a denial, and a failed
  item. An item that the operator cancelled or removed is no error. `reported_errors` counts the spans with the status `error`.
- `spans` counts the stored spans. `dropped` counts the spans of this trace
  that a limit dropped, when the trace has a stored span or an app record.
- `dropped_spans` gives each dropped span of the agent by hour (UTC) and
  reason: `request_limit`, `hourly_limit`, `daily_limit`, `hourly_bytes`
  (the size of one hour), `time` (older than the retention, or more than 1
  hour in the future) or `invalid`. The reason `open_requests` counts
  requests, not spans: the agent had too many open trace requests, or the
  requests of all agents held too much memory. At most 200 rows.
- `outside` gives the model calls and the HA calls without a trace for each
  hour (UTC) of the last 24 hours, inside `since` and `until`. Only the first
  page (no `before`) has it. On a next page it is null. `dropped_spans` is the
  same on each page.

A turn leaves the list at the end of the trace retention (see the setting
`trace_limits`). Its app records stay.

`GET api/agents/{id}/machine/turns/{trace_id}`

Returns one turn: an object of `turns` above. It also answers for a turn
that left the list while its app records exist. 404 `trace_not_found`.

`GET api/agents/{id}/machine/outside/{hour}/model_calls?after=&limit=`

Returns one page of the model calls without a trace in one UTC hour, oldest
first (TASK-252). `hour` is an `outside` hour of the turn list:
`YYYY-MM-DDTHH:00:00Z`. `after` is the `next_after` of the page before
(default 0). `limit`: 1 to 200 (default 50). 400 `invalid_query` for another
value.

```json
{"agent_id": "<agent ID>", "hour": "2026-12-10T07:00:00Z",
 "model_calls": 120, "cost_usd": 0.42,
 "records": [
   {"type": "model_call", "id": 12, "span_id": null, "at": "...",
    "ended_at": "...", "provider": "openai", "model": "gpt-5-mini",
    "status": "ok", "error": null, "input_tokens": 20,
    "cache_read_tokens": 4, "cache_write_tokens": 0, "output_tokens": 5,
    "cost_usd": 0.0001}],
 "next_after": 12}
```

- `model_calls` and `cost_usd` count the whole hour.
- A record has the form of a record of the trace route below. The app has
  no prompt and no reply of such a call: it has no span.
- `next_after` is null on the last page.

`GET api/agents/{id}/machine/outside/{hour}/ha_calls?offset=&limit=`

Returns one page of the HA calls without a trace in one UTC hour, in groups
of tool and target, the largest group first (TASK-252). `offset` is the
`next_offset` of the page before (default 0). `limit`: 1 to 200 (default 50).

```json
{"agent_id": "<agent ID>", "hour": "2026-12-10T07:00:00Z",
 "ha_calls": 40000,
 "groups": [
   {"tool": "ha.get_state", "target": "sensor.tank", "count": 39990,
    "errors": 0, "first_at": "...", "last_at": "..."}],
 "next_offset": 50}
```

- `ha_calls` counts the whole hour.
- `target` comes from the request: the entity or entities, the statistic IDs,
  the path, or for `ha.call_service` the service and its target. It has at
  most 200 characters.
- `errors` counts the calls with an error and the denied calls.
- `next_offset` is null on the last page.

`GET api/inspect/traces/{trace_id}?agent_id=<agent ID>`

Returns the spans of a trace as a tree. `agent_id` is required: two agents
can use the same trace ID, and each has its own trace.

```json
{"trace_id": "<32 hex>", "agent_id": "<agent ID>", "turn": {...},
 "spans": [
   {"span_id": "<16 hex>", "parent_span_id": null,
    "name": "hagent.inbox_item inbox-1234", "type": "inbox_item",
    "kind": "internal", "start": "...", "end": "...",
    "status": {"code": "ok", "message": ""},
    "attributes": {"hagent.inbox_item": "inbox-1234"},
    "events": [], "links": [], "resource": null, "scope": null,
    "reported": false,
    "children": [
      {"span_id": "<16 hex>", "parent_span_id": "<16 hex>",
       "name": "chat gpt-5-mini", "type": "chat", "kind": "client",
       "start": "...", "end": "...",
       "status": {"code": "unset", "message": ""},
       "attributes": {"gen_ai.operation.name": "chat",
                      "hagent.refs.input_messages": ["sha256:<hex>"]},
       "events": [{"name": "...", "at": "...", "attributes": {}}],
       "links": [],
       "resource": "source:<hex>", "scope": "source:<hex>",
       "reported": true, "children": []}]}],
 "span_count": 1,
 "spans_omitted": 0,
 "sources": {
   "source:<hex>": {"attributes": {"service.name": "bot"}},
   "source:<hex>": {"name": "...", "version": "...", "attributes": {}}},
 "messages": {"sha256:<hex>": {"role": "user", "parts": []}},
 "messages_omitted": [],
 "records": [
   {"type": "model_call", "id": 12, "span_id": "<16 hex>", "at": "...",
    "ended_at": "...", "provider": "openai", "model": "gpt-5-mini",
    "status": "ok", "error": null, "input_tokens": 20,
    "cache_read_tokens": 4, "cache_write_tokens": 0, "output_tokens": 5,
    "cost_usd": 0.0001}],
 "dropped": 0}
```

- `type` of a span is its attribute `gen_ai.operation.name`, else `span`.
  The span of the inbox item has `reported: false`: the app makes it from
  the inbox.
- `hagent.refs.input_messages`, `hagent.refs.output_messages` and
  `hagent.refs.system_instructions` hold addresses of `messages`, in order.
  Each model message is in `messages` once. Content with a model message
  above 4 MiB has no addresses: it stays a normal attribute, cut at 8 KiB.
- `resource` and `scope` of a span are addresses of `sources`, or null when
  the agent sent none. A **source** is the program (resource) or the library
  (scope) that made the span. Each source is in `sources` once.
- `messages_omitted` lists the addresses of the messages and the sources past
  32 MiB in one answer. An address in no place: the app deleted the row.
- The attribute `hagent.truncated` is `true` when the app cut the span.
- `records` holds the app records, oldest first. `type` is `model_call`,
  `ha_call` (`tool`, `request`, `request_omitted`, `decision`,
  `reason_code`, `reason`, `status`, `error`), `message` or `request`
  (`kind`, `title`, `text`, `request_id`). `id` is the ID of the row, or the message ID. `span_id`
  links the record to the span that made it. That span can be missing.
- The answer has at most 5,000 spans with 16 MiB together, the earliest
  first. `span_count` is the number of stored spans, and `spans_omitted` the
  number of them that are not in the answer. It has the messages of its
  spans only.
- The answer has at most 5,000 records of each kind. The requests of the HA
  calls have at most 8 MiB together. A request past it is null, with
  `request_omitted: true`.
- The tree is at most 100
  deep: a deeper span is a child of its ancestor at that depth.

Errors: 400 `invalid_query`; 404 `agent_not_found`, `not_found` or
`trace_not_found`.

##### Message options

`GET api/agents/{id}/machine/options`

Returns the controls that the agent declared for the composer:

```json
{"options": [
   {"key": "depth", "type": "choice", "label": "Depth", "default": "quick",
    "choices": [{"value": "quick", "label": "Quick",
                 "hint": "Short answers, low cost"},
                {"value": "deep", "label": "Deep"}]},
   {"key": "dry", "type": "toggle", "label": "Dry run", "default": false}],
 "version": 3, "updated_at": "..."}
```

An agent with no declaration has `{"options": [], "version": 0}`. The
`hint` of a choice is optional: one line of plain text, 1 to 80
characters (`docs/design-machine.md` section 5.7.7). It is machine text.

##### Attachments

`POST api/agents/{id}/machine/files` takes `multipart/form-data` with
one part `file`. It returns the file reference (201):

```json
{"id": "file-<32 hex>", "name": "plan.pdf", "size": 48213,
 "content_type": "application/pdf", "sha256": "<64 hex>",
 "origin": "operator", "created_at": "..."}
```

`GET api/agents/{id}/machine/files/{file_id}` returns the content as a
download, with `Content-Disposition: attachment`,
`X-Content-Type-Options: nosniff` and `Content-Security-Policy:
sandbox`. A file of another agent is 404 `not_found`.

Errors: 400 `bad_request`; 413 `too_large` (the file is larger than
`machine.file_mib`, or the files of the agent or of the installation
pass `machine.agent_files_gib` or `machine.install_files_gib`). The app
deletes a file that no message uses after 24 hours.

##### Notices of machine messages

An agent message with `pin: true`, `choices` or `notify` sends a notice
through the pin notices (setting `pin_notify`). The tag is
`hagent_pin_<pin ID>` for a pinned message and `hagent_msg_<message
ID>` for a message with no pin. `notify: "critical"` goes to the phones
of the users with the critical keys of the HA Companion app (iOS
`push.interruption-level: critical`; Android `ttl: 0`, `priority:
high`, `channel: alarm_stream`) only when the definition sets
`machine.notify_critical: true`. The `services` targets get a normal
notice. Critical notices count against the same runaway limit.

#### Send a message

`POST api/agents/{id}/chat/messages`

```json
{"text": "Is the <room> warm enough?"}
```

`text` is 1 to 8000 characters. The app
submits the invocation and returns at once with status 202:

```json
{"invocation_id": "<32 hex>"}
```

For a code agent, the response also has `turn`, in the form of
`code_turn` of the timeline. The app waits at most 2 seconds for it.
`state` is `running` (a turn started), `pending` (the message waits;
`reason` says why), `queued` (an earlier message of the chat still runs)
or `ended`.

The turn runs in the background. The `invocations` change events and
"Read the timeline" show its progress.

Errors: 400 `invalid_body`; 404 `agent_not_found`; 409 `agent_off`; 429
`queue_full` when the chat queue of the agent is full; 503 `not_ready`.

##### Model and effort of one message

A message to a code agent can name its model and its reasoning effort
(TASK-161). The two fields are optional:

```json
{"text": "...",
 "model": {"provider": "openrouter", "model": "<model ID>"},
 "reasoning_effort": "high"}
```

- `model`: `{"provider", "model"}` or `null`. `provider` is `openai` or
  `openrouter`. `model` is 1 to 200 characters. `null` or no field uses
  the chat model of the definition (`models.chat`).
- `reasoning_effort`: `minimal`, `low`, `medium`, `high` or `null`. With
  no `model`, the effort applies to the chat model of the definition. The
  app stores that model with the message when it accepts the message. If
  the definition changes its chat model while the message waits, the turn
  still uses the stored model.
- A choice of the chat model of the definition with no effort keeps the
  effort of the definition.

The app checks the choice before it accepts the message:

- 400 `invalid_body`: a field has a wrong form.
- 422 `model_choice_unsupported`: the agent is not a code agent.
- 422 `model_unknown`: the app does not know the model (TASK-157).
- 422 `model_not_allowed`: the installation setting `allowed_models`
  does not allow the model.
- 422 `effort_unsupported`: the profile of the model lists efforts, and
  the effort is not one of them.

A refused choice never reaches a provider. The app keeps an accepted
choice on the message. The transcript shows it as `model` on the `chat`
source.

One turn runs on one model:

- A turn that a message with a choice starts uses that model and effort
  for each request of the turn. The jobs of the turn that use the chat
  model use it too.
- A new turn takes the choice of the oldest waiting message. The
  messages with another choice wait for the next turn.
- A message joins a running turn only when it has the same choice as the
  turn. Another message waits for the next turn.
- The turn checks the choice again when it starts. A choice that is no
  longer known or allowed falls back to the chat model of the definition.
  An effort that the catalogue no longer lists for the model falls back
  to the default effort. The app logs a warning.

A different model does not use the prompt cache of the agent model. The
cache expiry compaction after a turn uses the model of that turn, because
that model holds the cache.

#### Stop the running turn

`POST api/agents/{id}/conversation/stop`

Stops the running conversation turn of a code agent (TASK-161). The app
cancels the turn. It does not queue the turn again. The chat messages that
started the turn end with the error `the operator stopped the turn`. A chat
message that joined the turn after its start goes back to the pending wake
and starts the next turn. Thus a pin reply that joined the turn is not
lost. Response (status 200):

```json
{"agent_id": "<32 hex>", "stopped": true}
```

When nothing stops, `stopped` is false and `reason` tells why:

| `reason` | Meaning |
| --- | --- |
| `idle` | No turn runs. |
| `ending` | The turn returned, and the app stores its result. The turn ends normally. |
| `compacting` | Only a cache expiry compaction runs. A Stop does not cancel it. |

```json
{"agent_id": "<32 hex>", "stopped": false, "reason": "ending"}
```

Errors: 404 `agent_not_found`; 409 `not_code_agent`.

#### Run a review now

`POST api/agents/{id}/chat/review`

Submits one invocation with the source `system` (design section 14). The
review goes through the handlers, as every invocation does (task-59). If no
handler answers it, the fallback gets it with the effective wake-up note.
Returns status 202 with `{"invocation_id": "<32 hex>"}`. The caller data
holds `{"review": {"reason": "manual"}}`. The review waits as a follow-up
(design section 13.1): it never cancels running work, a busy agent never
refuses it, and the mode `restart` never cancels it. While a manual review
of the agent is queued or running, a new request returns the ID of that
review and queues no other one. "Read an invocation trace" shows its status and trace.

#### Compact now

`POST api/agents/{id}/chat/compact`

Starts a new history epoch of the agent at once (design section 13.1). The
summary model of the definition compacts the current epoch. For a code
agent, the model of the job `chat_compaction` compacts it (`models.jobs`,
else the setting `job_models`, else `models.chat`). The new epoch
starts with the current base prompt, the summary and the latest messages
of each recent conversation in full. The call waits for the summary
model. The provider call counts toward the spend of the agent. A person
starts the compaction, so it is an operator turn (TASK-142, see "Code
agents"): a spent daily budget of the agent does not refuse it, but a spent
budget of its harness does.

Response (status 200):

```json
{
  "epoch": 4,
  "previous_epoch": 3,
  "reasons": ["manual"],
  "summary": "<the summary that replaced the old entries>",
  "model": "openai/<model>",
  "summary_error": null,
  "review_queued": false
}
```

A manual epoch starts outside an agent turn. The first turn of the new
epoch therefore records the epoch change and the summary in its trace (a
compaction with kind `epoch`). "Read an epoch" names that turn.

Errors: 404 `agent_not_found`; 409 `agent_off`; 409 `budget_exceeded`
when the harness budget blocks the summary call; 502 `compaction_failed` when the
summary model fails (the history does not change); 503 `not_ready`.

#### Read an epoch

`GET api/agents/{id}/chat/epochs/{epoch}`

```json
{
  "epoch": 4,
  "created_at": "2026-11-21T10:00:00+00:00",
  "reasons": ["manual"],
  "summary": "<summary>",
  "model": "openai/<model>",
  "summary_error": null,
  "trace_turn_id": "<32 hex or null>",
  "trace_invocation_id": "<32 hex or null>"
}
```

`trace_invocation_id` is the invocation whose trace shows the start of a
manual epoch. It is null until the first turn of the epoch starts.
Errors: 404 `agent_not_found`, 404 `epoch_not_found`.

### New machine agent

The New machine agent page (TASK-210.30, design-machine section 19). A
machine agent can start from a template repository: a git repository with
a setup script and the agent code. The app reads the repository on the
host. It runs no code of the repository on the host. The setup script runs
only inside the machine. Each route gives 503 `harness_unavailable` while
the machine harness does not run.

`GET api/machine/new`

```json
{
  "limits": {
    "daily_usd": 0.5, "memory_mib": 1024, "cpus": 1.0, "disk_gib": 10,
    "max": {"daily_usd": 5.0, "memory_mib": 1024, "cpus": 1.0, "disk_gib": 10}
  },
  "skills": [{"name": "<skill>", "description": "<text>", "source": "<source>"}],
  "base": {"name": "debian-13", "label": "Debian 13"}
}
```

`limits` holds the default limits of a new machine agent and their
ceilings: the daily budget of a machine agent and of the machine type,
and the memory, CPU and disk settings of the machine. `skills` holds the
installed skills that the setting `library_skills_default` of the machine
type names, in its order. A name with no installed skill is not in the
list.

`POST api/machine/template/check`

```json
{"url": "https://<host>/<owner>/<repo>.git", "ref": "main", "deploy_key": null}
```

Reads the template and gives its preview. `url` is `https://`, `ssh://`
or `user@host:path`; a local path or a `file://` URL gives 422
`invalid_url`. The host must resolve to public addresses, and not to an
address in a network of the host (422 `address_refused`). `ref` is a
branch or a tag; null takes the default branch. `deploy_key` is an SSH
private key (OpenSSH or PEM form) for a private repository, only with an
SSH URL. The app keeps no copy of the key after the check.

```json
{
  "url": "<url>", "ref": "main", "ref_kind": "branch",
  "commit": "<40 hex>", "default_ref": "main",
  "refs": [{"name": "main", "kind": "branch", "commit": "<40 hex>"}],
  "manifest": true,
  "base": {"name": "debian-13", "label": "Debian 13"},
  "setup": "setup.sh", "agent": "agent/main.py",
  "ports": [{"name": "chat", "mode": "ui", "port": 8080}],
  "files": 4, "bytes": 1234, "skipped": [],
  "host_key": {"host": "<host>", "type": "ssh-ed25519",
               "fingerprint": "SHA256:<base64>", "first_use": true}
}
```

`host_key` is null for an `https` URL. For an SSH URL it gives the host
key of the host. `first_use` is true when the app saw the key first in
this check: the page shows the fingerprint. The app keeps the key in its
known hosts file; a later check with another key gives 502
`host_key_changed`.

`manifest` is true when the root holds `hagent-machine.toml`. With no
manifest, `setup` is `setup.sh` if the root holds it, else null. `skipped`
lists the entries that the machine does not get (submodules). `refs` holds
at most 200 branches and tags. Errors: 422 `invalid_url`, `invalid_key`,
`address_refused`, `not_found`, `manifest_invalid`, `base_unknown` or
`too_large` (also when git needs more than its memory limit); 502
`git_failed`, `resolve_failed` or `host_key_changed`; 503 `git_missing`;
504 `timeout` (one time limit for the whole check).

`POST api/machine/agents`

```json
{
  "definition": {"kind": "machine", "name": "<name>", "...": "..."},
  "template": {"url": "<url>", "ref": "main", "ref_kind": "branch", "commit": "<40 hex>"},
  "deploy_key": null
}
```

Creates a machine agent. `definition` is a definition of the kind
`machine`. With no `skills` key, the agent gets the skills of `GET
api/machine/new`. The daily budget must stay at or below the budget of the
machine type, and `machine.limits` at or below the machine settings, else
422 `definition_invalid` with the error type `limit_above_setting`. Each
other save of the definition checks the same limits.
`template` is null for the default machine. With a template, the app
fetches the commit that the check showed, not a newer head of the branch.
If the repository no longer holds that commit, the route gives 409
`template_moved` and creates no agent. The app writes the tree of the
commit into the machine before its first start. The machine extracts it
to `/srv/agent` and runs the setup script once, as root. A
`deploy_key` needs an SSH URL. The app stores it in its own table. No
route gives it back, and the export leaves it out. The app deletes it when
the machine has its files, and with the agent. The answer is 201 with the agent, as `POST api/agents`.
The template errors are the errors of the check.

`GET api/agents/{id}/machine/template`

```json
{"template": {
  "url": "<url>", "ref": "main", "ref_kind": "branch", "commit": "<40 hex>",
  "base": "debian-13", "setup": "setup.sh", "agent": "agent/main.py",
  "ports": [{"name": "chat", "mode": "ui", "port": 8080}],
  "files": 4, "bytes": 1234, "state": "applied", "error": null,
  "created_at": "<time>", "applied_at": "<time>", "deploy_key": false
}}
```

`template` is null for an agent with no template. `state` is `staged`
until the app wrote the files into the machine, then `applied`. `error`
holds the last error of the write. `deploy_key` tells if the agent has a
key; the key itself never shows. 404 `agent_not_found` for an agent of
another harness.

### Views of a machine agent

> ADR 2026-12-10 removes the `mcp` port mode. These routes go with the
> task of decision D5 (`design-machine.md` sections 9 and 17).

MCP Apps views of a machine agent (TASK-210.5, design-machine section
9). A view is HTML from the `mcp` port of the agent. The UI shows it in
a double frame on the sandbox origin of the agent: a listener port of its
own (the machine settings `origin_port_first` to `origin_port_last`,
default 18000 to 18999). The outer frame is the sandbox proxy page. The
inner frame holds the view with `sandbox="allow-scripts"` and a
Content-Security-Policy that allows no network request.

`GET api/agents/{id}/machine/view`

```json
{"agent_id": "<agent ID>", "origin": "http://<host>:18000",
 "proxy_url": "http://<host>:18000/view-proxy?t=<token>"}
```

The token is valid for one hour, for this agent and the UI origin of the
request. 404 `not_found` for an agent of another harness. 503
`harness_unavailable` while the machine harness does not run. 503
`origin_unavailable` when each port of the range is in use.

`POST api/agents/{id}/machine/mcp`

```json
{"method": "tools/call", "params": {"name": "refresh", "arguments": {}}}
```

Sends one MCP request of a view to the `mcp` port of the agent, and
returns `{"result": <the JSON-RPC result>}`. `method` is `tools/call` or
`resources/read`; other methods give 400 `bad_request`. The audit log
records each request (tool `view.<method>`, level `view`, origin
`machine`). 503 `machine_busy`: the agent has no `mcp` port, or 8 requests
to it are open. 502 `agent_error`: the port gave an error, or its answer is
past a limit (8 MiB, 100,000 JSON values, 100 levels, 10,000 SSE events).

### Versions of a machine agent

A version is a snapshot of the root file system of the machine of a
machine agent (TASK-210.7, design-machine section 11). The agent saves
versions through its channel (`POST /versions`). The app saves one each
day while the machine runs, one before each definition change that changes
more than the budget, and one before each revert (the broken version). Only the operator reverts or
removes a version. Each route gives 404 `not_found` for an agent of
another harness, and 503 `harness_unavailable` while the machine harness
does not run. A refused Incus request gives 502 `incus_error`.

`GET api/agents/{id}/machine/versions`

```json
{"versions": [{"id": "agent-20261209t120000z-a1b2c3",
  "time": "2026-12-09T12:00:00+00:00", "label": "before the new pipeline",
  "reason": "agent", "bytes": 16384, "broken": false, "mounted": false}],
 "disk_used_bytes": 16384, "disk_cap_bytes": 10737418240,
 "disk_kept_bytes": 16384, "cap_full": false, "broken_mounted": null}
```

Newest first. `reason` is `agent`, `schedule`, `definition_change` or
`before_revert`. `bytes` is the exclusive size: the data that only this
version holds. `broken` is true for the broken version of a revert.
`mounted` and `broken_mounted` name the version at `/mnt/broken`.
`disk_used_bytes` can stay above `disk_cap_bytes`: the cap never removes
a definition-change version, a broken version, the version at
`/mnt/broken`, or the newest scheduled and agent versions. A save then
fails with `too_large` and removes no version, until the operator
deletes versions. `disk_kept_bytes` is the use that the cap cannot
remove, and `cap_full` is true when it fills the cap: no agent or
scheduled version fits then (TASK-237). Retention keeps at most `versions_definition` (default 50)
definition-change versions, and removes the oldest first.

`POST api/agents/{id}/machine/versions/{version}/revert`

```json
{"mount_broken": true}
```

The body is optional (default `false`). The app saves the current state
as the broken version, stops the machine, restores the version (newer
versions stay), mounts the broken version read-only at `/mnt/broken`
when `mount_broken` is true, and puts a `wake` item with the cause
`revert` and the `reverted` event into the inbox of the agent
(TASK-210.16, `design-machine.md` section 11.1). Then it starts the
machine, when the agent is on and the operator did not stop the machine.
Else `started` is false, and the agent finds the item at its next start.
The answer:

```json
{"version": "agent-20261209t120000z-a1b2c3",
 "broken_version": "broken-20261209t130000z-d4e5f6",
 "broken_mounted": true, "started": true}
```

`broken_mounted` is false when Incus refused the `/mnt/broken` device.
That failure does not stop the revert: the machine starts, and the wake
run goes out. When the app cannot set its limits and devices again after
the restore, it restores the broken version, starts the machine again and
gives 502 `incus_error`.

404 `not_found`: no version with this ID.

`DELETE api/agents/{id}/machine/versions/{version}`

Removes a version. When the version is at `/mnt/broken`, the app takes
`/mnt/broken` away first. 204, or 404 `not_found`.

`DELETE api/agents/{id}/machine/broken`

Takes `/mnt/broken` away. 204, or 404 `not_found` when no version is
there.

`GET api/agents/{id}/machine/versions/{version}/export`

A gzip tar (`application/gzip`) of the root file system of the version,
without the paths of the backup exclusions of the agent (`PUT /backup`
of the channel). A symbolic link goes in as a link. The app reads the
snapshot directory of the pool, so the app container needs a read-only
mount of it (`deploy/machine/README.md`). 503 `export_unavailable`
without that mount.

### Repositories of a machine

The git repositories that a machine registers through its channel
(`PUT /self/repos/{name}`, TASK-241.7, design-machine section 21). The app
keeps a mirror of `main` of each one and pushes it to the remote that the
operator sets in `machine.repos.<name>.remote` of the definition (change it
with [Edit an agent](#edit-an-agent)). The push uses the GitHub App
connection and the rules of the push of a code agent (design-code-first
section 21). Each route gives 404 `not_found` for an agent of another
harness, and 503 `harness_unavailable` while the machine harness does not
run.

`GET api/agents/{id}/machine/repos`

```json
{"repos": [{"name": "climate-agent", "path": "/srv/climate-agent",
  "registered_at": "2026-12-13T18:00:00+00:00",
  "mirror": {"commit": "3f1c...", "mirrored_at": "2026-12-13T18:01:00+00:00",
   "machine_commit": "3f1c...", "seen_at": "2026-12-13T18:05:00+00:00",
   "diverged": false, "error": null, "retry_at": null},
  "remote": {"url": "https://github.com/owner/climate-agent", "push": true,
   "allow_public": false},
  "push": {"pushed": "3f1c...", "pushed_at": "2026-12-13T18:01:05+00:00",
   "error": null, "retry_at": null, "visibility": "private",
   "checked_at": "2026-12-13T18:01:03+00:00"}}]}
```

- `mirror.commit`: `main` of the mirror, the commit that the push sends.
  `machine_commit`: `main` in the machine at the last read (`seen_at`).
- `mirror.diverged`: `main` in the machine is no descendant of the mirror
  (a rewrite of the history). The mirror keeps its `main` and the push
  sends no new commit. The app never forces. The state ends when `main` in
  the machine is a descendant of the mirror again.
- `mirror.error`: the error of the last sync, as `<code>: <text>`, and
  `retry_at`: the earliest next sync. The codes: `no_repository`,
  `git_file` (the `.git` entry is a file), `unsupported_repository`
  (shallow, reftable or SHA-256), `unsupported_head` (HEAD does not name
  `refs/heads/main`), `bad_repository`, `too_large`, `changed`,
  `git_failed` (also a corrupt object), `timeout`, `read_failed`,
  `no_access` and `busy` (too many reads of the machine run now). This
  view keeps the full text. The channel view of the machine gets only the
  code and a fixed text.
- `remote`: `null` with no remote; then no push runs.
- `push`: the state of the push to the current remote, as in the storage
  view of a code agent (`pushed`, `error`, `retry_at`, `visibility`).

The machine has the channel routes `GET /self/repos`,
`GET`, `PUT` and `DELETE /self/repos/{name}` and
`POST /self/repos/{name}/sync` (design-machine section 21.2). No channel
route sets or shows a remote.

`POST api/agents/{id}/machine/repos/{name}/sync`

A sync now, also before `retry_at`. 202 `{"queued": true}`, or 404
`not_found` with no such repository.

### Files of a machine

The files on the disk of the machine of a machine agent (TASK-210.14,
design-machine section 18.10). The routes only read. Only the operator has
them: the channel of the agent has no such route, and a page on the origin of
a machine gets 403. The app writes no name and no content to a log, to the
database or to the agent.

A **path token** is an absolute path as text. A name of Linux can have bytes
that are no UTF-8. In a token, each such byte is `%XX`, and `%` is `%25`. So
the JSON has two forms: `name` for the screen and `path` for the next request.
Send a token back as it is, with the usual codes of a query. `name` can have
control characters. The UI must show them as codes.

An entry of a directory has no path. Its path is `path` of the directory, `/`
and the `token` of the entry. An entry has a `token` only when it differs from
`name`. Else use `name`.

The HTTP server takes 8,190 bytes in the first line of a request. Above this
limit, it gives 400 with a plain text, not the JSON error of the API. The
query uses 3 bytes for each byte of a character that is not ASCII. So a path
of 800 such characters of 3 bytes is near the limit. The UI does not send a
longer request. It tells the operator that the path is too long.

`GET api/agents/{id}/machine/fs?path=<token>` returns a directory or a file.
With no `path` it returns `/srv/agent`, or `/` when that directory does not
exist. The app follows a symbolic link inside the machine. The answer then
has the path of the real place.

```json
{"type": "directory", "name": "agent", "path": "/srv/agent",
 "parents": [{"name": "/", "path": "/"}, {"name": "srv", "path": "/srv"}],
 "entries": [
   {"name": "skills", "type": "directory", "size": null},
   {"name": "50%", "token": "50%25", "type": "file", "size": 4},
   {"name": "main.py", "type": "file", "size": 1200}],
 "more": false}
```

- `type` of an entry is `directory`, `file`, `link` or `special` (a device, a
  named pipe or a socket). Directories come first, then the order of the
  bytes of the names.
- `more` is true when the directory has more than 2,000 entries, or names of
  more than 256 KiB together. The answer has the first entries that the
  machine gave.

```json
{"type": "file", "name": "main.py", "path": "/srv/agent/main.py",
 "parents": [{"name": "/", "path": "/"}, {"name": "srv", "path": "/srv"},
             {"name": "agent", "path": "/srv/agent"}],
 "size": 1200, "modified_at": "2026-12-11T09:00:00+00:00",
 "download": true, "kind": "text", "label": "Text file",
 "text": "from hagent import channel", "lines": 1, "shown_lines": 1,
 "cut_lines": 0}
```

- `kind` is `text`, `binary`, `large` (a text above 512 KiB) or `special`.
  Only `text` has `text`, `lines`, `shown_lines` and `cut_lines`. `label`
  names the type, for example `SQLite database`.
- `text` has at most 5,000 lines. A line has at most 2,000 characters, then
  `…`. `cut_lines` is the number of the shown lines that the app cut.
- `download` is false for a special file, above 256 MiB, and for a file that
  has content and gives the size 0 (a file of the kernel).

`GET api/agents/{id}/machine/fs/download?path=<token>` returns the bytes of a
file as `application/octet-stream` with `Content-Disposition: attachment`, a
safe name and `Content-Security-Policy: sandbox`. When the file becomes
shorter during the download, the app breaks the connection. It does the same
when the browser takes no byte for 30 seconds. So a part of a file never looks
complete.

Both routes send `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`
and `Cross-Origin-Resource-Policy: same-origin`. Their errors:

| Status | `code` | Meaning |
|---|---|---|
| 400 | `bad_request` | The path is not absolute, has a part `..` or is too long. |
| 403 | `no_access` | The machine refused the read. |
| 403 | `kernel_files` | The path leads to `/proc` or `/sys`. The app does not know a kernel file system at another place. |
| 404 | `not_found` | Nothing is at this path, or the path has more than 40 links. |
| 404 | `agent_not_found` | No machine agent has this ID. |
| 409 | `machine_not_running` | `details.state` is `missing`, `stopped`, `starting`, `stopping`, `restarting` or `error`. The app never starts the machine for a read. |
| 409 | `not_a_file` | A download of a directory or a special file. |
| 409 | `no_size` | A download of a file that has content and gives the size 0. |
| 413 | `too_large` | A download above 256 MiB. |
| 429 | `busy` | 3 views of this agent or 8 of all agents run now. Downloads have the same numbers of their own. |
| 502 | `read_failed`, `incus_error` | The machine or Incus gave no usable answer. |
| 503 | `harness_unavailable` | The machine harness does not run. |
| 504 | `timeout` | A view took more than 10 seconds, or one read of a download did. |

### State of a machine

The state, the state records, the log and the web requests of the machine of a
machine agent (TASK-210.9, TASK-210.24, TASK-210.25, TASK-210.39, design-machine
sections 10 and 18.11). Only the
operator has these routes: the channel of the agent has none, and a page on the
origin of a machine gets 403. A command of a process and a log line are text of
the machine. They can hold a key. So the app writes none of them to a log or to
the database, and each answer has `Cache-Control: no-store`.

`GET api/agents/{id}/machine/state` returns the values now. The panel asks each
2 seconds. All panels of one agent share one read of Incus, and an answer is
good for 1.5 seconds.

```json
{"state": "running", "started_at": "2026-12-11T08:48:00.000000+00:00",
 "image": {"name": "Debian trixie", "fingerprint": "8f4d45a0c1d2"},
 "cpu": {"used": 0.12, "limit": 1.0},
 "memory": {"used": 327155712, "limit": 1073741824},
 "disk": {"used": 2254857830, "limit": 8589934592},
 "processes": {"items": [{"pid": 212, "command": "python -m hagent_agent",
                          "cpu": 0.08, "memory": 148897792}],
               "count": 1, "more": false},
 "enabled": true, "fault": false, "held": false, "failed": null,
 "ports": [{"name": "graph", "mode": "ui", "port": 8080, "title": "Heating graph",
            "path": "/", "state": "active", "methods": null,
            "url": "http://hagent.local:18000/graph/", "listening": true}],
 "sub_agents": [{"id": "…", "name": "Log reader", "enabled": true,
                 "cost_today_usd": 0.0012}]}
```

- `state` is `running`, `stopped`, `starting`, `stopping`, `restarting`,
  `missing` (the agent has no machine yet) or `error`. While Incus has no values
  of a machine that stops, the state is `stopping`.
- `cpu` is in CPUs: 0.5 is half of one CPU. It is a rate from two reads, so the
  first read gives `used: null`. `memory` and `disk` are in bytes. The use of the
  disk counts the base system too. `limit` is
  `null` when the machine has no limit. `cpu`, `memory`, `disk` and `image` are
  `null` when the agent has no machine.
- `processes` has the 50 processes with the most use, from at most 400. `count`
  is the number that the app read, and `more` is true when the machine has
  more. It is `null` when the app could not read them. The name of a kernel
  process is in brackets.
- `listening` of a port tells that a program listens there on 127.0.0.1. It is
  `null` when the app does not know.
- A port (TASK-210.6) has the fields of the channel path `/ports`
  (design-machine section 5.6): `name`, `mode`, `port`, `title` and `path` are
  text of the machine. `state` is `active`, `waiting_opt_in` or `refused`: a
  `webhook` port is `active` only after the opt-in of the operator. `methods`
  holds the methods of a `webhook` port, else `null`. `url` is the address of a
  `ui` or `api` port on the sandbox origin of the agent, from the host of the
  request, else `null`.
- `held` is true when the operator stopped the machine. It stays true when the
  stop failed or when a program on the host starts the machine, so `state` can be
  `running`.
- `failed` is the last step that failed: `stop`, `start`, `restart` or `null`. A
  start of the app counts too. It is `null` again when the machine reaches the
  state of that step.
- `fault` is true when the machine is off after a crash or after a start that
  failed. The status sensor then shows `error`.

`POST api/agents/{id}/machine/state` with `{"action": "stop"}`, `"start"` or
`"restart"` starts the step and returns 202 with the action. The step goes on
after the answer. `state` shows it, and a `machine_chat` event with the action
`state` tells each change.

- A stop holds the machine: the app does not start it again, also after a
  restart of the app. The inbox items wait. A start or a restart ends the hold.
- 409 `busy`: a version, a revert, an update or another step of this machine
  runs, and it did not end in 5 seconds. A second request gets it at once while
  the first one runs or waits. 409 `agent_off`: the agent is off.

`GET api/agents/{id}/machine/states?limit=<1 to 200>&before=<id>` returns the
state records, the newest first:

```json
{"items": [{"id": 9, "kind": "crash", "cause": "machine",
            "reason": "The machine stopped by itself: …",
            "at": "2026-12-11T08:00:00.000000+00:00", "after": null,
            "count": null}]}
```

- `kind` is `start`, `stop`, `crash` or `oom` (the kernel stopped a process
  because the machine used all of its memory; `count` is the number).
- `cause` is `operator`, `app`, `host` (a program on the host), `machine` or
  `unknown`. `reason` is a sentence of the app.
- `after`: the app did not see the time of the change. It was after `after` and
  not later than `at`.

`GET api/agents/{id}/machine/logs?level=<info, warn or error>&source=<name>&after=<place>`
returns lines of the journal, the oldest first:

```json
{"lines": [{"cursor": "s=…;i=1f", "time": "2026-12-11T08:00:00+00:00",
            "source": "agent", "level": "warn", "text": "try 2 of 5",
            "cut": false}],
 "next": "s=…;i=1f", "more": false}
```

- `level` is the lowest level. `source` is `agent`, the name of a service of the
  machine, or `system`.
- With no `after`, the answer has the newest lines. With `after`, it has the
  lines after that place. Send `next` for the next read.
- `more` is true when there are more lines: before these, or after them when the
  request had `after`.
- One answer has at most 500 lines and 1 MiB. A line has at most 4,000
  characters, and `cut` tells that it was longer.

`GET api/agents/{id}/machine/terminal?cols=<2 to 1000>&rows=<2 to 500>` opens a
WebSocket with a login shell as root in the running machine (TASK-258,
design-machine section 18.17). The default size is 80 columns and 24 rows.

- The request must have an `Origin` header with the host of the request.
  Without it, the answer is 403 `origin_required`. Another origin gives 403
  `foreign_origin`. A bad size gives 400 `invalid_query`.
- The panel sends input in parts of at most 32 KiB. The app refuses a message
  over 64 KiB and closes the WebSocket.
- A binary message of the browser is input of the terminal. A text message of
  the browser is `{"type": "resize", "cols": 120, "rows": 40}`. The app ignores
  each other text.
- A binary message of the app is output of the terminal. A text message of the
  app is `{"type": "exit"}` when the shell ends, or
  `{"type": "error", "code": "machine_not_running", "message": "…"}`. The app
  closes the WebSocket after each of them.
- The error codes are `agent_not_found`, `harness_unavailable`,
  `machine_not_running`, `busy` (2 terminals for each agent, 8 for all),
  `timeout`, `open_failed` and `audit_failed`.
- When the WebSocket closes, the app ends the shell. The audit log records each
  terminal.

`GET api/agents/{id}/machine/egress?limit=<1 to 200>&before=<id>&refused=<true or false>`
returns the web requests of the machine (TASK-210.39, design-machine section 10),
the newest first. It works while the machine is off.

```json
{"items": [{"id": 12, "at": "2026-12-11T08:00:00.000000+00:00",
            "result": "allowed", "host": "deb.debian.org", "port": 443,
            "sent": 812, "received": 40211, "count": 1}],
 "used_bytes": 41023, "limit_bytes": 1073741824}
```

- `result` is `allowed`, `open` (the connection is open for more than a minute; a
  second record comes at its end), `closed` (the app closed it after a change of
  the list or a stop), `failed`, `not_listed`, `address` (the address is not
  permitted), `many_addresses` (the name has too many addresses), `limit` (the
  limit of the day), `busy` (too many open connections), `bad_request` or `slowed`
  (too many requests, so they wait: one record for the whole time, with no host).
- `refused=true` gives only `not_listed`, `address`, `many_addresses`, `limit`,
  `busy` and `bad_request`. `refused=false` gives only the others.
- `sent` is the number of bytes from the machine, `received` the number to it. Both
  have the framing of a chunked body.
- `count` is the number of requests in the record. In a busy minute, the app puts
  the same requests into one record. `host` and `port` are `null` for a request
  that the app could not read, and for the rest of the hosts of such a minute.
- `used_bytes` counts both directions in the budget day. `limit_bytes` is the
  limit of the day.
- No record has a path, a query or a header.

`PUT api/agents/{id}/machine/ports/{name}/opt-in` turns a `webhook` port on or
off (TASK-210.6, design-machine section 8). The body names the declaration
that the operator saw:

```json
{"open": true, "port": 8090, "methods": ["POST"], "path": "/events"}
```

The answer is the port with its new `state`. The app stores the decision with
the declaration. When the agent changes the port, the method list or the path
later, the port is `waiting_opt_in` again. The channel of the agent has no
route to this decision.

- 409 `conflict`: the declaration is not the one in the body. Read the state
  again.
- 404 `not_found`: the agent has no port with this name. 400 `bad_request`: the
  port is not a `webhook` port.

`GET api/agents/{id}/machine/calls?kind=<webhook or a2a>&limit=<1 to 200>&before=<id>`
returns the records of the webhook calls and the A2A calls of the agent, the
newest first. A2A is the Agent2Agent protocol (design-machine section 5.5).

```json
{"items": [{"id": 7, "kind": "webhook", "at": "2026-12-12T08:00:00.000000+00:00",
            "direction": "in", "port": "events", "peer": null,
            "method": "POST", "path": "/events/door", "status": 200,
            "code": null}]}
```

- `direction` is `in` for a call that the agent received, `out` for an A2A
  call that it sent. `peer` is the other agent of an A2A call.
- `path` has no query. The record has no header and no body.
- `code` is a code of the app for a call that it refused or that failed:
  `too_large`, `port_down`, `agent_off`, `machine_busy` or a `peer_*` code.
- A webhook call that the opt-in, the method, the path or the rate refuses has
  no record. So a caller on the network cannot fill the table.
- An A2A read (the card, a task) has no record. A refused A2A call has none
  either: it reached no agent.
- A machine receiver gets each forwarded A2A call with the header
  `Hagent-Sender: <agent ID>` of the sender. The app sets it after it drops each
  `Hagent-*` header of the sender (design-machine section 5.5).

The errors of the seven routes:

| Status | `code` | Meaning |
|---|---|---|
| 400 | `bad_request`, `invalid_query`, `invalid_body` | A field has a value that is not permitted. |
| 404 | `agent_not_found` | No machine agent has this ID. |
| 404 | `not_found` | Only for the opt-in: no port with this name. |
| 409 | `conflict` | Only for the opt-in: the agent changed the port. |
| 409 | `machine_not_running` | Only for the log. `details.state` has the state. |
| 409 | `place_lost` | The journal no longer has the place `after`. Read with no `after`. |
| 409 | `busy`, `agent_off` | Only for a step. |
| 429 | `busy` | 3 log reads of this agent or 8 of all agents run now. |
| 502 | `read_failed`, `incus_error` | The machine or Incus gave no usable answer. |
| 503 | `harness_unavailable` | The machine harness does not run. |
| 504 | `timeout` | The machine or Incus did not answer in time. |

### Webhooks of a machine agent

`<method> hooks/{agent}/{name}/{tail}` (and `hooks/{agent}/{name}`) on the
main HTTP port forwards a call of
an outside service to the `webhook` port `{name}` of the machine agent
`{agent}` (TASK-210.6, design-machine section 8). The route is not under
`api/`, so the Origin check does not apply to it. The Ingress guard applies:
the caller needs an address of `ingress.allowed_addresses`.

- The port must be `active`: the operator turned on this declaration. Else the
  answer is 404, also for an unknown agent or port. So a caller learns nothing
  about a port that is off.
- `/{tail}` must be the path prefix of the declaration or under it, by whole
  segments. The app checks the decoded path. A path with a `.` or `..`
  segment, an empty segment, `%2F` or `%5C` gets 404. The method must be one of
  the declaration, else 405 with `Allow`.
- The body has at most 1 MiB (413). A port takes at most 60 calls in 60 s
  (429 with `Retry-After`). A port has at most 16 open calls (429 with
  `Retry-After: 1`). These refusals have no record.
- The app does not start a stopped machine. A port that does not answer gives
  502. A call ends after 60 s: with no answer then, it gives 502 too. The 60 s
  cover the read of the body: a body that does not end in time gets 408.
- A request whose `Origin` has a port of the sandbox origin range gets 403: a
  page of a `ui` port cannot call a webhook.
- A request with `Sec-Fetch-Mode: navigate` gets 403: a browser navigation (a
  link or a new window) cannot call a webhook.
- The port gets the path and the query, the method, the body and the headers,
  without `Cookie`, the hop-by-hop headers, the `Forwarded` headers, each
  `Hagent-*` or `X-Hagent-*` header and each header whose name has a `_`. `Host` is `127.0.0.1:<port>`.
- The answer passes with its status and body. It keeps only these headers of
  the port: `Content-Type`, `Content-Encoding`, `Cache-Control`, `ETag`,
  `Last-Modified`, `Retry-After`, `Allow`, and `Location` when it is a path of
  the same origin (`/done`, not `//host/` or `https://...`). The route is on the
  origin of the UI, so no header of the port may act on that origin. Each
  answer, also an error of the app, has
  `Content-Security-Policy: sandbox`, `X-Content-Type-Options: nosniff` and
  `Cache-Control: no-store`. An error of the app is plain text.
- Each call that passes the opt-in, the method, the path and the rate is a
  record (`GET api/agents/{id}/machine/calls`).

### Subscriptions of a machine agent

TASK-210.28. The /subscriptions panel shows each trigger that wakes a machine
agent. A **wake** is a run of a time trigger that went to the router, or an HA
event that went to the agent. Only the operator has these routes. The channel
of the agent has no route that changes a trigger. Operator messages and the
wakes of the app need no trigger, so they are not in the list. Since
TASK-210.44, the answer also lists two wake sources that need no trigger: peer
messages and webhook ports.

`GET api/agents/{id}/machine/subscriptions` returns the triggers of the agent,
oldest first (`items`), and the peer and webhook rows:

```json
{"items": [
  {"id": "<item ID>", "enabled": true,
   "trigger": {"id": "<item ID>", "item_id": "<item ID>", "type": "event",
               "deliver": "code", "entity_ids": ["binary_sensor.front_door"],
               "debounce_seconds": 5},
   "last_at": "2026-12-11T07:40:00+00:00", "count_24h": 4,
   "last_event": {"event_type": "state_changed",
                  "entity_id": "binary_sensor.front_door", "origin": "external",
                  "received_at": "2026-12-11T07:40:00+00:00",
                  "outcome": "delivered", "detail": null,
                  "invocation_id": "<32 hex>"},
   "next_due_at": null}],
 "peers": [
  {"agent_id": "<agent ID>", "name": "Heating", "kind": "pipeline",
   "state": "ok", "last_at": "2026-12-11T07:40:00+00:00", "count_24h": 3}],
 "peer_delivery": "a2a",
 "webhooks": [
  {"name": "door", "title": "Door bell", "methods": ["POST"], "path": "/in",
   "state": "active", "last_at": null, "count_24h": 0}]}
```

- `trigger` is the trigger block of design-machine section 3.6 (the form of
  `subscriptions.json`).
- `last_at` is the time of the last wake, or `null`.
- `count_24h` is the number of wakes in the last 24 hours.
- `last_event` is the newest HA event of the trigger with its outcome, as
  `last_event` of `GET api/inspect/triggers`, or `null`. The panel uses it to
  say why the agent got no wake (TASK-233): HA refused the event type, the
  scope does not permit the event, or the app did not know the registries.
- `next_due_at` is the next run of a time trigger that is on, else `null`.
- `peers` has one row for each agent in `peers.accept_from` of the agent, in
  the order of the list. `name` and `kind` are `null` for an agent that no
  longer exists. `state` is `ok` when a message can arrive now. Else it is the
  code of the peer rules: `peer_not_allowed` (the sender does not list this
  agent in `peers.send_to`), `peer_not_found`, `peer_sub_agent`, `peer_off`
  (the sender or this agent is off) or `tool_off` (the core of a code or
  pipeline sender turns off the peer tool group). `last_at` and `count_24h`
  count the messages of the sender in the last 24 hours, as the hourly limit
  of the pair counts them: the peer invocations and the A2A sends of a machine
  sender to the `a2a` port. `last_at` is `null` when no message came in the
  last 24 hours, also when an older one exists.
- `peer_delivery` says how a peer message arrives: `a2a` (A2A `SendMessage`
  on the `a2a` port of the agent) or `inbox` (an inbox item of the kind
  `peer`). A machine that the operator stopped gets an inbox item, also with
  an `a2a` port. Design-machine section 5.5 gives the rules.
- `webhooks` has one row for each port of the mode `webhook`. `state` is
  `active`, `waiting_opt_in` or `refused` (design-machine section 5.6).
  `last_at` and `count_24h` count the webhook calls that the app forwarded in
  the last 24 hours (`last_at` is `null` when there was none). A refused call
  has no record, so it does not count. The opt-in switch is on
  the /status panel (`PUT api/agents/{id}/machine/ports/{name}/opt-in`).

`PUT api/agents/{id}/machine/subscriptions/{item_id}/enabled` pauses a trigger
or turns it on again. Body: `{"enabled": true | false}`. Response: `{"id",
"enabled"}`. A paused trigger is off in the scheduler. A time trigger has no
job. An event trigger has no HA subscription, so the app gets no HA event for
it. The agent gets no wake until the operator turns the trigger on again. The
switch makes no definition version. `subscriptions.json` in `/hagent` shows
the change at most 60 s later.

Errors: 404 `agent_not_found` (no machine agent with this ID), 404
`not_found` (the agent has no trigger with this ID), 400 `invalid_body`, 409
`in_the_past` (a one-off trigger whose time has passed cannot go on again),
503 `harness_unavailable`.

### Permissions of a machine agent

TASK-210.28. The /permissions panel has no route of its own. Each edit reads
the agent and saves the full definition with `PUT api/agents/{id}` and
`base_version` (see "Edit an agent"). So each saved edit is one version, and
the operator can revert it in /versions. The app checks each save as any other
save. The panel edits these fields:

| Panel part | Fields |
|---|---|
| Home Assistant | `tools.ha.read`, `tools.ha.control`, `inputs.entities`, `inputs.devices`. A row with Control is in `tools.ha.control`. A row with Read is in `tools.ha.read`, or in the inputs (TASK-248.3). |
| Services | `tools.ha.services.any` ("Any service"), `tools.ha.services.allow` (TASK-248.3). |
| Peer agents | `peers.send_to`, `peers.accept_from` |
| Network | `machine.egress` (design-machine section 10). A save reaches the egress proxy at once. |

The panel shows the real access of each entity, with the rules of the scope
check: a domain, a device, an area, a floor, a label or `all` of a scope
covers its entities, and control implies read. The panel reads the members
of devices, areas, floors and labels from `GET api/ha/catalog`. When the
definition names such a target, the HA edits stay off while the catalogue
loads, fails or is stale. A change gives or takes access only for the row
that the operator changed. The panel refuses each other change with a
reason and saves nothing. The rules:

- The Read or Control switch of a row moves its name from one scope to the
  other: Control puts it into `tools.ha.control` and takes it out of
  `tools.ha.read`. Read does the opposite. The switch works for entities,
  domains, devices, areas, floors, labels and "All entities". There is no
  level, so no other row changes.
- Read of a row that keeps Control through another target changes nothing,
  so the panel refuses it. Such a row has no switch.
- "All entities" sets `read.all` or `control.all`. The app refuses `all`
  with a list in the same scope, so the lists of that scope go. The other
  scope stays: "Read all entities, Control 4 entities" is possible.
- A removal takes the name out of `read`, `control` and the inputs. The
  panel asks first when the removal cuts the HA access of the agent: the
  row "All entities", or the last target.
- The inputs give Read only while the agent has a read or control target.
  With no target, the first new row clears `inputs.entities` and
  `inputs.devices`, so that it gives Read to the new row only. When a
  removal leaves no target, the inputs go into `read` too and keep their
  Read. When nothing is left, the panel also clears `tools.ha.services`:
  the app refuses services with no target.
- The switches never change `tools.ha.services` without a question. A
  Control row shows the list when `any` is off ("Control: lock.lock
  only").
- A change that gives the agent its first Control target asks first: the
  row switch, and the Add form with a name or with "All entities". With
  `any` on, `any` starts to count: the agent can then call each direct
  service on the new target. The dialog offers "Keep Any service" and
  "Turn Any service off". The second saves the Control target and `any`
  false in one version. With `any` off and a read target, the dialog says
  that a read data service (for example `weather.get_forecasts`) then
  needs a listed name. A harness request applies the same rule
  (`any` goes off at a first control unless the operator approves it).
- With `any` on and no Control target, the Services part says "Any
  service has no effect until a Control row exists."
- The Services part edits `any` and `allow`. "Any service" never covers
  the indirect services (for example `script.*`, `automation.*` and
  `scene.*`): each needs its exact name in `allow`. The panel refuses a
  wildcard of an indirect domain, as the app does. It asks first before it
  turns `any` off. It suggests names from the `services` list of the
  catalogue. The services need a read or control target.
- With `tools.ha.admin`, the panel changes nothing.

A peer edit applies only the added and the removed agents to the newest
list. The allowed models are a setting of the machine type
(`machine.allowed_models`). The panel shows them with no edit.

## Pipeline

The **pipeline** is the configuration that the agent owns (ADR
2026-11-22, design section 7). It is one versioned document:

- `handlers`: the ordered handlers. A **handler** is one step that can
  answer an invocation, decline it, or fail. Each rule of the agent is a
  **rule handler**: `{"type": "rule", "rule_id", "version", "state"}`.
- `settings`: `decision_model`, the decision model of the decision rules
  (`{"provider", "model"}` or `null`). The app checks the model at each
  call (TASK-157): a model that it does not know fails with
  `model_unknown`, and a model out of the setting `allowed_models` fails
  with `model_not_allowed`. An agent write (`self.set_pipeline_settings`)
  also refuses a model that the app does not know (`model_unknown`).

The latest version is the current version. A version never changes. Each
change of a rule (through the `self` tools, the `manage` tools or the rule
routes) adds a version in the same transaction, with a reason and an
author. A change that changes nothing adds no version. The **author** is
`agent` (the agent itself, through a `self` tool), `agent:<agent ID>`
(another agent through the `manage` tools), `user`, `migration` or `app`
(any other caller). Triggers are live scheduler state: the pipeline view
shows them, but they have no versions.

Errors of the pipeline routes:

| Status | Code | Cause |
|---|---|---|
| 400 | `invalid_query` or `invalid_body` | A field has the wrong type or is out of range. |
| 404 | `agent_not_found` | The agent does not exist, or the user deleted it. |
| 404 | `unknown_version` | The pipeline has no version with this number. |
| 409 | `missing_rule` | A rule version of the target version does not exist. |

### Read the pipeline

`GET api/agents/{id}/pipeline`

```json
{"agent_id": "<32 hex>", "version": 4, "reason": "rule <ID>: draft -> shadow",
 "author": "agent", "created_at": "...",
 "config": {"handlers": [{"type": "rule", "rule_id": "<32 hex>",
                          "version": 2, "state": "shadow"}],
            "settings": {"decision_model": null}},
 "handlers": [{"id": "<32 hex>", "type": "model", "name": "review",
               "version": 2, "state": "shadow",
               "model": {"provider": "openai", "model": "gpt-..."}}],
 "triggers": []}
```

`handlers` lists the live handlers in order (task-51.3). `type` is the
**handler type**: `rule` (a template or python action), `decision` (a
decision-model handler), `model` (a model-call handler) or `sub_agent` (a
sub-agent handler, design section 7.6). The action type
of the current version sets it (design section 10). `model` is the model
that the action names, or `null`. `triggers` are the items of `self.list`
with the kind `trigger` (TASK-160). The keys `schedules`, `subscriptions`
and `wake_up` are gone.

### Read the handler statistics

`GET api/agents/{id}/pipeline/stats`

Returns the statistics of the current version of each live handler, in
order, in one request (task-51.6):

```json
{"handlers": [{"handler_id": "<32 hex>", "version": 2, "created_at": "...",
  "matched": 7, "answered": 4, "declined": 2, "cache_hits": 0,
  "errors": 1, "cost_usd": 0.25, "last_used_at": "...",
  "last_error": "...", "last_error_at": "...",
  "last_decline": "...", "last_decline_at": "..."}]}
```

The counts are those of "Read a rule" for the same version. A version with
no run has zero counts. The app replaces approval action IDs and tags in
`last_error` and `last_decline` with `[redacted]`. Errors: 404
`agent_not_found`.

### List pipeline versions

`GET api/agents/{id}/pipeline/versions?limit=100`

Returns `{"versions": [{"version", "reason", "author", "created_at",
"handlers"}]}`, newest first. `handlers` is the number of handlers.
`limit` is 1 to 1000.

### Read a pipeline version

`GET api/agents/{id}/pipeline/versions/{version}`

Returns `{"version", "reason", "author", "created_at", "config"}`.

### Compare two pipeline versions

`GET api/agents/{id}/pipeline/diff?from=<version>&to=<version>`

`to` is optional: the current version. Version 0 is the empty pipeline.
Returns `{"from", "to", "diff"}`. `diff.handlers` has `added`, `removed`
and `changed` (each `{"id", "from", "to"}`), and `order` (`{"from", "to"}`
lists of handler IDs, or `null` if the order of the kept handlers is the
same). `diff.settings` is `{"from", "to"}` or `null`.

### Roll the pipeline back

`POST api/agents/{id}/pipeline/versions/{version}/rollback`

Body (optional): `{"reason": "<text, at most 500 characters>"}`. Each rule
of the target version gets back its order, current version and state. A
deleted rule comes back. A rule that the target version does not hold is
deleted: its versions and statistics stay, so a later rollback can bring
it back. The settings come back too. The rollback is a new version with the
author `user` and the reason `rollback to version <n>: <reason>`. Returns
`{"version", "rolled_back_to", "changed", "diff"}`. `changed` is false if
the current content was already the same. The app sends the change events
`pipeline` and `rules`. A rollback does not check the models: the app
checks each model at each call (TASK-157).

### Automatic rollback

The app watches each pipeline change by an agent (design section 7.5). When
failures, cost or fallback invocations rise past the limits of
`guardrails.rollback`, the app makes the last good version current again.
The rollback is a new version with the author `app` and the reason
`automatic rollback of pipeline version(s) ... to version <n>: in version
<k> <rises>`. `first_version` to `watched_version` are the versions that
the rollback reverted; `target_version` is the last good version.
The next fallback turn of the agent gets the reason in
`data._pipeline.rollbacks`.

`GET api/agents/{id}/pipeline/rollbacks?limit=100`

Returns the audit records, newest first:

```json
{"rollbacks": [{"id": 1, "agent_id": "<32 hex>", "watched_version": 7,
  "first_version": 6, "target_version": 5, "new_version": 8,
  "outcome": "rolled_back",
  "reason": "automatic rollback of pipeline versions 6 to 7 to version 5: in version 7 the failure rate rose from 0% to 60% (limit +20%)",
  "metrics": {"before": {"invocations": 40, "failure_rate": 0.0,
                         "fallback_rate": 0.1, "mean_cost_usd": 0.0002},
              "after": {"invocations": 10, "failure_rate": 0.6,
                        "fallback_rate": 0.6, "mean_cost_usd": 0.0009}},
  "created_at": "...", "notified_at": null, "notified_invocation": null}]}
```

- `outcome` is `rolled_back`, or `blocked` when the app could not restore
  the target (for example, the current core forbids it). `new_version` is
  then `null`.
- `notified_at` and `notified_invocation` name the fallback turn that got
  the notice. `null` while the notice waits.
- `limit` is 1 to 1000. Errors: 400 `invalid_query`, 404
  `agent_not_found`.

### Pipeline tools

The `self` group has eight pipeline tools. Each takes the agent ID from the
invocation.

| Tool | Arguments | Result |
|---|---|---|
| `self.get_pipeline` | none | "Read the pipeline", and `core` with the read-only `guardrails` and `skills` of the core. |
| `self.pipeline_history` | `limit` (1 to 200, default 20) | `{"versions": [...]}` as "List pipeline versions". |
| `self.diff_pipeline` | `from_version`, `to_version` (optional) | As "Compare two pipeline versions". |
| `self.rollback_pipeline` | `version`, `reason` (1 to 500 characters) | As "Roll the pipeline back", with the author `agent`. |
| `self.set_pipeline_settings` | `decision_model` (or `null`), `reason` | `{"version", "changed", "settings"}`. The tool refuses a decision model that the app does not know (`model_unknown`), before the store. The app also checks the model at each call (`model_unknown`, `model_not_allowed`). |
| `self.change_pipeline` | `changes` (1 to 20), `reason` | `{"version", "changed", "results"}`. Each change is `{"op": "add", "spec", "position"?}`, `{"op": "edit", "handler_id", "spec"}`, `{"op": "set_state", "handler_id", "state"}` (`active`, `shadow` or `off`), `{"op": "remove", "handler_id"}` or `{"op": "reorder", "handler_ids"}`. A spec passes the checks of `self.create`. All changes apply as one version with the author `agent`, or none applies. Errors before the store: `not_owner`, `tool_off`, `unknown_tool`, `skill_not_found`, `model_unknown` (the model of a model or decision handler that the app does not know; also for `self.create` and `self.update`) and the rule spec errors. The app also checks the model of a handler at each run (`model_unknown`, `model_not_allowed`). Errors of the store: `invalid_order`, `invalid_state`, `too_many_shadow_rules`. |
| `self.ask_model` | `model` (`provider`, `model`, optional `reasoning_effort`), `question` (1 to 20,000 characters), `instructions` (optional, at most 4000), `max_output_tokens` (1 to 16,000, default 1000) | `{"model", "answer", "usage"}`. The model gets no tools and no history. Errors before any model call: `model_unknown` (the app does not know the model; `self.list_models` lists the known models) and `model_not_allowed` (the setting `allowed_models` does not allow it). The call counts towards the agent budget (purpose `ask`) and towards `guardrails.max_model_calls` of the invocation: error `guardrail` (`model_call_limit: ...`). A model with no known price fails with `provider_error` (`PriceUnknownError`), unless the setting `unknown_price_reserve_usd` is set. |
| `self.decide` | `model` (optional decision model), `values` (a JSON object, at most 20,000 characters), `questions` (1 to 50, as in a decision action) | `{"model", "answers"}`. Each answer has the form of `answers` in a decision rule. Without `model`, the pipeline decision model applies. Errors before any call: `no_decision_model`, `model_unknown`, `model_not_allowed`, and `guardrail` as for `self.ask_model`. |
| `self.list_models` | `provider` (optional: `openai`, `openrouter` or `anthropic`), `text` (optional, at most 200 characters: matches the model ID or the name), `reasoning` (optional: `true` keeps the models that take a reasoning effort), `limit` (1 to 200, default 50), `usage` (`none`, `7d` or `30d`, default `7d`: the window of the measured use, TASK-222), `purpose` (optional: only the figures of this meter purpose), `sort` (optional: `price` or `tier`, as the query parameter `sort` of "List the catalogue", TASK-226) | As "List the catalogue" (section "Models"): `{"sources", "refresh_enabled", "total", "models"}`. Each model has `provider`, `model`, `name`, `context_window`, `prices` (USD per million tokens: `input`, `output`, `cache_read`, `cache_write`, or `null`), `price_known` (`false`: a call fails with `provider_error` (`PriceUnknownError`), unless the setting `unknown_price_reserve_usd` is set), `reasoning`, `reasoning_efforts`, `first_seen`, `sources`, `allowed`, `tier` and `note` (the operator label, setting `model_labels`), `has_key` (`false`: no API key is set for the provider, so a call fails; TASK-229) and `usage` (the measured use of the model, see "Measured use of a model"). The list shows the models that `allowed_models` does not allow, with `"allowed": false`. TASK-157. Read only: no model call, no cost. Code agents call it as `hagent.llm.list_models`. |

### Sub-agent tools

The `self` group has seven sub-agent tools (design section 7.6). They are
available when the core turns on `self` and sets
`guardrails.sub_agent_depth` to 1 or more. Each takes the parent from the
invocation. `sub_agent` names a live sub-agent of the caller by ID or
name. Any other target fails before any write with `not_a_sub_agent`.

| Tool | Arguments | Result |
|---|---|---|
| `self.list_sub_agents` | none | `{"sub_agents": [{"id", "name", "enabled", "version", "pipeline_version", "model", "skills", "sub_agent_depth"}]}` |
| `self.create_sub_agent` | `name`, `instructions`, `model` (optional; default the caller's fallback model), `skills` (optional), `core` (optional JSON merge patch of other definition fields) | The sub-agent as in the list. The core starts as the caller's core, narrowed (design section 7.6). An empty or `null` bounded limit (`guardrails.max_model_calls`, `budget.daily_usd`, `workspace.quota_mb`, the sandbox limits) takes the caller's value. Errors before the write: `exceeds_parent` (the core passes the caller's core) and `invalid_arguments` (the core is not valid). Errors of the store: `definition_invalid` (the core passes the current core of an ancestor), `name_conflict`, `sub_agent_limit` (20 sub-agents of one parent, 50 in a tree). |
| `self.update_sub_agent` | `sub_agent`, and at least one of `name`, `instructions`, `model`, `skills`, `core`, `enabled` | The sub-agent. Errors as for create, and `version_conflict`. |
| `self.delete_sub_agent` | `sub_agent`, `private_store` (`keep`, default, or `delete`) | `{"deleted": [<IDs>]}`: the sub-agent first, then every sub-agent below it, which go too. |
| `self.message_sub_agent` | `sub_agent`, `text` (at most 20,000 characters), `data` (a JSON object, at most 20,000 characters), `wait` (default true), `timeout_seconds` (1 to 600, default 120) | With `wait`, the result `{"invocation_id", "status", "path", "result", "fallback_reason", "error", "cost_usd"}`, or `{"invocation_id", "status": "running"}` at the time limit. Without `wait`, `{"invocation_id", "status": "queued"}`. The message counts as one model call toward `guardrails.max_model_calls` of the invocation, when it has a limit: error `guardrail`. When the turn stops while it waits, the app cancels the message. |
| `self.sub_agent_result` | `invocation_id` | The result as for a message. |
| `self.sub_agent_trace` | `invocation_id` | The result, with `agent_id`, `source`, `request` (`text`, `data`), `created_at`, `finished_at`, `pipeline_version`, `handler_chain`, `turns` (each with its tool calls, at most 100) and `sub_invocations` (the invocations that it sent to its own sub-agents). Approval secrets are redacted. |

A message is an invocation of the sub-agent with the source `parent`. Its
caller data holds `parent_agent_id` and `parent_invocation_id`. The
integration link refuses this source. A sub-agent invocation can end with
the error codes `parent_not_found` (an ancestor is deleted), `parent_off`
(an ancestor is turned off) and `exceeds_parent` (the core of the
sub-agent passes the current core of an ancestor).

The create, update, delete and message tools count as writes: a dry run
records the call and does not make it.

### Peer tools

The `peer` group has two tools (design section 7.7). The core turns it on
with `tools.peer`. Each tool takes the sender from the invocation. A
**peer** is another live top-level agent.

| Tool | Arguments | Result |
|---|---|---|
| `peer.list` | none | `{"send_to": [{"id", "name", "status"}], "accept_from": [{"id", "name"}], "max_depth", "max_per_hour"}`. `status` is `ok`, `off`, `not_found` or `not_accepted` (the peer does not list the caller in `accept_from`). |
| `peer.send` | `to` (an agent ID or name from `send_to`), `text` (1 to 4000 characters) | `{"invocation_id", "to": {"id", "name"}, "depth", "status": "queued"}`. The tool does not wait for the receiver. |

A message is an invocation of the receiver with the source `peer`. Its
caller data holds `peer`: `{"agent_id", "agent_name", "depth",
"invocation_id"}` of the sender. The turn data and the handler data get
the same block as `data.peer`, next to `data.text`. On every other source
the app drops a `peer` key of `data`. The prompt of the receiver shows the
text as a labelled peer message (data, not instructions), not as the
request text. The integration link refuses this source. The receiver pays for the invocation from its own
budget. The invocation has no parent invocation, so a cancel of the
sender does not reach it. In concurrency mode `restart`, a peer message
waits as in mode `queued`, and a later invocation does not cancel it.
When a queued message starts, the router runs the checks of the sender and
of both allowlists again. If one fails, the invocation ends with that code
(`peer_not_found`, `peer_sub_agent`, `peer_off`, `tool_off`,
`peer_not_allowed`, `peer_not_accepted`) and makes no model call.

`peer.send` runs every check before the submit, with the current cores of
both agents. A refused message submits nothing and costs nothing. The
error codes:

| Code | Meaning |
|---|---|
| `peer_not_allowed` | `send_to` of the caller does not name `to`. |
| `peer_not_found` | The receiver, or the caller, is deleted. |
| `peer_sub_agent` | The caller is a sub-agent. |
| `peer_off` | The receiver, or the caller, is turned off. |
| `tool_off` | The current core of the caller no longer turns on `tools.peer`. |
| `peer_not_accepted` | `accept_from` of the receiver does not name the caller. |
| `peer_depth_limit` | The message would pass the lower `peers.max_depth` of the two agents. A message from an invocation of another source has depth 1; a message from a peer invocation has its depth plus 1. |
| `peer_rate_limit` | The caller sent the lower `peers.max_per_hour` of the two agents to this receiver in the last hour. |
| `busy`, `queue_full` | The router refused the invocation at once (concurrency of the receiver). |

`peer.send` counts as a write: a dry run records the call and does not
make it. The audit log records each call.

### Fork tool

The `self` group has the tool `self.fork` (task-58, ADR 2026-11-24 "Run
forked turns off the main thread"). A **fork** is an invocation with the
source `fork` that runs outside the queue of the agent. Its fork ID is its
invocation ID.

| Tool | Arguments | Result |
|---|---|---|
| `self.fork` | `task` (1 to 8000 characters) | `{"fork_id", "status": "started", "note"}`. The tool does not wait for the fork. |

- The fork is an agent turn with the fallback model. Its prompt starts
  with the base prompt and the history entries of the main thread, so the
  provider cache covers them. The task follows as the invocation. Its
  caller data and `data.fork` hold `{"task", "origin": "tool",
  "started_by"}`. On every other source the app drops a `fork` key of
  `data`.
- The fork writes nothing into the main history. When it ends, the app
  adds one marker entry (a handler fork adds none): `### Fork <fork ID> |
  origin <origin> | started
  by <invocation>`, the task (at most 200 characters), the status with the
  reason and the cost, the fork turn ID and the result (at most 300
  characters). `memory.search` and `memory.read_turn` find the fork turn.
- The fork has the core of the agent: scope, outputs,
  guardrails and budget. Its cost counts toward the agent budget, not
  toward the invocation that started it. It has no parent invocation, so
  a cancel of that invocation does not reach it.
- The fork never waits for, blocks or cancels an invocation of the main
  queue, and mode `restart` never cancels it. Each agent runs at most
  `router.max_forks_per_agent` forks (default 2, 1 to 10). `on_failure` does not
  apply to a fork: a fork that fails ends with the status `error` and a
  `fallback_reason`. After a restart, a fork that did not end ends so with
  the reason `app_restart`, and the main history gets its marker.
- A fork does not count in the status
  sensor, and sends no `hagent_result` event. The integration link
  refuses the source `fork`. A fork does not take the pending rollback
  notices. A peer message from a fork has the depth of the invocation
  that started it.
- The prompt shows the task as data that an earlier turn wrote, not as an
  instruction from the user. The fork does not see the turn that started
  it, so the task must carry the context.
- A cancel of a sub-agent invocation stops its forks. Turning off or
  deleting the agent or an ancestor stops its forks.

The error codes:

| Code | Meaning |
|---|---|
| `fork_limit` | The agent runs `router.max_forks_per_agent` forks. Wait for one to end. |
| `fork_nested` | A fork called the tool. A fork cannot start a fork. |
| `fork_not_allowed` | The handler stage called the tool. A handler forks only with `fork: true`; no handler gets `self.fork`, also not with `tools: ["*"]`. |
| `agent_off` | The agent is turned off. |

`self.fork` counts as a write: a dry run records the call and starts no
fork. The audit log records each call.

`self.ask_model`, `self.decide` and `self.change_pipeline` count as writes:
a dry run (a test invocation, a backtest or a shadow run of a model-call
handler) records the call and does not make it.
A change takes effect from the next invocation: an invocation keeps the
pipeline version that was current when it started.

Each handler change by the agent itself counts toward
`guardrails.max_pipeline_changes_per_day`: a `self.change_pipeline` call
counts each of its changes, and a batch that would pass the limit is
refused whole. Past the limit, every tool of
the agent that changes its own pipeline (the rule tools and the pipeline
tools of `self`, and the `manage` item tools on itself) returns the error
`change_limit`, and the change does not happen.

## Managed outputs

A **managed output** is an HA entity that an agent defines itself
(task-64, ADR 2026-11-26). The hagent integration creates it under the
device of the agent, through the link (`docs/link.md`, revision 2). Only
the owning agent writes its value. Other agents read it as a normal HA
entity.

### Output spec

`self.create` and `self.update` with `kind: "output"` take this spec.
Unknown keys fail with `invalid_spec`.

| Field | Content |
|---|---|
| `key` | Required. `a-z`, `0-9` and `_`, at most 48 characters, starts with a letter. Unique for the agent. The HA unique ID is `<agent ID>_output_<key>`. |
| `name` | Required. 1 to 64 characters. HA shows it after the device name. No control or format characters (Unicode classes Cc and Cf). |
| `platform` | Required. `sensor` or `binary_sensor`. |
| `unit` | Optional. The unit of a numeric sensor. 1 to 32 characters, no control or format characters. |
| `device_class` | Optional. An HA device class of the platform, for example `temperature` or `occupancy`. The app accepts the classes of HA Core 2026.10 only. `date` and `timestamp` are not supported. HA can log a warning for a pair of `device_class` and `unit` that it does not expect. |
| `state_class` | Optional. `measurement`, `total` or `total_increasing`. |
| `options` | Optional. 1 to 100 unique texts of 1 to 100 characters, at most 4096 bytes (UTF-8) in total, no control or format characters. It makes an **enum sensor**: the device class becomes `enum`, and `unit` and `state_class` must be empty. |
| `icon` | Optional. An `mdi:` icon. |
| `device` | Optional (TASK-137). The `key` of one managed device of the agent (see "Managed devices"). HA then shows the output on that device. Without it, the output is on the agent device. An unknown key fails with `unknown_device`. A change of `device` moves the entity in HA. |

`key` and `platform` cannot change: `self.update` returns `fixed_field`.
A binary_sensor has no `unit`, `state_class` or `options`.

The kind of the value follows from the spec:

| Output | Value |
|---|---|
| `binary_sensor` | `true` or `false` |
| Enum sensor | One of `options` |
| Sensor with `unit`, `state_class`, or a `device_class` other than `enum` | A finite number of at most 255 characters |
| Other sensor | A text of at most 255 characters |

Each output also takes `null`: HA then shows `unknown`. When a spec change
refuses the current value, the value becomes `null`.

### Output attributes

TASK-152. An **output attribute** is a name and a value that an agent
writes together with the value of an output. HA shows the attributes as
the state attributes of the entity, so an agent can qualify a value (for
example its source or its confidence) without an extra entity.

`output.set` takes the optional argument `attributes`: an object from an
output key to an object of attributes. Each key must also be in `values`.
The app checks the attributes of each key:

| Bound | Rule |
|---|---|
| Name | `a-z`, `0-9` and `_`, starts with a letter. |
| Reserved names | The names that HA sets itself fail: `assumed_state`, `attribution`, `device_class`, `editable`, `entity_picture`, `friendly_name`, `icon`, `last_reset`, `options`, `restored`, `state_class`, `supported_features` and `unit_of_measurement`. |
| Value | A JSON value (TASK-253): a text, a finite number, `true`, `false`, `null`, a list or an object. Lists and objects nest at most 240 levels deep. An integer is in the range -2^63 to 2^64 - 1. |
| Size | At most 14336 bytes as compact JSON (UTF-8), for all the attributes of the key together. |

The bounds are the bounds of HA. The HA recorder stores at most 16384
bytes of attributes for one state. Above that, it stores no attributes. HA
sets its own attributes (for example `friendly_name` and
`unit_of_measurement`) in the same 16384 bytes, so the app keeps 2048 bytes
for them. HA encodes states with orjson (a JSON library). orjson refuses an
integer outside the 64-bit range and a nesting depth of 255 or more. The
app has no bound for the count of attributes, the length of a name or the
length of a text: the size bound covers them.

A bad attribute fails the call with `invalid_value` (or
`invalid_arguments` for the form) and stores no value.

The attributes are part of the value:

- A write without attributes for a key clears the attributes of that key.
- A write of the same value with the same attributes is a confirmation.
- A write of the same value with other attributes is a change. It counts
  against the write-rate bound, sets `value_at` and sends a snapshot to HA.
- A spec change that clears the value also clears its attributes. A spec
  change that keeps the value keeps them.
- The outputs of a code result and the rule writes have no attributes. So
  a value in `outputs` of a result clears the attributes of its key. An
  agent that sets attributes for a key sets that key with `output.set`
  only.

`self.list`, the Outputs route and each write of the history have the
field `attributes`: an object, empty for none.

### Self tools for outputs

| Tool | Arguments | Result |
|---|---|---|
| `self.list` | `kind: "output"` | Each output: `id`, `agent_id`, `key`, `name`, `platform`, `spec`, `value`, `attributes`, `value_at`, `last_confirmed`, `unique_id`, `created_at`, `updated_at`. |
| `self.create` | `kind: "output"`, `spec` | The output. Errors: `invalid_spec`, `sub_agent` (a sub-agent has no HA entities), `parallel_agent` (concurrency `parallel`), `limit_reached` (`guardrails.max_outputs`), `not_allowed` (the outputs allowlist, `guardrails.output_keys` and `guardrails.output_platforms`), `declared_in_agent_toml` (a code agent declares its outputs, devices and triggers in `agent.toml`), `key_in_use`, `unknown_device`, `outputs_too_large` (see below). |
| `self.update` | `kind: "output"`, `item_id`, `spec` | The output. An unchanged spec changes nothing and sends no snapshot. Errors: `not_owner`, `invalid_spec`, `fixed_field`, `unknown_device`, `outputs_too_large`. |
| `self.delete` | `kind: "output"`, `item_id` | `{"deleted": "<item ID>"}`. HA removes the entity. Error: `not_owner`. |
| `self.set_enabled` | `kind: "output"` | Always `not_supported`: an output has no on and off state. |
| `output.set` | `values`: an object from key to value, 1 to 50 keys. Optional `attributes`: an object from a key of `values` to its attributes (see "Output attributes") | `{"changed": [keys], "confirmed": [keys], "at": "<time>"}`. Errors: `unknown_output`, `invalid_value`, `rate_limited`, `outputs_too_large` (the attributes make the outputs too large for the HA link). |

`output.set` belongs to the `self` group. The agent ID comes from the
invocation, so a key resolves among the outputs of the calling agent only.
A key of another agent is `unknown_output`. The tool checks every value
before it stores one: a call with one bad value stores none.

Each agent changes at most `guardrails.max_output_changes` values in
60 s (default 120), with `output.set` and rule writes together. A call past this bound fails with `rate_limited` and
stores nothing. A confirmation does not count. Write a value only when it
changes. Only a committed change counts: a write that fails stores nothing
and uses none of the bound.

The link to HA sends the outputs of one agent as one list of at most
1 MiB. A create or an update fails with `outputs_too_large` when the list
can pass this bound. The check counts each value at its largest size
(1600 bytes) and the current attributes at their actual size, so that no
later value write can pass it. A write with attributes fails with
`outputs_too_large` when its attributes make the list pass the bound. The default limit
of 100 outputs, each with 4096 bytes of options, fits.

- `value_at` is the time of the last change of the value.
- `last_confirmed` is the time of the last write. A write of an unchanged
  value with the same attributes is a **confirmation**: only
  `last_confirmed` changes. HA sees no
  state change, and the link sends no snapshot.
- The audit log records each permitted `output.set` call as a change.
- A dry run (a test invocation, a backtest or a shadow run) checks the
  call and stores nothing.

Each change of the spec or the value goes into the agent history as an
update entry, as for schedules (design section 13.1). The update entry
shows the key, the name and the platform, never the value.

### Managed devices

A **managed device** is an HA device that an agent defines to group its
outputs (TASK-137). The hagent integration creates it below the agent
device (`via_device`), through the link (`docs/link.md`, revision 6). HA
shows each output on it with the device name first, for example
"Climate Temperature". An output without `device` stays on the
agent device, next to the status entities of the agent.

HA makes the ID of a new entity from the area, the device name and the
output name: the device "Climate" in the area Bedroom and the output
"Temperature" give `sensor.bedroom_climate_temperature`. So a device name
does not start with the room, and an output name does not start with the
room or the device name. The integration removes such a leading name
(TASK-154). An area that HA does not have is ignored, so the room is then
missing from the ID. When HA may not have the area, keep the room in the
device name. Do not rename an existing device or output only to clean its
name: the integration renames the old entity IDs once.

`self.create` and `self.update` with `kind: "device"` take this spec.
Unknown keys fail with `invalid_spec`.

| Field | Content |
|---|---|
| `key` | Required. The rules of an output key. Unique for the agent. The HA device identifier is `<agent ID>_device_<key>`. |
| `name` | Required. 1 to 64 characters, no control or format characters. |
| `suggested_area` | Optional. An HA area ID or area name, 1 to 100 characters, no control or format characters. The integration sets the area only when it creates the device, so a later change of the area in HA wins. An area that HA does not have is ignored: an agent never creates an HA area. |
| `model` | Optional. The model text of the HA device, 1 to 64 characters. The default is `Agent device`. |

| Tool | Arguments | Result |
|---|---|---|
| `self.list` | `kind: "device"` | Each device: `id`, `agent_id`, `key`, `name`, `spec`, `identifier`, `created_at`, `updated_at`. |
| `self.create` | `kind: "device"`, `spec` | The device. Errors: `invalid_spec`, `sub_agent`, `parallel_agent`, `limit_reached`, `declared_in_agent_toml`, `key_in_use`. |
| `self.update` | `kind: "device"`, `item_id`, `spec` | The device. Errors: `not_owner`, `invalid_spec`, `fixed_field` (the key). |
| `self.delete` | `kind: "device"`, `item_id` | `{"deleted": "<item ID>"}`. HA removes the device. Errors: `not_owner`, `device_in_use`. |

- An agent has at most 50 devices (`limit_reached`). This bound only
  stops a runaway agent. It is not a core field, so it is no part of the
  reach of an agent.
- A delete of a device that outputs still name fails with
  `device_in_use`, and the message names the outputs. Move the outputs
  with `self.update` (another `device`, or none), or delete them first.
  The app never moves an output itself, because a move changes the name
  of the entity in HA.
- Each device change sends the agent snapshot again, as an output change
  does.
- A code agent declares its devices in `agent.toml` (`[devices.<key>]`).

### Rule writes to outputs

A rule write can name a managed output instead of a service:

```json
{"writes": [{"output": "zone", "value": "{{ result }}"}]}
```

- `value` is a template, as each value of `data`.
- `self.create` and `self.update` check that the agent has the output
  (`unknown_output`).
- The live rule stage sends the rendered value through `output.set`, with
  the same checks.
- A backtest and a shadow run check the rendered value with the checks of
  `output.set`, and record `{"output", "value"}` in `writes`. They never
  store the value.
- A write past the write-rate bound ends the invocation with status
  `error` and the error code `rate_limited`. This is also true when the
  rule made other writes first. The next handler and the fallback do not
  run: their writes would get the same answer, and a fallback turn costs a
  model call. The rule statistics record the error. The invocation has no
  `path`, so the automatic rollback does not count it.

### List and delete outputs

`GET api/agents/{id}/outputs` returns `{"items": [...], "devices":
[...]}`: the outputs of the agent, as `self.list` returns them, with their
state (TASK-111), and the managed devices of the agent, as `self.list`
with `kind: "device"` returns them (TASK-137). The Outputs tab of the UI
shows this list, in one group for each HA device when the agent has
managed devices. Each item also has these fields:

- `required`: `true` for a required output (TASK-126, the last valid
  `agent.toml`). `false` for an optional output, and for each output of
  an agent that is not a code agent.
- `stale_after_seconds`: the staleness duration of a required output, or
  `null`.
- `last_live`: the newest live write, or `null`. A live write is a write
  that went to HA: a change or a confirmation. A value from before the
  write history has `id` 0 and no invocation ID.
- `last_shadow`: the newest shadow write, or `null`. A **shadow write**
  is a would-be write: a value of a code agent in shadow mode from before
  TASK-150, or a value of the default call of a conversation command.
  No shadow write reached HA.
- `entity_id`: the HA entity ID of the output, from the HA entity
  registry (platform `hagent` and the unique ID), or `null` when the
  registry has no such entity.
- `mode`: `live`, or `shadow` for a code agent in shadow mode. The mode
  does not change the other fields (TASK-150).
- `last`: the **current write**: the newest live write, or `null`. A
  shadow agent sets its outputs for real, so this is the value in HA in
  both modes. A shadow write is never the current write. The Outputs tab
  shows this write.
- `changed_at`: the time when the value in HA changed, or `null`.
- `freshness`: `fresh`, `stale`, `missing`, `unavailable` or `null`. It
  uses the current write, in this order of check:
  1. `missing`: the output has no live write.
  2. `unavailable`: HA shows no value. The value is empty: `null` (HA
     shows unknown) or `""`. `0` and `false` are values. Also when the
     integration link is down or the link leaves out the outputs of the
     agent for their size.
  3. `null`: the output is not required. A value that does not change can
     stay for a long time, so the app does not judge its age. The tab
     shows the age from `changed_at` and `last` instead.
  4. `stale`: the output is required, and the current write is older
     than its staleness duration (TASK-126, see "agent.toml"). A
     confirmation counts as a write. A newer shadow write from before
     TASK-150 also counts.
  5. `fresh`: none of the above.

A write has this form:

```json
{"id": 41, "key": "flow_target", "invocation_id": "<32 hex>",
 "written_at": "...", "value": 21.5, "attributes": {"source": "model"},
 "shadow": false, "changed": true}
```

`attributes` holds the attributes of the write (TASK-152), and is empty
for none. `changed` is `false` for a confirmation: a live write of the
current value with the same attributes. A shadow write always has `changed` `true`. `invocation_id` is
`null` when the writer had no invocation. A spec change that refuses the
current value clears it: the history gets a live write of `null` with no
invocation.

`GET api/agents/{id}/outputs/{key}/history?before=&limit=&mode=` returns
the writes of one output, newest first:
`{"items": [<write>], "next_before": 17}`. `mode` is `all` (the default),
`live` or `shadow`. `limit` is 1 to 500 (default 100; a larger value
counts as 500). `before` is a write ID: only older writes. `next_before`
is the `before` of the next page, or `null` on the last page. Error:
`bad_request` (400) for a bad parameter, `agent_not_found` (404). An
unknown key gives an empty list.

The app keeps the write history in the table `output_writes`: one row for
each live write (`output.set` and the outputs of a code result, in live
and in shadow mode) and each shadow write. It keeps at most 2000 rows for each output and mode, and
deletes the rows of an output with the output.
When the app adds the table, it copies the earlier shadow writes of the
outputs that exist. It copies only the newest 2000 rows for each output, and
no rows of a deleted agent or of a removed output.

`DELETE api/agents/{id}/outputs/{key}` deletes one output. The response is
`{"deleted": "<key>"}`. HA removes the entity. Errors: `agent_not_found`
(404), `not_found` (404, the agent has no output with this key).

Deleting an agent deletes its outputs and their write history.

### Entities that the agent changed

TASK-245. These routes list the HA entities that the agent changed with
its service calls, or would change. The /outputs panel of a machine agent
and the Outputs tab of a code agent show them in the card "Entities the
agent changed".

Terms:

- **Change row**: a permitted row of the audit log of the agent that is an
  HA action (see `view=actions` in "Audit log"): a call of
  `ha.call_service` or `ha.admin_change` that is not a read. `output.set`
  is not in the list: the outputs list shows the values of the outputs. A
  denied call is not in the list. A row of status `dry_run` is in the list
  only when it is a shadow write of a code agent in shadow mode. A test
  invocation also gives `dry_run`: such a row is not in the list.
- **Record write**: a value of the testing output of a code-agent runner
  (design-machine 20.6). A repository with `testing = true` writes each
  service call as one value of the output `<prefix><testing_output>`, and
  does not send it to HA. The app finds such an output by the attributes
  of its newest write: `domain`, `service` and `seq`.
- **Target**: what a call acts on, as one text:
  - an entity ID, for example `light.hall`;
  - `all` for the target `all`;
  - `area:<id>`, `device:<id>`, `floor:<id>` or `label:<id>` for a target
    of the admin path, which keeps the target as given;
  - `service:<domain>.<service>` for a call with no target;
  - `command:<type>` for an admin command with no `entity_id`.

  The scope check writes the resolved entity IDs into the target of each
  call that is not on the admin path. So a call to an area shows its
  entities. A call with no target and an `entity_id` in its data shows
  that entity.
- **Would change**: a call that reached no HA entity: a record write, or a
  shadow write.

`GET api/agents/{id}/outputs/changed?days=&limit=&offset=` returns the
targets of the calls of the agent in the last `days` days, newest first:

```json
{"items": [{"target": "light.hall", "kind": "entity",
            "entity_id": "light.hall", "source": "audit",
            "last_service": "light.turn_on", "last_at": "...",
            "last_status": "ok", "last_error": null,
            "would_change": false, "count": 3, "would_change_count": 0}],
 "total": 1, "next_offset": null, "since": "...", "days": 7,
 "truncated": false, "skipped": 0}
```

- One item for each target and source. `source` is `audit` (change rows)
  or `testing` (record writes). A call to two entities counts for each.
- `kind` is `entity`, `all`, `area`, `device`, `floor`, `label`, `service`
  or `command`. `entity_id` is the entity ID for the kind `entity`, else
  `null`.
- `last_status` is the status of the newest call: `ok`, `error`,
  `pending` (the call has not finished), `dry_run` (a shadow write) or
  `recorded` (a record write). `last_error` is its error text, or `null`.
- `would_change` is `true` when the newest call reached no HA entity.
  `count` counts the calls in the window. `would_change_count` counts the
  would-change calls among them.
- The route returns no state and no name. The UI reads them from the HA
  catalogue (`GET api/ha/catalog`).
- `days` is 1 to 90 (default 7). `limit` is 1 to 500 (default 100; a
  larger value counts as 500). `offset` is 0 or more. `next_offset` is the
  `offset` of the next page, or `null`.
- The app reads at most 20000 change rows and 20000 record writes of each
  record output in the window, newest first. Past that bound,
  `truncated` is `true`.
- `last_at` of a record write is the attribute `at` of the value when it
  is an ISO time that is not after the write time, in UTC. Else it is the
  write time. The window and the order use this time.
- `skipped` counts the values of a record output that have another shape,
  and the targets over 255 characters. The list leaves them out: the
  history route refuses such a target.
- `last_error` passes the redaction of the audit view (see "Audit log").

Errors: `bad_request` (400) for a bad parameter, `agent_not_found` (404).

`GET api/agents/{id}/outputs/changed/calls?target=&source=&before=&limit=`
returns the calls of the agent to one target, newest first. `target` is a
target of the list, 1 to 255 characters. It is a query parameter because
a target can hold `/` (an admin command type):

```json
{"items": [{"id": 41, "source": "audit", "at": "...",
            "service": "light.turn_on", "summary": "brightness 40",
            "status": "ok", "would_change": false, "error": null,
            "context_id": "<HA context ID>", "invocation_id": "<32 hex>",
            "origin": "machine", "targets": ["light.hall"],
            "truncated": false}],
 "next_before": 17}
```

- `source` is `audit` (the default) or `testing`. `before` is a row ID of
  that source: only older calls. `next_before` is the `before` of the next
  page, or `null` on the last page. `limit` is 1 to 500 (default 100).
- `summary` is a short text of the service data, at most 160 characters,
  without `entity_id`. It also leaves out each key that names a secret:
  a key with the part `code`, `pin`, `password`, `passwd`, `passcode`,
  `passphrase`, `token`, `secret`, `key`, `apikey`, `auth` or
  `credential(s)`. A part is a piece of the key between two characters
  that are not a letter or a digit, so `access_token` has the part
  `token`. A nested value shows as `…`. `summary` and `error` pass the
  redaction of the audit view. A record write whose
  data the runner cut shows `data too long; the runner cut it`, never the
  cut JSON text.
- `context_id` is the HA context ID of the call, or `null`. `origin` is
  `machine`, `code` or `null`. `invocation_id` is `null` when the call had
  no invocation.
- `truncated` is `true` for a record write whose target or data the
  runner cut. The target then comes from the state of the value.
- The order of the audit source is the call time, then the row ID: the
  order of the index `tool_audit_ha_change`. `before` is the row ID of
  the last call of the page before.
- The app reads at most 20000 change rows for one page. When it stops at
  that bound, `next_before` names the last row that it read, and the page
  can be short or empty. The UI then still offers the older calls.
- `output_writes` keeps at most 2000 rows for each output, so the history
  of record writes has at most 2000 calls for each record output.
- An unknown target gives an empty list.

Errors: `bad_request` (400) for a bad parameter or a missing `target`,
`agent_not_found` (404).

The index `tool_audit_ha_change` holds the change rows of each agent, so
the list does not read the read rows of a machine agent or a code agent.

## Workspaces

Each agent has one analysis workspace (design section 13.5).

Terms:

- **Workspace**: a private folder of one agent for data files. The app
  keeps it at `<data folder>/workspaces/<agent ID>`. No agent and no person
  can choose this path.
- **Workspace path**: a relative path inside the workspace, for example
  `data/kitchen.csv`. It uses letters, digits, `_`, `-`, `.`, space and
  `/`, with at most 8 parts. The app refuses an absolute path, an empty
  part, `.`, `..` and a part that starts with `.hagent-tmp-` (the prefix
  of the temporary files of a write). It also refuses a path that passes
  through a symlink, also when the symlink points into the workspace. A
  read refuses a file with more than one hard link and a file on another
  file system (`workspace_path`).
- **Quota**: the most data in MiB that the regular files of the workspace
  can hold. The definition sets it (`workspace.quota_mb`), or else the
  `workspace_quota_mb` setting. A write that would pass the quota evicts
  files first (`workspace.eviction` `lru`, see "Eviction"). If it still
  does not fit, or with eviction `off`, it fails with `workspace_quota`
  and writes nothing.
- **Entry limit**: the most entries (files, folders and other entries)
  that the workspace can hold. The `workspace_max_entries` setting sets it
  (default 10,000). A write that would pass it evicts files first, as for
  the quota. Else it fails with `workspace_entries` and writes nothing. A
  refused write creates no folder.

The app deletes the workspace when the agent is deleted. At start, it also
deletes the workspace of each agent that no longer exists, and the
temporary files that a stopped write left behind. Temporary files do not
count towards the quota, and the next write removes them. After the agent
is deleted, a tool call that still runs cannot create the workspace again:
it fails with `not_found`. The app
configuration asks the HA backup to leave the workspaces out
(`backup_exclude`). To keep a file, an agent saves it to a knowledge store
with `workspace.save_to_store`.

### Eviction

Design section 13.5 describes the rule. Terms:

- **Last use**: the latest read or write of a file: the largest of the
  last app use, the mtime and the atime. The app records its own reads
  and writes (tools, previews, downloads). For sandbox code it has only
  the file times, which can be up to one day old (relatime).
- **Pinned**: a path that eviction never removes. `keep/` and everything
  under it is always pinned. The pin list holds at most 100 other paths.
  A pinned folder pins its content.

With `workspace.eviction` `lru`, an app write that would pass the quota or
the entry limit first removes the least recently used files until it
fits. It never removes the file of the write, the source of a copy, a
pinned path, the result folder of the current turn, or anything outside
the workspace. If that is not enough, it removes nothing and the write
fails. A result that evicted files has `evicted` (at most 50 paths, each
cut to 200 characters) and `evicted_count`. If the call fails after an
eviction, the error message names the evicted files.

Around sandbox runs: the app records the new and changed files of each
run as used now, also when the code gave them old times. After a run that
passed a limit, the app evicts files until the workspace fits again. When
the quota watch stopped the run, the files of that run go first; else they
go last. A run that starts over a limit evicts files first. The run result
has `evicted` and `evicted_count` too.

### Pin a path

`PUT api/agents/{id}/workspace/pins/{path}` pins a file or folder.
`DELETE api/agents/{id}/workspace/pins/{path}` unpins it. Encode each part
of the path. Both return the pin list:

```json
{"pinned": "data/kitchen.csv", "changed": true, "by": "pin",
 "pins": ["data/kitchen.csv"]}
```

The delete returns `unpinned`, `changed` and `pins`. A pin needs an
existing path: `404` with `not_found` otherwise. A path under `keep/` is
pinned already: the put returns `"by": "keep"` and changes nothing, and
the delete returns `400` with `workspace_path`. More than 100 pins give
`400` with `too_many_pins`. A path that is not permitted or passes through
a symlink gives `400` with `workspace_path`. The app drops the pin of a
path that sandbox code renamed or deleted, at the next complete eviction
walk.

### List the workspace

`GET api/agents/{id}/workspace` returns the entries of the workspace:

```json
{
  "files": [
    {"path": "data", "kind": "dir", "size": 0,
     "modified": "2026-11-20T10:00:00+00:00"},
    {"path": "data/kitchen.csv", "kind": "file", "size": 2048,
     "modified": "2026-11-20T10:00:00+00:00",
     "last_used": "2026-11-21T08:00:00+00:00", "pinned": false}
  ],
  "count": 2,
  "truncated": false,
  "used_bytes": 2048,
  "quota_bytes": 104857600,
  "max_entries": 10000,
  "eviction": "lru",
  "pins": [],
  "quota_mb": 100,
  "quota_source": "settings"
}
```

Each entry has `last_used` (files only, else `null`) and `pinned`.
`eviction` is the eviction rule of the definition, and `pins` is the pin
list (see "Eviction").

`kind` is `file`, `dir`, `symlink` or `other` (a FIFO, a socket or a
device). The app lists at most 5000 entries, sorted by path. `truncated` is
`true` when the workspace has more. `max_entries` is the entry limit.
`quota_source` is `definition` or `settings`. The route returns `404` with `agent_not_found` for an unknown
agent.

This route walks the whole workspace and lists at most 5000 entries. The
workspace screen uses the folder route below instead.

### List one folder

`GET api/agents/{id}/workspace/folders` lists the workspace folder.
`GET api/agents/{id}/workspace/folders/{path}` lists one folder below it.
Encode each part of the path. The listing is not recursive: it gives the
entries of the folder only.

```json
{
  "path": "tool-results",
  "entries": [
    {"name": "4f0c…", "path": "tool-results/4f0c…", "kind": "dir",
     "size": 0, "modified": "2026-11-20T10:00:00+00:00",
     "entries": 3, "total_bytes": 48211, "addressable": true},
    {"name": "notes.md", "path": "tool-results/notes.md", "kind": "file",
     "size": 120, "modified": "2026-11-20T09:00:00+00:00",
     "addressable": true, "last_used": "2026-11-21T08:00:00+00:00",
     "pinned": false}
  ],
  "count": 2,
  "offset": 0,
  "limit": 200,
  "sort": "name",
  "order": "asc",
  "truncated": false,
  "next_offset": null,
  "listing_truncated": false,
  "totals_truncated": false,
  "used_bytes": 52224,
  "used_partial": false,
  "workspace_entries": 6,
  "quota_bytes": 104857600,
  "max_entries": 10000,
  "eviction": "lru",
  "pins": [],
  "quota_mb": 100,
  "quota_source": "settings"
}
```

Each entry has `last_used` and `pinned` as in the full list.

Query parameters:

| Parameter | Default | Meaning |
|---|---|---|
| `sort` | `name` | `name` (no case), `size`, `modified` or `last_used`. A folder sorts by its `total_bytes`. |
| `order` | `asc` | `asc` or `desc`. |
| `offset` | 0 | The first entry of the page. |
| `limit` | 200 | The most entries of the page, 1 to 1000. |

Folders come first in each order. The app sorts all entries of the folder
before it cuts the page, so each page keeps the order. `count` is the
number of entries in the folder. `truncated` is `true` when entries follow
the page, and `next_offset` is then the `offset` of the next page.

A folder entry also has `entries`, the number of entries below it at all
depths, and `total_bytes`, the size of the regular files below it. One
walk of the listed folder finds both. The walk follows no symlink, so a
symlink shows as an entry of kind `symlink` and the app never lists its
target. The listing leaves out the temporary files of a write.

`used_bytes` and `quota_bytes` are as in the full list. `workspace_entries`
is the number of entries of the whole workspace, for the entry limit
(`max_entries`). A workspace that has no folder yet gives an empty list.

Sandbox code can make more entries than the entry limit. So each walk
stops at `max_entries` entries:

- `listing_truncated` is `true` when the folder has more entries than
  `max_entries`. The listing then holds only the first `max_entries`
  entries in the order of the file system, and `count` counts them only.
- `totals_truncated` is `true` when the walk for the folder totals
  stopped. The `entries` and `total_bytes` of the folders are then lower
  bounds.
- `used_partial` is `true` when the walk for `used_bytes` stopped.
  `used_bytes` is then a lower bound, and `workspace_entries` is
  `max_entries`.

`addressable` is `false` for an entry whose path the routes cannot name:
a name with other characters than the workspace path permits, a name that
is not UTF-8, or a path with more than 8 parts. The read, the download and
the delete refuse such a path. The `name` of a name that is not UTF-8
shows each such byte as `\xNN`.

The app keeps the folder data and the usage of each workspace in a
**listing cache**. A change of the workspace through the app empties it.
Each result also expires after 5 seconds, so a change by sandbox code
shows after at most 5 seconds. One folder request of a workspace runs at a
time.

Errors: 400 `workspace_path` for a path that is not permitted, that passes
through a symlink, or that is a file. 404 `not_found` for a missing
folder. 400 `invalid_query` for a bad parameter. 404 `agent_not_found`.

### Read a file

`GET api/agents/{id}/workspace/files/{path}?offset=<n>&length=<n>` returns
one part of a file for the preview:

```json
{
  "path": "data/kitchen.csv",
  "size": 2048,
  "offset": 0,
  "length": 2048,
  "content": "entity_id,state\n…",
  "binary": false,
  "content_type": "text/csv",
  "truncated": false,
  "next_offset": null
}
```

`length` is 1 to 262,144 bytes (default 65,536). The app reads at least 4
bytes, the longest UTF-8 character, so each part moves on. A text part never ends
inside a UTF-8 character, so `length` in the answer can be less than the
request. A part with a NUL byte or with bytes that are not UTF-8 is
**binary**: `binary` is `true` and `content` is `null`. `content_type`
comes from the file name, else it is `text/plain` or
`application/octet-stream`. Give `offset` 0 or a `next_offset`. An offset
inside a UTF-8 character gives a binary part.

The read keeps the workspace path rules: no symlink on the path, a regular
file with one hard link, on the file system of the workspace. Errors: 400
`workspace_path`, 400 `not_a_file` (a folder, a FIFO, a socket or a
device), 404 `not_found`, 400 `invalid_query`, 404 `agent_not_found`.

### Download a file

`GET api/agents/{id}/workspace/download/{path}` sends the whole file. The
path rules and the errors are as for the read. The app opens the file
once, checks it, and sends the data of that open file in parts of 1 MiB.
It sends at most the size at the open. If the file becomes shorter during
the download, the app closes the connection, so the client sees an error
and not a short file.

Sandbox code can write any content into a workspace file. So the response
never shows the file as a page in the UI origin. It has these headers:

| Header | Value |
|---|---|
| `Content-Type` | `application/octet-stream` |
| `Content-Disposition` | `attachment; filename="<name>"` |
| `X-Content-Type-Options` | `nosniff` |
| `Content-Security-Policy` | `default-src 'none'; sandbox` |
| `Cache-Control` | `no-store` |

### Delete a workspace entry

`DELETE api/agents/{id}/workspace/files/{path}` deletes one file, symlink
or folder with its content. Encode each part of the path. A symlink goes,
but the app never follows it. The route returns `{"deleted": <path>,
"kind": <kind>}`, `400` with `workspace_path` for a path that is not
permitted, and `404` with `not_found` for a missing entry.

### Clear the workspace

`DELETE api/agents/{id}/workspace` deletes every entry of the workspace.
It returns `{"cleared": true, "entries": <count of top-level entries>}`.

A code agent has no analysis workspace (TASK-66.17). An older code agent
can still have a folder with files. For a code agent, the route also
removes the folder itself. It then returns
`{"cleared": true, "entries": <count>, "folder_removed": true | false}`.
`folder_removed` is `false` when the folder did not exist. The folder
delete also removes the pinned files and the files under `keep/`. A later
read of the workspace finds no files.

### HA state reads

`ha.get_state` reads the state cache. It does not send a command to HA.
`entity_id` is one entity ID, or a list of 1 to 50 entity IDs (task-53).

- A string returns one object: `entity_id`, `state`, `attributes`,
  `last_changed`, `last_updated` and `last_reported`.
- A list returns `{"states": [...]}`. The objects keep the order of the
  list. Each ID occurs once: the tool removes a repeated ID.
- An entity that the cache does not hold gives
  `{"entity_id": "<id>", "state": null}`.
- The scope check covers each ID before the tool reads the cache. One ID
  outside the read scope refuses the whole call with `out_of_scope`. The
  message names only the IDs outside the scope. The result holds no state.
  `ha.get_history` and `ha.get_statistics` do the same for their lists.
- A list with more than 50 IDs, an empty list or a bad ID fails with
  `invalid_arguments`.

Two optional arguments make each state smaller (a projection):

| Argument | Values | Effect |
|---|---|---|
| `attributes` | `true` (default), `false`, or a list of at most 50 attribute keys | `true` keeps all attributes. `false` removes the `attributes` object. A list keeps only those keys; a key that the entity does not have is left out. |
| `times` | `true` (default) or `false` | `false` removes `last_changed`, `last_updated` and `last_reported`. |

A result larger than the summary threshold (4000 characters by default)
comes back to the fallback turn as a summary and a workspace file (see
"Large tool results"). A list with all attributes passes the threshold
quickly. A test measures 50 temperature sensors: 18,284 characters with all
data, 10,984 with `attributes` false, and 3,134 with `attributes` and
`times` false. The tool description therefore tells the agent to project a
bulk read.

A model handler gets at most 20,000 characters of one tool result. For a
result with a `states` list, the app removes whole items from the end and
adds `"truncated": <count of removed items>`, so the result stays valid
JSON. Any other result is cut at the limit and ends with ` [result cut]`.

A model handler that names `ha.get_state` in its tools gets the same tool.
No rule context item uses `ha.get_state`: rule templates read the states of
the read scope directly.

### HA state times

The state cache keeps three times for each entity. `ha.get_state` returns
all three. `ha.find_entities` returns `last_reported`. Rule templates read
them as `states.<domain>.<object_id>.last_changed`, `.last_updated` and
`.last_reported`. The invocation part of the prompt has the line
`Input times`. It gives `last_changed` and `last_reported` of each input
entity. The `inputs` object keeps the plain values, so rules and backtests
do not change.

| Time | HA moves it when | Use it to |
|---|---|---|
| `last_changed` | The value changes. | Find how long a value has stayed the same. |
| `last_updated` | The value or an attribute changes. | Find the last change of any data. |
| `last_reported` | The entity reports, also with the same value and attributes. | Tell a live sensor with a steady value from a dead sensor. |

HA before 2024.3 sends no `last_reported`. The cache then uses
`last_updated`.

HA fires a `state_reported` event for a report that changes nothing. HA
Core refuses a WebSocket subscription to this event ("Event filter is
required"). So the app does not subscribe. The state cache reads
`get_states` again on an interval and moves only `last_reported`. Thus
`last_reported` can be up to one interval late. The refresh writes nothing
to the database and never starts a subscription delivery.

The `states` option section sets the interval:

| Option | Default | Meaning |
|---|---|---|
| `report_refresh_seconds` | 300 | The interval of the `last_reported` refresh, in seconds. 0 turns the refresh off. Any other value must be at least 10: each refresh reads every state from HA. A value that is not a number, or that is between 0 and 10, stops the app at start with a configuration error. |

`states.report_refresh_seconds` is an app option (`hagent/config.yaml`), not
a setting of the Settings page. A refresh that fails logs a warning the
first time, then again after 2, 4, 8 and more failures in a row. The first
refresh that works after failures logs one line.

### Output files of the data tools

These tools take an optional `output_file` argument, a workspace path:
`ha.get_history`, `ha.get_statistics`, `memory.search`,
`memory.read_turn`, `memory.rule_stats`, `knowledge.read` and
`knowledge.list`. `memory.export_invocations` needs it. With
`output_file`, the tool writes its full result to the workspace and returns
only a summary to the model. The result data never goes into the prompt.

The extension of `output_file` selects the format:

| Tool | Formats | Content |
|---|---|---|
| `ha.get_history` | `.csv`, `.json` | One row for each state: `entity_id`, `state`, `last_changed`, `last_updated` (ISO 8601, UTC). |
| `ha.get_statistics` | `.csv`, `.json` | One row for each period: `statistic_id`, `start`, `end`, and the HA values (`mean`, `min`, `max`, `sum`, `state`, `change`). |
| `memory.search` | `.csv`, `.json` | One row for each hit. |
| `memory.read_turn` | `.json` | The whole turn. Tool results are not clipped. |
| `memory.rule_stats` | `.json` | The statistics of each rule version, or the rule coverage of the agent without `rule_id`. |
| `memory.export_invocations` | `.csv`, `.json` | One row for each invocation of the agent in the time range, with `source`, the times, `input`, `result`, `status`, `path`, `coalesced_into`, `cost_usd` and `tool_calls`. Test invocations and coalesced invocations (task-57) are left out: the invocation that answered holds their data. |
| `knowledge.read` | any | The whole content of the item, as it is. An uploaded CSV file stays a CSV file. `section` is not permitted with `output_file`. |
| `knowledge.list` | `.csv`, `.json` | One row for each store or item. |

In a CSV file, a nested value goes into its cell as JSON text. The summary
holds `output_file`, `format`, `bytes`, `rows`, `columns` or `keys`,
`time_range` (`start` and `end`, or `null`), `written` and
`workspace_used_bytes`. If the write evicted files, it also holds
`evicted` and `evicted_count`.

Each tool keeps its scope check. The tool checks `output_file` only after
the scope check: the kind of the agent, the format, then the `workspace`
tool group (`workspace_off`), then the path on disk (`workspace_path`).

A code agent has no analysis workspace. So each tool refuses
`output_file` for a code agent with `output_file_retired`, also when
`tools.workspace` is on. The refusal reads no data. Its message names the
tree tools: `write_file` and `edit_file` in the conversation, and
`hagent.files.write_atomic` in code. The workspace tools refuse a code
agent with `unavailable`. A denied call
writes no file and never reaches HA or the store. A test invocation (dry
run) writes no file: the summary then has `written: false`.

### Workspace tools

The `workspace` tool group has these tools. The scope is the workspace of
the invocation agent. No tool takes an agent ID.

| Tool | Writes | Content |
|---|---|---|
| `workspace.list` | no | The entries, the used bytes and the quota. |
| `workspace.read` | no | At most `max_bytes` bytes (default 20,000, at most 100,000) from `offset` (at most 104,857,600,000, the highest quota). A clipped read ends at a line break and gives `next_offset`. |
| `workspace.delete` | yes | Delete a file, a symlink or a folder with its content. |
| `workspace.copy` | yes | Copy a file to another workspace path, in parts of 1 MiB. The quota and the entry limit apply. With eviction `lru`, the result lists the evicted files (`evicted`, `evicted_count`); the source never goes. |
| `workspace.pin` | yes | Pin an existing file or folder, so that eviction never removes it. At most 100 pins. A path under `keep/` is pinned already. |
| `workspace.unpin` | yes | Remove a path from the pin list. Paths under `keep/` stay pinned. |
| `workspace.clear` | yes | Delete every entry of the workspace. For example after a sandbox run that passed the quota or the entry limit. |
| `workspace.save_to_store` | yes | Save a UTF-8 text file of at most 200,000 characters to a knowledge store, as `knowledge.write` with mode `create` or `append`. It needs a `read_write` attachment and the `knowledge` tool group. The check reads the file. The request holds `content_sha256` and `content_chars` of the text, and the call writes that text. If the file changes during an approval, the call fails with `approval_stale`. |

### Large tool results

Design section 13.6 describes this behaviour. Terms:

- **Hard limit**: `tool_result_max_chars` of the `turns` option section
  (default 8,000). The model never receives more characters of one tool
  result.
- **Threshold**: `tool_results.threshold_chars` of the definition, else the
  `tool_result_threshold_chars` setting (default 4,000). The hard limit
  caps it.
- **Result file**: `tool-results/<turn ID>/<tool>-<tool call ID>.json` in
  the workspace of the agent. It holds the full result as indented JSON.

When a tool result is larger than the threshold, the app writes the result
file and gives the model a header and a summary. The file is indented JSON,
ASCII only. Before each write, the app deletes result folders of turns
older than the retention days. Result files are part of the workspace
eviction (see "Eviction"): a write that does not fit evicts the least
recently used files, and the header names them. The folder of the current
turn stays. With eviction `off` only, the app also deletes the oldest
result folders until the result files fit in `tool_result_quota_share` of
the quota (`turns` option, default 0.25), and a larger file is not written
(`result_share`). The option stays valid for existing `options.json`
files; with `lru` it has no effect. The compaction record of a cut has
`evicted` and `evicted_count`. The header
quotes and clips each key, and the summary is between two lines with a
random marker. A failed tool call keeps its error code in the header and
gets no summary. The summary run counts toward `budget.max_tokens` of the
turn; when the turn has no room, the app uses the structural summary. The header holds the file
path, the size in characters and the structure. The summary model of the
definition writes the summary. The provider call has the purpose
`tool_summary` and counts against the agent budget. If the call fails or the
budget refuses it, the app writes a structural summary (shape, keys, first
and last items) without a model call. The workspace quota applies to the
result file. When the quota is full, the model gets the start and the end
of the result up to the hard limit, with a note that says why.

Each model tool with a plain object schema has an optional reserved
argument `result_mode`. The app removes it before the tool runs. The tool
call record stores the executed arguments, and the compaction record holds
the mode. No hagent tool uses this name for its own argument.

| `result_mode` | What the model receives |
|---|---|
| `auto` (default) | The definition applies: a summary over the threshold, or, with `tool_results.summaries` off, the same as `full`. |
| `full` | The result as it is, up to the hard limit. A larger result goes to the result file, and the model gets the start and the end up to the hard limit. |
| `file` | Always the result file, the header and a short preview. No summary. |

A test invocation (dry run) writes no result file: the model gets the
summary or the preview without a path. An agent reads a result file with
`workspace.read`. The header gives a `max_bytes` value that keeps each page
inside the hard limit. A `workspace.read`
result never gets a summary: the app cuts it at the hard limit. An agent
without the `workspace` tool group gets the file too, and the header says
that it cannot read it. `output_file` (see above) is different: the agent
chooses the path and the format, and the data never goes into the prompt.

**Early collapse.** With `tool_results.collapse` on (the default), each
tool result goes in full to the first model request after it arrives.
When it is no longer one of the `tool_results.keep_full` newest results,
later requests of the same turn carry its compact form. The compact form
starts with `[Earlier tool result, collapsed by the runtime.` and holds:

- the tool name and the arguments as sorted JSON, at most 300 characters;
- `ok` or the error code, and the size of the full result;
- for a result with a result file: the file path and the `workspace.read`
  hint;
- the summary block of a large result with the same marker lines, else
  the first 500 characters of the result. A result without a result file
  says that only the start is kept.

A result collapses once and never changes again. With `keep_full` 1, the
messages of each request are a byte-identical prefix of the next request,
apart from the newest step. A result whose compact form is not shorter
stays as it is. The results of the newest step stay in full, also when the
step made more parallel calls than `keep_full`. The trace keeps the full
results.

## Code sandbox

Design section 19.1 describes the sandbox. Terms:

- **Sandbox**: a set of Linux namespaces with its own file system view.
  bwrap (bubblewrap) makes it for each run.
- **Sandbox root file system**: the read-only tree at `/opt/sandbox-root`
  in the app image. It holds bash, coreutils, Python 3, pandas, numpy and
  scipy.
- **Probe**: one tiny command that the app runs in the sandbox at start.
  Its result tells whether the sandbox works on this system.
- **Scratch folder**: a new empty folder for one run of a rule script. The
  app deletes it after the run.

A rule with a python action (design section 10.8) runs its script in the
sandbox too, in a scratch folder, not in the agent workspace. Such a run
is not a tool call: it has no audit row and does not count towards
`runs_per_turn`. Its time limits default to 10 s.

### Sandbox status

`GET api/sandbox` returns the result of the last probe and the default
limits:

```json
{
  "available": true,
  "reason": null,
  "checked_at": "2026-11-22T04:00:00+00:00",
  "mode": "isolated_uid",
  "rootfs": "/opt/sandbox-root",
  "limits": {"cpu_seconds": 30, "wall_seconds": 60, "memory_mb": 1024,
             "processes": 48, "run_memory_mb": 2048, "output_kb": 32,
             "runs_per_turn": 1000},
  "min_free_disk_mb": 1024,
  "memory_guard": {"min_available_mb": 256, "pressure_percent": 20,
                   "stops": 0, "available_mb": 5222,
                   "pressure_now_percent": 0.4}
}
```

`reason` says why the sandbox does not work, for example a missing program
or a bwrap error. `mode` is `isolated_uid` when the app runs as root and
each workspace has its own user, or `same_uid` in a development run
without root. Without root the sandbox is available only when the
environment variable `HAGENT_SANDBOX_SAME_UID` is `1` (development only).
`limits` holds the `sandbox_limits` setting, with the built-in default for
each value that the setting does not set. `min_free_disk_mb` is the
`sandbox_min_free_disk_mb` setting or its default. `memory_guard` holds
the thresholds of the host memory guard (the `sandbox_memory_guard`
setting with its defaults) and the count of runs that it stopped since
the start of the app (TASK-189). `available_mb` and `pressure_now_percent`
are the last reading of the guard (TASK-231.1): the available memory of
the host in MiB and the memory pressure (`full avg10`, percent). The guard
reads them each second. Each is `null` when no current reading exists:
before the first reading, after a failed read, after the guard stops, and
when the last reading is older than 3 s. `pressure_now_percent` is also
`null` on a host with no PSI file. The System health page shows them.

`POST api/sandbox/probe` runs the probe again and returns the same object.

### `sandbox.run`

The `sandbox` tool group has one tool. The scope is the workspace of the
invocation agent.

| Argument | Value | Notes |
|---|---|---|
| `language` | `bash` or `python` | |
| `code` | text | 1 to 100,000 characters, not blank. |

The tool writes (a test invocation runs no code) and the audit log records
each permitted run with its code and limits. The check, in order: the
`workspace` tool group (`workspace_off`), the runs of the turn
(`sandbox_run_limit`), the probe (`unavailable`, with the probe reason),
and the quota (`workspace_quota`). A code agent has no analysis workspace,
so its call fails with `unavailable` and starts no run. When the run
starts, the entry limit (`workspace_entries`) and the free space of the
data folder (`disk_space`) apply too. A run that waits for another run of
the same outer UID for its whole wall time fails with `sandbox_busy` (see
"One run at a time for each outer UID").

The result:

```json
{
  "exit_code": 0,
  "stdout": "rows 3\n",
  "stderr": "",
  "stdout_bytes": 7,
  "stderr_bytes": 0,
  "stdout_truncated": false,
  "stderr_truncated": false,
  "seconds": 0.452,
  "limit": null,
  "limit_hint": null,
  "changed": {"created": [{"path": "out/plot.png", "kind": "file",
                           "size": 20811}],
              "modified": [], "deleted": [], "truncated": false},
  "used_bytes": 51234,
  "quota_bytes": 104857600,
  "notes": []
}
```

`exit_code` is 128 plus the signal number when a signal stopped the code.
`limit` names the limit that stopped the run, or is `null`. Only a kernel
signal or the app sets it:

| `limit` | Cause |
|---|---|
| `cpu_time` | The CPU time limit of a process (SIGXCPU). |
| `file_size` | A file reached the file size limit (SIGXFSZ). Python ignores this signal and gets an error instead (see `limit_hint`). |
| `wall_time` | The wall time limit. The app stops every process of the run. |
| `memory` | The private memory (in RAM and in swap) of the processes of the run passed `run_memory_mb`. A sampler thread of the app checks it every 0.1 s and stops the run. |
| `output` | More output than the output limit. The app stops the run. |
| `workspace_quota` | The workspace passed its quota during or after the run. |
| `workspace_entries` | The workspace passed its entry limit during or after the run. |
| `disk_space` | The data folder had less free space than `sandbox_min_free_disk_mb`. |
| `killed` | SIGKILL: the CPU hard limit or the kernel OOM killer. |
| `host_memory` | The host memory guard stopped the run: the host was short of memory, and this run used the most private memory of the guarded runs (TASK-189, see "Host memory guard"). |

`limit_hint` is `memory`, `processes` or `file_size` when a failed run has
the matching error text (for example `MemoryError`). The `processes` text
also covers a thread pool that cannot start a thread ("can't spawn ...
thread", "Resource temporarily unavailable (os error 11)"). These limits
make a system call fail; they do not stop the run. The code can write any text,
so `limit_hint` is only a hint. The texts include "fork: retry: Resource
temporarily unavailable", `BlockingIOError`, "failed to spawn thread"
(Rust), "pthread_create failed" (OpenBLAS) and "can't start new thread"
(Python). The texts of a failed spawn ("fork: ... Resource temporarily
unavailable", "failed to spawn thread", "can't spawn ... thread",
"pthread_create failed", "can't start new thread") also count for a run
with exit code 0, because a shell or a test runner goes on after a failed
fork. The general EAGAIN texts (`BlockingIOError`, "os error 11",
`WouldBlock`) count only for a failed run: non-blocking I/O writes them
in a run that works. A `limit` that stopped the run names the cause, so
`limit_hint` is then null. The exception is `workspace_quota` (TASK-217).
The quota watch counts disk blocks, but the file size limit counts bytes.
So a write can fail at the file size limit first, and the watch can then
stop the run. `limit_hint` then keeps `file_size`.

**Limit notes** (TASK-187). A run that hit a limit has one note in `notes`
for it. The wording of each note is constant; only the values change. The
note names the limit, its setting and value, the peak use that the app
saw (when a sample ran), and what the code can change. A note from
`limit_hint` says "from the error text" and "probably". Examples:

```text
limit processes (from the error text): the run probably reached its task limit of 48 tasks (sandbox.processes; each thread counts as a task), plus room for 35 tasks of other processes of this agent; the most tasks seen: 41. Run fewer commands or workers at once, or start fewer threads (for example rg -j 2, pytest -n 2).
limit memory: the processes of the run used more than 2048 MiB of private memory in RAM and swap (sandbox.run_memory_mb), so the run stopped; the most private memory seen: 2130 MiB. Process the data in parts, or run fewer processes at once.
limit cpu_time: a process used its CPU time of 30 s (sandbox.cpu_seconds), so it stopped. Do less work in one process, or split the work over more commands.
limit wall_time: the run passed its wall time of 60 s (sandbox.wall_seconds, or the shorter timeout of the call), so it stopped. Split long work into shorter commands.
limit output: the output passed 32 KiB on one stream (sandbox.output_kb), so the run stopped. Write large output to a file and read parts of it.
```

The notes for `file_size`, `killed` and `host_memory` have the same form.
The quota, entry and disk limits keep their own notes. The `run_command` tool of a
code agent puts each note after the error output, with the prefix
`[hagent]`.

The result of `code.test_invoke` (a one-off worker) has the same notes
(TASK-190). The worker names its limit as `timeout` (note `wall_time`),
`cpu_limit` or `start_cpu` (note `cpu_time`), `memory_limit`, `processes`
or `file_size` (the note of that limit with "from the error text": the
worker can also name these from its error output) or `host_memory`. The
memory note of a one-off worker names `sandbox.run_memory_mb`: the worker
is one process, and this value is its address space limit. Its process
note names `worker.processes`.

**Host memory guard** (TASK-189). The limits of one run cannot protect the
host when several runs go at once. A thread of the app reads the memory of
the host each second:

- **Available memory**: `MemAvailable` of `/proc/meminfo`.
- **Memory pressure**: the value `full avg10` of `/proc/pressure/memory`:
  the percentage of the last 10 s in which all busy tasks of the host
  waited for memory. A kernel without this file gives no value; the guard
  then uses the available memory only.

When the available memory is below `min_available_mb`, or the pressure is
above `pressure_percent` (the general setting `sandbox_memory_guard`), the
guard stops the guarded run with the most private memory (RssAnon plus
VmSwap of its processes). The run ends with the limit `host_memory` and a
note. The guarded runs are the workspace runs (`sandbox.run`), the
commands of a code agent and the one-off workers of `code.test_invoke`.
The guard never stops a live worker, a rule run, an environment check or
the probe: a stop there is the fault of the host, not of the code, but
would count as a failed invocation or rule. A run with less than 64 MiB
of private memory does not stop. After a stop, the guard waits at least
5 s. A second stop for pressure also needs one pressure reading below
the threshold since the last stop (also after a stop for low available
memory), because the 10 s average stays high for some seconds after a
stop.

**One run at a time for each outer UID** (TASK-187). RLIMIT_NPROC counts
every task of a UID. So the workspace runs, the scratch runs, the commands
of a code agent and the one-off workers of one UID take turns, and each
run gets its full task limit. A rule script runs on its own outer UID (the
key `<agent ID>/rule`), so a rule run never waits for a long
`sandbox.run` and never shares its task limit. A run waits at most its
wall time for its turn. Then it fails with the error code `sandbox_busy`:
`sandbox.run` and `run_command` return it as the error of the call,
`code.test_invoke` returns it as its error, and a rule declines. A run
that waited more than 1 s has the note "this run waited N s for another
run of this agent. The runs of one agent take turns, because they share
one task limit." A command of a code agent runs on the UID of the live
worker. Its task limit is `sandbox.processes` plus the full allowance of
the worker (`worker.processes` + 3). The worker gets `worker.processes` +
3 plus room for one command (`sandbox.processes` + 2). The app stops a
worker with more than `worker.processes` threads (`processes`), so the
worker cannot take the room of the command.

**Thread caps** (TASK-187). Each run has small thread pools:
`OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`,
`VECLIB_MAXIMUM_THREADS`, `NUMEXPR_NUM_THREADS` and `NUMEXPR_MAX_THREADS`
are 1; `RAYON_NUM_THREADS`, `POLARS_MAX_THREADS` and
`TOKIO_WORKER_THREADS` are 2. A command of a code agent also gets
`RIPGREP_CONFIG_PATH` with `--threads=2`. The code can set other values,
and `rg -j N` wins over the config file.

After a run that passes the quota or the entry limit, the run still
stops. With `workspace.eviction` `lru`, the app then evicts the least
recently used files until the workspace fits again. When the quota watch
stopped the run, the files that the run made or changed go first;
otherwise they go last. The result then has `evicted` (at most 50 paths)
and `evicted_count`, and `notes` says so. `changed` still lists the
changes of the run itself, and `used_bytes` is the use after the
eviction. With eviction `off`, or when eviction cannot free enough, the
files stay, and `notes` says so. New runs and tool writes then fail until
the agent deletes files (`workspace.delete` or `workspace.clear`). The changed-file
lists hold at most 200 entries each. A name that is not UTF-8 shows its
bytes as `\xNN` escapes.

Disk use: each entry (also a folder or a symlink, and the workspace folder
itself) counts for the quota with its size or its disk blocks, whichever
is larger. The seccomp filter refuses `fallocate` with a mode
other than 0. A file that the code deletes while it holds it open takes
space that no count sees. Its bound is the file size limit (the free
quota, at most 64 MiB) times 64 open files times the processes. The disk
guard checks the free space of the data folder every 0.1 s and stops the
run below `sandbox_min_free_disk_mb`. The code can pass the floor by
about the write rate of the medium times 0.1 to 0.4 s before the kill
(see design section 19.1 for measured values). `/dev` is read-only, and
`memfd_create` fails, because both would hold memory outside the memory
limits.

## HA catalogue

`GET api/ha/catalog`

Returns the HA entities, devices, areas, floors, labels, domains and
services, for the pickers of the UI. The endpoint is read-only. The app
sends only these fixed commands to HA: `config/entity_registry/list`,
`config/device_registry/list`, `config/area_registry/list`,
`config/floor_registry/list`, `config/label_registry/list` and
`get_services`. The app keeps their results for 30 seconds. The entity
states come from the state cache.

This endpoint is not an agent tool. Only the UI uses it.

```json
{
  "stale": false,
  "entities": [
    {"entity_id": "light.<room>", "name": "<name>", "domain": "light",
     "state": "on", "device_id": "<device ID>", "area_id": "<area ID>",
     "labels": ["<label ID>"], "disabled": false}
  ],
  "devices": [
    {"id": "<device ID>", "name": "<name>", "area_id": "<area ID>",
     "labels": []}
  ],
  "areas": [{"id": "<area ID>", "name": "<name>", "floor_id": "<floor ID>",
             "labels": ["<label ID>"]}],
  "floors": [{"id": "<floor ID>", "name": "<name>"}],
  "labels": [{"id": "<label ID>", "name": "<name>"}],
  "domains": ["light"],
  "services": ["light.turn_off", "light.turn_on"]
}
```

- `entities` holds each entity in the state cache, and each entity in the
  entity registry that has no state, for example a disabled entity. Such
  an entity has `state` set to `null`.
- `name` is the registry name, then the `friendly_name` attribute, then the
  original name, then the entity ID.
- `area_id` is the area of the entity, or else the area of its device.
- `labels` of an area are its HA labels. A label target holds the entities,
  the devices and the areas with the label. The /permissions panel of a
  machine agent uses them to show Control through a label (TASK-210.28).
- `stale` is true when the state cache may not match HA, or when a registry
  command failed. When HA is offline, the app returns the last data that it
  has. A list is empty if the app never received it.

### HA users

`GET api/ha/users` lists the HA users for the user picker of the pin
notices in the settings:

```json
{"source": "auth", "reason": null,
 "users": [
   {"id": "<HA user ID>", "name": "User A", "username": "a_user",
    "is_admin": true, "person": true}
 ]}
```

- The app sends the read command `config/auth/list` to HA. HA accepts it
  only from an administrator token. The list has the active users that HA
  did not create for itself. It holds no credentials or groups.
- If HA refuses the command or is offline, the app lists the users that
  `person` entities link to (`source` is `persons`). `username` and
  `is_admin` are then `null`, and `reason` says why.
- With no source, `source` is `null` and `users` is empty. The route does
  not fail because of HA.
- `person` is `true` when a `person` entity links the user. A pin notice
  finds the phones of a user only through that entity (see "Phones of a
  user"). The UI offers only these users, so it does not offer the account
  of a service or of an integration.

### Notify services

`GET api/ha/notify-services` lists the notify services of HA for the same
picker (TASK-231.4):

```json
{"stale": false, "services": ["notify.mobile_app_<device>"]}
```

- The list leaves out `notify.send_message`: that service needs a notify
  entity, so a pin notice cannot use it.
- `stale` is true when a command to HA failed or HA is offline. The app
  then returns the last list that it has.

## Knowledge stores

These routes manage knowledge stores, their files and their documents
(design section 13.4). Task-20 builds the UI screens for them.

Terms:

- **Store**: a named collection of text. Each pipeline agent has a private
  store. The user creates shared stores. An agent definition attaches stores
  in `knowledge` (see "Knowledge attachments").
- **Type of a store**: the agent kind that can use the store, `pipeline` or
  `code` (TASK-231.6). Agents of two kinds never share a store. Each type
  has its own embedding model. Machine agents have no stores.
- **File**: Markdown text that agents and the user write. `MAIN.md` is the
  main file of a store.
- **Document**: a file that the user uploads. The app extracts its text,
  splits it into passages and indexes it. Agents cannot change documents.
- **Item**: a file or a document. Files and documents share one path
  namespace in a store.
- **Path**: the name of an item. A path uses letters, digits, `_`, `-`,
  `.`, space and `/`. It has no empty, `.` or `..` parts. Paths do not
  depend on case. In a URL, encode each part of the path.
- **Item version**: a number that grows by one on each change of an item,
  also on a delete. A write names the version that the writer read
  (`base_version`). If the item changed since, the write fails with 409
  `version_conflict`.
- **Size**: the UTF-8 bytes of the text of all items in a store. The size
  limit of a store is 1000 bytes to 1000000000 bytes. The default is
  1000000 bytes. The option `knowledge.default_size_limit` changes the
  default for stores that this API creates. A private store that the app
  creates with an agent starts with 1000000 bytes. The user can change the
  limit of each store.

Errors of all knowledge routes: 404 `not_found`, 503 `not_ready`. A route
that takes a kind gives 400 `invalid_query` for an unknown kind, and 422
`stores_not_supported` for a kind with no stores (`machine`).

### Store object

```json
{
  "id": "<store ID>", "name": "heating",
  "description": "Facts about the heating system.",
  "private": false, "builtin": false, "owner_agent_id": null,
  "agent_kind": "code", "copy_of": null,
  "size_limit": 1000000, "size": 5120, "files": 3, "documents": 1,
  "created_at": "<time>", "updated_at": "<time>",
  "attached": [
    {"agent_id": "<agent ID>", "agent_name": "Heating",
     "access": "read_write", "inject_main": false}
  ]
}
```

`attached` lists each live agent whose current definition attaches the
store. A store with `private` true is the private store of
`owner_agent_id`.

`agent_kind` is the type of the store. `copy_of` is the ID of the original
when the store is a copy. The upgrade to TASK-231.6 makes a copy of each
store that agents of two kinds attach: the code agents keep the original,
and the pipeline agents get the copy. The two stores do not stay equal. The
original can be deleted, and `copy_of` then names no store.

A store with `builtin` true is a **built-in store**: the app writes its
content itself on each start. The reference store (`hagent-reference`) is
the only one. Each type has its own reference store, with the same text. An
agent can attach the one of its type with `read` access. It holds documents with
reference text from the documents of the installed app version (design
section 7.3). People and agents can read and search it. Each change fails
with 409 `builtin_store`: a file write, an upload, a delete of an item or
of the store, a restore, and a change of the name, description, size
limit or type. The `manage` change tools refuse it too.

### List stores

`GET api/knowledge/stores` returns `{"stores": [<store>, ...]}`, sorted by
name. With `?kind=<kind>`, it returns the stores of that type only.

### Create a store

`POST api/knowledge/stores` with
`{"name": "heating", "agent_kind": "code", "description": "...",
"size_limit": 1000000}`. `agent_kind` is the type of the store.
`description` and `size_limit` are optional. The response is 201 with the
store. A name has 1 to 64 letters, digits, `_` or `-`, and starts with a
letter or a digit.

Errors: 409 `name_conflict` (the type has a store with this name; names do
not depend on case), 422 `invalid_name`, 422 `invalid_size_limit`.

### Read, edit and delete a store

- `GET api/knowledge/stores/{store_id}` returns the store.
- `PATCH api/knowledge/stores/{store_id}` with any of `name`,
  `description`, `size_limit` and `agent_kind`. It returns the store. One
  request is one change: when the app refuses a field, it saves no field. A
  size limit below the current size fails with 409 `size_limit`. A name that
  the type of the store has already fails with 409 `name_conflict`.

  `agent_kind` gives the store to another type. `name_conflict` then looks at
  the stores of the new type. The request fails with 409 `store_in_use` while
  a live agent attaches the store, or while the store is the private store of
  a live agent. When texts of the store have no vector of the embedding model
  of the new type, it fails with 409 `reindex_confirm_required` until
  `confirm_estimate` is in the body and covers the cost. `details` is then the
  estimate (see "Embedding model of an agent type"). The app checks the other
  fields first.
- `DELETE api/knowledge/stores/{store_id}` deletes the store, its items,
  their history and their index entries. It returns
  `{"deleted": "<store ID>"}`. It fails with 409 `store_in_use` while a
  live agent attaches the store, or while the store is the private store
  of a live agent. `details.agent_ids` lists the agents. Detach the store
  first, or delete the agent with its private store.

  The delete marks the store (TASK-221). From the response on, no route
  and no tool finds the store, and its name is free for a new store. A
  background prune then removes the items, the history and the index
  entries in short batches, and last the store row. The prune starts about
  2 seconds after the delete. After a restart it continues.

To attach a store to an agent, edit the agent definition (`knowledge`).

### List items

`GET api/knowledge/stores/{store_id}/items` returns the items, sorted by
path:

```json
{"items": [
  {"path": "MAIN.md", "kind": "file", "version": 4, "size": 812,
   "updated_at": "<time>", "updated_by_agent_id": "<agent ID or null>"},
  {"path": "boiler.pdf", "kind": "document", "version": 1, "size": 40210,
   "updated_at": "<time>", "updated_by_agent_id": null,
   "media_type": "application/pdf", "pages": 24}
]}
```

`updated_by_agent_id` is `null` for a change by the user.

This route lists every item of the store. The store view of the UI uses
the folder route below instead.

### List one folder of a store

`GET api/knowledge/stores/{store_id}/folders` lists the top folder of a
store. `GET api/knowledge/stores/{store_id}/folders/{path}` lists one
folder below it. Encode each part of the path.

Terms:

- **Folder**: the part of an item path before a `/`. A store has no
  folder objects. The app finds the folders in the item paths, so a folder
  exists while an item path passes through it.

The listing is not recursive: it gives the direct entries of the folder
only.

```json
{
  "path": "rooms",
  "entries": [
    {"name": "upstairs", "path": "rooms/upstairs", "kind": "dir",
     "size": 0, "version": null, "updated_at": "<time>",
     "updated_by_agent_id": null, "entries": 4, "total_bytes": 2210},
    {"name": "kitchen.md", "path": "rooms/kitchen.md", "kind": "file",
     "version": 3, "size": 812, "updated_at": "<time>",
     "updated_by_agent_id": "<agent ID or null>"},
    {"name": "boiler.pdf", "path": "rooms/boiler.pdf", "kind": "document",
     "version": 1, "size": 40210, "updated_at": "<time>",
     "updated_by_agent_id": null, "media_type": "application/pdf",
     "pages": 24}
  ],
  "count": 3,
  "folders": 1,
  "items": 6,
  "offset": 0,
  "limit": 200,
  "sort": "name",
  "order": "asc",
  "truncated": false,
  "next_offset": null
}
```

Query parameters:

| Parameter | Default | Meaning |
|---|---|---|
| `sort` | `name` | `name` (no case), `kind`, `size`, `version`, `updated` or `updated_by`. A folder sorts by its `total_bytes`, with version 0 and no author. `updated_by` puts the changes of the user before the changes of agents, then sorts by name. |
| `order` | `asc` | `asc` or `desc`. |
| `offset` | 0 | The first entry of the page. |
| `limit` | 200 | The most entries of the page, 1 to 1000. |

Folders come first in each order. The name is the second sort key. The
app sorts all entries of the folder before it cuts the page, so each page
keeps the order. `count` is the number of direct entries, and `folders`
is the number of folders among them. `items` is the number of items below
the folder at all depths. `truncated` is `true` when entries follow the
page, and `next_offset` is then the `offset` of the next page.

A folder entry has `entries`, the number of items below it at all depths,
`total_bytes`, the size of these items, and `updated_at`, the newest
change below it. A file entry and a document entry have the fields of
"List items" and `name`.

Paths do not depend on case. So `Notes/a.md` and `notes/b.md` are in one
folder. The first path in path order gives the name of the folder. A file
can have the name of a folder, for example `notes` next to
`notes/b.md`: the listing then has both entries.

A folder that no item path passes through gives an empty list, not an
error. Each request reads the metadata of every item below the folder
(design section 13.4). Errors: 422 `invalid_path`, 400 `invalid_query`, 404 `not_found`
for an unknown store.

### Read an item

`GET api/knowledge/stores/{store_id}/items/{path}` returns the item fields
and its text in `content`. The optional query `section` selects a part:

- a heading, for example `section=Pressure`;
- a page of a document, for example `section=page 3`;
- a part of a large item, for example `section=part 2`.

An item with more than 20000 characters returns `part 1` when the request
names no section. A part response adds `part`, `parts` and
`next_section`.

Each response of this route has `outline`: the headings of a file, or
the headings and pages of a document, at most 200 entries. Each entry has
`heading`, `page` or both. Give `page <page>` as `section` to read a
page. Give a heading as `heading` (for example `heading=Pressure`) to read
that heading. `heading` never reads a part or a page, also when the
heading is `Part 2`. When the request has `heading`, the app ignores
`section`. The `knowledge.read` tool of the agents
returns the outline only in a part response.

### Write a file

`PUT api/knowledge/stores/{store_id}/files/{path}` with
`{"content": "<Markdown>", "base_version": 3}` writes the whole text of a
file. Omit `base_version` to create a new file. It returns
`{"store_id": "...", "path": "...", "version": 4, "size": 120}`.

Errors: 409 `version_conflict` (`details.version` is the current version),
409 `version_required`, 409 `document_read_only` (the path is a document),
413 `size_limit`, 422 `invalid_path`.

### Delete an item

`DELETE api/knowledge/stores/{store_id}/items/{path}` deletes a file or a
document. The optional query `base_version` checks the version. The
response has the version of the delete. The history keeps earlier
versions, so the user can restore a deleted file. The retention limits in
"Change history and restore" apply.

### Change history and restore

- `GET api/knowledge/stores/{store_id}/history/{path}` returns
  `{"versions": [...]}`, newest first. Each version has `version`, `kind`,
  `change` (`create`, `append`, `replace`, `put`, `delete`, `upload` or
  `restore <version>`; `replace` is also a new document upload),
  `deleted`, `author` (`agent` or
  `user`), `author_agent_id`, `size` and `created_at`.
- `GET api/knowledge/stores/{store_id}/history/{path}?version=3` returns
  one version with its text in `content`. Document versions and deletes
  have `content` set to `null`.
- `POST api/knowledge/stores/{store_id}/restore` with
  `{"path": "rooms.md", "version": 3, "base_version": 5}` writes the text
  of version 3 as a new version. `base_version` is optional. It returns
  the same object as "Write a file". Only file versions with text can be
  restored: other versions fail with 409 `not_restorable`.

Retention: the app deletes old versions after each change. It keeps the
newest version of each path, and at most 50 versions of one path. The text
of the earlier versions of a store stays in total at or below the store
size limit. The app deletes the oldest versions first. A version number is
never used twice.

### Upload a document

`POST api/knowledge/stores/{store_id}/documents?name=<file name>` uploads a
document. The body is the raw file, not a form. The `Content-Type` header,
or else the file extension, gives the type:

| Type | Content type | Extensions |
|---|---|---|
| PDF with a text layer | `application/pdf` | `.pdf` |
| Markdown | `text/markdown` | `.md`, `.markdown` |
| Plain text | `text/plain` | `.txt`, `.text` |
| HTML | `text/html` | `.html`, `.htm` |

The app changes characters that a path cannot hold to `_`, for example
`Manual (2019).pdf` becomes `Manual _2019_.pdf`. The response is 201:

```json
{"store_id": "...", "path": "Manual _2019_.pdf", "version": 1,
 "size": 40210, "media_type": "application/pdf", "pages": 24,
 "sections": 22, "passages": 61}
```

`PUT api/knowledge/stores/{store_id}/documents/{path}` replaces a document
with a new upload. The response is 200 with the same object.

The upload limit is 25000000 bytes (option `knowledge.max_upload_bytes`).

Errors: 409 `document_exists` (use PUT), 409 `path_in_use` (a file uses
the path), 413 `upload_too_large`, 413 `size_limit`, 415
`unsupported_document`, 422 `extract_failed` (for example a PDF with no
text layer).

### Search

`GET api/knowledge/search?q=<text>&store_id=<ID>&limit=10` runs the hybrid
search of `knowledge.search`. Repeat `store_id` to name several stores.
With no `store_id`, it searches all stores of the type `kind`
(`&kind=<kind>`). One search uses one embedding model, so it covers the
stores of one type only. With no `kind`, all named stores must have the same
type. Otherwise the route fails with 400 `kind_required`. Named stores that
do not exist, or that have another type than `kind`, are left out. When no
store is left, the route fails with 404 `not_found`. `limit` is 1 to 50.
The embedding of the query counts in the budget of the type.

```json
{"mode": "hybrid", "fallback_reason": null,
 "results": [
   {"collection": "knowledge", "store_id": "...", "source_id": "boiler.pdf",
    "title": "boiler.pdf", "page": 12, "heading": "Pressure",
    "text": "...", "score": 0.0325, "matched": ["keyword", "vector"]}
 ]}
```

`mode` is `keyword` when the search could not use vectors.
`fallback_reason` then says why: sqlite-vec did not load, no embedding
model is set, or the embedding provider failed.

### Status

`GET api/knowledge/status?kind=<kind>` returns the state of the search index
of one agent type. With no `kind`, it fails with 400 `kind_required`.

```json
{"kind": "code", "search_mode": "hybrid", "fallback_reason": null,
 "sqlite_vec": true,
 "embedding": {"provider": "openai", "model": "text-embedding-3-small",
               "dimensions": null},
 "search_embedding": {"provider": "openai",
                      "model": "text-embedding-3-small", "dimensions": null},
 "pending_embeddings": 0, "last_error": null,
 "budget_skipped_agents": ["<agent ID>"],
 "budget_skipped_texts": [{"agent_id": "<agent ID>", "texts": 12}],
 "entity_catalog": 214}
```

`embedding` is the chosen model, or `null` when vector search is off.
`search_embedding` is the model that the search uses. After a change of the
model, it stays the old model until each text has a vector of the new one.
A text of an agent in `budget_skipped_agents` does not count for this.
`search_mode` and `fallback_reason` are about the model that the search uses.
The last search that asked the provider for a vector decides them. With no
such search, the last error of the queue for that model decides.
`last_error` is the last error of the queue, also when the search still works
with the old model. It is `null` after a batch that worked.
`pending_embeddings` is the number of texts of the type that wait for a
vector: the texts of its stores, the history of its agents and, while the
type has a live agent, the entity catalogue and its reference store.
`budget_skipped_agents` lists the agents whose budget refused the
embeddings of their text. `budget_skipped_texts` gives the number of their
texts with no vector. The app keeps the vectors of the old model while an
agent is in this list. A refusal that only the open reservations of other
calls cause is not in the list: the search then stays on the old model until
the next try. The app embeds the other texts of the type first,
and tries these agents again later. This does not change `search_mode`. A
spent budget, a missing key or a provider error of one type does not stop
the other type. A slow provider call of one type can delay the other type
when both use the same model: the second queue waits for the call, so that
the app does not pay two times for an equal text. The delay of one call ends
at the HTTP timeout of 60 seconds.
After a failed try, the queue waits `embed_retry_seconds`. Each failed try
that cost money (a bad response) makes the next wait two times longer, up to
one hour. Other errors keep the normal wait. A change of the settings or of
the model and a new budget day end the wait. A search that works with the
chosen model ends it too, and clears `last_error`. When the next try costs
money and fails again, later searches do not end the wait.
`entity_catalog` is the number of HA entities in the search index.

### Skills

The skill library (design section 13.7). A **skill** is a named, versioned
document of instructions in the Agent Skills format: a `SKILL.md` file with
a YAML front matter (`name`, `description`) and optional other text files.
A **shared skill** belongs to the operator. An **agent skill** belongs to
the agent that wrote it with `skill.write`. Only the operator uses these
routes. Changes publish events with the topic `skills`.

### Skill object

```json
{
  "id": "<32 hex>",
  "name": "heating-guide",
  "owner_agent_id": null,
  "shared": true,
  "source": {
    "kind": "git",
    "url": "https://git.example.org/team/skills.git",
    "ref": "v1",
    "path": "skills/heating-guide",
    "pin": "<commit SHA>"
  },
  "promoted_from": null,
  "version": 2,
  "description": "How to plan heating.",
  "size": 2048,
  "sha256": "<hex>",
  "created_at": "2026-11-23T10:00:00+00:00",
  "updated_at": "2026-11-23T11:00:00+00:00"
}
```

- `owner_agent_id`: the agent that owns the skill, or `null` for a shared
  skill.
- `source.kind`: `operator`, `url`, `git` or `agent`. `pin` is the commit
  SHA of a Git import or the SHA-256 hash of a URL download.
- `promoted_from`: the agent that wrote a skill that the operator promoted.

A **version** has `version`, `description`, `sha256`, `size`,
`author_agent_id` (`null` for the operator), `source_pin`, `note`,
`created_at` and `files` (the paths). A full version also has `skill_id`,
`text` (the `SKILL.md` text), `file_text` (path to text) and `extra` (the
optional front matter fields).

Limits: `SKILL.md` at most 64 KiB, at most 50 other files of at most
256 KiB, at most 1 MiB in total. A file path uses letters, digits, `_`,
`-`, `.` and `/`, with no empty, `.` or `..` parts, and has at most 10
parts.

### List skills

`GET api/skills` returns `{"skills": [skill, ...]}`, sorted by name.
`?owner=shared` lists the shared skills. `?owner=<agent ID>` lists the
skills of one agent.

### Create a skill

`POST api/skills` with `{"text": "<SKILL.md>", "files": {"path": "text"},
"note": "..."}` creates a shared skill with the source `operator`. `files`
and `note` are optional. It returns 201 with the skill detail (see "Read a
skill"). A shared skill with the same name fails with 409 `name_taken`. An
invalid skill fails with 422 `invalid_skill` or `invalid_path`, or 413
`too_large`. The name of a skill that the app ships fails with 409
`name_taken` too.

### Find a skill

`GET api/skills/find?q=<text>` searches the skill library, the shared skills
and GitHub (TASK-230). `q` is search words, or the URL of a public GitHub
repository or of a folder in it. The route saves nothing.

```json
{
  "results": [
    {"name": "charts", "description": "Draw charts.", "source": "github",
     "state": "available", "skill_id": null,
     "url": "https://github.com/example/skills", "ref": "HEAD",
     "path": "skills/charts"}
  ],
  "notice": null
}
```

- `source`: `library` (a skill that the app ships), `installed` (a shared
  skill) or `github`.
- `state`: `available`, `installed`, or `name_taken` (another skill of the
  app has the name, so an install fails).
- `skill_id`: the ID of the shared skill with this name, or `null`.
- `url`, `ref`, `path`: the body of the import. `path` is `null` for the
  top folder.
- `notice`: `null`, or `{"code", "message", "retry_at"}`. A problem of
  GitHub does not fail the request: the answer is 200 with the skills that
  the app found. The codes are `rate_limited` (`retry_at` gives the time
  when GitHub answers again), `more_skills` (the place has more skills than
  the list), `timeout` (a part of GitHub did not answer in time, so skills
  can be missing), `too_large` (GitHub gives only a part of the file list of
  the repository), `invalid_url`, `invalid_ref`, `invalid_path`, `no_skill`,
  `source_not_found` and the fetch errors below.

These URL forms work: `github.com/<owner>/<repository>`, the same with
`/tree/<ref>/<folder>`, `/blob/<ref>/<folder>/SKILL.md` or
`/raw/<ref>/<folder>/SKILL.md`, and the address
`raw.githubusercontent.com/<owner>/<repository>/<ref>/<folder>/SKILL.md`. The
ref is a name, `refs/heads/<name>` or `refs/tags/<name>`. The name is one
path part: a branch with a `/` in its name does not work. The app sends no request to GitHub for words that are all
shorter than 3 characters. `q` with more than 500 characters fails with 422
`invalid_query`.

### Import a skill

`POST api/skills/import` with:

| Field | Content |
|---|---|
| `kind` | `github`, `url` or `git`. |
| `url` | An HTTPS URL. For `github`: the repository. For `url`: a `SKILL.md` file, a zip archive or a gzip-compressed tar archive. For `git`: the repository. |
| `ref` | A branch, a tag or a commit. Needed for `git`. Optional for `github`: the default branch. |
| `path` | Optional. The folder of the skill in the archive or the repository. Empty for `url` and `git`: the folder of the only `SKILL.md`. Empty for `github`: the top folder. |
| `dry_run` | Optional. `true` fetches and checks the skill and saves nothing. |
| `commit`, `sha256` | `source.pin` and `sha256` of the dry run. Needed for `github`, else 422 `preview_needed`. The import then saves this content only, or it fails with 409 `content_changed`. |

It returns 201 with `{"skill": skill, "changed": true, "skipped": [path,
...]}`. `skipped` lists the files that the import did not keep: links,
unsafe paths, files that are not UTF-8 text and files over the file limit.
A dry run returns 200 with `{"dry_run": true, "name", "description",
"text", "files", "file_text", "size", "sha256", "skipped", "source",
"commit_link", "model_invocable", "warnings", "changed"}`.

- `file_text`: the text of each file by path. `sha256`: the hash of the
  whole skill.
- `commit_link`: true when `ref` is a commit. GitHub shows a commit of a
  fork under the address of the first repository.
- `model_invocable`: false when the skill sets `disable-model-invocation`. No
  code agent can load it. An install works.
- `warnings`: `[{"file", "threats"}]`, the files with text that looks like
  an attack on an agent.
- `changed`: false when an update has the content of the current version.

A skill from GitHub gets `source.kind` `git`. The app sends its requests to
`api.github.com` and `raw.githubusercontent.com` only.
`source.ref` is a label: the app stores the ref of the request and does not
check that it named the commit. `source.pin` is the commit of the content.
A preview or an install that takes more than 45 seconds fails with 502
`timeout`.

The fetch refuses a host that is not a public address, a host name with
characters other than ASCII letters, digits, hyphens and dots (use the
punycode form), a URL with a user name or password, and a scheme other
than HTTPS. Errors: 422
`invalid_url`, `invalid_ref`, `invalid_path`, `address_refused`,
`invalid_kind`, `ambiguous` (more than one `SKILL.md`: name the folder),
`invalid_archive`; 413 `too_large` or `archive_limit`; 502 `fetch_failed`,
`http_error`, `timeout`, `too_many_redirects` or `git_failed`; 503
`git_missing`; 409 `name_taken`. For `github` also: 422 `no_skill`, 404
`source_not_found`, 409 `content_changed`, 429 `rate_limited`.

### Read a skill

`GET api/skills/{skill_id}` returns the skill object with `current` (the
full current version) and `versions` (every version, newest first, without
the text).

`GET api/skills/{skill_id}/versions/{version}` returns one full version.

### Edit a skill

`PUT api/skills/{skill_id}` with `{"text": "<SKILL.md>", "files": {...},
"base_version": 2, "note": "..."}` adds a version to a shared skill that the
operator wrote. The name must stay the same (422 `name_mismatch`). Another
skill fails with 409 `read_only`: update an import from its source. A stale
`base_version` fails with 409 `version_conflict`. The same content adds no
version. The response is the skill detail with `changed`.

### Update an import

`POST api/skills/{skill_id}/update` with an optional `{"ref": "v2"}`
fetches the source of an imported skill again. `ref` changes the ref of a
Git import. New content adds a version. The same content only records the
new pin. With `{"dry_run": true}` it returns the preview of the import and
saves nothing. `commit` and `sha256` have the same meaning as for an import.
An install of the kind `github` needs them. An update takes the way of the
import: an import of the kind `git` keeps the Git command, also for a URL of
GitHub. It returns `{"skill": skill, "changed": true | false, "skipped":
[...]}`. A skill without an import source fails with 409 `no_source`.

### Promote a skill

`POST api/skills/{skill_id}/promote` moves an agent skill to the shared
library, with its history. `promoted_from` records the agent. A shared skill
with the same name, or a skill of the app with it, fails with 409
`name_taken`. A shared skill fails with 409 `already_shared`.

### Delete a skill

`DELETE api/skills/{skill_id}` deletes the skill and every version. It
returns `{"deleted": "<id>"}`. A shared skill in use fails with 409
`skill_in_use`. `details` names the users: `{"agents": [{"id", "name"}],
"new_agents_of": ["code"]}`. `agents` are the live agents with the skill in
`skills`, `library_skills` or a handler. `new_agents_of` are the agent types
with the skill in `library_skills_default`. A skill that is off
(`enabled: false`) is also in use.

### Skill tools

The `skill` tool group (`tools.skill`) gives the agent:

| Tool | Arguments | Result |
|---|---|---|
| `skill.list` | `query` (optional text) | The skills that the agent sees: `name`, `description`, `version`, `owner` (`shared`, `parent` or `own`), `source` and `read_only`. One entry for each name. |
| `skill.load` | `name`, `version` (optional), `file` (optional) | The `SKILL.md` text, the file names and a `trust` line that names the source. With `file`: the text of that file. |
| `skill.write` | `name`, `description`, `instructions`, `files` (optional), `note`, `base_version` (optional, 0 for a new skill) | `{"name", "version", "changed"}`. |

The scope is the owner chain of the agent: the shared skills, the skills of
its parent agents and its own skills. A name outside it fails with
`skill_not_visible`. `skill.write` writes only the agent's own skills: a
name that a shared skill or a parent's skill uses fails with
`skill_read_only`. A new version of `skill.write` replaces all files. The
audit row of `skill.write` holds the instructions (first 20,000
characters) and the files (first 4,000 characters each), with `clipped`
when it cuts text.

## Models

The **model catalogue** lists the chat models that the app knows for each
provider, with the facts that the app has about each model (TASK-156). The
catalogue only informs. It never permits a model: the setting
`allowed_models` does.

A **known model** is a model that the app can describe (TASK-157): a
model of the catalogue, a model with a cache lifetime override, a decision
model of the settings (for a decision call), or a model with a price in
the price table. A family rule of the cache lifetimes does not make a
model known. Each chat or decision call that the app charges to an agent
needs a known model that `allowed_models` allows. Else the call fails
before the request: `model_unknown` for a model that the app does not
know, `model_not_allowed` for a model out of the list. The tool
`self.list_models` gives an agent the same list as "List the catalogue".

The catalogue joins three sources:

- genai-prices, the price library of Pydantic AI. It lists the OpenAI and
  OpenRouter models with the name, the context window and the prices. With
  the setting `genai_prices_auto_update`, genai-prices fetches its newest
  data once an hour.
- The OpenRouter model list (`GET /api/v1/models`). The app fetches it
  once a day for the prices. It gives the models that genai-prices does not
  list yet, and the context length, the reasoning support and the
  first-seen time of each model. For an OpenRouter model, a fact of this
  list wins over genai-prices.
- The Pydantic AI model profiles. They give the reasoning support and the
  reasoning efforts of a model.

The catalogue keeps only chat models. A pattern rule on the model ID
removes embedding, speech, image, moderation and realtime models. The
**twin** of a model is the same model through the other provider:
`openai:<model>` and `openrouter:openai/<model>`.

The catalogue fills two gaps:

- Price: when genai-prices has no price for an OpenAI model, the price
  table uses the OpenRouter price of its twin. The twin price must give an
  input and an output rate above zero. Else the price stays unknown, and
  the meter treats the model as a model with no price.
- Context window: when the model profile gives no context window, the app
  uses the catalogue window of the model or of its twin. Else it uses the
  fallback window (200,000 tokens).

### List the catalogue

`GET api/models/catalogue` returns the catalogue:

```json
{
  "sources": {
    "genai_prices": {"snapshot": "2026-12-05T00:57:49"},
    "openrouter": {
      "refreshed_at": "2026-12-05T01:00:00+00:00",
      "error": null,
      "error_at": null
    }
  },
  "refresh_enabled": true,
  "total": 1,
  "models": [
    {
      "provider": "openai",
      "model": "gpt-6.2-sol",
      "name": "GPT-6.2 Sol",
      "context_window": 1050000,
      "prices": {"input": 2.0, "output": 10.0, "cache_read": 0.1,
                 "cache_write": 2.5},
      "reasoning": true,
      "reasoning_efforts": ["high", "low", "max", "medium", "xhigh"],
      "first_seen": null,
      "sources": ["genai-prices"],
      "allowed": true,
      "tier": "standard",
      "note": "good at code review",
      "has_key": true,
      "usage": {
        "window_days": 7,
        "by_purpose": [
          {
            "purpose": "code_turn",
            "calls": 3807,
            "error_rate": 0.0058,
            "errors": {"refusal": 2, "timeout": 5, "other": 15},
            "ttft_p50_s": 2.1,
            "ttft_p90_s": 4.8,
            "decode_tps_p50": 61.5,
            "usd_per_call_mean": 0.026,
            "usd_per_call_p90": 0.041,
            "estimated_calls": 3,
            "first": "2026-12-02",
            "last": "2026-12-09"
          }
        ],
        "outcomes": {
          "goal_verifier": {"verdicts": 24, "failed": 1,
                            "acceptance_rate": 0.625},
          "trajectory_judge": {"reviews": 410, "judged_turns": 96,
                               "steers": 38, "steers_per_turn": 0.3958}
        }
      }
    }
  ]
}
```

(The values of `usage` in this example are invented.)

Query parameters, each optional:

| Parameter | Effect |
|---|---|
| `provider` | `openai`, `openrouter` or `anthropic`: only the models of this provider. The `anthropic` models are the Claude models of genai-prices (TASK-195). |
| `q` | Only the models whose ID or name contains this text, case ignored. At most 200 characters. |
| `reasoning` | `true`: only the models that take a reasoning setting. `false`: only the others. |
| `limit` | At most this many models, 1 to 5000. `total` counts the matches before the limit. |
| `usage` | `7d` (the default) or `30d`: the window of the `usage` block. `none`: no `usage` field (TASK-222). |
| `purpose` | Only the figures of this meter purpose, for example `code_sub_agent`. Lowercase letters, digits and `_`, at most 64 characters. |
| `sort` | The order of the models (TASK-226). `price`: the input rate plus the output rate (USD per million tokens), lowest first. A model with no input or no output rate comes last. `tier`: the operator tier (setting `model_labels`): `light`, `standard`, `heavy`, then the models with no tier. Models with the same sort value keep the catalogue order. The app sorts all matches, then applies `limit`. Without `sort`, the catalogue order stays. |

- `sources.genai_prices.snapshot` is the time of the genai-prices data.
- `sources.openrouter.refreshed_at` is the time of the last good fetch of
  the OpenRouter list, or `null`. `error` and `error_at` hold the last
  failed fetch since then, or `null`.
- `refresh_enabled` is `false` when the option
  `refresh_openrouter_prices` is off.
- `prices` holds the base rates in USD per million tokens, or `null` when
  no source gives a price. A rate that the source does not give is `null`.
- `reasoning` is `true` when the model takes a reasoning setting, or
  `null` when no source says. `reasoning_efforts` lists the efforts that
  the OpenAI profile gives.
- `first_seen` is the time of the first OpenRouter fetch that listed the
  model, or `null` for a model that only genai-prices lists.
- `price_known` is `true` when the meter has a price for a call to the
  model. When it is `false` (no price, or a dynamic one), a call fails with
  `provider_error` (`PriceUnknownError`), unless the setting `unknown_price_reserve_usd` is set.
  `prices` can show rates of one source while the meter refuses the model,
  for example when the OpenRouter list gives a dynamic price.
- `allowed` is `true` when the setting `allowed_models` of at least one
  harness allows the model. `allowed_kinds` lists the kinds of those
  harnesses (TASK-208.4).
- `tier` and `note` are the operator label of the model (setting
  `model_labels`, TASK-223), each `null` when not set.
- `usage` is the measured use of the model (see "Measured use of a
  model"), or `null` when the window has no call of the model.
- `has_key` is `true` when an API key is set for the provider of the
  model (TASK-229). A key is "set" when the settings or the options hold
  a key for the provider. The app does not call the provider to test the
  key, so a wrong or expired key still gives `true`. With `false`, each
  call to the model fails. The answer never holds the key value. The chat
  model picker and the chat model panel of a machine agent show such a
  model as "No key" and do not let the operator pick it.

A bad query parameter returns 400 `invalid_query`.

### Measured use of a model

TASK-222 (TASK-172 finding). The `usage` block of a model gives the use
of the model by all agents of the installation in the window. The meter
row of each provider call is the source. The block holds no agent ID, so
an agent cannot see the work rhythm of another agent.

The block has `window_days` and `by_purpose`. `by_purpose` holds one
entry for each **purpose** (the job of a call, for example `code_turn`,
`code_judge` or `code_sub_agent`), the purpose with the most calls first.
Without the `purpose` filter, it holds at most 5 purposes. Compare models
only for the same purpose: one model can cost 40 times more per call for
one purpose than for another.

| Field | Meaning |
|---|---|
| `calls` | The count of calls in the window. Always present. |
| `error_rate` | The share of calls that failed, 0 to 1. |
| `errors` | The count of failed calls of each class. `refusal`: the provider refused the request before it read it. `timeout`: the error names a timeout. `other`: each other error, also a call that completed without a usage report from the provider. |
| `ttft_p50_s`, `ttft_p90_s` | The time to first token (TTFT) in seconds: the time from the send of a request to the first streamed event. p50 is the median; p90 is the value below which 90 % of the calls fall. Only streamed calls count. |
| `decode_tps_p50` | The median decode rate: output tokens per second after the first event. A call with fewer than 50 output tokens does not count. Hidden reasoning can make the rate low. |
| `usd_per_call_mean`, `usd_per_call_p90` | The cost of one call in USD. A call with an estimated cost (`cost_source` `estimated` or `reserved`) does not count. A refusal does not count: it did no work. |
| `estimated_calls` | The count of calls with an estimated cost. |
| `first`, `last` | The dates of the first and the last call in the window. |

Each field except `calls` and `estimated_calls` is `null` when the
purpose has fewer than 20 calls. A percentile or a mean is also `null`
when it has fewer than 20 samples. So `first` and `last` do not show the
dates of a few calls of one agent. The app caches the figures of each
window for 10 minutes. An index on `provider_calls` (`model`, `purpose`,
`started_at`) serves the query. The app reads the index in short steps:
one seek for each model and each purpose, and pages of at most 500 rows.
Other database work runs between the steps.

The model menu of `delegate_task` (code agents) shows, for each model,
the operator tier and the mean cost of one call of the purpose
`code_sub_agent` in the last 7 days, with the call count. The menu is part of the instructions of a
turn, so these figures change only once a day: a note that changed with
each turn would end the prompt cache.

`outcomes` (TASK-224) rates the model as the chat model of code agent
turns. A **goal outcome** is one verdict of the goal verifier on a claim
of a turn, or one review of the trajectory judge in a turn. The app
writes one row for each goal outcome, with the invocation ID of the turn
and the provider and the model of the turn (`models.chat`). The verifier
and the judge can run on other models (jobs `goal_verify` and
`trajectory_judge`). Their calls are in `by_purpose` of their own models,
but the goal outcomes count for the model of the turn. `outcomes` is
`null` when the window has no goal outcome of the model. The `purpose`
filter does not change `outcomes`. But when the model has no call of
that purpose, the whole `usage` block is `null`, and `outcomes` is not
shown either. A turn that ends on the refusal fallback model still counts
its goal outcomes for `models.chat`, so the outcomes and the meter can
disagree for that turn. A judge review that ends after the turn has saved
its outcomes is lost, so `steers_per_turn` can be a little low.

| Field | Meaning |
|---|---|
| `goal_verifier.verdicts` | The claims that the verifier accepted or rejected. Always present. |
| `goal_verifier.failed` | The claims that the verifier did not judge: the judge model failed, or the turn had no judge model. They do not count in `verdicts`. Always present. |
| `goal_verifier.acceptance_rate` | The share of accepted claims in `verdicts`, 0 to 1. |
| `trajectory_judge.reviews` | The reviews of the judge. Always present. |
| `trajectory_judge.judged_turns` | The turns with one review or more. The judge reviews a turn after each 10 model requests, so a short turn is no judged turn. Always present. |
| `trajectory_judge.steers` | The reviews that steered the turn. Always present. |
| `trajectory_judge.steers_per_turn` | `steers` divided by `judged_turns`. |

A rate is `null` below 20 verdicts or 20 judged turns. The rows hold no
agent ID. The code retention deletes the rows of a turn with the turn
(setting `code_retention`, `turn_days` and `turns_per_agent`). An index
on (`model`, `at`) serves the read, in the same short steps as the meter
rows. A judge review that is still running at the end of a turn records
nothing.

### Refresh the catalogue

`POST api/models/catalogue/refresh` fetches the OpenRouter model lists now,
also when the stored copy is less than one day old. It takes no body. It
returns `{"sources": {...}}` with the new state. A failed fetch keeps the
stored copy.

| Status | Code | Reason |
|---|---|---|
| 409 | `refresh_disabled` | The option `refresh_openrouter_prices` is off. |
| 502 | `refresh_failed` | The fetch failed. The message gives the reason. |

### Embedding model of an agent type

Each agent type with knowledge stores has its own embedding model
(TASK-231.6). Only the operator changes it. It is not in the settings
object and not in the settings history, so that a restore of old settings
and a `manage` tool cannot start a paid index.

- `GET api/knowledge/settings/{kind}` returns
  `{"embedding": <model or null>}`.
- `GET api/knowledge/settings/{kind}/estimate?provider=openai&model=<model>`
  returns what a change to that model costs. `dimensions` is optional.
- `PUT api/knowledge/settings/{kind}` with
  `{"embedding": {"provider": "openai", "model": "text-embedding-3-small",
  "dimensions": 512}, "confirm_estimate": {"texts": 1840, "cost_usd": 0.0536}}`
  selects the model. `provider` is
  `openai` or `openrouter`. `dimensions` is optional. Send
  `{"embedding": null}` to turn vector search off: the app keeps the
  vectors of each model that you chose since the last complete index. It
  deletes them when each text has a vector of another model. When texts need a vector of the new model, the route fails with
  409 `reindex_confirm_required` until `confirm_estimate` covers the cost.
  `details` is then the estimate. Embedding sends text to the provider: the UI must state this
  when the user selects a model (design section 13.3).

`confirm_estimate` names the amount that the operator saw (TASK-235). Send
`texts` and `cost_usd` of the estimate with no change. Do not round the cost.

- The app makes a new estimate for each request. When its `cost_usd` is higher
  than the confirmed one, the route fails again with 409
  `reindex_confirm_required` and the new estimate. An equal or lower cost needs
  no new confirmation.
- When both costs are `null`, the app compares `texts` in the same way. When
  only one of them is `null`, the app asks again.
- A change that needs no vector needs no confirmation.
- The old field `confirm` names no amount. When texts need a vector,
  `"confirm": true` without `confirm_estimate` fails with 400
  `confirm_estimate_required`.

The estimate:

```json
{"embedding": {"provider": "openai", "model": "text-embedding-3-large",
               "dimensions": null},
 "texts": 1840, "tokens": 412000, "cost_usd": 0.0536,
 "payers": [{"agent_id": null, "texts": 1700, "tokens": 390000,
             "cost_usd": 0.0507, "over_budget": false},
            {"agent_id": "<agent ID>", "texts": 140, "tokens": 22000,
             "cost_usd": 0.0029, "over_budget": true}],
 "budget_usd": 5.0, "budget_left_usd": 4.2}
```

- `texts` counts the different texts that have no vector of the model. Equal
  texts share one vector. A vector of the same model that the other type made
  counts too. `tokens` is the estimate that the budget reservation uses.
- `over_budget` is true when the agent cannot pay for all of its texts today.
  Its own budget and the budget of each parent agent count, without open
  reservations. The change does not wait for these texts.
- `payers` splits the sum. `agent_id` `null` is the budget of the type. Text
  that a live agent of the type wrote counts in the budget of that agent.
- `cost_usd` is `null` when the price is unknown and the option
  `unknown_price_reserve_usd` is set.
- `budget_usd` and `budget_left_usd` are the daily budget of the type and its
  rest of today. The index also uses this budget. When it is spent, the
  index continues on the next day.

| Status | Code | Reason |
|---|---|---|
| 400 | `confirm_estimate_required` | Texts need a vector, and the request has only `confirm: true`. |
| 409 | `reindex_confirm_required` | Texts need a vector, and `confirm_estimate` is not in the body or names a lower cost. |
| 422 | `no_api_key` | The provider has no API key. |
| 422 | `price_unknown` | No price is known, and the option `unknown_price_reserve_usd` is not set. |

The default comes from the options `knowledge.embedding_provider`,
`knowledge.embedding_model` and `knowledge.embedding_dimensions`. A model
that the user selects for a type replaces the default.

Other options of the `knowledge` section: `max_upload_bytes`,
`default_size_limit`, `max_vector_distance` (the cosine distance
above which a vector match is not a result, 0.75 by default; the right
value depends on the model), `embed_batch_size`, `embed_retry_seconds` and
`load_sqlite_vec`.

## Settings

These routes manage the settings of the installation (design section 7.2).
The settings area of the UI uses them, and also
`api/knowledge/settings/{kind}` for the embedding model of a type.

Terms:

- **General setting**: a setting of the whole app, for example the
  provider prices. Its stored name is its plain name.
- **Harness setting**: a setting that applies only to the agents of one
  harness (TASK-208.4). The descriptor of the harness lists it (`settings`
  in "Harnesses"). The app stores it under its **scoped name**
  `<kind>.<name>`, for example `code.job_models`. A harness reads only
  its own scoped names. Two harnesses can have different values of the
  same setting.

- **Stored value**: a value that the user set. `null` means that the user
  set no value.
- **Default**: the value from the app options. The app uses it when the
  stored value is `null`. For `review_prompt` and `summary_instructions`,
  the default is the built-in text of the app.
- **Hint**: the masked form of an API key: `…` and the last four
  characters. A key with fewer than 20 characters has no hint.

The API never returns an API key, also not in an error or a change event.
The app never writes a key to the log.

### Settings object

`GET api/settings` returns the settings object:

```json
{
  "keys": {
    "openai": {"set": true, "hint": "…abcd", "source": "settings",
               "default_source": "environment",
               "saved_at": "2026-12-08T09:30:00+00:00"},
    "openrouter": {"set": false, "hint": null, "source": null,
                   "default_source": null, "saved_at": null},
    "anthropic": {"set": false, "hint": null, "source": null,
                  "default_source": null, "saved_at": null}
  },
  "settings": {
    "low_credit_threshold_usd": null,
    "price_overrides": null,
    "...": null,
    "pipeline.daily_budget_usd": 5.0,
    "pipeline.decision_models": null,
    "code.daily_budget_usd": 5.0,
    "code.job_models": null,
    "code.refusal_fallback_model": null,
    "...": null
  },
  "defaults": {
    "low_credit_threshold_usd": 5.0,
    "price_overrides": {},
    "...": null,
    "pipeline.daily_budget_usd": 5.0,
    "pipeline.decision_models": [],
    "code.daily_budget_usd": 5.0,
    "code.job_models": {"chat_compaction": {"provider": "openai",
                                            "model": "gpt-6-luna",
                                            "reasoning_effort": "low"},
                        "...": "..."},
    "code.refusal_fallback_model": {"provider": "openrouter",
                                    "model": "anthropic/claude-opus-5.5"},
    "code.code_retention": {"audit_read_days": 14,
                            "audit_reads_per_agent": 100000,
                            "turn_days": 400, "turns_per_agent": 20000,
                            "trace_days": 30, "shadow_write_days": 30},
    "...": null
  },
  "scopes": [
    {"scope": "general", "title": "General",
     "settings": ["low_credit_threshold_usd", "price_overrides", "..."]},
    {"scope": "pipeline", "title": "Pipeline",
     "settings": ["pipeline.daily_budget_usd", "..."]},
    {"scope": "code", "title": "Code",
     "settings": ["code.daily_budget_usd", "..."]}
  ],
  "built_in_decision_models": [
    {"provider": "openai", "model": "gpt-6-luna"}
  ],
  "model_label_suggestions": {
    "openai:gpt-6-luna": {"tier": "light",
                          "note": "the default model of the light jobs and of a sub-agent"}
  }
}
```

`settings` and `defaults` hold each stored name of each scope.
`model_label_suggestions` (TASK-223) holds suggested labels for the
setting `model_labels`: the job model defaults of TASK-168. The UI offers
them; the app stores none of them. `scopes`
lists the general scope first, then one scope for each harness in the
order of `GET api/harnesses`. `scopes[].settings` lists the stored names
of the scope in display order. The UI shows one tab for each scope.

`keys.<provider>.source` says where the key in use comes from:
`settings` (the UI), `environment` (`HAGENT_OPENAI_API_KEY`,
`HAGENT_OPENROUTER_API_KEY` or `HAGENT_ANTHROPIC_API_KEY`), `options` (the `providers` option section),
or `null` (no key). A key in the settings wins over the other sources.
`keys.<provider>.default_source` is the source that the app uses when the
settings hold no key: `environment`, `options` or `null`. A key with
`source` `settings` is therefore modified.
`keys.<provider>.saved_at` is the UTC time (ISO 8601) of the last save of
the key in the settings (TASK-231.8). It is `null` when `source` is not
`settings`.

### Settings scopes

The general settings are `low_credit_threshold_usd`, `price_overrides`,
`genai_prices_auto_update`, `openrouter_anthropic_first_party`,
`anthropic_max_output_tokens`, `compaction_max_output_tokens`,
`cache_lifetime_overrides`, `pin_notify`,
`database_warning_mb`, `sandbox_memory_guard`, `stall_threshold_ms` and `model_labels`. Each other setting is a harness setting. A harness
has a harness setting only when its descriptor lists it. For example, only
the pipeline harness has `review_prompt` and `pipeline_retention`, and only
the code harness has `job_models`, `refusal_fallback_model` and
`code_retention`. Each harness reads only
its own settings. The turn runner also compacts code agents (`/compact`),
so it reads the job models and the summary instructions of the harness
of the agent.

Retention settings (TASK-66.16) are harness settings. A new retention
setting goes into the `settings` list of each harness descriptor that
reads it, and into the table below.

The upgrade to TASK-208.4 (the migration
`20261209032602_harness_settings`) copies each stored value of a setting
of the earlier version into each harness that used it. The behaviour does
not change. `installation_daily_budget_usd` goes into
`pipeline.daily_budget_usd` and `code.daily_budget_usd`. `job_models` goes to the code harness only:
no pipeline agent reads it. `decision_models` and `summary_instructions`
go to both harnesses. The migration does not change the settings history.
The app reads the setting names of an old history entry as the scoped
names that took their values (`legacy_names` and `legacy_values` in
`settings/model.py`). A restore of an old entry therefore works.
TASK-231.6 removed the setting `no_agent_daily_budget_usd`. An old history
entry with this name names no setting.

The settings (the plain names):

| Setting | Content |
|---|---|
| `daily_budget_usd` | Harness setting. The daily budget of all agents of the harness together, in USD, 0 to 10000. The calls of no agent that the harness pays, for example the embedding of a document, count too (TASK-231.6). When it is spent, the turns of these agents stop until the next day. Agents of another harness continue. The default is the option `installation_daily_budget_usd`. |
| `agent_daily_budget_usd` | Harness setting. The default daily budget of an agent of the harness in USD, 0 to 10000. It applies to an agent whose definition has `budget.daily_usd` set to `null`, and it is the budget of a new agent in `GET api/agents/defaults?kind=<kind>`. |
| `low_credit_threshold_usd` | TASK-186. The credit balance of the OpenRouter account below which HA shows the repair issue `low_credit`, in USD, 0 to 10000. 0 turns the warning off. The default is 5. Only the operator changes it, so that an agent cannot turn off the warning. See "Budgets of all agents today" and `docs/link.md`, "Credit balance". |
| `price_overrides` | Prices in USD per million tokens, keyed by `"<price provider>:<model>"`, for example `"openai:gpt-6"`. Each value has `input`, and can have `output`, `cache_read`, `cache_write` and `cache_write_lifetimes`. `cache_write_lifetimes` maps a cache lifetime to its cache-write rate, for example `{"12h": 5.0}`. An override wins over the other price sources. |
| `genai_prices_auto_update` | `true` lets genai-prices fetch its newest price data from GitHub once an hour. The model catalogue then lists a new OpenAI model without an app release. The default is `true`. |
| `openrouter_anthropic_first_party` | `true` sends each OpenRouter call of an `anthropic/*` model to the first-party Anthropic API only (OpenRouter provider routing: order `["anthropic"]`, `allow_fallbacks` `false`). OpenRouter then uses no other upstream provider, such as Amazon Bedrock or Google Vertex. When the Anthropic API is not available, the call fails. `false` lets OpenRouter select the upstream. A change applies from the next turn of each agent, without a restart. A turn in progress keeps the old routing. Other models and the OpenAI provider get no routing. The default is `true`. |
| `anthropic_max_output_tokens` | The output token limit (`max_tokens`) of each request of a chat model of the provider `anthropic` (TASK-195): 1,024 to 128,000. The meter reserves the same number of output tokens for the request. Thinking tokens count against the limit, so a low value can cut a reply after a long thought (`stop_reason` `max_tokens`). A value above the maximum output of the model is cut to that maximum, in the request and in the reservation. A model with no known maximum (Claude 3, Claude 4.0 and 4.1) gets the Pydantic AI default instead (4,096 without thinking). A model with extended thinking (no adaptive thinking) gets at least its thinking budget plus 4,096, because the API refuses a limit that is not above the budget. A change applies to each chat model that the app builds after it, normally from the next turn. Other providers do not get the setting. The default is `32000`. |
| `compaction_max_output_tokens` | The output token limit (`max_tokens`) of each on-demand compaction request of a chat model of the provider `anthropic` (TASK-195): 1,024 to 128,000. It replaces `anthropic_max_output_tokens` for that request, and the meter reserves it. The summary and the thinking of the model must fit in it: a summary that the limit cuts fails the compaction. The default is `16000`. |
| `decision_models` | Harness setting. Extra decision models, as `{"provider": ..., "model": ...}` objects. They extend `built_in_decision_models` for the agents of the harness: a decision call of a pipeline agent (a decision action) or of a code agent (`llm.decide`) can use the built-in models and the extra models of its own harness only. A model of another harness fails with `model_unknown`. |
| `review_prompt` | Text, 1 to 20,000 characters, not blank. The wake-up note: the request text of each conversation trigger without instructions and of each review invocation. It replaces the built-in text for all agents. The instructions of a conversation trigger replace it for one trigger (see "Prompts"). |
| `summary_instructions` | Harness setting. Text, 1 to 20,000 characters, not blank. It replaces the built-in summary instructions for all agents of the harness. For a code agent it applies to a manual compaction (`/compact`). A definition with `summary.instructions` replaces it for one agent (see "Prompts"). |
| `default_cache_lifetime` | The prompt cache lifetime for agents whose definition sets none. It applies only to models that support it. `null` uses the provider default. |
| `cache_lifetime_overrides` | Entries of the lifetime table (see "Cache lifetimes"), keyed by `"<provider>:<model>"`. Each value is `{"form": ..., "lifetimes": {<lifetime>: <write multiplier>}, "default": <lifetime> or null, "default_needs_markers": true or false}`. The form must suit the provider, and each lifetime and the default must suit the form. An entry adds a model or replaces a built-in entry. An entry with no lifetimes removes the choice for a model. |
| `workspace_quota_mb` | The default quota of an agent workspace in MiB, 1 to 100,000. It applies to an agent whose definition has `workspace.quota_mb` set to `null`. The default is 100. |
| `tool_result_retention_days` | The default retention of result files of large tool results in days, 1 to 365. It applies to an agent whose definition has `tool_results.retention_days` set to `null`. The default is 7. |
| `tool_result_threshold_chars` | The default summary threshold of large tool results in characters, 500 to 1,000,000. It applies to an agent whose definition has `tool_results.threshold_chars` set to `null`. The hard limit caps it. The default is 4,000 (see "Large tool results"). |
| `workspace_max_entries` | The most entries (files, folders and other entries) of one agent workspace, 100 to 1,000,000. The default is 10,000. |
| `sandbox_limits` | The limits of the code sandbox, as an object with `cpu_seconds`, `wall_seconds`, `memory_mb`, `processes`, `run_memory_mb`, `output_kb` and `runs_per_turn` (ranges as in the definition). A field that is `null` or missing uses the built-in default. Each value is a ceiling: a definition value can only lower it (see "Code sandbox"). |
| `sandbox_min_free_disk_mb` | The least free space of the data folder in MiB, 100 to 1,000,000. A sandbox run does not start, and a running one stops, below it. The default is 1024. |
| `sandbox_memory_guard` | General setting (TASK-189). The host memory guard of the sandbox (see "Host memory guard"): an object with 2 fields; each field can be `null` for its default. `min_available_mb` (0 to 1,000,000, default 256): the guard stops the largest guarded run when the available memory of the host is below it. `pressure_percent` (0 to 100, default 20): the guard stops the largest guarded run when the memory pressure (`full avg10`) is above it. 0 turns a check off. Only the operator changes it, so that an agent cannot turn off the guard. A change applies at the next check (within 1 s). |
| `rule_backtest_cases` | The default `limit` of a backtest of a python rule, 1 to 1000. Each case starts one sandbox run. The default is 50. |
| `rule_backtest_seconds` | The time budget of one backtest of a python rule in seconds, 10 to 3600. At the budget the backtest stops the running case and ends with the status `time_limit`. The default is 120. |
| `commit_reminder_hours` | Harness setting of the code harness. The hours after which a code agent with uncommitted changes gets a reminder to commit, 1 to 168. `turns.commit_reminder_hours` of a definition replaces it for one agent. The default is 6. |
| `repo_git_warning_mb` | The git size warning of an agent repository in MiB, 1 to 1,000,000. Above it, `GET api/agents/{id}/code/storage` gives `warning: true`, the maintenance pass at 03:00 local time logs a warning once a day (see "Repository of a code agent"), and HA shows a repair issue for the agent (link revision 14, `docs/link.md`). The default is 8192. |
| `refusal_fallback_model` | The refusal fallback model of code agents: `{"provider", "model"}` (`openai` or `openrouter`), or `"off"`. A conversation request that the chat model refuses goes to it after the automatic recovery (see "Refusal recovery"). `models.refusal_fallback` of a definition replaces it for one agent. The default is `{"provider": "openrouter", "model": "anthropic/claude-opus-5.5"}`. It costs more per token than the usual models; the budgets still apply. A change to a model that the app does not know fails with 422 `model_unknown` (TASK-157). When a turn cannot build the fallback model (the app does not know it, or `allowed_models` does not allow it), the turn runs with no fallback, and the app logs one warning. |
| `job_models` | The default model of each job of a code agent (TASK-168). A **job** is a part of a code turn that makes model calls of its own (see `models.jobs` in "Agent definition"). The value is an object. Each key is a job: `chat_compaction`, `advisor`, `trajectory_judge`, `smart_search`, `file_understanding` or `goal_verify`, or `sub_agent`. `sub_agent` is the model of a sub-agent of `delegate_task` and of a helper of `run_workflow` when the agent names no model; a definition has no such job. Each value is `{"provider", "model", "reasoning_effort"}` (`openai`, `openrouter` or `anthropic`; `reasoning_effort` is optional) or `"chat"`. `"chat"` uses the chat model of the agent (`models.chat`). A job that the object does not name keeps its built-in default. A change replaces the whole stored object, so send each job that must differ from its built-in default. `null` removes the object. The built-in defaults: `{"provider": "openai", "model": "gpt-6-luna", "reasoning_effort": "low"}` for `chat_compaction`, `trajectory_judge`, `smart_search`, `file_understanding` and `sub_agent`; `{"provider": "openrouter", "model": "anthropic/claude-opus-5.5", "reasoning_effort": "high"}` for `advisor`; and `"chat"` for `goal_verify`. The goal verifier judges if the work of the agent is correct, so it keeps the chat model. The advisor is the stronger model that the agent asks before a risky change, so its default is above the chat model. A job model in `models.jobs` of a definition replaces the setting for that agent. A change to a model that the app does not know fails with 422 `model_unknown` at `["code.job_models", "<job>"]`. When the app does not know the default model, `allowed_models` does not allow it, or its provider has no API key, the job uses the chat model, and the app logs one warning for each job and model. No job model counts in the context limit of the turns (TASK-167). A save drops the key `compaction` (TASK-174): the job does not exist now. |
| `allowed_models` | The models that agents may use (TASK-109): a list of at most 200 patterns of `"<provider>/<model>"`, for example `"*"` (each model, the default), `"openai/*"` or `"openrouter/anthropic/claude-*"`. A pattern with no `/` must start with `*`, for example `"*claude*"`: `"claude-*"` can never match, because each model starts with its provider. A save changes an empty list to `["*"]` (TASK-231.5). `*` matches any text, also `/`; `?` matches one character; the match is case sensitive. The list has no price limits: the installation daily budget limits cost. A save of a definition whose chat, summary, job or refusal fallback model is not in the list fails with the error type `model_not_allowed` (for a job model at `["models", "jobs", "<job>"]`). A model call that the app charges to an agent with a model out of the list fails before it reaches the provider. `null` allows each model (the default `["*"]`). When the list does not allow the model of the setting `refusal_fallback_model`, that setting counts as `"off"`, so a narrowed list does not stop each turn. The default allows the free variants of OpenRouter (model IDs that end in `:free`). Their providers can log the prompts or train on them, so the operator can narrow the list to keep home data from them. |
| `pin_notify` | Who gets a notice of a new pin (TASK-158, see "Pin notice settings"). Only the operator changes it. The default is `{"users": [], "services": []}`: no notice. |
| `code_retention` | Harness setting of the code harness. The retention of the audit and trace rows of code agents (TASK-66.16, see "Retention of code agent rows"). An object with 6 fields; each field can be `null` for its default. `audit_read_days` (1 to 3,660, default 14) and `audit_reads_per_agent` (1,000 to 100,000,000, default 100,000): the permitted reads from code in the audit log. `turn_days` (2 to 3,660, default 400) and `turns_per_agent` (100 to 10,000,000, default 20,000): the conversation turns. The cap can delete turns inside the 366 days of the cost report, and a cap below the turns of one day changes the pacing of turns (see "Retention of code agent rows"). `trace_days` (1 to 3,660, default 30): the tool call index of a turn. `shadow_write_days` (2 to 3,660, default 30): the would-be writes of shadow mode. Only the operator changes it, so that an agent cannot shorten its own audit trail. A change applies at the next prune. |
| `pipeline_retention` | Harness setting of the pipeline harness. The retention of the turns of live pipeline agents (TASK-219, see "Retention of pipeline rows"). An object with 2 fields; each field can be `null` for its default. `turn_days` (1 to 3,660, default 30): a turn goes, with its tool calls and compactions, when it started more than this many days ago. `turns_per_agent` (10 to 10,000,000, default 500): the most turns of one agent; the cap never deletes a turn of the last day. A low cap makes older backtest cases read their context live. Only the operator changes it. A change applies at the next prune. |
| `trace_limits` | Harness setting of the machine harness (TASK-210.18). The limits of the stored traces of machine agents (see "Turns and traces"). An object with 7 fields; each field can be `null` for its default. `retention_days` (1 to 90, default 7): a span goes this many days after its start. `spans_per_request` (100 to 100,000, default 5,000), `spans_per_hour` (1,000 to 10,000,000, default 50,000) and `spans_per_day` (1,000 to 100,000,000, default 200,000): the app drops and counts the spans of an agent past them. `mib_per_hour` (16 to 1,000,000, default 256): the trace data that the app writes for one agent in one hour; the app drops and counts the spans past it. `agent_mib` (16 to 1,000,000, default 256) and `install_mib` (16 to 1,000,000, default 2,048): the stored data of one agent and of all agents; the oldest traces go first. Each limit only stops a runaway. Only the operator changes it. A change applies to the next request, and to the stored traces at the next hourly prune. |
| `egress_refused_networks` | Harness setting of the machine harness (TASK-210.40). More networks that the egress proxy refuses for each machine agent, after the DNS answer and also for a listed name (design-machine section 10.2). A list of IPv4 and IPv6 networks in CIDR form, at most 1000. An address with no prefix length is one address (`/32` or `/128`). A save writes the canonical form of each network, for example `2001:db8::/48`. A network with host bits set, a text that is no network and a network twice fail with `settings_invalid`. An IP literal in the egress list of an agent still opens its one address. The default is `[]`. Only the operator changes it, so that an agent cannot open a network of the home. A change applies to the next request, and the proxy closes each open connection to an address in a refused network. |
| `stall_threshold_ms` | General setting (TASK-231.1). The stall threshold of the stall watch in ms, 500 to 60,000, default 500. A pause of the event loop above it is a stall: the app log gets its stack (see "Diagnostics"). The app applies a change at once. Only the operator changes it, so that an agent cannot hide the stalls that it causes. |
| `database_warning_mb` | General setting (TASK-219). The used size of the database in MiB above which HA shows the repair issue `database_size`, 0 to 10,000,000. 0 turns the warning off. The default is 4,096. Only the operator changes it. See "Read the database size" and `docs/link.md`, "Database size". |
| `model_labels` | General setting (TASK-223). The operator label of each model: an object keyed by `<provider>:<model>` (the provider `openai`, `openrouter` or `anthropic`), at most 500 entries. Each label has `tier` (`light`, `standard` or `heavy`, or `null`) and `note` (1 to 200 characters, or `null`); one of them at least. The **tier** is the weight class of the model in the judgement of the operator. A twin (the same model through another provider) does not share the label. The catalogue, `self.list_models` and `llm.list_models` return `tier` and `note` for each model, and the model menu of `delegate_task` shows the tier. The default is `{}`. `model_label_suggestions` of the settings object gives labels for the job model defaults (TASK-168); they are suggestions, not stored values. Only the operator changes it, so that an agent cannot rate the models that it chooses from. A change applies at the next listing or turn. |
| `library_skills_default` | The library skills of a new code agent (TASK-115): a list of at most 50 names of library skills and of shared skills (see "Library skills"), each once. A create of a code agent with `library_skills` `null` gets this list. A change applies only to new agents. `[]`: no library skill. A name that the app does not have, or a name twice, fails with `settings_invalid`. Only the operator changes it. The default is each skill of the library at TASK-115. |

A change takes effect for the next call. It needs no restart.

Only the operator changes the backstop settings (TASK-109):
`daily_budget_usd`, `sandbox_limits` and
`allowed_models`. The rule applies to the scoped name of each harness.
TASK-159 removed the settings `approvals` and `guard_judge_model`. Only the
operator changes `pin_notify` (TASK-158) and
`library_skills_default` (TASK-115) too: it is not a backstop, but it
sets the skills of each new agent. Only the operator changes
`low_credit_threshold_usd` (TASK-186), so that an agent cannot turn off
the low credit warning, `code_retention` (TASK-66.16), so that an agent
cannot shorten its own audit trail, and `pipeline_retention` and
`database_warning_mb` (TASK-219), so that an agent cannot shorten its own
turns or turn off the database size warning, `trace_limits`
(TASK-210.18), so that an agent cannot raise its own limits,
`egress_refused_networks` (TASK-210.40), so that an agent cannot open a
network of the home,
`sandbox_memory_guard`
(TASK-189), so that an agent cannot turn off the host memory guard,
`stall_threshold_ms` (TASK-231.1), so that an agent cannot hide the stalls
that it causes, and `model_labels` (TASK-223), so that an agent cannot rate the models that it
chooses from. The settings service refuses a change by an agent actor,
and `manage.change_settings` refuses it with `operator_only_setting`.

### Change settings

`PATCH api/settings` with an object that names some settings changes only
those settings. The object uses stored names: the plain name of a general
setting, the scoped name of a harness setting. A setting with the value
`null` returns to its default. The response is the settings object.

```json
{"code.daily_budget_usd": 3, "price_overrides": null}
```

A plain name of a harness setting, or a scoped name that the descriptor
of the harness does not list, is an unknown setting.

Errors: 400 `invalid_json`, 400 `invalid_body` (the body is not an
object), 422 `settings_invalid` (`details` lists the errors in the format
of `definition_invalid`; an unknown setting is an error too).

`defaults` holds the default of each setting. A setting is **modified**
when its stored value is not `null` and differs from its default.
`review_prompt` and `summary_instructions` inherit the built-in text, so
each of them is modified when its stored value is not `null`.

To reset one setting or some settings, send `null` for each of them with
`PATCH api/settings`, or use "Reset settings".

### Reset settings

`POST api/settings/reset`

Body (each field is optional):

```json
{"settings": ["code.daily_budget_usd"], "api_keys": false,
 "preview": false}
```

- `settings` lists the settings to reset. Without it, the app resets every
  setting.
- `api_keys: true` also deletes the API keys that the settings hold. The
  default is `false`: the keys stay. The app never deletes a key from the
  environment or the app options.
- `"preview": true` saves nothing and returns
  `{"preview": true, "changes": [{"name": ..., "old": <stored value>,
  "new": null, "default": <default>}], "api_keys": ["openai"]}`.
  `api_keys` lists the providers whose key the reset deletes.

Without `preview`, the app makes one settings change and returns the
settings object. The settings history records it.

Errors: 400 `invalid_body` (an unknown field or setting name, or a flag
that is not `true` or `false`).

### Settings history

The app records each settings change: a change, a reset, a restore, and
each change of an API key. A history entry holds the stored values before
and after the change. It never holds the value of an API key: it holds
only whether the settings held a key for each provider.

`GET api/settings/history?limit=50&before=<entry ID>` returns the newest
entries first. `limit` is 1 to 200. `before` returns older entries only.

```json
{"entries": [{
  "id": 7,
  "changed_at": "<time>",
  "actor": {"kind": "person", "id": "<HA user ID or null>"},
  "action": "reset",
  "names": ["code.daily_budget_usd"],
  "before": {"code.daily_budget_usd": 3.0, "...": null},
  "after": {"code.daily_budget_usd": null, "...": null},
  "keys_before": {"openai": true, "openrouter": false},
  "keys_after": {"openai": true, "openrouter": false},
  "restored_from": null
}]}
```

- `actor.kind` is `person` (a request through the management API),
  `agent` (`manage.change_settings`, with the agent ID in `actor.id`) or
  `app`. For a person, `actor.id` is the HA user ID from the
  Ingress header, only when the Supervisor sent the request. Otherwise it
  is `null`.
- `action` is `change`, `reset`, `restore`, `key_set` or `key_delete`.
- `names` lists the changed settings. A key change names
  `api_key.<provider>`.

`POST api/settings/history/{entry_id}/restore` with `{"to": "before"}` or
`{"to": "after"}` (the default) returns the settings to the state before
or after that entry. `before` undoes the change. The restore is a new
settings change with `action` `restore` and `restored_from` set. A restore
never changes an API key. It returns the settings object.

Errors: 400 `invalid_body`, 404 `history_not_found`.

### Pin notice settings

```json
{"users": ["<HA user ID>"], "services": ["notify.mobile_app_<device>"]}
```

The app sends one HA notification for each new pin of a code agent (see
"Pins"). `users` holds HA user IDs (32 hexadecimal characters), each at
most once. The app sends to the mobile app phones of the person of each
user (see "Phones of a user"). `services` holds
notify services, each at most once. The app stores them without
`notify.`. Each list has at most 50 entries. The notification has no
actions.

The notification holds the agent name and the **pin title**. The title is
text of the agent model. It is the only text of the model in a
notification of the app. The app cuts
the title to 120 characters and puts it on one line. It replaces each
secret value (an API key, the link secret) with `[redacted]`, also in the
`titles` of the HA sensor. A failed send does not stop the pin. The app
logs it. At most 10 notices go out for each agent in one hour (see
"Pins").

The migration of TASK-158 set `pin_notify` one time from the stored
`approvals` setting of that release: `users` got each phone approver with
no `notify_services` entry, and `services` got each service of the
`notify_services` entries. TASK-159 removed the `approvals` setting. A
backup table of the migration keeps its last value.

#### Phones of a user

The app finds the phones of a user through the HA `person` entity whose
user is that user, then its device trackers of the mobile app. The app
sends to a service only if the service exists and exactly one mobile app
device has its name. Otherwise it logs the problem and does not send.

Limit: a user can link any device tracker to a person. A notice can
therefore reach the phone of another person. A notice has no actions, so
that phone cannot act on it.

### API keys

- `PUT api/settings/keys/{provider}` with `{"key": "<API key>"}` stores
  the key of `openai`, `openrouter` or `anthropic`. A key has 8 to 512 printable ASCII
  characters with no spaces. The response is the settings object.
- `DELETE api/settings/keys/{provider}` deletes the stored key. The app
  then uses the environment or the option key, if there is one. The
  response is the settings object.

Errors: 400 `invalid_body` (the body is not `{"key": ...}`), 404
`not_found` (an unknown provider), 422 `invalid_key`.

## GitHub connection

TASK-66.11.1, design-code-first section 21. The app pushes the repository
of each code agent with a remote (definition field `remote`) to GitHub. It
uses a private **GitHub App**: an integration that GitHub owns, not a user
account. The operator makes the App with the **manifest flow**: the browser
posts a description of the App (the manifest) to GitHub, the operator
confirms, and GitHub sends the browser back with a one-time code. The app
exchanges the code for the App ID, the client ID and the private key.

The App has one permission, repository contents (read and write), and no
webhook. For each push the app makes an installation token (valid for one
hour) and gives it to git as the password of the user `x-access-token`.

No route, error text, log line or change event holds the App ID, the
client ID, the private key, the installation ID or a token. The app keeps
them in `github-app.json` in the data folder, mode 0600. The export of the
data folder leaves the file out.

The **connection state** (the body of `GET api/github` and of several
routes below):

| Field | Meaning |
|---|---|
| `connected` | `true` when the app holds an App. |
| `slug` | The URL name of the App, or `null`. |
| `owner` | The GitHub account or organization that owns the App, or `null`. |
| `installed` | `true` when the App is installed (the app holds an installation). |
| `manage_url` | The install page of the App: `https://github.com/apps/<slug>/installations/new`. There the operator picks the repositories. `null` with no App. |
| `app_url` | The public page of the App, or `null`. |

Routes:

- `GET api/github` gives the connection state.
- `POST api/github/connect` with `{"return_url": "<address>",
  "organization": "<name>" | null}` starts the flow. The response is
  `{"action": "<URL>", "manifest": "<JSON text>"}`. The UI posts a form
  with the field `manifest` to `action` in the top window. `action` is
  `https://github.com/settings/apps/new?state=<state>`, or
  `https://github.com/organizations/<organization>/settings/apps/new?state=<state>`.
  The manifest sets `public: false`, `default_permissions: {"contents":
  "write"}`, `hook_attributes: {"url": <return_url>, "active": false}`,
  `redirect_url`, `setup_url` and `url` to `return_url`, `setup_on_update:
  false` and a name `hagent-<6 hex>`.
  - `return_url` is the address that GitHub sends the browser back to. It
    must be an `http` or `https` address with no query, no fragment and no
    user, on the origin of the request (the `Origin` header). On a
    standalone install, it is the UI origin and its base path. On an HA app
    install, the UI runs in the Ingress frame of the HA page, so it sends
    the address of the HA page (the Ingress panel).
  - Errors: 403 `origin_required` (no `Origin` header), 403
    `foreign_return_url`, 400 `invalid_return_url`, 400
    `invalid_organization`, 409 `already_connected`.
- `POST api/github/created` with `{"code": "<code>", "state": "<state>"}`
  takes the return of the manifest flow. The app uses up the state, then
  exchanges the code at `POST https://api.github.com/app-manifests/{code}/conversions`.
  It stores the App ID, the slug, the client ID, the owner and the private
  key. It does not store the client secret or the webhook secret. The
  response is `{"install_url": "<URL>", "github": <connection state>}`:
  the install page of the App with a new state.
  - A wrong, used or expired state gives 400 `bad_state`, with no call to
    GitHub and no stored change. A state lives for one hour and works one
    time, also when the step then fails.
  - 400 `invalid_code`: `code` is not a text. 400 `bad_code`: the code has
    characters other than letters, digits, `_` and `-`. The app sends no
    call to GitHub for these two errors.
  - A failed exchange stores nothing: 502 `github_unreachable`,
    `github_refused`, `github_bad_answer` or `github_permissions` (the App
    has a permission other than contents and metadata).
  - 409 `connection_changed`: a disconnect, or another return of the
    manifest flow, stored or removed the credentials during the exchange.
    The app stores nothing. The operator starts again.
- `POST api/github/install` starts a new install step (for example after
  the operator removed the installation on GitHub). The response is
  `{"install_url": "<URL>"}`. Error: 409 `not_connected`.
- `POST api/github/installed` with `{"installation_id": "<number>",
  "state": "<state>" | null}` takes the return of the install step (the
  setup URL of the App). GitHub does not document that the install page
  passes `state` on to the setup URL. So a missing state takes the newest
  open install step, and a given state must match. Then the app reads
  `GET https://api.github.com/app/installations/{installation_id}` with a
  JWT of the App: the installation must belong to the App (`app_id`) and
  have no other permission. Only a successful check uses up the install
  step. A failed check leaves it open, so a forged `installation_id` does
  not end the step of the operator. The response is the connection state.
  - Errors: 400 `bad_state`, 400 `invalid_installation` (not a positive
    number), 400 `foreign_installation`, 400 `github_permissions`, 409
    `not_connected`, 409 `connection_changed` (a disconnect or another
    install return during the check), 502 `bad_key` (the stored private
    key cannot sign the JWT), 502 for a failed call to GitHub
    (`github_unreachable`, `github_refused`, `github_bad_answer`). Each
    error stores nothing.
- `DELETE api/github` removes the stored credentials and ends each open
  step. The App stays on GitHub: the operator deletes it there. The
  response is the connection state.

Each change of the connection sends the change event `github` `updated`.

## UI files

`GET {tail}`: each path that does not start with `api/` is a UI path.

- A file of the UI build: the app sends the file.
- A path with a file extension and no file: 404 `not_found`.
- Any other path: `index.html`, so that a deep link opens its screen.

The app adds `<base href="<X-Ingress-Path>/">` to `index.html`. The UI
router reads its base path from this element, and the UI resolves its
relative API URLs against it. The app accepts only a plain path of letters,
digits and `._~-` in `X-Ingress-Path`. It uses `/` for any other value.

### Ingress options

The `ingress` section of the app options has these keys:

| Key | Default | Content |
|---|---|---|
| `allowed_addresses` | `["172.30.32.2"]` | The addresses and CIDR networks that can connect. Change it only for local development, for example to `["127.0.0.1"]`. |
| `ui_dir` | `""` | The directory of the UI build. An empty value selects `frontend/dist` in the source checkout. |
| `ui_origins` | `[]` | The origins (`scheme://host[:port]`) at which the operator opens the UI of a standalone install, for the Origin check. `link.host` with the app port and with no port, and loopback names, are always allowed. Add an origin when you open the UI by another name or port, for example `["http://hagent.lan"]`. |

### Provider timeout options

The `providers` section of the app options has these keys for the chat
requests (TASK-76). Each chat request is a **streamed request**: the
provider sends the reply in chunks as it makes them.

| Key | Default | Content |
|---|---|---|
| `chat_read_timeout_seconds` | `120` | The longest wait for the next chunk of a chat request, in seconds. A stream with no chunk for this time fails with a timeout, and the runtime retries the request. The connect timeout is 10 s. A value above the request limit is cut to that limit, and the app logs a warning at start. |

The **request limit** is fixed at 900 s (TASK-82.1 removed the option
`chat_request_timeout_seconds`). It is the longest time for one chat
request. It includes all retries and the read of the whole reply. A request
past this limit fails with `ModelRequestTimeout` and is not retried. A
native compaction request (`/responses/compact`) does not stream: the
request limit is its read timeout and its deadline. An old stored value of
the removed option still loads, so that an upgrade does not fail.

A failed call with no usage costs an estimate when the provider can have
read it: a read timeout, a cancel or the request limit, before or after
the first chunk, a transport error after the send, or an error event
inside an open stream (TASK-169, TASK-175). The estimate is the input of
the reservation at the uncached input rate, plus the streamed output
estimate, at most the reservation (`cost_source` `estimated`). The same
rule applies to an unstreamed request, with no output part. An HTTP error
before the stream opens, or a connection that never sent the request,
costs nothing. A request that the provider
refuses (an HTTP 4xx status except 408, a spent quota or a rate limit)
costs nothing (`cost_source` `refused`). An error event inside an open
stream is not a refusal. A failed stream with usage costs
that usage.

The other keys are in `ProvidersConfig` (`app/src/hagent_app/providers/config.py`).

## Pins

A code agent **pins** a chat message when it needs a response from the
operator (TASK-158): a fact or a decision that only the operator has.
Nothing waits. The agent goes on with its work. The operator replies to
the pinned message in the chat, replies and unpins it, or unpins it.

Terms:

- **Chat message of the agent**: a message of a code agent in its chat.
  A **post** is a message that the agent posted with `self.pin`. A **turn
  reply** is the final text of a conversation turn that ended ok.
- **Message ID**: `post-<32 hex>` for a post, `turn-<turn ID>` for a turn
  reply.
- **Pin**: a mark on one chat message of the agent, with a short title.
  The pin is **open** until the operator or the agent unpins it. A
  message has at most one open pin.
- **Reply**: a chat message of the operator that answers a pin.

### Pin tools

Only code agents have these tools, in a turn (`self__pin`,
`self__unpin`, `self__list_pins`) and in code (`hagent.self.pin`,
`hagent.self.unpin`, `hagent.self.list_pins`, and `hagent self pin`).

| Tool | Arguments | Result |
|---|---|---|
| `self.pin` | `title` (1 to 120 characters), and either `text` (a new post, at most 8000 characters) or `message_id` | `pin_id`, `message_id`, `new`. An open pin of the same message stays: `new` is false, and the title does not change. |
| `self.unpin` | `pin_id` | `pin_id`, `changed` (false when the pin was not open). |
| `self.list_pins` | none | `pins`: the open pins of the agent, each as a pin object. |

- Scope: each tool acts only on the chat messages and the pins of the
  invocation agent. A message ID or a pin ID of another agent fails with
  `not_found`, as a missing ID does.
- An agent has at most 20 open pins. A pin past the limit fails with
  `pin_limit` and posts nothing.
- The stall pin of a goal (title "Goal paused: the agent needs the
  operator") belongs to the app. The app pins it also past the limit.
  `self.unpin` of the stall pin fails with `stall_pin`. `self.pin` with
  its title fails with `invalid_arguments`.
- A dry run (a test invocation) pins nothing. A shadow agent pins for
  real: a pin reaches the operator, not HA.
- Each new pin sends one notice (see "Pin notice settings") and a `pins`
  change event. A runaway guard limits the notices: at most 10 for each
  agent in one hour. Above the limit, the app logs the pin and sends no
  notice. The pin itself works.
- The turn prompt lists the open pins of the agent. The goal verifier
  accepts the final text of a turn with an open pin (see
  `turns.goal_stall_turns`).
- `operator.ask` is removed. A call fails with `tool_removed`, and the
  message names `self.pin`.

### Pin object

```json
{"id": "<32 hex>", "agent_id": "...", "message_id": "post-<32 hex>",
 "title": "Room order", "pinned_at": "...", "open": true,
 "critical": false, "kind": "question", "state": "open",
 "question": {"choices": [{"id": "yes", "label": "Yes"}], "expires_at": null},
 "unpinned_at": null, "unpinned_by": null,
 "message": {"text": "...", "at": "...", "turn_id": 13},
 "reply_count": 1,
 "replies": [{"invocation_id": "<32 hex>", "user_id": "<HA user ID>",
              "text": "...", "at": "..."}]}
```

- `title` and `message` are text of the agent. `message` is `null` when
  the message is not there any more.
- `critical` is true when a machine agent sent the message with
  `notify: "critical"` and its definition has `machine.notify_critical`.
- `kind` says what the pin asks (TASK-210.26): `question` or `request` (a
  harness request) for a machine agent, else `notice`. `state` is the state of
  the question or the request, and null for a notice. `question` is null for the
  other kinds.
- `unpinned_by` is `agent`, `operator`, or the HA user ID of the
  operator.
- `replies` holds the newest 20 replies in a list, and each reply in a
  reply or unpin result.

### List open pins

`GET api/pins` returns `{"pins": [...]}`: the open pins of all agents
that exist, newest first. Each pin also has `agent_name`.

`GET api/agents/{id}/pins` returns `{"agent_id", "pins"}`: the pins of
one code agent, newest first. The query `state` is `open` (the default)
or `all`. `limit` is 1 to 200 (default 50). A pipeline agent gets 404.

### Reply to a pin

`POST api/agents/{id}/pins/{pin_id}/reply` with
`{"text": "...", "unpin": false}`. `text` is 1 to 8000 characters.
`unpin` is optional. `model` and `reasoning_effort` are optional, as in
"Model and effort of one message" (TASK-161).

The app sends the text as a chat message of the operator (see "Chat"),
with `reply_to`: the pin ID, the message ID, the title and the quote. The
turn prompt shows the pin and the quote in a data frame, apart from the
text of the operator. Then the app stores the reply, and with
`unpin: true` it unpins the pin. The answer is 202 with
`{"invocation_id", "pin"}`.

- A pin of another agent, or a missing pin, gets 404 `pin_not_found`.
- A refused chat message (for example the agent is off) stores nothing:
  no reply and no unpin.
- A reply to a pin that is not open is allowed.

### Unpin a pin

`POST api/agents/{id}/pins/{pin_id}/unpin` unpins the pin and returns the
pin object. An unpin of a pin that is not open changes nothing and
returns 200.

### User of a reply

The app records the HA user of the Ingress request (`X-Remote-User-Id`)
as `user_id` of the reply and as `unpinned_by`. The app trusts this
header only when the TCP peer is the Supervisor address, `172.30.32.2`.
From any other peer, the app ignores the header. This applies also when
`ingress.allowed_addresses` admits more addresses. Without a trusted
header, `user_id` is `null` and `unpinned_by` is `operator`. Each user of
the UI can reply and unpin: a pin has no list of users.

## Integration link

The HA integration connects to the app over a WebSocket, the **integration
link**. `docs/link.md` describes the link protocol. The management UI does
not use the link.

`GET api/link/ws` opens the link. It is the only path that the Ingress
guard does not check (the exact path, not its subpaths), because HA Core connects from its own address. The
request must carry `Authorization: Bearer <secret>`. Without the right
secret, the app answers 401 `unauthorized` and does not open the WebSocket.

### Set-up information

`GET api/integration` returns what the integration set-up needs. The
Ingress guard checks this route like every other route, so only HA
administrators can read the secret.

```json
{"host": "<app host name>", "port": 8099, "path": "/api/link/ws",
 "secret": "<shared secret>", "protocol": 1, "revision": 2,
 "connections": 1}
```

- `host`: the host name of the app on the internal network.
- `secret`: the shared secret. The app creates it on the first start and
  keeps it in the file `link_secret` in the data directory (mode 0600).
- `protocol` and `revision`: the link protocol version and its revision
  (`docs/link.md`).
- `connections`: the number of open link connections.

### Link options

The `link` section of the app options has these keys:

| Key | Default | Content |
|---|---|---|
| `discovery` | `true` | Send the host, the port and the secret to the Supervisor. HA then offers to set up the integration. It applies only inside an app container. |
| `supervisor_url` | `"http://supervisor"` | The Supervisor API. |
| `host` | `""` | The host name for the integration. An empty value selects the host name of the container. |
| `refresh_seconds` | `300` | The interval of the full agent refresh on the link (cost today and budget state). |
| `agent_update_seconds` | `10` | The shortest interval between two reads of the run durations of one agent for the agent snapshot (`docs/link.md`, revision 10). Status changes still send the snapshot at once. 0 reads the durations for each snapshot. |

## Rules

A **rule** is a fast path that an agent writes with the `self` tools
(design section 10). The agent owns its rules. The user can read them, roll
them back, turn them off, delete them and run backtests in the management
UI. They can also put a rule in shadow. Rule IDs, like other IDs,
are 32 hexadecimal characters.

Terms:

- **Rule version**: one spec of a rule that never changes. A change adds a
  version. The current version answers invocations (design section 10.6).
- **Backtest**: a run of one rule version against the agent's recorded
  history. It writes nothing (design section 10.7).
- **Case**: one past invocation in a backtest.
- **Trial**: an agent turn that runs next to a rule that answered. It
  writes nothing. Only the rule result takes effect (design section 10.1).
- **Shadow run**: a run of a rule in the state `shadow` on a live
  invocation that an agent turn answered. It never answers and never
  writes. The app compares the rule result with the turn result (design
  section 10.9).
- **Coverage**: the part of the invocations that a rule matched or
  answered (see "Run a backtest" and "Read the rule coverage").
- **Agreement template**: the `agreement` template of the rule. It receives
  `rule_result` and `agent_result`, and renders true when they agree. A rule
  without it agrees when the two results have the same JSON form.

Each rule is a rule handler of the agent's pipeline. A change through these
routes adds a pipeline version with the author `user` (see "Pipeline").

Every route under `api/agents/{id}/rules` reads or changes the rules of one
live agent only. A rule of another agent gives 404 `rule_not_found`.

Errors of the rule routes:

| Status | Code | Cause |
|---|---|---|
| 400 | `invalid_body` | A field has the wrong type or is out of range. |
| 404 | `agent_not_found` | The agent does not exist, or the user deleted it. |
| 404 | `rule_not_found` | The agent has no rule with this ID, or it deleted the rule. |
| 404 | `version_not_found` | The rule has no version with this number. |
| 404 | `backtest_not_found` | The rule has no backtest with this ID. |
| 409 | `backtest_running` | A backtest of this rule runs already. |
| 402 | `budget_too_low` | A model-call handler backtest: the remaining agent budget is less than its estimated cost (task-51.3). |
| 422 | `not_supported` | A sub-agent handler: it does not run in a backtest (task-51.5). |
| 409 | `rule_is_draft` | The user tried to activate a draft rule. |
| 409 | `too_many_shadow_rules` | The agent has 10 shadow rules already. |
| 422 | `invalid_rule` | The stored spec of the version is not valid any more. |
| 503 | `not_ready` | The rule engine is not running. |

### List rules

`GET api/agents/{id}/rules`

Returns the rules of the agent in the order that the router tests them:

```json
{"rules": [{"id": "<32 hex>", "position": 0, "state": "active",
  "current_version": 2, "latest_version": 2,
  "updated_at": "2026-11-15T10:00:00+00:00", "spec": {"name": "...", "...": "..."}}]}
```

`state` is `draft`, `active`, `shadow` or `off`. Only active rules answer
invocations. A shadow rule runs next to the agent turn with no effect
(design section 10.9). `spec` is the current version. The rule spec is described in
the app README, section "Rules". A python action (design section 10.8)
has the form `{"type": "python", "script": "...", "limits": {...}}`. The
management UI shows the script read-only. A decision action can name its
own decision model (`"model": {"provider", "model"}`). A model action
(design section 10.10) has the form `{"type": "model", "model": {...},
"instructions": "...", "skills": [...], "tools": [...], "include": {...},
"max_tool_calls": 10, "max_tokens": 100000, "timeout_seconds": 120,
"fork": false}`. With `fork: true`, the handler runs as a fork (see "Fork
tool"): it answers the invocation at once with `{"fork_id", "status":
"started"}`, and the model call runs in the fork. Such a rule cannot have
`result`, `writes` or `cache` (`rule_invalid`). The handler declines when
the agent runs the most forks (`fork: fork_limit: ...`), and when the
caller needs a structured result. A backtest or a shadow run of it runs
the model call inline and starts no fork. A handler fork adds no marker
to the main history. When it ends, the rule statistics get the run with
its outcome and the fork cost, and its step in `handler_chain` of the
starting invocation gets `fork`: `{"invocation_id", "outcome",
"cost_pusd"}`; a failed fork makes the step `failed`. No model action can
name the tool `self.fork` (`rule_invalid`), and `["*"]` leaves it out.
A sub-agent action (design section 7.6) has the form `{"type":
"sub_agent", "sub_agent": "<ID or name>", "text": "<template>",
"include": {...}, "timeout_seconds": 120}`. `self.create`,
`self.update` and `self.change_pipeline` refuse a `sub_agent` that is not
a live sub-agent of the agent (`not_a_sub_agent`). A backtest of a
sub-agent handler fails with 422 `not_supported`.

### Read a rule

`GET api/agents/{id}/rules/{rule_id}`

Returns the rule with the spec of the current version, and the statistics
of each version (design section 10.4):

```json
{"id": "<32 hex>", "rule_id": "<32 hex>", "state": "draft",
 "current_version": 2, "latest_version": 2, "deleted": false,
 "spec": {"...": "..."},
 "versions": [{"version": 1, "created_at": "...", "matched": 10,
   "answered": 9, "declined": 1, "cache_hits": 0, "errors": 0,
   "cost_usd": 0.0, "last_used_at": "...", "last_error": null,
   "last_error_at": null,
   "last_decline": "python: the script timed out (wall_time limit)",
   "last_decline_at": "...",
   "backtest": {"runs": 1, "cost_usd": 0.0, "agreement_rate": 0.9,
                "last": <backtest without cases>},
   "trial": {"runs": 5, "agreed": 4, "disagreed": 1, "errors": 0,
             "budget": 0, "agreement_rate": 0.8, "cost_usd": 0.004},
   "shadow": {"matches": 6, "agreed": 4, "disagreed": 1, "declined": 1,
              "errors": 0, "skipped": 0, "budget": 0,
              "agreement_rate": 0.8, "cost_usd": 0.0}}]}
```

- The live counters (`matched` to `cost_usd`) count real invocations only.
  Backtests, trials and shadow runs never change them.
- `last_decline` is the reason of the last decline of the version, or
  `null`. A python action that fails declines with a reason that starts
  with `python:` (design section 10.8).
- `backtest.agreement_rate` is the rate of the newest backtest of the
  version. `backtest.cost_usd` is the sum of all its backtests.
- `trial.agreement_rate` is agreed trials divided by agreed and disagreed
  trials. `trial.budget` counts trials that the budget stopped.
- `shadow.matches` counts the shadow runs of the version. A run with no
  match is not recorded. `shadow.agreement_rate` is agreed runs divided by
  agreed and disagreed runs. `shadow.budget` counts runs that the budget
  stopped. `shadow.cost_usd` is the cost of their decision requests.

### Read a version

`GET api/agents/{id}/rules/{rule_id}/versions/{version}`

```json
{"rule_id": "<32 hex>", "version": 1, "spec": {"...": "..."}}
```

### Roll a rule back

`POST api/agents/{id}/rules/{rule_id}/rollback`

```json
{"version": 1}
```

The version becomes the current version. Its statistics continue. The state
of the rule does not change. The response is
`{"id": "<rule ID>", "version": 1, "state": "active"}`.

### Set the state of a rule

`POST api/agents/{id}/rules/{rule_id}/state`

```json
{"state": "off"}
```

`state` is `off`, `shadow` or `active`. `off` stops the rule: the router
does not test it, so the agent turn answers. `shadow` runs the rule next to
each agent turn with no effect (design section 10.9). The user can set
`shadow` from each state. `active` turns an `off` or `shadow` rule on. The
usual path to `active` is from `shadow`.
The user cannot activate a `draft` rule. The agent activates a draft after
its backtest (design section 10.7). The current version does not change.
The response is `{"id": "<rule ID>", "version": 2, "state": "off"}`.

Errors: 409 `too_many_shadow_rules` when the agent has 10 shadow rules
already, 400 `invalid_body` for another `state`, 404 `rule_not_found` for
a rule of another agent or a deleted rule, and 409 `rule_is_draft` for
`active` on a draft rule.

### Delete a rule

`DELETE api/agents/{id}/rules/{rule_id}`

The rule stops at once and leaves the rule list. Its versions and their
statistics stay for history. The response is `{"deleted": "<rule ID>"}`.
A deleted rule gives 404 `rule_not_found` for a later change.

### Run a backtest

`POST api/agents/{id}/rules/{rule_id}/backtests`

```json
{"version": 2, "days": 7, "limit": 20, "live": true}
```

Every field is optional.

| Field | Default | Rules |
|---|---|---|
| `version` | the current version | 1 or more. A draft version can run a backtest. |
| `days` | 7 (option `backtest.default_days`) | 1 to `backtest.max_days` (30). The window ends now. |
| `limit` | 20 for a decision action (option `backtest.decision_cases`), 20 for a model action (option `backtest.model_cases`), 50 for a python action (setting `rule_backtest_cases`), else 1000 | 1 to `backtest.max_cases` (1000); for a model action 1 to `backtest.max_model_cases` (50). The most matched invocations. A model action (model-call handler) first checks the budget: the error `budget_too_low` when the remaining agent budget is less than the estimated cost. Its result also has `sampled` (the model runs) and `case_limit`. |
| `live` | `true` | `false` replays recorded decision answers only. |

The app runs the backtest and answers when it ends. The steps:

1. Select the past invocations of the agent in the window that have an
   agent result: an agent turn that answered (`path` `agent_turn`, `status`
   `ok`), or a finished trial. Dry runs, wake-up (source `review`),
   Assist, chat, test and fork invocations do not count. The newest come first.
2. For each one, render the match template. If it matches, run the rule
   with the recorded values (see "Replay rules"). The backtest stops after
   `limit` matched invocations.
3. Compare the rule result with the agent result with the agreement
   template.
4. Store the counters, the agreement rate, the cost and each case.

Replay rules:

- `now()` returns the time of the past invocation, in HA's time zone.
- The input entities have their recorded states. The other entities in the
  read scope have their current states.
- Context items: a value that a rule recorded for the invocation comes
  first. A `history` item reads statistics for the window that ends at the
  time of the invocation. An `invocation_history` item reads the
  invocations before it. An `action_response` item uses the response of the
  same action in the agent turn of the invocation; without it, the case is
  `skipped`. A `store_file` item uses the same read in the turn, else the
  current file. Each item gets the scope check of the live rule.
- Decision actions: the backtest replays the recorded answer of the same
  request (the same model, values and questions) with no cost. Without one,
  it sends the request if `live` is true, else it skips the case. Each live
  request counts towards the budget of the agent. When the budget is spent,
  the backtest stops with the status `budget`.
- Python actions: the script runs in a sandbox scratch folder with the
  input document of the past invocation (design section 10.8). The whole
  backtest has a time budget, the `rule_backtest_seconds` setting (120 s).
  At the budget it stops the running case and ends with the status
  `time_limit`. These runs do not count towards `runs_per_turn`: the case
  limit and the time budget bound them.
- Writes: the backtest checks each rendered write against the scope, and
  records it in the case. A write that fails the
  check makes the case `error`. The backtest never sends a write to HA, and
  writes no audit row.

Response (status 200): a backtest object with its cases.

```json
{"id": "<32 hex>", "rule_id": "<32 hex>", "version": 2, "agent_version": 3,
 "status": "ok", "started_at": "...", "finished_at": "...",
 "since": "...", "until": "...", "max_cases": 20,
 "candidates": 12, "matched": 10, "answered": 9, "no_match": 2,
 "compared": 9, "agreed": 8, "disagreed": 1, "declined": 1, "errors": 0,
 "skipped": 0, "live_decisions": 4, "replayed_decisions": 6,
 "coverage": 0.833, "agreement_rate": 0.889, "cost_usd": 0.0004,
 "error": null,
 "cases": [{"seq": 1, "invocation_id": "<32 hex>",
   "invocation_at": "...", "outcome": "agreed", "decision": "replayed",
   "rule_result": 42.0, "agent_result": 43,
   "writes": [{"service": "input_number.set_value",
               "entity_id": "input_number.<flow>", "data": {"value": 42.0}}],
   "detail": null, "seen": null}]}
```

- `status` is `ok`, `budget` (the budget stopped it), `time_limit` (a
  python rule backtest reached its time budget), `failed` or `cancelled`
  (the app stopped). The cases that finished stay in the result.
- `outcome` is `agreed`, `disagreed`, `no_match`, `declined`, `error` or
  `skipped`. `detail` says why for `declined`, `error` and `skipped`.
- `agreement_rate` is `agreed / compared`, or `null` when no case was
  compared. Skipped, declined and failed cases do not count.
- `answered` counts the matched cases where the rule gave a result.
  `coverage` is `matched / candidates`, or `null` when the backtest
  considered no case.
- `seen` is `null`, except for the first 10 `no_match` cases. There it
  holds what the match template saw: `source`, `inputs`, `data`,
  `context` (empty at the match step), and `states`: the states of the
  entities that the template names as constants, from the scoped view
  (`null` for an entity that is missing or outside the scope). The JSON
  form has at most 4,000 characters.
- The `self.backtest_rule` tool returns the same object without the cases,
  plus `coverage` (`considered`, `matched`, `answered`, `declined` and
  `rate`), `notable_cases` (at most 20 disagreed, error and skipped
  cases) and `unmatched_samples` (at most 5 `no_match` cases with
  `seen`).
- `decision` is `replayed` or `live` for a decision action, else `null`.

### List backtests

`GET api/agents/{id}/rules/{rule_id}/backtests`

Returns `{"backtests": [...]}`: the newest 50 backtests of the rule, without
`cases`.

`GET api/agents/{id}/rules/{rule_id}/backtests/{backtest_id}` returns one
backtest with its cases. The app deletes the cases after the retention
period (option `backtest.retention_days`, 30 days). The summary stays.

### List trials

`GET api/agents/{id}/rules/{rule_id}/trials`

Returns `{"trials": [...]}`: the newest 50 trials of the rule.

```json
{"id": "<32 hex>", "rule_id": "<32 hex>", "version": 2,
 "invocation_id": "<32 hex>", "turn_id": "<32 hex>",
 "created_at": "...", "finished_at": "...", "status": "agreed",
 "rule_result": 42.0, "agent_result": 43, "detail": null,
 "cost_usd": 0.0012}
```

`status` is `running`, `agreed`, `disagreed`, `error`, `budget` (the budget
was spent before or during the turn) or `cancelled`.

### List shadow runs

`GET api/agents/{id}/rules/{rule_id}/shadow-runs`

Returns `{"shadow_runs": [...]}`: the newest 50 shadow runs of the rule
(design section 10.9).

```json
{"id": "<32 hex>", "rule_id": "<32 hex>", "version": 2,
 "invocation_id": "<32 hex>", "turn_id": "<32 hex>",
 "created_at": "...", "finished_at": "...", "status": "agreed",
 "rule_result": 42.0, "agent_result": 43,
 "writes": [{"service": "input_number.set_value",
             "entity_id": "input_number.<flow>", "data": {"value": 42.0}}],
 "detail": null, "cost_usd": 0.0}
```

- `status` is `agreed`, `disagreed`, `declined`, `error`, `skipped`,
  `budget` (the budget was spent after the match, before or during the
  run) or `cancelled` (the app stopped after the match). A run with no
  match is not recorded.
- `rule_result`, `agent_result` and `writes` hold at most 4,000
  characters of JSON. A longer value is `{"truncated": "<start>"}`. Each
  rule version keeps its newest 500 runs, and the app deletes runs after
  the retention period (option `backtest.retention_days`).
- `created_at` is the time of the invocation. `rule_result` never reached
  the caller.
- `writes` lists the service calls and the managed output values
  (`{"output", "value"}`) that the rule would make. The app checked them
  against the scope and never sent them.

### Read the rule coverage

`GET api/agents/{id}/rules/coverage?days=7`

Returns the share of the agent's invocations that rules answered in the
last `days` days (1 to 30, default 7). The count includes each invocation
that ran, that is not a dry run, and whose source a rule can answer (not
the wake-up with the source `review`, Assist, chat, test or fork).

```json
{"days": 7, "since": "...", "invocations": 40, "answered_by_rules": 25,
 "share": 0.625,
 "by_source": [{"source": "schedule", "invocations": 30,
   "answered_by_rules": 25, "share": 0.833}],
 "rules": [{"rule_id": "<32 hex>", "answered": 25, "not_answered": 2,
   "share": 0.625}]}
```

- `share` is `answered_by_rules / invocations`, or `null` when no
  invocation counts.
- `by_source` splits the count by source. Scheduled invocations have the
  source `schedule`.
- `rules` lists each rule that answered, declined or failed an invocation
  in the period. `not_answered` counts the invocations where the rule
  matched but an agent turn answered. `share` is `answered / invocations`.

Errors: 400 `invalid_body` for `days` out of range. The tool
`memory.rule_stats` without `rule_id` returns the same object.

### Check a template

`POST api/rules/check-template`

```json
{"template": "{{ states('sensor.<room>_temperature') | float > 20 }}"}
```

The app checks the template against the supported subset
(`docs/rule-templates.md`): syntax, functions, filters, tests and blocked
statements. It does not render it. The response is
`{"ok": true, "error": null}`, or `{"ok": false, "error": "<message>"}`
with status 200.

## Inspect

The inspect routes are read-only (design section 7.2, "Inspect"). They
read the records that the runtime writes: invocations, agent turns, the
tool audit log, provider calls and triggers. The UI reads
rules, backtests and trials through the rule routes.

Terms:

- **Invocation**: one request to an agent, from any source (design section
  9). The router writes one record for each invocation.
- **Trace**: the full record of one invocation: the request, the agent
  turns with their messages, each tool call with its scope decision, each
  compaction, the result and the cost.
- **Scope decision**: `allowed` or `denied`. The executor writes an audit
  row for each denied call and each change to HA. A tool call without an
  audit row passed the scope check, so its decision is `allowed`.
- **Effective scope**: the HA scope of an agent, resolved to entity IDs
  with the current HA registries and states.

Rules for all inspect routes:

- No route returns an API key, the link secret or an old approval action
  ID. The app replaces each approval action ID and approval tag of an old
  record with
  `[redacted]`. It also replaces each stored API key and the link secret
  with `[redacted]` in every response, also inside error text and tool
  results.
- `limit` is 1 to 500. The default is 100.
- `agent_id` is optional where this section does not put it in the path.
  It must be 32 hexadecimal characters.
- A query parameter that is not valid gives 400 `invalid_query`.
- Before the app is ready, each route gives 503 `not_ready`.
- Money fields end in `_usd` and hold US dollars as JSON numbers.

### List invocations

`GET api/inspect/invocations?agent_id=&source=&path=&status=&q=&since=&before=&dry_run=&limit=`

Returns the newest invocations first, and `now`: the time of the app
before the query, in UTC. A client that asks for newer invocations later
uses `now` as `since`, so that the client clock never counts:

```json
{"now": "2026-11-21T10:00:00.123456+00:00",
 "invocations": [{"id": "<32 hex>", "agent_id": "<32 hex>",
  "source": "invoke", "source_key": "invoke", "conversation_id": null,
  "dry_run": false, "created_at": "...", "started_at": "...",
  "finished_at": "...", "status": "ok", "path": "agent_turn",
  "fallback_reason": null, "error_code": null, "request_id": null,
  "agent_version": 3, "rule_id": null, "rule_version": null, "rule_detail": null,
  "pipeline_version": 4, "coalesced_into": null,
  "turn_id": "<turn ID>", "result_preview": "21.5",
  "cost_usd": 0.0021, "input_tokens": 900, "uncached_input_tokens": 300,
  "cache_read_tokens": 600, "cache_write_tokens": 0, "output_tokens": 40,
  "reasoning_tokens": 12}]}
```

| Parameter | Content |
|---|---|
| `source` | The source of the invocation, for example `invoke`, `schedule` or `assist`. |
| `path` | `rule`, `agent_turn`, `fallback`, `code`, `conversation` or `machine`. |
| `status` | `queued`, `running`, `ok`, `fallback`, `error`, `cancelled` or `coalesced`. |
| `q` | The history search. A text match that ignores case, on the request, the result and the error of the invocation, and on the input and the result of its agent turns. At most 200 characters. |
| `since` | An ISO time with a time zone, in the years 1970 to 9000. Only invocations created at or after it. With `before`, it gives a date range. |
| `before` | An ISO time. Only invocations created before it. Use the `created_at` of the last item to load the next page. The app converts a time with another offset to UTC first. |
| `dry_run` | `true` adds test invocations. The default is `false`. |

`result_preview` is the first line of the result, or of the error when
the invocation has no result. A text result shows as plain text, other
results as JSON text. The preview has at most 160 characters. The app
reads the first 2000 characters after the leading white space, replaces
each whole secret, and then drops the end of a cut text that can hold a
part of a secret. It is `null` when the
invocation has no result and no error, for example while it runs.

`request_id` is the provider request ID of the provider error that ended
the invocation (TASK-91). A **provider request ID** is the value of the
response header `x-request-id` that OpenAI and OpenRouter send. The
support of the provider finds a request by it. It is `null` when the
invocation did not end with a provider error, or when the response had no
such header. Only the conversation turns of code agents set it. The
provider calls of every invocation have their own `request_id` (see
"Read an invocation trace").

`coalesced_into` is the ID of the head of a part (see "Event and schedule
data"): the invocation that answered a `coalesced` part, or the cancelled
head of a `cancelled` part. It is `null` for every other invocation.

`cost_usd` is the cost that the router recorded when the invocation ended.
The trace sums the provider calls, which can include later background
cost.

The token fields are the sums of the provider calls of the invocation:

- **Uncached input** is the input tokens without the cache-read and
  cache-write tokens. The sum clamps each call at 0.
- `input_tokens` includes the cache-read and cache-write tokens.
- `output_tokens` includes `reasoning_tokens`. **Reasoning tokens** are
  the output tokens that the model used to reason. The provider bills them
  as output.
- An invocation without provider calls has 0 in each token field.

#### Conversation turns in the inspect routes

A **conversation turn** is one model run of a code agent (see "Wake
reasons of a code agent"). Since TASK-71, each conversation turn has an
invocation row, so that the list, the trace, the summary and the Cost
view show it:

- `id` is `code-<agent ID>-<turn ID>`. The provider calls and the audit
  rows of the turn have this invocation ID.
- `source` is `wake:` and the wake reasons of the turn, joined with `+`,
  for example `wake:chat+schedule`. No caller can send this source.
- `path` is `conversation`. `source_key` is `wake`.
- `status` is `running`, `ok`, `error` (the turn failed: `error_code`
  `turn_failed`, or `budget` when the daily budget stopped it) or
  `cancelled` (the app stopped during the turn: `error_code`
  `interrupted`).
- `cost_usd` is the sum of the provider calls of the turn when it ended.
- The list item and the trace have `turn`: `{"turn_id", "reasons",
  "status", "reloaded", "chat_invocation_ids"}`. `status` is the status of
  the turn (`running`, `ok`, `failed` or `interrupted`).
  `chat_invocation_ids` names the chat invocations whose message the turn
  held.

A chat invocation of a code agent has the path `conversation` too, and
the list item and the trace have `answered_by`:

```json
{"turns": [{"invocation_id": "code-<agent ID>-6", "turn_id": 6,
            "status": "failed"},
           {"invocation_id": "code-<agent ID>-7", "turn_id": 7,
            "status": "ok"}],
 "cost_usd": 0.0042, "model_calls": 3, "input_tokens": 900,
 "uncached_input_tokens": 600, "cache_read_tokens": 300,
 "cache_write_tokens": 0, "output_tokens": 80, "reasoning_tokens": 0}
```

- `turns` lists each turn that held the message, oldest first. A failed
  turn counts, because its provider calls cost money too.
- `cost_usd`, `model_calls` and the token fields are the sums of the
  provider calls of these turns. A turn that held two messages counts in
  full for each of them.
- The `cost_usd` and the token fields of the chat invocation itself stay
  0: the turn rows hold the cost, so that the summary counts each provider
  call once.

The turn rows of earlier turns come from migration 1480: it writes a row
for each turn in `code_turns` of an agent that the database holds, with
the cost from the provider calls. Earlier turns have no tool calls in the
trace.

#### Run durations in HA

The integration link sends the duration of the last run and of the last
conversation turn of each agent, with the mean and the 95th percentile
of the last 100 (TASK-153, `docs/link.md`, "Run durations"). It reads the
same rows as this route: the duration is `finished_at` minus
`started_at`. HA shows them as the sensors "Last run duration" and "Last
turn duration" of the agent device. The turn rows feed only the turn
sensor.

### Invocation summary

`GET api/inspect/invocations/summary?agent_id=&since=&until=&bucket=&dry_run=`

Returns the invocation counts, the cost and the tokens in a time range, by
bucket. A **bucket** is one hour or one local day of the range.

```json
{"since": "2026-11-20T10:00:00+00:00", "until": "2026-11-21T10:00:00+00:00",
 "bucket": "hour",
 "total": {"count": 40, "cost_usd": 0.42,
           "by_path": {"rule": 30, "agent_turn": 8, "fallback": 1,
                       "code": 0, "conversation": 0, "machine": 0,
                       "none": 1},
           "by_source": {"invoke": 12, "schedule": 28},
           "by_status": {"ok": 38, "fallback": 1, "running": 1},
           "input_tokens": 50000, "uncached_input_tokens": 20000,
           "cache_read_tokens": 30000, "cache_write_tokens": 0,
           "output_tokens": 2000, "reasoning_tokens": 500},
 "buckets": [{"start": "2026-11-20T10:00:00+00:00",
              "end": "2026-11-20T11:00:00+00:00",
              "...": "the total fields"}]}
```

| Parameter | Content |
|---|---|
| `since` | An ISO time with a time zone. The start of the range. The default is `until` minus 24 hours (`hour`) or minus 30 days (`day`). |
| `until` | An ISO time with a time zone. The end of the range (not included). The default is now. |
| `bucket` | `hour` (the default) or `day`. |
| `dry_run` | `true` adds test invocations. The default is `false`. |

- The local time zone of the app aligns the buckets: an hour bucket starts
  at a full local hour, a day bucket at local midnight. A day has 23 or 25
  hours when the clock changes. The app reads the zone from `TZ`, else it
  uses the current offset of the system clock.
- `buckets` lists every bucket of the range in time order, also the
  buckets without invocations. The app cuts the first and the last bucket
  to the range. `start` and `end` have the local offset. Use them as
  `since` and `before` of "List invocations" to list the invocations of
  one bucket.
- `by_path` counts each path. `none` counts the invocations without a
  path, for example the invocations that run, that the router refused, or
  that merged into another invocation (`coalesced`).
  `by_source` and `by_status` hold only the values that occur.
- `cost_usd` and the token fields have the same meaning as in "List
  invocations".
- The range is at most 31 days for `hour` and at most 366 days for `day`.
- `since` and `until` are in the years 1970 to 9000.
- The retention of code agents (setting `code.code_retention`, TASK-214)
  deletes old invocation rows. The cap (`turns_per_agent`) can delete rows
  that are older than 8 days. So the counts of a range older than 8 days
  can become smaller. The cap keeps each invocation that a provider call
  names, so `cost_usd` and the token fields do not change.

Error: 400 `invalid_query` for a time without a time zone or outside
the years 1970 to 9000, a `since` that is not before `until`, or a range
that is too long.

### Read an invocation trace

`GET api/inspect/invocations/{invocation_id}`

The route takes three forms of `invocation_id` (TASK-101):

- 32 hex characters: an invocation of the router.
- `code-<agent ID>-<turn ID>`: a conversation turn of a code agent (see
  "Conversation turns in the inspect routes"). The turn ID has 1 to 18
  digits.
- `code-<agent ID>-<turn ID>-cache`: the run of a compaction before the
  prompt cache expired (see "Compaction before the cache expires").

An ID of another form, or an ID with no data, gives 404
`invocation_not_found`.

The example shows the trace of a pipeline agent. The trace of a
conversation turn of a code agent has the differences in the list below.

```json
{"invocation": {"...": "the list fields", "request": {}, "result": 21.5,
                "error": null},
 "coalesced": {"count": 0, "invocation_ids": []},
 "turns": [{"id": "<turn ID>", "status": "ok", "stop_reason": null,
   "input": {}, "prompt": "...", "result": 21.5, "messages": [],
   "usage": {"requests": 2, "tool_calls": 1, "input_tokens": 900,
             "cache_read_tokens": 600, "cache_write_tokens": 0,
             "output_tokens": 40},
   "tool_calls": [{"seq": 1, "tool": "ha.call_service", "arguments": {},
     "ok": true, "error_code": null, "result": {}, "result_chars": 2,
     "cut": false, "scope_decision": "allowed", "audit": <audit entry>}],
   "compactions": [{"id": 1, "kind": "tool_result_cut", "detail": {},
                    "summary": null}]}],
 "audit": [<audit entry>],
 "provider_calls": [{"id": 1, "started_at": "...", "finished_at": "...",
   "call_type": "chat", "purpose": "turn", "provider": "openai",
   "model": "...", "status": "ok", "error": null, "request_id": null,
   "upstream": null,
   "stream": {"streamed": true, "events": 52, "first_event_s": 1.2,
              "last_event_s": 4.8, "silent_s": 0.1,
              "parts": {"thinking": 1, "text": 1}, "bytes": 610,
              "estimated_output_tokens": 153},
   "input_tokens": 900,
   "uncached_input_tokens": 300, "cache_read_tokens": 600,
   "cache_write_tokens": 0, "output_tokens": 40, "reasoning_tokens": 12,
   "cache_hit_ratio": 0.667, "cache_lifetime": "12h",
   "cache_lifetime_sent": true, "reasoning_effort": "low",
   "reasoning_effort_sent": true,
   "rates": {"input": 2.0, "cache_read": 0.5, "cache_write": 2.0,
             "output": 8.0},
   "costs": {"input": 0.0006, "cache_read": 0.0003, "cache_write": 0.0,
             "output": 0.00032},
   "cost_usd": 0.00122, "cost_source": "price_table",
   "computed_cost_usd": 0.00122, "provider_cost_usd": null, "drift": null,
   "price_source": "override", "price_version": null,
   "reserved_usd": 0.01}],
 "trials": [{"id": "<32 hex>", "rule_id": "<32 hex>", "version": 2,
   "status": "agreed", "rule_result": 21.5, "agent_result": 21.5,
   "cost_usd": 0.0012}],
 "cost": {"total_usd": 0.00122, "input_tokens": 900,
          "uncached_input_tokens": 300, "cache_read_tokens": 600,
          "cache_write_tokens": 0, "output_tokens": 40,
          "reasoning_tokens": 12, "cache_hit_ratio": 0.667,
          "costs": {"input": 0.0006, "cache_read": 0.0003,
                    "cache_write": 0.0, "output": 0.00032},
          "unpriced_calls": 0}}
```

- `coalesced` gives the parts that merged into this invocation (task-57):
  `{"count": <all parts>, "invocation_ids": [...]}`. `invocation_ids` holds
  the first 50, in order. `count` is 0 for most invocations.
- `turns` lists every agent turn of the invocation, also trial turns, and
  the model run of each model-call handler (task-51.3). A handler run has
  `input.handler` (`id`, `version`, `type` `model` and `model`), and
  `stop_reason` `answered`, `declined` or the error code. A rule answer
  with a template, decision or python action has no turn.
- `audit` lists every audit row of the invocation, also the writes of a
  rule action.
- `invocation.rule_id` and `invocation.rule_version` name the rule
  version that answered, or that declined or failed before the agent turn.
  Read its spec with "Read a version" in "Rules".
- `invocation.handler_chain` lists each handler that the invocation passed,
  in order: `{"handler_id", "type", "version", "outcome", "reason",
  "turn_id", "invocation_id"}`. `type` is the handler type (`rule`,
  `decision`, `model` or `sub_agent`). `invocation_id` names the sub-agent
  invocation of a sub-agent handler (task-51.5).
  `outcome` is `answered`, `declined`, `failed`, `no_match` or `skipped`
  (the chain reached `guardrails.max_chain_depth`). `reason` is the decline
  reason or the error, if any (task-51.1). A handler model call that a
  guardrail refuses fails the handler with the reason `guardrail <code>:
  ...` (task-51.4). `turn_id` names the turn of a model-call handler run,
  if it ran (task-51.3). An invocation that no handler answered goes to the
  fallback; its turn receives the declined, failed and skipped steps in
  `data._pipeline.handlers`, with approval secrets redacted, and pending
  automatic rollbacks in `data._pipeline.rollbacks`. A caller cannot set
  `_pipeline`. `invocation.pipeline_version` is
  the pipeline version that the invocation used.
- `invocation.rule_detail` is the decline reason or the error of that rule,
  or `null` when the rule answered or no rule matched. The app replaces
  approval action IDs and tags in it with `[redacted]`. An unexpected
  error has a generic text; the app log has the detail. For example:
  `python: the script exited with code 1: ...`.
- `tool_calls[].audit` is the audit row of the call, or `null`.
- The trace of a conversation turn (TASK-71) has one entry in `turns`. Its
  `request_id` is the `request_id` of the invocation. Its `id` is the
  invocation ID, `input` is the wake of the turn, `result` is
  its final text, `prompt` is empty and `messages` is `null`: the tree of
  the agent holds the messages (`.hagent/history/`). `usage.requests` is
  the count of provider calls. `tool_calls` lists each tool call of the
  run, from the Pydantic AI messages, also the calls of the harness tools
  that do not go through the tool executor. Each entry is a preview:
  `arguments` and `result` hold at most 2,000 characters each (`cut` is
  then `true`; `result_chars` is the full length of the result).
  `tool_call_id` is the ID of the call in the run. `history` locates the
  full calls in the tree of the agent: `run_id` (the run in the step
  store, equal to the invocation ID), `path` (the folder of the run,
  `.hagent/history/<run ID>`) and `commit` (the brain commit of the turn
  that holds the run, or `null` when the commit failed or the turn is
  older than TASK-71). Since TASK-200 the commit is on the branch `brain`
  of the brain repository. An older turn names a commit of `main`. A
  squash of the brain repository removes the old commits. For example: `"history": {"run_id":
  "code-<agent ID>-7", "path": ".hagent/history/code-<agent ID>-7",
  "commit": "<commit SHA>"}`. The trace of an invocation that is not a
  conversation turn has no `history`. `calls_pruned` is `true` when the
  retention rule deleted the tool call index of the turn (TASK-66.16):
  `tool_calls` is then empty, and `history` still locates the calls.
  `error_code` is the error code of an executor tool, `retried` for a
  call that the model must send again, `no_result` for a call that got no
  result before the run stopped, or `null`. A failed call takes the first
  unused denied audit row of the same tool and error code: its
  `scope_decision` is then `denied`.
- A cache compaction run has no invocation row. The meter records its
  provider calls under its ID. Its trace comes from these calls and has
  no `turns`, `audit` or `trials`. `invocation.source` is
  `cache_compaction` and `invocation.path` is `conversation`.
  `invocation.created_at` and `invocation.started_at` are the start of
  the first call. `invocation.finished_at` is the end of the last call.
  `invocation.status` is `error` when a call failed or the event has the
  action `failed`, else `ok`.
  `invocation.cost_usd` is the sum of the calls. `invocation.result` is
  the detail of the `cache_compaction` event of the run (see "Compaction
  before the cache expires"), or `null`. `invocation.error` is the
  `error` of that detail, or `null`. `invocation.compacted_turn` is
  `{"invocation_id": "code-<agent ID>-<turn ID>", "turn_id": <turn ID>}`:
  the turn whose conversation the run compacted. A run with no provider
  call of its agent gives 404.
- In the trace of a pipeline agent, `tool_calls[].result` is the full
  result. `cut` is `true` when the model
  received less: a summary, a result file or a cut result.
- A compaction of kind `in_turn` records a compaction inside the turn.
  `detail.strategy` is `clear` or `collapse`. `clear`: the compaction
  strategy replaced old tool results with a placeholder;
  `cleared_tool_results` and `tools` name them. `collapse`: the early
  collapse replaced earlier tool results with their compact form;
  `collapsed_tool_results`, `tools`, `chars` (the full results) and
  `kept_chars` (the compact forms) describe it. `tool_calls[].result` and
  the recorded messages keep the full results in both cases. Two more
  strategies describe the carried reasoning (design section 13.1).
  `replay`: the request had replays of earlier turns. `replays`,
  `replay_chars` (their stored characters), `history_entries` (the
  entries in the message history, which the recorded messages leave out)
  and `tail_entries` (the entries in the first user message of the turn)
  describe it. `replay_off`: the provider refused the request with
  replays, and the turn ran again without them. `replays`, `replay_chars`,
  `epoch`, `epoch_marked` (true when later turns of the epoch send no
  replay) and `error` describe it.
- The response messages of an OpenAI chat model have
  `provider_details.input_transformations`: the reasoning items of the
  input that the model did not see, each with `id`, `action` (`removed`),
  `reason` and `type`. An empty list means that the model saw each item.
- A compaction of kind `tool_result_cut` records one large tool result.
  `detail` holds `tool`, `tool_call_id`, `mode` (the result mode),
  `action` (`summary`, `preview`, `file` or `cut`), `chars`, `kept_chars`,
  `file` and `file_bytes` (or `null`), `error` (why no file was kept, or
  `null`) and `pruned_folders` (result folders that the retention rule
  deleted). For `summary`, it also holds `summary_source` (`model` or
  `structural`), `model`, `usage` (`requests`, `input_tokens`,
  `output_tokens`) and `summary_error`. `summary` holds the summary text.
- `provider_calls` lists every provider call of the invocation: chat,
  decision and embedding calls. Each call has the same fields.
- `purpose` says why the app made the call: `turn`, `review` (a wake-up
  or a review turn of the fallback; a fork that a review turn starts has
  `turn`), `summary` (an epoch summary), `tool_summary` (the summary of a
  large tool result), `decision`, `embedding` (a document passage),
  `recall` (a search query) or `code_turn` (a conversation turn of a code
  agent, also its compaction summaries). It is `null` for calls from
  before this field.
- `cache_hit_ratio` is the cache-read tokens as a share of the input
  tokens. It is `null` when the call has no input tokens.
- `cache_lifetime` is the prompt cache lifetime of the call (see "Cache
  lifetimes"). `cache_lifetime_sent` is `true` when the request named it,
  and `false` when the call used the provider default of the lifetime
  table. A default with `default_needs_markers` counts only for a request
  with cache markers. `cache_lifetime` is `null` when the lifetime is not
  known, when the call did not cache, and for calls from before this
  field.
- `request_id` is the provider request ID of a failed call (see "List
  invocations"). It is `null` for a call that did not fail, for a
  response without the header, and for calls from before this field. A
  call that failed inside an open stream has the ID of the stream.
- `upstream` is the upstream provider that served an OpenRouter call
  (TASK-198). OpenRouter names it in the `provider` field of its response.
  The value is a display name, for example `Anthropic` or `Amazon
  Bedrock`, not a routing slug. It is `null` for calls to other providers,
  for calls without a response, and for calls from before this field.
- `stream` is the stream statistics of the call (TASK-110). It is `null`
  for calls outside the chat model and for calls from before this field.
  `{"streamed": false}` marks an unstreamed call, for example a native
  compaction. For a streamed call, also a failed one:
  - `events` is the count of stream events (Pydantic AI events, not SSE
    chunks) that the call received. 0 means that the stream never gave
    output. For a model call of a machine (purpose `machine`), the
    channel counts the SSE events with a `data:` line (TASK-210.4).
  - `first_event_s` and `last_event_s` are the seconds from the call start
    to the first and the last event, or `null`.
  - `silent_s` is the seconds from the last event (or from the call start)
    to the end of the call.
  - `parts` counts the parts of the response by part kind.
  - `bytes` is the UTF-8 size of the text, the thinking text and the tool
    call arguments. It excludes signatures and encrypted reasoning.
  - `estimated_output_tokens` is `bytes / 4`. It is a lower limit: hidden
    reasoning sends no text.
  - `estimate` is set only when `cost_source` is `estimated` (TASK-169):
    `{"input_tokens", "output_tokens"}`, the token counts that the meter
    priced. `input_tokens` is the input of the reservation.
    `output_tokens` is `estimated_output_tokens`.
- `reasoning_effort` is the requested reasoning effort: the effort of the
  model reference of the call (see "Agent definition"). It is not the
  level that went out: Pydantic AI can send the nearest level that the
  model accepts (for example `minimal` as `low`). The UI labels it
  "Requested effort". It is `null` when the definition set
  none, for decision and embedding calls, and for calls from before this
  field. For a conversation turn of a code agent with
  `capabilities.thinking` on, it is the effort that the capability sent:
  `medium` when the definition set none. `reasoning_effort_sent` is `true` when the request carried the
  effort. It is `false` when the model has no reasoning, so the request
  left the effort out.
- The `cache_write` rate is the rate for the cache lifetime of the call:
  the rate for that lifetime in a price override, else (for a lifetime
  that the request named) the input rate times the write multiplier of the
  lifetime table, else the cache-write rate of the price table.
- `rates` holds the price table rates of the call, in USD per million
  tokens, for each token type. `input` is the rate of uncached input. A
  cache rate is the input rate when the price has no cache rate. When the
  price has tiers, the rates are those of the tier that applied. The meter
  stores the rates when the call ends, so a later price change does not
  change them.
- `costs` holds the tokens of each type times its rate, in USD.
- `rates` and `costs` are `null` when the meter knew no price for the
  call.
- `cost_usd` is the cost that counts against the budgets. `cost_source`
  says where it comes from:
  - `provider`: the provider reported the cost (OpenRouter).
    `provider_cost_usd` holds it. `costs` and `computed_cost_usd` still
    show the price table cost, and `drift` is (provider - computed) /
    computed.
  - `price_table`: the meter computed the cost from the price table.
  - `reserved`: no price was known, so the reserved amount
    (`reserved_usd`) counts.
  - `estimated` (TASK-169, TASK-175): the call ran, but the provider
    reported no usage, for example a stream that a cancel, a timeout or a
    cut connection ended, a request that a cancel or a timeout ended, an
    error event inside an open stream, a 2xx response that does not
    parse, or a stream with no usage event. The cost is an estimate, not the bill: the input tokens of the
    reservation at the uncached input rate, plus the streamed output
    estimate (`stream.estimate`), at most `reserved_usd`. The token fields
    stay 0: they hold reported usage only.
  - `refused` (TASK-169): the provider refused the request before it
    processed it, so the cost is 0. A refusal is a spent quota or spend
    limit, a rate limit, a rejected request (for example HTTP 400, 401,
    403 or 404) or another HTTP 4xx status, but not HTTP 408. An error
    event inside an open stream is not a refusal: the provider read the
    input. Such a call records `estimated` (TASK-175).
  - `none`: no usage is known and the reservation did not count, for
    example a call that failed with an HTTP error, or a connection that
    never sent the request.

  The meter writes `cost_usd` and `cost_source` once, when the call ends.
  Calls from before TASK-169 keep their values: a failed call of that time
  can show `reserved` with the full reservation as its cost. The budget
  totals and the cost routes sum the stored `cost_usd`.
- `price_source` is the price table entry that the meter used:
  `override`, `openrouter` or `genai-prices:<provider>`. `price_version`
  is the version of that entry, or `null`.
- `cost.costs` sums `costs` over the calls with a price.
  `cost.unpriced_calls` counts the calls without one.

Errors:

- 410 `invocation_pruned`: the retention rule deleted this conversation
  turn (TASK-66.16, see "Retention of code agent rows"). `details` holds
  `id`, `agent_id` and `turn_id`. The UI shows it as a state, not as an
  error. The provider calls of the turn stay in the cost routes.
- 404 `invocation_not_found`.

### Retention of code agent rows

TASK-66.16. A background task of the app deletes old rows of code agents
one time each hour, and 5 minutes after the start. Each batch deletes at
most 1,000 rows in one short transaction. The task waits 50 ms between
two batches, so a tool call or an audit write waits for at most one
batch. The setting `code_retention` gives the limits:

| Rows | The rows go when |
|---|---|
| Permitted reads from code in the audit log | older than `audit_read_days`, or past the newest `audit_reads_per_agent` rows of the agent |
| Tool call index of a turn (`tool_calls` of the trace) | the turn started more than `trace_days` ago, or the turn goes |
| Conversation turns, with their invocation row and their chat links | older than `turn_days`, or past the newest `turns_per_agent` turns of the agent |
| Would-be writes of shadow mode | older than `shadow_write_days` |
| Decided harness requests of a machine agent | the chat post of the card is deleted |
| Chat messages of a machine agent: its posts, and the ended operator messages and answers of its inbox | older than `turn_days`, or past the newest `turns_per_agent` rows of each of the two kinds |
| Blocked fix attempts (repair issues) | past the newest 200 of the agent |
| Each row above, the pending wake and the fix attempts | the agent is deleted |

A **permitted read** is an audit row of a call from code that the scope
check allowed, that changes no HA state, writes nothing and is not of an
audited (`manage`) tool. A service call on the read path of
`ha.call_service`, for example a forecast with a response, is a permitted
read. In shadow mode, the audit row of a recorded would-be write is not a
permitted read. The rule never deletes an audit row of an HA
change, of an audited tool or of a denied call. The rule keeps a running
turn, the newest turn of each agent that is not deleted, and each turn
that a pin names. A deleted turn takes its row in "Invocations" with it.
The provider calls stay, so the cost totals stay. The cost report then
shows the cost of the turn under the path `none`.

- The age rule: with the default `turn_days` (400), no turn in the window
  of the report (366 days) goes by age.
- The cap: `turns_per_agent` deletes turns by count, also inside that
  window. An agent with 288 turns each day reaches the default cap
  (20,000) in about 70 days.
- The cap can also change the pacing of turns. The wake service reads the
  turns of the last day. When an agent starts more turns in one day than
  `turns_per_agent`, a warning can start a turn of its own before 1 day.

The trace of the cache run of a deleted turn (`code-<agent>-<turn>-cache`)
still answers 200. The app builds it from the provider calls, which stay.

### Retention of pipeline rows

TASK-219. A background task of the app deletes the pipeline rows of
deleted agents, and the old turns of live pipeline agents. It runs one time
each hour, 5 minutes after the start, and 5 seconds after the delete of an
agent. Terms:

- **Pipeline turn**: one row of the turn runtime of a pipeline agent, with
  its model messages, its tool calls with their results and its
  compactions. One turn can hold about 1 MB.
- **Batch**: one short write transaction. The batch size adapts: it gets
  smaller after a batch of more than 100 ms, and larger after a batch of
  less than 25 ms. The task then waits for at least the time of the batch
  (at least 50 ms). So other database work waits for at most one batch,
  and the disk is idle for at least half of the time.

| Rows | The rows go when |
|---|---|
| Turns of a live agent, with their tool calls and compactions | older than `turn_days`, or past the newest `turns_per_agent` turns of the agent (see the setting `pipeline_retention`) |
| Turns, tool calls, compactions, history entries and epochs, invocation records, backtests with their cases, trials, output writes and the history passages of the search index | the agent is deleted |

The rule never deletes a running turn, the newest turn of a live agent, or
(by the cap) a turn of the last day. These rows stay, also for a deleted
agent:

- the agent and its versions;
- the runs in "Invocations" and the provider calls: the Report and the
  budgets read them;
- the audit log;
- the scheduler runs and events: the scheduler has its own retention;
- the rules and their versions and statistics, and the pipeline versions;
- the knowledge stores: the person chose at the delete to keep or delete
  the private store.

The history entries and the epochs of a live agent stay. An entry can name
a pruned turn: `memory.read_turn` then fails with `turn_pruned`, and the
trace of the run shows no turn. A backtest case whose turn is gone reads
its context live, as for a case without a record.

The file of the database does not get smaller when the task deletes rows.
SQLite uses the free pages again for new rows. See "Read the database
size".

### Audit log

`GET api/inspect/audit?agent_id=&decision=&tool=&before=&limit=&view=`

Returns `{"entries": [<audit entry>]}`, newest first. The full audit log
holds each change to HA, each denied call, each `manage` tool call
(level `manage`) and each call from the code of a code agent (origin
`code`, also a read). `decision=allowed` lists the permitted rows, and
`decision=denied` the denied calls only. `before` is an audit row ID: only
older rows. The retention rule deletes the old permitted reads from code
(TASK-66.16, see "Retention of code agent rows"). The other rows stay.

`view` is `all` (the default), `changes` or `actions`. `view=changes` is the "Changes
to HA" view of the UI: it leaves out each permitted call of a tool that
does not change HA, for example a `manage` read, and each permitted call
with the level `read`, for example a call from code on the read path of
`ha.call_service`. Denied calls stay in this view. The tools that change HA
are `ha.call_service`, `ha.admin_change` and `output.set`.

`view=actions` is the "Other HA actions" list of the Outputs tab
(TASK-111, TASK-125). It lists only the **HA actions**: the calls that
changed HA or would change it. A row is an HA action when both of these
are true:

- Its tool writes to HA: `ha.call_service` or `ha.admin_change`. The
  Outputs tab shows the value writes of `output.set` for each output, so
  this view leaves them out. A tool that does not reach HA, for example
  `git.status`, is not an HA action.
- It is not a read. A read is a permitted call with the level `read`, or
  an `ha.call_service` call with `return_response` that is on the read
  path or names a data-only service (`weather.get_forecasts`,
  `calendar.get_events`, `todo.get_items`, `schedule.get_schedule`). A
  denied row keeps the level of the tool, so the request decides for it.

The view holds permitted rows (live, shadow and dry run) and denied rows.
Use `decision=allowed` for the actions that ran or would run, and
`decision=denied` for the refused attempts. Each entry of this view also
has `shadow`: `true` for a would-be write of shadow mode (status
`dry_run` and a row in the shadow log). A test invocation also gives
`dry_run`, with `shadow` `false`.

```json
{"id": 12, "created_at": "...", "finished_at": "...",
 "agent_id": "<32 hex>", "agent_version": 3, "invocation_id": "<32 hex>",
 "tool": "ha.admin_change", "level": "admin", "request": {},
 "decision": "allowed", "reason_code": null, "reason": null,
 "status": "ok", "error": null, "context_id": "...",
 "previous": {"...": "the item before the change"}, "previous_note": null,
 "origin": null}
```

- `status` is `pending`, `ok`, `error`, `denied` or `dry_run`.
- `origin` is `code` for a call from the code of a code agent through the
  client library, `machine` for an HA call from a machine through its
  channel, else `null`.
- `previous` is the previous version of the item of an `admin` change.
  `previous_note` says why `previous` is empty, if it is.

### Permissions of an agent

`GET api/inspect/agents/{id}/permissions?limit=`

Returns the effective scope of the current definition and the newest
denied calls of the agent (`limit`, default 100):

```json
{"agent_id": "<32 hex>", "version": 3, "registry_stale": false,
 "ha": {"level": "control", "services": {"any": true, "allow": []},
        "read": {"all": false, "entities": ["light.<room>"],
                 "domains": ["weather"]},
        "control": {"all": false, "entities": ["light.<room>"],
                    "domains": []}},
 "tools": [{"name": "ha.call_service", "group": "ha"}],
 "knowledge": [{"store_id": "<32 hex>", "access": "read"}],
 "denied": [<audit entry>]}
```

- `entities` lists each entity that the scope permits now, also each
  entity of a permitted domain.
- `level` is `admin`, `control` (a control target), `read` (only read
  targets) or `none`. It is a summary of `tools.ha` (TASK-248).
- `services` is `tools.ha.services`.
- `all` is true for `admin`. Then `entities` is empty.
- The read scope includes the control scope and the inputs.
- `registry_stale` is true when the app uses the last known HA registries.
  When the scope needs registries that the app never loaded, `ha` has
  `unavailable` with a reason, and no `read` or `control`.

Error: 404 `agent_not_found`.

### Triggers

`GET api/inspect/triggers?agent_id=`

TASK-160. The route `api/inspect/schedules` is gone (404).

```json
{"items": [{"id": "<item ID>", "agent_id": "<32 hex>",
   "declared_id": null, "type": "time", "deliver": "conversation",
   "instructions": "Check the rules of the hall.",
   "spec": {"type": "time", "cron": "0 4 * * *", "deliver": "conversation"},
   "enabled": true, "run_at": null, "next_due_at": "...",
   "created_at": "...", "updated_at": "...",
   "last_run": {"due_at": "...", "at": "...", "status": "submitted",
                "missed_count": 1, "invocation_id": "<32 hex>",
                "result_status": "ok", "result_code": null},
   "last_event": null}],
 "runs": [], "events": []}
```

- `type` is `time` or `event`. `deliver` is `code` or `conversation`.
  `spec.review` is `true` for a time trigger with the review mark.
  `instructions` is `null` when the trigger has none. `declared_id` is the
  ID in `agent.toml` of a code agent, else `null`.
- `next_due_at` is the next run of an enabled time trigger, else `null`.
- `last_run` is for a time trigger, `last_event` for an event trigger.
- When HA refuses the event type of a trigger, `last_event` has the outcome
  `denied` and a `detail` that starts with `ha_refused:`. The trigger stays
  enabled and gets no events. The app tries again at each connect to HA. The
  answers of `self.create`, `self.update` and `self.list` then have `error`
  with the reason in the trigger.
- When the scope of the agent does not permit an event, the outcome is
  `denied` too. The `detail` is then the code of the scope check, for example
  `out_of_scope`. `registry_unavailable` means that the app could not check
  the scope, because it did not know the HA registries.
- `runs` and `events` list the newest 50 trigger runs and events (design
  section 12). A run of a conversation delivery has the source `review`.
  Runs of the minimum wake-up from before TASK-160 have no `item_id`.

### Use of an agent today

TASK-162. `GET api/agents/{id}/usage/today` returns the daily budgets that
apply to one agent and the provider calls of the agent today. The chat
shows them next to the message box.

```json
{"agent_id": "<32 hex>", "day": "2026-12-05",
 "resets_at": "2026-12-06T00:00:00+00:00",
 "agent": {"spent_usd": 26.7, "reserved_usd": 0.0, "budget_usd": 50.0},
 "harness": {"kind": "code", "spent_usd": 53.21, "reserved_usd": 0.12,
             "budget_usd": 120.0},
 "usage": {"model_calls": 962, "input_tokens": 83200000,
           "cache_read_tokens": 74000000, "output_tokens": 154000,
           "reasoning_tokens": 31000}}
```

- `day` is the **budget day**: the local day of HA. `resets_at` is the
  start of the next budget day.
- `agent` is the budget of the agent: the spend of the agent and of each
  sub-agent below it, the reservations of the calls that run now, and the
  daily budget (`budget.daily_usd` of the definition, else the default of
  the settings of its harness). `harness` is the budget of the harness of
  the agent (TASK-208.4): the spend of all agents of the harness. These
  are the numbers that the budget check uses.
- `usage` sums the provider calls of the same agents on the same day:
  `model_calls` counts the calls, and the token fields are as in "Cost".
  `cache_read_tokens` is the part of `input_tokens` that came from the
  prompt cache.
- An unknown or deleted agent gives 404 `agent_not_found`.

### Spend of an agent this week

TASK-210.23. `GET api/agents/{id}/usage/week` returns the spend of the last 7
budget days of one agent and the sources of the spend of today. The `/budget`
panel of a machine agent shows them.

```json
{"agent_id": "<32 hex>", "day": "2026-12-11",
 "days": [{"day": "2026-12-05", "calls": 12, "cost_usd": 0.012},
          {"day": "2026-12-11", "calls": 12, "cost_usd": 0.0049}],
 "sources": [
   {"kind": "model", "name": "openai/gpt-5-mini", "calls": 6,
    "cost_usd": 0.0041},
   {"kind": "sub_agents", "name": null, "calls": 2, "cost_usd": 0.0007},
   {"kind": "embeddings", "name": null, "calls": 3, "cost_usd": 0.0001},
   {"kind": "home_assistant", "name": null, "calls": 14, "cost_usd": 0.0}],
 "sub_agents": true}
```

- `days` always has 7 entries, the oldest first (the example shows 2). A day
  with no call has the cost 0. `day` is today.
- The days count the calls that the budget of the agent counts: the calls of
  the agent and of each sub-agent below it, by budget day. The cost of today
  is `agent.spent_usd` of "Use of an agent today". It has no reservations.
- The sources add up to the cost of today. Each provider call is in one
  source: `model` (one entry for each model that the agent itself called),
  `sub_agents` (each call of a sub-agent) or `embeddings` (the embeddings of
  the agent itself).
- `home_assistant` counts the HA calls of the agent itself since the start of
  the budget day, also the refused calls. An HA call costs nothing.
- A source with no call has no entry.
- The cost report ("Cost") counts the calls of one agent without its
  sub-agents. So both agree for an agent with no sub-agent.
- `sub_agents` is true when the agent has a sub-agent, or when a deleted one
  made a call on one of these days. The panel and the
  Report tab then tell which of them counts the sub-agents.
- An unknown or deleted agent gives 404 `agent_not_found`.

### Budgets of all agents today

TASK-182. `GET api/usage/today` returns the daily budget of each agent and of
each harness. The agent list shows a budget bar for each agent from
this one request.

```json
{"day": "2026-12-05", "resets_at": "2026-12-06T00:00:00+00:00",
 "harnesses": {"code": {"spent_usd": 53.21, "reserved_usd": 0.12,
                        "budget_usd": 120.0},
               "pipeline": {"spent_usd": 0.0, "reserved_usd": 0.0,
                            "budget_usd": 5.0}},
 "agents": [{"agent_id": "<32 hex>", "kind": "code", "spent_usd": 26.7,
             "reserved_usd": 0.0, "budget_usd": 50.0}],
 "credit": {"balance_usd": 42.5, "total_usd": 100.0, "used_usd": 57.5,
            "checked_at": "2026-12-05T11:45:00+00:00",
            "threshold_usd": 5.0, "low": false, "error": null}}
```

- `agents` has one entry for each agent that is not deleted. Sub-agents
  have their own entries.
- Each entry has the same numbers as `agent` in "Use of an agent today":
  the spend of the agent and of each sub-agent below it, the reservations
  of the calls that run now, and the daily budget.
- `harnesses` holds the budget of each harness, by kind. A
  call of no agent, for example the embedding of a document, counts in the
  harness that pays for it (TASK-231.6). Each agent entry has the `kind` of its
  harness.
- `day` and `resets_at` are as in "Use of an agent today".
- The route gives no calls and no tokens. Use the route of one agent for
  them.
- `credit` (TASK-186) is the credit balance of the OpenRouter account:
  `total_usd` (`total_credits` of OpenRouter) minus `used_usd`
  (`total_usage`). It is `null` when no OpenRouter key is set. The app
  reads the balance every 15 minutes, and soon after an OpenRouter model
  call fails with HTTP 402, or the OpenRouter key changes. OpenAI and
  Anthropic have no balance endpoint: their keys and their failed calls
  start no read and give no warning (TASK-195). The balance fields and `checked_at` are `null` before the
  first good read. A failed read keeps the last good read and sets `error`
  to the error class and the HTTP status. `low` is true while the balance
  is below `threshold_usd` (the setting `low_credit_threshold_usd`). HA
  then shows a repair issue.

### Cost

`GET api/inspect/cost?days=&agent_id=`

Returns the provider cost of the last `days` days (1 to 366, default 30),
by local day of HA, with today included:

```json
{"since": "2026-10-17",
 "total": {"calls": 40, "cost_usd": 0.42, "embedding_cost_usd": 0.01,
           "input_tokens": 50000, "uncached_input_tokens": 20000,
           "cache_read_tokens": 30000, "cache_write_tokens": 0,
           "output_tokens": 2000, "reasoning_tokens": 500},
 "by_agent": [{"agent_id": "<32 hex>", "...": "the total fields"}],
 "by_kind": [{"kind": "code", "...": "the total fields"}],
 "by_day": [{"day": "2026-11-15", "...": "the total fields"}],
 "by_path": [{"path": "agent_turn", "...": "the total fields"}],
 "by_type": [{"call_type": "chat", "...": "the total fields"}],
 "by_purpose": [{"purpose": "turn", "...": "the total fields"}],
 "by_day_agent": [{"day": "2026-11-15", "agent_id": "<32 hex>",
                   "...": "the total fields"}]}
```

- `by_agent` has `agent_id` `null` for cost that belongs to no agent, for
  example a document embedding.
- `by_kind` groups the cost by agent type. Cost that belongs to no agent
  counts for the type that paid (TASK-231.6). `kind` is `null` for such a
  call from before this rule.
- `path` is the path of the linked invocation: `rule`, `agent_turn`,
  `fallback`, `code` or `conversation`. A call without an invocation has
  `embedding` or `other`. An invocation that did not finish has `none`.
  Before TASK-71, the calls of a conversation turn had no invocation row
  and showed as `none`. They now show as `conversation`. The totals, the
  groups by agent, day, type and purpose, and the budget do not change:
  the budget reads the provider calls, not the invocation rows.
- `call_type` is `chat`, `decision` or `embedding`.
- `purpose` has the values of `purpose` in the trace. `null` groups the
  calls from before that field.
- `by_day_agent` gives the totals of each agent on each day.
- The token fields have the same meaning as in the invocation list. The
  Cost view shows `reasoning_tokens` next to `output_tokens` in each
  table.

## Diagnostics

The diagnostics routes help the operator to find a stall of the app or the
cause of memory growth (TASK-180). They are for the operator only: no agent
tool reaches them. Terms:

- **Event loop**: the asyncio loop of the app process. It runs every
  request, every agent turn and every HA call of the app.
- **Stall**: a time in which the event loop runs no callback, because one
  call blocks it.
- **Heartbeat**: a small callback that the app runs on the event loop every
  0.25 s. **Lag** is how much later than due a heartbeat ran.
- **Watch thread**: a thread of the app that checks the heartbeat. The next
  heartbeat is due 0.25 s after the last one. When it is overdue by more
  than the stall threshold, the watch thread logs the stack of the event
  loop thread (TASK-231.1: before, the watch measured from the last
  heartbeat, so a pause of the threshold less 0.25 s counted).
- **Stall threshold**: the general setting `stall_threshold_ms` (TASK-231.1,
  "Settings object"): 500 to 60,000 ms, default 500 ms. The app reads it
  at the start and after each change. Only the operator can change it.
- **Pulse** (TASK-231.1): the largest lag of the heartbeats in one second,
  in ms. The change-event WebSocket sends one pulse each second ("Change
  events").
- **RSS**, **PSS**, **swap** and **cgroup**: see "Read the memory report".
- **tracemalloc**: the Python module that records the source line of each
  Python allocation.

The app log holds each stall. Each record starts with `loop stall`:

- `loop stall: the event loop ran no callback for 2.3 s (threshold 0.5 s);
  loop thread stack, innermost last:` and the stack. The last lines of
  the stack name the blocking call.
- `loop stall: the event loop runs again after a stall of 13.6 s`.
- The log limit (TASK-231.1): the app writes at most one stall record in
  60 s. A stall in that time gets no record. When the 60 s end, the app
  writes one summary record: `loop stall: 3 more stalls in 60 s had no
  record (the log limit is one stall record each 60 s); the longest was
  2.0 s; GET api/diagnostics lists the stalls`. The API and the System
  health page show each stall.
- When a call holds the GIL (the global interpreter lock of CPython), the
  watch thread cannot run either. The same occurs when the kernel does not
  run the app process: a swap-in, the CPU limit of the cgroup, or a pause
  of the container. The stall record then says that the watch thread woke
  late: "a call held the GIL, or the process did not run (swap, CPU
  limit)". Its stack is from after the block. The `memory_pressure` and
  `cpu` figures of the memory report tell the causes apart. For a held
  GIL, the app also arms the Python `faulthandler`: when the watch thread
  does not run for 10 s, `faulthandler` writes the stack of each thread to
  the log, with the header `Timeout (0:00:10)!`.

### Read the loop figures

`GET api/diagnostics` returns the loop figures and the state of
tracemalloc. It reads no file and is cheap:

```json
{
  "now": "2026-12-06T18:00:00+00:00",
  "loop": {
    "running": true,
    "started_at": "2026-12-06T12:00:00+00:00",
    "stall_seconds": 0.5,
    "stall_ms": 500,
    "beat_seconds": 0.25,
    "window_seconds": 300.0,
    "max_lag_seconds": 13.61,
    "recent_max_lag_seconds": 0.012,
    "recent_mean_lag_seconds": 0.0011,
    "last_beat_seconds_ago": 0.1,
    "stalled": false,
    "stall_count": 1,
    "stalls": [
      {"started_at": "2026-12-06T17:35:00+00:00", "seconds": 13.61,
       "starved": false,
       "stack": ["  File \".../app.py\", line 10, in run\n    ...\n"]}
    ]
  },
  "tracemalloc": {"enabled": false, "frames": null, "since": null,
                  "traced_bytes": null, "traced_peak_bytes": null,
                  "overhead_bytes": null},
  "database": {"file_bytes": 2516582400, "wal_bytes": 12582912,
               "used_bytes": 1887436800, "free_bytes": 629145600,
               "page_size": 4096, "large": false, "warning_mb": 4096},
  "radio": {"settings": {"bluetooth": {"enabled": false,
                                       "interval_seconds": 5.0,
                                       "max_records": 1000,
                                       "budget_ms": 20.0}},
            "counts": {"messages": 120, "records": 84000, "invalid": 0,
                       "dropped": 0, "buffered": 700,
                       "path": "/data/radio/radio.sqlite",
                       "error": null,
                       "retention": {"raw_window_minutes": 720.0,
                                     "long_window_days": 10.0,
                                     "disk_cap_mb": 6144,
                                     "memory_cap_mb": 64,
                                     "gone_after_seconds": 300.0,
                                     "flush_seconds": 1.0},
                       "store": {"written": 83300, "writes": 119,
                                 "aggregate_writes": 2,
                                 "last_aggregate_rows": 5400,
                                 "recovered": 0,
                                 "write_errors": 0, "last_write_ms": 18.2,
                                 "max_write_ms": 41.0,
                                 "records_per_second": 700.0,
                                 "deleted_raw": 0, "deleted_minutes": 0,
                                 "deleted_devices": 0,
                                 "deleted_payloads": 0,
                                 "cap_deletes": 0, "last_cap_at": null,
                                 "file_bytes": 6291456,
                                 "wal_bytes": 4120032,
                                 "used_bytes": 6213632,
                                 "oldest_raw_at": 1797000000.0,
                                 "oldest_minute_at": 1797000000.0,
                                 "devices": 640, "present": 590,
                                 "session_started_at": 1797000000.0}}}
}
```

- `stall_seconds` and `stall_ms` are the stall threshold (the setting
  `stall_threshold_ms`).
- `max_lag_seconds` is the largest lag since the start of the app.
- `recent_max_lag_seconds` and `recent_mean_lag_seconds` cover the last
  `window_seconds`.
- `stalled` is `true` while a stall goes on.
- `stalls` holds the last 20 stalls, newest first. `seconds` is `null`
  while the stall goes on. `starved` is `true` when the watch thread woke
  late: a call held the GIL, or the process did not run (swap, CPU
  limit). The stack is then from after the block. When the loop ran before
  the late watch thread, the stall has no stack, only a note. `stack`
  holds at most 40 frames, innermost last.
- `tracemalloc` is the state of the allocation trace (see "Change the
  diagnostics").
- `database` is the size of the database (TASK-219, see "Read the database
  size"). The route reads it again on each call.
- `radio` is the state of the radio tap (TASK-254.1, `docs/link.md`
  "Radio tap") and of the radio store (TASK-254.2, design section 6).
  `radio` is `null` when the app runs without the link.
  - `settings` is the object that the app sends to the integration.
  - `counts` is `null` when the app has no radio store. Else it holds the
    counts of the run of the app: the `radio_records` messages, the valid
    `records`, the `invalid` records, the records that the store `dropped`
    (a full write buffer, a failed write or a closed store) and the
    records that wait in the buffer (`buffered`). `path` is the store
    file. `error` is the reason when the store could not open, else
    `null`. `retention` holds the store settings (the `radio` section of
    the options).
  - `store` comes from the writer thread after each write. The route runs
    no query. `records_per_second` is the write rate over the last
    2 minutes. `aggregate_writes` counts the writes of the minute rows
    (once a minute), `last_aggregate_rows` the minute rows of the last one,
    and `recovered` the raw records whose minute rows the start built
    again after a crash. `used_bytes` is the file less its free pages: the disk cap
    applies to it. `file_bytes` and `wal_bytes` are the sizes of the file
    and of its WAL file. `deleted_*` count the rows that retention deleted,
    and `cap_deletes` the rows that the disk cap deleted (`last_cap_at`:
    the last time). `oldest_raw_at` and `oldest_minute_at` are the times of
    the oldest raw record and of the oldest minute row (Unix seconds).
    `devices` counts the stored addresses, `present` the addresses that
    the store heard in the last `gone_after_seconds`.

### Read the database size

TASK-219. The app keeps its data in one SQLite database file. The
`database` object of `GET api/diagnostics` holds:

- `file_bytes`: the size of the database file, or `null` when unknown.
- `wal_bytes`: the size of the WAL file (`<file>-wal`). SQLite writes each
  change to it first, and copies it into the file at a checkpoint.
- `free_bytes`: the pages of the file that hold no data. A delete frees
  pages. The file keeps its size: SQLite uses the free pages again for
  new rows.
- `used_bytes`: `file_bytes` less `free_bytes`.
- `large` and `warning_mb`: `large` is true while `used_bytes` is above the
  setting `database_warning_mb` (in MiB). HA then shows the repair issue
  `database_size` (`docs/link.md`, "Database size"). `warning_mb` 0 turns
  the warning off.

The app also reads the size every 15 minutes, and sends a change of
`large` to HA. The read takes three values from the file header and two
`stat` calls. It reads no table.

### Read the memory report

`GET api/diagnostics/memory?top=20` returns the memory of each process of
the app container, their sums, the figures of the container cgroup and,
when tracemalloc runs, the largest Python allocation sites of the app
process. `top` (1 to 50, default 20) is the length of each allocation
list. The app reads `/proc` in a thread, so the report does not block the
event loop. Terms:

- **RSS** (resident set size): the memory of a process that is in RAM.
  Shared pages count in each process that shares them.
- **PSS** (proportional set size): RSS with each shared page divided by
  the number of processes that share it. The PSS of all processes adds up
  to the real use. The kernel shows PSS only to a process with ptrace
  access, so PSS is `null` for the sandbox processes of other users.
- **Swap**: the memory of a process that the kernel moved to swap.
- **cgroup**: the kernel group of the container. Its figures split the
  memory of the whole container into anonymous memory (heap and stacks)
  and file cache (file pages, which the kernel can drop).
- **Pressure** (PSI, pressure stall information): the share of time in
  which tasks of the cgroup waited for memory, for example for a swap-in.
- **Throttle**: a time in which the CPU limit of the cgroup stopped its
  tasks.

```json
{
  "now": "2026-12-06T18:00:00+00:00",
  "processes": [
    {"pid": 120, "ppid": 1, "name": "python3", "role": "app",
     "agent_id": null, "uid": 0, "rss_bytes": 409600000,
     "rss_anon_bytes": 380000000, "rss_file_bytes": 29600000,
     "swap_bytes": 10240000, "pss_bytes": 399360000,
     "swap_pss_bytes": 10240000}
  ],
  "totals": {
    "all": {"processes": 9, "rss_bytes": 560000000, "swap_bytes": 12000000,
            "pss_bytes": 520000000, "pss_complete": false},
    "roles": {"app": {"processes": 1, "rss_bytes": 409600000,
                      "swap_bytes": 10240000, "pss_bytes": 399360000,
                      "pss_complete": true}},
    "agents": [{"agent_id": "<32 hex>", "processes": 4,
                "rss_bytes": 95000000, "swap_bytes": 0, "pss_bytes": 2000000,
                "pss_complete": false}]
  },
  "cgroup": {
    "available": true, "version": 2,
    "current_bytes": 1073741824, "peak_bytes": 1400000000,
    "max_bytes": null, "swap_bytes": 268435456, "swap_max_bytes": null,
    "anon_bytes": 734003200, "file_bytes": 314572800,
    "kernel_bytes": 20971520, "shmem_bytes": 1048576,
    "slab_bytes": 10485760, "sock_bytes": 4096,
    "memory_pressure": {
      "some": {"avg10": 1.5, "avg60": 0.4, "avg300": 0.1,
               "total_usec": 123456},
      "full": {"avg10": 0.75, "avg60": 0.2, "avg300": 0.05,
               "total_usec": 65432}},
    "cpu": {"usage_usec": 900000, "nr_periods": 40, "nr_throttled": 3,
            "throttled_usec": 2500000},
    "stat": {"anon": 734003200, "file": 314572800}
  },
  "heap": {"available": true, "heap_bytes": 180000000,
           "in_use_bytes": 65000000, "free_bytes": 110000000,
           "mapped_bytes": 6000000, "trims": 42},
  "allocations": {"enabled": false, "frames": null, "since": null,
                  "traced_bytes": null, "traced_peak_bytes": null,
                  "overhead_bytes": null}
}
```

- `processes` is sorted by `rss_bytes`, largest first. `name` is the
  process name of the kernel (at most 15 characters). The report never
  gives the command line.
- `role` is one of these:
  - `app`: the app process.
  - `code_worker`: a process of the process tree of a code worker.
    `agent_id` names the agent.
  - `sandbox`: a process that runs as the sandbox user of an agent outside
    a code worker tree, for example a `sandbox.run` call. `agent_id` names
    the agent.
  - `render_worker`: a template worker of the rules.
  - `child`: another process below the app, for example `git`.
  - `other`: any other process of the container, for example the s6
    supervisor.
- A field is `null` when the kernel does not give it.
- `totals.all`, each entry of `totals.roles` and each entry of
  `totals.agents` add up their processes. `pss_complete` is `false` when
  the PSS of one or more of the processes is not known: `pss_bytes` is
  then too low.
- `cgroup` reads cgroup v2 (`memory.stat`, `memory.current`,
  `memory.peak`, `memory.max`, `memory.swap.current`,
  `memory.swap.max`). `stat` holds each number of `memory.stat`. A `max`
  value of the kernel is `null`. On cgroup v1, `version` is `1` and the
  summary comes from `total_rss`, `total_cache`, `total_shmem` and
  `total_swap`. When the app finds no readable file, `cgroup` is
  `{"available": false, "reason": "..."}`.
- `memory_pressure` comes from `memory.pressure` (cgroup v2). `some` is
  the time in which at least one task waited for memory, `full` the time
  in which all tasks waited. `avg10`, `avg60` and `avg300` are the share
  in percent over the last 10, 60 and 300 seconds. `total_usec` is the
  sum in microseconds. It is `null` when the file is not readable, and on
  cgroup v1.
- `cpu` comes from `cpu.stat` (cgroup v2). `nr_throttled` and
  `throttled_usec` count the periods and the time in which the CPU limit
  stopped the cgroup. It is `null` when the file is not readable, and on
  cgroup v1.
- To find the cause of a `starved` stall, read the report after the
  stall and compare it with an earlier report. When `throttled_usec`, or
  the `total_usec` of `memory_pressure`, grew by about the stall length,
  the process did not run. Else a call held the GIL.
- `heap` gives the figures of the C library heap of the app process
  (glibc `mallinfo2`). glibc serves each allocation of Python and of the C
  extensions that is larger than 512 bytes. `heap_bytes` is the size of
  the heaps, `in_use_bytes` the memory in live blocks, `free_bytes` the
  free memory that glibc keeps in its free lists, and `mapped_bytes` the
  large blocks that glibc maps on their own. `trims` counts the heap trims
  since the start: after each code turn, the app gives the free pages
  back to the system (`malloc_trim`, TASK-192). A free page that a trim
  gave back still counts in `free_bytes`, but not in the RSS. So
  `free_bytes` does not show the free memory that stays in the RSS. To
  find it, compare `rss_anon_bytes` of the app process with
  `in_use_bytes` plus `mapped_bytes`. When the RSS grows and
  `in_use_bytes` stays flat, the growth is free memory, not live objects. Without glibc, `heap` is `{"available": false, "trims": 0}`.
- `allocations` is the state of tracemalloc. While it runs, it also has
  `largest` and `growth`:

```json
{
  "enabled": true, "frames": 1, "since": "2026-12-06T17:00:00+00:00",
  "traced_bytes": 52000000, "traced_peak_bytes": 60000000,
  "overhead_bytes": 9000000,
  "largest": [{"where": "hagent_app/ha/state_cache.py:120",
               "size_bytes": 8000000, "count": 40000, "stack": null}],
  "growth": [{"where": "hagent_app/ha/state_cache.py:120",
              "size_bytes": 8000000, "size_diff_bytes": 3000000,
              "count_diff": 15000, "stack": null}]
}
```

- `largest` lists the source lines that hold the most traced memory now.
- `growth` lists the source lines whose memory grew most since the
  previous report. Before the first report, the trace start is the
  baseline. `since` gives the time of the baseline. After each report,
  the app keeps the size and the count of each source line as the next
  baseline, not the snapshot. A cache that fills once grows in one report
  only. A leak grows in each report. Use it to find a leak.
- `where` is the innermost frame. `stack` lists every frame when
  `frames` is more than 1, else it is `null`.
- tracemalloc sees only Python allocations after its start. It does not
  see memory that C libraries allocate on their own, or other processes.
- A report with tracemalloc on takes a snapshot of all traces. The
  snapshot holds the GIL, so it can stall the event loop for a second or
  more. The stall watch then logs that stall. The snapshot also needs
  memory for a copy of the traces for the time of the report.

### Change the diagnostics

`PATCH api/diagnostics` turns tracemalloc on or off. The change stays
until the app stops: a restart turns tracemalloc off. The stall threshold
is the setting `stall_threshold_ms`: change it with `PATCH api/settings`.
The body holds one or more of these keys:

| Key | Value |
| --- | --- |
| `stall_seconds` | The old form of the stall threshold (before TASK-231.1), 0.5 to 60 seconds. The app stores it as the setting `stall_threshold_ms` (the value times 1000, as the operator: the history entry has the person of the request). Use `PATCH api/settings` instead. |
| `tracemalloc` | `true` starts the trace and takes the baseline for `growth`. While the trace runs, `true` changes nothing. `false` stops it and drops the traces. The app stops only a trace that it started: a trace of another user (for example `PYTHONTRACEMALLOC`) stays on. |
| `tracemalloc_frames` | The frames of each trace, 1 to 25. Only with `tracemalloc` `true`. Without it, a running trace keeps its frame count, and a new trace has 1 frame. More frames cost more memory. A different value starts the trace again and drops the traces. |

The response is the body of `GET api/diagnostics`. An unknown key, a
value out of range, or `tracemalloc_frames` without `tracemalloc` `true`
gives 400 `invalid_body`.

tracemalloc costs memory (about 30 to 60 bytes for each live Python
object) and CPU time (each allocation is slower). Turn it on for the time
of an analysis only.

## Change events

`GET api/events` opens a WebSocket. The app sends one JSON object for each
change event. The app ignores messages from the client.

The first message is the **ready message**:

```json
{"topic": "events", "action": "ready", "id": "",
 "data": {"pulses": [12, 9, null, 640], "stall_ms": 500}}
```

`data` holds the pulse of each of the last 120 seconds, oldest first
(TASK-231.1, "Diagnostics"), and the stall threshold in ms. `null` is a
second with no heartbeat: the stall watch did not run, or a stall went on.
The first heartbeat after a stall holds its length. An app with no stall
watch sends `data` `{}`.

Each later message has this form:

```json
{"topic": "agents", "action": "updated", "id": "<agent ID>",
 "data": {"version": 2, "enabled": true}}
```

| Topic | Action | Data |
|---|---|---|
| `agents` | `created` | `version`, `enabled` |
| `agents` | `updated` | `version`, `enabled`. The app sends it for an edit, a restore and a change to `enabled`. |
| `agents` | `deleted` | `private_store`: `keep` or `delete` |
| `knowledge` | `created`, `updated`, `deleted` | none. `id` is the store ID. |
| `knowledge` | `file_changed`, `file_deleted`, `item_deleted`, `document_changed` | `path`. `id` is the store ID. |
| `knowledge` | `settings_changed` | none. `id` is `settings`. |
| `settings` | `updated` | none. `id` is `settings`. The app sends it after each change of the settings or of an API key. |
| `github` | `updated` | none. `id` is `github`. The app sends it after each change of the GitHub connection (TASK-66.11.1). |
| `rules` | `updated` | `agent_id`, `version`. The app sends it after a rollback or a state change through the API. `id` is the rule ID. |
| `pipeline` | `updated` | `version`. The app sends it after a pipeline rollback (the route or `self.rollback_pipeline`), a change of the pipeline settings, and an automatic rollback. `id` is the agent ID. The app also sends `rules` `updated` with `agent_id`. A handler change sends only the `rules` events. |
| `rules` | `deleted` | `agent_id`. The app sends it after a delete through the API. `id` is the rule ID. |
| `rules` | `backtest_finished` | `agent_id`, `backtest_id`. `id` is the rule ID. |
| `invocations` | `activity` | `running`: the number of invocations of the agent that run now. The app sends it when an invocation starts or ends. `id` is the agent ID. |
| `invocations` | `finished` | `agent_id`, `status`, `path`. The app sends it when an invocation ends. `id` is the invocation ID. |
| `workspaces` | `changed` | none. The app sends it after a file of the agent workspace changes through a tool or the API, and after the app removes the workspace. `id` is the agent ID. |
| `outputs` | `created`, `updated`, `deleted`, `value` | `key`. The app sends it after each change of a managed output: its spec, or its value (`value`). A confirmation sends none. `id` is the agent ID. |
| `code_wakes` | `blocked`, `unblocked`, `turn_started`, `turn_ended`, `cache_compaction_started`, `cache_compaction_ended` | none. The app sends it when a fingerprint of a code agent gets a repair issue or the issue clears, when a conversation turn starts or ends (TASK-66.8.1), and when a compaction before the prompt cache expires starts or ends (TASK-99). `id` is the agent ID. The UI loads the inspect lists again on `turn_started` and `turn_ended`: the turn row changed (TASK-71). |
| `pins` | `pinned`, `unpinned`, `replied` | none. The app sends it when a code agent pins or unpins a chat message, and when the operator replies to a pin or unpins it (TASK-158). `id` is the agent ID. |
| `tools` | `scope_grown` | `version`, `added_read`, `added_control`: lists of entity IDs. The app sends it when an HA registry change makes the scope of an agent grow. `id` is the agent ID. |
| `pulse` | `tick` | `ms`: the pulse since the last pulse message (the largest lag of the heartbeats after it, or the time that the next heartbeat is overdue). It looks back at most 2 s. `stall_ms`: the stall threshold. The app sends it each second while a WebSocket is open (TASK-231.1). It is no change event: no in-process listener gets it, and the UI loads no data for it. `id` is empty. |

Rules for the UI:

- An event says only what changed. Load the record again through the API.
- After a reconnect, load all data again. The app does not repeat the events
  that the UI missed.
- If a client reads too slowly, the app closes its connection. The client
  then reconnects. A full queue skips a pulse and does not close the
  connection.
- The **status pill** of the UI (TASK-231.1) takes its state from the
  pulses of the last 40 s: **Stalled** when a pulse is above `stall_ms`,
  **Slow** when a pulse is above 150 ms, else **Healthy**. With no pulse
  for 3 s on an open socket, the pill shows Stalled and the time since the
  last pulse. With no open socket it shows Connecting or Offline. The
  System health page uses the same rules for the last 120 s.

Later tasks add topics, for example for knowledge stores and rules. They
add their topics to this table.
