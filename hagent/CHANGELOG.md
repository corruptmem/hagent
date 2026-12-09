# Changelog

## 0.6.0

- Code agents: a background task now deletes old audit and trace rows of code agents, so the database no longer grows with no limit. It deletes permitted reads from code after 14 days (at most 100,000 for each agent), the tool call index of a turn after 30 days, turns after 400 days (at most 20,000 for each agent) and would-be writes of shadow mode after 30 days. Rows of HA changes, of `manage` tools and of denied calls stay. The new operator setting `code_retention` changes the limits. A deleted agent now takes its pending wake and its fix attempts with it, and the task deletes its other rows. The trace of a deleted turn shows that the turn is past its retention time.

- HA: a code agent whose git directory is above `repo_git_warning_mb` gets the repair issue "The repository of hagent agent <name> is large". The app measures the size at start and every hour, and the issue clears when the size falls to the limit or below. Link revision 14 adds the snapshot field `repo_size`.

- Code agents: the settings `code_agents` and `max_workers` are gone. Code agents are always on, and the app keeps up to 4 warm workers at start. The app option `chat_request_timeout_seconds` is gone from the options: a chat request has a fixed limit of 900 s. An old stored option value still applies, so remove it from the options to get the fixed limit (TASK-82.1).

- Scopes: an area, device, floor or label in an HA scope keeps leaving out hidden entities and entities with an entity category, as an HA target does. A read of such an entity now fails with a message that names this rule and the fix: add the entity to the scope by its entity ID (TASK-133).

- The code agent job `compaction` is gone from `models.jobs`, from the setting `job_models`, from the definition editor and from the Settings job models table. It did nothing since the turn compaction stopped making a model call. A migration removes the key from the stored definitions and the stored setting. An old client, an old definition version and an old `agent.toml` still load: the app drops the key.

- A provider call that can have cost money but reports no usage now
  records an estimate (`cost_source` `estimated`), not cost 0 (`none`).
  This covers a cancelled or timed-out unstreamed request (chat with
  streaming off, compaction, decision, embedding), a stream that a cancel
  or a timeout ends before its first chunk, a transport error after the
  request left the app, a 2xx response that does not parse, and an error
  event inside an open stream with no visible output (for example after hidden reasoning). The estimate is the
  input of the reservation at the uncached input rate, plus the streamed
  output estimate, at most the reservation. A connection that never sent
  the request and an HTTP error before the stream opens still cost
  nothing.

- Code agents: the brain git no longer gets secret values. The app replaces the link secret, the HA access token and each API key with `[redacted]` before it writes the snapshots, the step events, the work log, the steps file and the chat transcript of a code agent. Commits made before this version can still hold them.

- The plan archive of a code agent rotates: at 4 MiB, the next append moves `.hagent/plan-archive.jsonl` to `.hagent/plan-archive.1.jsonl` and starts a new file. The reads take both files. A second rotation drops the oldest entries from the files that the app reads. The git history keeps them. The app now logs a warning with the agent ID when it cannot read an archive file. Before, the archive turned silently empty past 16 MiB.

- The scheduler no longer writes its job store on the event loop. The job store keeps the jobs in memory, and a writer thread writes each change to the same SQLite file. A slow SQLite commit (37.5 s once on a live install) stopped the whole app before. The writer logs a write of 1 s or more. The file format does not change, so the jobs and their next run times stay after the update (TASK-188).
- A skill import measures the size of the clone in a thread, not on the event loop (TASK-188).

- Sandbox: a host memory guard stops the one-off sandbox run with the most memory (a command, a workspace run or a `code.test_invoke` worker) when the host runs short of memory, so that HA keeps running. The agent gets a `host_memory` note. Live workers and rule runs never stop. The new general setting "Host memory guard" sets the least available memory (default 256 MiB) and the most memory pressure (default 20 %) (TASK-189).

- Code agents: the result of a `code.test_invoke` run that hits a limit now names the limit (wall time, CPU time, memory, threads or file size) with the same note as a sandbox command (TASK-190).

- Settings: the field "Default runs per turn" of the code sandbox accepts 1 to 10,000, the range of the API (TASK-191).

- App: the memory of the app process grows much less with the code turns. A code turn parses and writes the whole conversation history. glibc kept the freed memory of each turn, so the RSS grew to the peak of the largest turn and stayed there. Now the app gives the free heap memory back to the system after each code turn and after each cache expiry compaction (`malloc_trim`, in a thread, one at a time). The brain commit after a turn no longer parses the history snapshot: it reads only the snapshot states, so each turn parses the history once, not twice. A read of a brain file asks for the file size, not for the limit of 16 or 64 MiB. In a soak test with three code agents and 450 turns, the app RSS grew from 241 MB to 469 MB before the change, and from 240 MB to 294 MB after it. A live measurement must still confirm the effect (TASK-192).
- App: the memory report of the diagnostics (`GET api/diagnostics/memory`) has a new section `heap`: the glibc heap of the app process, with the memory in use, the free memory that glibc keeps, and the count of heap trims. When the RSS grows and the memory in use stays flat, the growth is free memory, not live objects (TASK-192).
- App: the prune of the brain commit keeps the two newest runs with a complete snapshot, not only the newest. When the newest snapshot has bad messages, each turn fails. The operator removes that run, and the next turn continues from the run before it. Before, the prune could remove that run from the tree (TASK-192).

- New provider `anthropic`: Claude chat models through the Anthropic Messages API, with its own API key in the settings (TASK-195). The model catalogue lists the Claude models, and the meter prices cache writes at 1.25x input (5 minutes) or 2x (1 hour). Claude models on this provider compact on demand, so the provider compaction and the cache expiry compaction apply to them. Claude models through OpenRouter keep the reset. The low credit warning stays an OpenRouter warning: an Anthropic key or a failed Anthropic call starts no balance read. The provider serves chat models only: no decision models and no embeddings.
- `scripts/compaction_compare.py` compares the reset and the on-demand summary, each with the work log, at the recorded compaction points of a history store (TASK-195). The live run waits for an Anthropic key (TASK-213).
- New general settings `anthropic_max_output_tokens` (default 32,000) and `compaction_max_output_tokens` (default 16,000) (TASK-195). Each Anthropic chat request sends the first as `max_tokens`, and each Anthropic compaction request sends the second. The meter reserves the same value, so the daily budget bounds the cost of a long reply. The value is cut to the maximum of the model, and older Claude models keep the limit that they had before.

- A chat message that a spent daily budget blocks now names the budget.
  The status reads "Waiting for more agent budget" or "Waiting for more
  harness budget" instead of "Waiting for a turn". The harness budget
  wins when both are spent. The status shows the amount that the
  next call needs, the spent amount and the limit, and a link to the
  budget setting: the agent definition, or the Settings tab of the
  harness. When the budget is free again, the normal status comes
  back. The chat timeline (`code_turn.budget`) and the conversation
  (`pending_chat[].budget`) carry the budget.

- A code agent whose failure fingerprint changes after each reload now
  gets the HA repair issue too. After three issues turns in a row that
  reloaded the code while the failures did not fall (at least as many
  failure fingerprints, and a new one), the app raises the repair issue
  for the agent. The reserved fingerprint `churn:issues_turns` carries it
  in the `blocked` list of the link. It is a notification only. It clears
  after 24 hours with no issues turn, or when you clear it in the app.
  After a clear, four more issues turns of that kind raise it again. The HA
  issue now counts "repair items", so the text fits both a failure class
  and the churn.
  Before, such an agent could run an issues turn every 10 minutes with no
  notification, bounded only by the cost budget.

- `git.commit` of a code agent keeps the executable bit: a file that its
  owner can run in the tree gets the mode 100755, as with `git add`. A
  change of the bit only is now a change, and `git.diff` shows it.
  Before, each committed file got the mode 100644.
- `git.commit` refuses a symlink of `main` with a new target
  (`refused_files`). Before, the commit left the change out with no error.

- App: the app is now a surface with agent harnesses behind one interface (ADR 2026-12-08). The router hands each invocation to the harness of its agent, and the surface components ask the harness for a feature instead of the agent kind. The pipeline and code agents behave as before.

- App: the pipeline code is now one harness package. `turns/`, `rules/` and `backtest/` moved under `pipeline/`, and the pipeline run (the handler stage and the fallback turn) moved from the router into `pipeline/harness.py`. The helpers that the surface and the harnesses share moved to the new package `common/`. A test fails when one harness package imports another. The pipeline and code agents behave as before.

- UI: the management UI builds the agent screens, the New agent button and the definition view from the harness descriptors (`GET api/harnesses`). The New agent button is a split button: its main part makes an agent of the default harness, and its menu lists the other harnesses. A number in the descriptor (`new_agent_order`) sets the order: code comes first, then pipeline. When the default harness is unavailable, the main part makes an agent of the next available harness. Each harness has its own creation screen (`agents/new/<kind>`). The code and pipeline screens look and work as before.
- App: `GET api/harnesses` lists the harness descriptors with the definition fields, the screens, the chat commands, a definition schema for each kind and the availability. A harness whose prerequisite check fails at start shows as unavailable, and the router refuses the invocations of its agents. A check that raises an exception makes only its own harness unavailable.
- App: a definition error about a harness field or a harness feature names the field or the feature, for example "models.jobs is not a field of the harness of the kind 'pipeline'".

- Settings: the settings screen has a General tab and one tab for each harness. The provider keys, prices, provider routing, the low credit warning, the pin notices and the budget of calls of no agent are general. The budgets, models, prompts, cache lifetime, workspace and sandbox defaults and the library skills are settings of each harness. Each harness reads only its own values (TASK-208.4).
- Budgets: each harness has its own daily budget. A spent budget of one harness no longer stops the agents of another harness. The model calls of no agent (for example embeddings) have their own daily budget (TASK-208.4).
- Upgrade: the migration copies each stored setting into each harness that used it, so the behaviour does not change. The installation budget goes into the budget of each harness and into the budget of calls of no agent. The job models go to the code harness only, because no pipeline agent reads them. The decision models and the summary instructions go to both harnesses (TASK-208.4).
- API: `PATCH api/settings`, the reset and the settings history use scoped names such as `code.job_models`. `GET api/settings` adds `scopes`. The usage routes give the harness budget in place of the installation budget (TASK-208.4).

- HA: a spent harness budget now gives the repair issue "hagent has spent the daily budget of the <harness> harness". The issue names the harness and its numbers, and says that the agents of the other harnesses continue. Two spent harness budgets give two issues. A spent `no_agent_daily_budget_usd` gives its own repair issue. The single installation budget issue goes. Link revision 14 adds the `hello` field and the message `installation_budgets`.

- Standalone install: the app can run on a Linux VM under systemd, not under the HA Supervisor, from the same container image. It connects to HA with `HAGENT_HA_URL` and the long-lived token of an HA user in `HAGENT_HA_TOKEN`. `deploy/standalone/` holds a Podman Quadlet unit, an env file template, an options example, a build script and the install guide. Without the Supervisor, you add the integration by hand. The app logs that the Supervisor discovery is not available.
- The app removes the HA token from its log output and from its process environment after the start. So no child process (sandbox run, environment build, git command) inherits it. The sandbox self-check (`python -m hagent_app.sandbox`) now also checks `HAGENT_HA_TOKEN` and the HA address of a standalone install.

- Export and restore of the agent state for a standalone install. `python -m hagent_app.backup export` writes one file (mode 600) with the database, the repository of each code agent with its full history, the scheduler job store, the installation ID and the link secret. It runs while the app runs: it pauses the git writes and copies each database with the SQLite online backup API. It leaves out the provider API keys, `options.json`, the agent environments, the workspaces and other work files. `python -m hagent_app.backup restore` writes the export into an empty data folder on a new host. `--new-identity` makes a new installation ID and link secret. `deploy/standalone/README.md` gives the VM backup on Proxmox and the move to a new host.

- Machine harness, first part (TASK-210.3): the new agent kind `machine`
  is the default of the New agent button on a standalone install with
  Incus. The app checks its prerequisites at start (Incus socket and
  access, a btrfs pool, the image, the machine directory) and shows the
  harness as unavailable with a reason code otherwise. The outer shell
  makes, starts, stops and removes one unprivileged Incus container for
  each machine agent: no network interface, a pinned isolated user ID
  range, memory, CPU, process and disk limits from outside, a disk
  reserve for a full machine, and a read-only `/opt/hagent`. Each machine
  has its own channel socket; the channel knows the agent from the
  socket and serves `GET /self`. Each Incus write passes an allowlist of
  config keys and devices. At start the app brings each machine in line
  with its agent (start, stop or remove). Only host root and the machine
  can reach its channel socket. `deploy/machine/README.md` gives the
  install, with an hourly host check of the btrfs quota groups.

- Machine harness, model and HA APIs (TASK-210.4): a machine calls models
  with a stock OpenAI or Anthropic SDK or Pydantic AI and only a base URL
  change. The channel serves OpenAI chat completions, responses and the
  model list, and Anthropic messages (for the direct Anthropic provider of
  TASK-195), with streams that pass through unbuffered. The model name is
  a model key such as `openai/gpt-5.2` or
  `openrouter/anthropic/claude-sonnet-5.5`. The app adds its own key,
  checks the allowed models of the machine harness, reserves the cost
  before the call and records it after. The call pays from the agent and
  from the budget of the machine harness; a spent budget refuses with HTTP
  402 before the provider, also for a call that the operator asked for. No
  key reaches the machine. The channel also serves a subset of the HA REST
  and WebSocket APIs (states, services, service calls, history, logbook,
  event and entity subscriptions, registry lists) through the scope check
  of the agent: lists and event streams hold only entities in the read
  scope, each event is checked against the scope at that time, service
  calls go through the tool executor, and each call has an audit row with
  the origin `machine`. `GET /self` shows the spend of today and the
  number of HA entities in the scope, and `GET /self/scope` lists the
  scope.
- Machine channel details (TASK-210.4): a model stream with no usage, or a
  stream that ends early, pays an estimate of its streamed output. A
  provider error such as 503 passes with its own retry headers, so the SDK
  can retry it. The channel refuses the OpenRouter fields `models` and
  `route`, because they can serve a model that the harness does not allow.
  The logbook hides a cause outside the scope. The audit table gets one
  new column; the migration reads the table once and does not rewrite it.

- Code agents: the background retention task now also deletes old code
  invocation records (with their stdout and stderr), the other invocation
  rows of code agents (events, tests and chat messages) and the posts with
  no turn. They follow `turn_days` and `turns_per_agent` of the setting
  `code.code_retention`. The cap keeps the rows of the last 8 days, each
  invocation with provider calls and each pinned post, so the cost report
  and the budgets do not change. The posts of a deleted turn and the chat
  messages that it answered go with it.
- The audit row of a would-be write of shadow mode now goes with its last
  would-be write, after `shadow_write_days`. The audit rows of `llm.ask`
  and `llm.decide` from code now count as reads: they go after
  `audit_read_days`.

- `git.restore` of a code agent keeps the executable bit: a file of mode
  100755 in the commit gets the mode 0700 in the tree, so a later
  `git.commit` keeps the mode 100755. Before, each restored file got the
  mode 0600, and the next commit stored 100644.
- The commits of the app and of the operator keep the mode of each file of
  `main`. Before, each file of these commits got the mode 100644.

- Sandbox: when the workspace quota stops a run after a write failed at the file size limit, the run result keeps the hint `file_size` (TASK-217).

- Code agents: a rejected change of an executable guarded file now keeps the executable bit when the app writes the accepted bytes back, so the next commit keeps the git mode 100755.

- Delete the pipeline rows of a deleted agent in the background: its turns with their tool calls and compactions, its history entries and epochs, invocation records, backtests, trials, output writes and history search passages. The runs, the provider calls and the audit log stay. Before this change these rows stayed, and the turns of two deleted agents filled 9.2 GB of a 12 GB database (TASK-219).
- Delete old turns of live pipeline agents: the new pipeline setting `pipeline_retention` holds the age (default 30 days) and the cap per agent (default 500 turns). Running turns, the newest turn and (by the cap) the turns of the last day stay. Each batch is one short transaction with an adaptive size, and a pause of at least its own time. `memory.read_turn` answers `turn_pruned` for a deleted turn (TASK-219).
- Show the database size (file, WAL, free and used bytes) in the diagnostics. Above the new general setting `database_warning_mb` (default 4,096 MiB of used pages), link revision 13 raises the HA repair issue `database_size` (TASK-219).

## 0.5.65

- Code agents: a background tool no longer fails a turn with "EOF while parsing a string". The step store wrote a line of `events.jsonl` or `tool_effects.jsonl` outside its lock. So a check from another thread could read half a line. Now one lock of the run covers each check, write and read of these logs, and each snapshot save.
- Code agents: a turn that ends ok but saves no complete snapshot of the conversation is now an error. The app logs it and records the repository event `snapshot_missing`. The chat shows a note on the turn: the next turn continues from an older turn. The note gives the first message where the history breaks the pairing of tool calls and tool results. Before, such turns were silent, and the agent lost the context of each of them.
- Code agents: an agent no longer stops saving its conversation after a failed turn and two resets before a cold request. A failed turn after a tool step leaves a snapshot that ends with tool results. The next turn merges its prompt into them. A later reset kept these tool results at the start of the history without their tool calls. Each later turn then saved no snapshot and started again from the same old turn. Now the reset removes these tool results, so an affected agent saves its conversation again after the update. The turns since the break left no snapshot, so the agent continues from its last saved turn. The work log still holds their tool calls.

## 0.5.64

- Code agents: `smart_search` works again. Since 0.5.12, each call failed with "ripgrep failed: `__harness_rg_status=0`". Each command of the turn workspace put its output in a `hagent_data` frame. It also added the notes of the app after the error output. The harness reads the exit status of `rg` from the last line of the error output. So the harness read each search as a failure. Now the turn workspace gives the raw output of a command to a harness tool. Only `run_command` frames the output for the model. A search run has an output limit of 1 MiB, so a file listing of a large tree fits. A search that cannot start or that stops at a sandbox limit now fails only the call, not the whole turn. The error names the code or the limit, for example `sandbox_run_limit` or `workspace_quota`.

## 0.5.63

- Providers: each OpenRouter call of an `anthropic/*` model now goes to the first-party Anthropic API only, with no fallback to another upstream provider. One upstream keeps the prompt cache of an agent in one place. When the Anthropic API is not available, the call fails. The setting "Send Claude models on OpenRouter to Anthropic only" (`openrouter_anthropic_first_party`, default on) turns this off. Other models and the OpenAI provider are unchanged.
- Trace: each provider call now shows the upstream provider that OpenRouter named for it (`upstream` in the inspect API), for example "Anthropic" or "Amazon Bedrock".

## 0.5.62

- Code agents: a reset now puts the prompts of the current turn before its notice. The instructions then stay at the start of the system prompt, and the next request reads them from the prompt cache. Before, each reset changed the start of the system prompt, and the next request read only the tool definitions from the cache.
- Code agents: the commit reminder now stays in the history where it fired. Before, it went out with one request only on the OpenRouter route. The next request then changed an earlier message, and the thinking block of Opus 5.5 after the reminder became invalid.
- Providers: each OpenRouter call of an agent now sends the session `hagent-<agent ID>-<model>`. OpenRouter then keeps the calls of the agent on each model on one upstream provider (sticky routing) from the first request. Each upstream has its own prompt cache, and a thinking block of one upstream is not usable on another.

## 0.5.61

- Code agents: before a model request that would not read the prompt cache of the conversation, the app now resets the conversation. A request is cold when the cache window of the model passed since the last request, with a margin of 30 seconds. A request is cold also when the turn runs on another provider or model than the previous turn. The check runs before each request of a turn, so a request after a long wait inside a turn counts too. The reset is the reset of the turn: no model call, the same notice, the newest messages and the focus stay, and the agent finds the earlier work in its work log. The notice starts with the cause, and the chat shows it. A model with no known cache lifetime never resets. The setting `capabilities.cold_cache_reset` (default on) turns it off.
- Code agents: with the cold cache reset on, the cost model of the compaction before the cache expires no longer prices a compaction on a cold cache. The option "nothing" is then a cache write of the whole context at each size. With the setting off, the cost model is unchanged. The warm compaction before the expiry (provider compaction) stays.

## 0.5.60

- Chat: Enter now sends the message, and Shift+Enter or Alt+Enter starts a new line. Ctrl+Enter (Cmd+Enter on a Mac) still sends. Enter does not send while an input method composes a word. On a phone or a tablet with no mouse, Enter starts a new line and the send button sends.
- Chat: in a window of 1000 px or wider, a slash-command view (for example `/goal` or `/definition`) opens in a side panel right of the chat. The chat stays usable next to it. In a narrower window, the view opens as a full-screen modal. The focus stays in the composer when it opens the side panel. Escape or the close button closes the panel or the modal, and Escape in the composer also closes the side panel. A resize across 1000 px keeps the open view and its unsaved input. Escape on a toggletip in a view closes only the toggletip. In the side panel and on a phone, the Triggers and Knowledge views show cards, not a wide table. The views no longer show the note "Only you see this."
- UI: the text font no longer changes after the first paint, so a long chat does not move while the page loads. The UI preloads the Latin Inter font file.

- UI: short motion. Buttons, links, rows and menu items change colour with
  a transition, and a compact button shrinks a little while it is pressed.
  Popovers, menus, the slash palette, toggletips and dialogs fade in when
  they open. The side panel of a slash-command view slides in from the
  right, and the full-screen view modal fades in. An open step bar and an open step group fade in.
  A new chat row fades in, but the first load, older pages and a refetch
  do not animate. The page fades in when the screen changes. Each motion
  takes 120 to 200 ms and stops when the system asks for reduced motion.

- Chat: the chat of a code agent loads each page of turns in a brief form
  (`parts=brief` on `GET api/agents/{id}/conversation`). The prompt, thinking
  and tool texts are short, so a page of 10 busy turns is about a quarter of
  its old size. The steps of a turn load in full when you open them.
- Chat: a cut tool result now also gives its end (`result_end`), so the chat
  marks a long command that failed with its exit code.
- Chat: the chat of a code agent asks for its turns together with the agent
  when the browser knows the agent, and shows the outline of the turns while
  they load, in place of "Loading".
- UI: a screen that opens again shows its last data at once and loads again in
  the background. The Code view, the report, the trace, the pipeline screens,
  Settings and the store and skill views load as separate parts, so the first
  load of the UI is smaller.
- App: the conversation route reads the cost, the models, the notes and the
  posts of a turn in one database call, in place of four.
- UI: the knowledge, skills, definition, triggers and outputs views also load
  as separate parts. While a part loads, the side panel or the view modal
  shows its title and an empty body.
- UI: after an app update, an open tab that asks for an old screen part
  reloads the page once, in place of an error.
- UI: the Code tab of a code agent loads again when a turn ends. A request
  that fails with a client error (for example a deleted agent) shows the
  error at once, with no retry.

- Providers: OpenRouter can refuse a chat request with HTTP 402 and the reason `in_flight_budget_exhausted`: the balance cannot cover the other requests that still run. The app now retries this error after the `Retry-After` of the error plus a random part, else after a backoff from 5 s (TASK-186). The random part spreads the retries of agents that got the error at the same moment. The app tries a request at most 8 times, and waits at most 120 s before one retry. The request timeout of a chat request also limits the total wait. Every other HTTP 402 still fails at once. The turn error and the log name the reason of a 402.
- Providers: the app reads the credit balance of the OpenRouter account every 15 minutes, and soon after an HTTP 402. Below the new setting `low_credit_threshold_usd` (default 5 USD, 0 turns it off; only the operator changes it), HA shows the repair issue "The OpenRouter credit balance of hagent is low". The issue clears after a top-up. `GET api/usage/today` gives the balance as `credit`, and the Settings page shows it in the Budgets section. Link revision 12 adds the `hello` field and the message `credit`.

- Sandbox: a run that hits a limit now gets one short note that names the
  limit, its setting and value, and the peak use that the app saw. For
  example: "limit processes (from the error text): the run probably
  reached its task limit of 48 tasks (sandbox.processes; each thread
  counts as a task) ...". The notes cover the task count, the memory, the
  CPU time, the wall time, the file size, the output and SIGKILL. A note
  from the error text says "probably". The process hint now also matches
  the Rust "failed to spawn thread" panic of `rg`, the OpenBLAS
  `pthread_create` error and Python "can't start new thread". These spawn
  texts also count for a run with exit code 0. The general EAGAIN texts
  (`BlockingIOError`, `WouldBlock`) count only for a failed run.
- Sandbox: the default task limit (`sandbox_limits.processes`) is now 48,
  up from 8, and the range is 1 to 1024. RLIMIT_NPROC counts threads, and
  a test runner or `rg` starts dozens of them. `run_memory_mb` no longer
  lowers the task limit (with the defaults it cut it to 4). It now bounds
  the private memory (in RAM and in swap) of all processes of a run: a
  sampler thread checks it every 0.1 s and stops the run above it
  (`limit` `memory`). The default `run_memory_mb` is now 2048, down from
  4096. For a code agent it is also the address space of the worker. A
  `sandbox_limits` setting that raised `run_memory_mb` only to get more
  processes should go back to 2048, or at most 4096.
- Sandbox: each run caps the thread pools of OpenMP, OpenBLAS, MKL,
  vecLib and numexpr (1), and of rayon, polars and tokio (2). A command of
  a code agent also runs `rg` with 2 threads. A variable of the command or
  of the call wins, and `rg -j N` wins over the config file.
- Sandbox: the runs of one outer UID take turns, so one run can no longer
  starve another of the task limit. A run waits at most its wall time for
  its turn, then fails with `sandbox_busy`. A run that waited more than
  1 s says so in a note. A command of a code agent holds room for the full
  allowance of the live worker, and the worker holds room for one command.
  The app stops a worker with more than `worker.processes` threads. Rule
  scripts run on their own outer UID, so they never wait for a long
  `sandbox.run` and never share its task limit.

- Code agents: the brain commit at the end of a turn now keeps in memory only the brain files that changed since the last commit. Before, it held each file of the history (up to about 190 MB for an agent with a long history) and started one git process for each file. The file bound and the byte bound of the brain folder are unchanged (TASK-192).
- App: the app process now starts with a fixed glibc mmap threshold of 128 KiB (`MALLOC_MMAP_THRESHOLD_`). This is a candidate measure against the memory growth of the app process, not a proven fix. With a fixed threshold, glibc gives each block of 128 KiB or more its own mapping and returns it to the system on free. Local tests show no cost in time. A live measurement must still show whether it keeps the memory of the app flat (TASK-192).

## 0.5.59

- The agent list shows a budget bar for each agent: the spend of today, with
  the sub-agents and the calls that run now, against the daily budget of the
  agent. The bar has the same colours as the bar of the chat status. A new
  route, `GET api/usage/today`, gives the budgets of all agents in one
  request.

## 0.5.58

- Diagnostics: the app now checks its event loop every 0.25 s. When the loop runs nothing for 2 s (a stall), the app log gets one warning with the stack of the blocked call, and one more warning with the stall length when the loop runs again. Each record starts with `loop stall`. When the watch thread itself wakes late, the record says that a call held the GIL, or the process did not run (swap, CPU limit). For a held GIL, the Python `faulthandler` writes the stack of each thread to the log after 10 s.
- Diagnostics: the new route `GET api/diagnostics/memory` gives the memory (RSS, PSS and swap) of each process of the app container, with the agent of each code worker and sandbox process, the split of the container memory into anonymous memory and file cache, and the memory pressure and CPU throttle figures of the container. `GET api/diagnostics` gives the loop delay and the last stalls. `PATCH api/diagnostics` changes the stall threshold and turns the Python allocation trace (tracemalloc) on or off until the next restart. With the trace on, the memory report lists the Python source lines that hold the most memory and the lines whose memory grew most since the previous report.
- Settings: the new Diagnostics section shows the loop delay and the last stall, and reads the memory report on request.

## 0.5.57

- Code agents: `read_file` without `limit` now returns at most 100 lines, down from 200. A read with `limit` is unchanged.

- Backups: the HA backup of the app now leaves out the Python environments of the code agents (`/data/envs`) and the uv download cache (`/data/uv-cache`). On one installation they held about 9 GB. After a restore, the app builds each environment again from the approved environment files in the database. The first builds download the packages again.
- Code agents: a worker start, a one-off run or a test run of an agent with no environment now builds the environment first and then runs. Before, it failed with `environment_missing`. A build that failed before for the same files does not run again at once. If the agent has no environment, the next invocation tries the build again after 10 minutes. The next app start also tries it again.

- HA integration: a message for one agent now writes only the entities of that agent, and only the entities whose state or attributes changed. Before, each agent message wrote every hagent entity. In the test with two agents of 10 entities each, a changed output of one agent now writes 1 entity (was 20), a status change writes 1 entity (was 20), and an unchanged snapshot writes none (was 20). A link change still writes each entity.
- HA integration: the entities find their output, input and managed device in an index. The integration builds this index once per agent snapshot. Before, each property read scanned the outputs and copied the output and all managed devices. With about 385 entities, the HA log showed state updates of an output sensor of 1.4 to 1.5 seconds.

## 0.5.56

- Code agents: the start of each turn moves the completed and cancelled plan steps to the plan archive `.hagent/plan-archive.jsonl`, with the time and the turn (TASK-170). The plan tool results and the plan reminder then show only the open plan steps and the plan steps of the current turn. On a test plan of 40 finished and 5 open steps, the plan reminder goes from 4,268 to 450 characters, and a status update result from 4,420 to 602 characters. The turn prompt gives the count of archived plan steps. Milestone progress, the goal stall count and `wait_for_milestone` do not change.
- The `/plan` view counts the archived plan steps and shows them on request. The plan route has the query `archived=1` and the count `progress.archived`.

- Code agents: `read_file` without `limit` returns at most 200 lines. The header gives the lines shown and the total line count, and the note at the end names `offset` and `limit`.
- Code agents: the new tool `file_outline` gives the classes, functions and methods of a Python file with line ranges. Another file gives its line count and its first 20 lines.
- Code agents: the descriptions of `read_file` and `search_files` and the instructions say to search before a read, to outline a large file first and to read with `offset` and `limit`.
- Code agents: `compact_context` accepts a request from 0.2 of the effective context limit (was 0.4), about 52,000 tokens on a limit of 260,000.

- Code agents: a tool result above 8,000 characters is now stored for the rest of the turn, and the agent gets a preview of 2,000 characters with a handle. The agent reads the full result with `read_tool_result` or searches it with `grep_tool_result`. Before, the app cut the result to 8,000 characters. The store is one folder for each agent and turn in the app data area (`tool-output/`), outside the agent repository and out of reach of the agent shell. The app removes it when the turn ends, and removes all such folders when the app starts. One read of a stored result returns at most about 7,500 characters. `read_file` keeps its own read limit and does not store its result.
- Code agents: the instructions and the `run_code` description now tell the agent to use `run_code` for a large result (history, logs, entity lists) or for several calls that feed one answer, and to return only what it needs. Each tool result is sent again with each later request, so a small result costs less.
- Code agents: a tool call inside `run_code` now gives the code the full result. Before, the code got the result cut to 8,000 characters.
- Backups: the HA backup of the app now leaves out the stored tool results (`/data/tool-output`). They live for one turn only.

## 0.5.55

- Code agents use Pydantic AI Harness 0.79 (Pydantic AI 2.79). When the history of a turn gets too long, the app now clears it in one step and leaves the agent a note. The earlier tool calls and their full results stay in a work log, which the agent can search and read again. This compaction makes no model call and rewrites the prompt cache only once. The old compaction missed its target and broke the cache on each clear. Models that compact at the provider (OpenAI Responses) keep the provider compaction.

- The chat shows the full result of each tool call, also when a compaction or a trimmed result removed it from the history of the agent. A cleared history shows as "Context compacted by a reset", with the note that the agent got, after the prompt of the turn and the cleared steps.
- After a reset, the agent keeps the prompt and the chat messages of the current turn, and the focus that it gave `compact_context`. It no longer keeps the first prompt of the conversation. When the kept history is already close to the limit, the next reset waits, so that a reset does not run at each step.

- The turn compaction model (`models.jobs.compaction`) is no longer used, and its context window no longer lowers the context limit of the turns. The setting stays, so that saved definitions still load.

- Code agents: a new installation setting `job_models` gives the default model of each job that `models.jobs` leaves unset, and of a sub-agent that names no model. The default is gpt-6-luna with reasoning effort low for the turn compaction, the chat compaction, the trajectory judge, the smart search, the file understanding and sub-agents. The advisor defaults to anthropic/claude-opus-5.5 through OpenRouter with reasoning effort high. The goal verifier keeps the chat model. A default that the app does not know, that `allowed_models` refuses or whose provider has no API key falls back to the chat model, with a warning in the log. The Settings screen has a Job models section.
- Code agents: the trajectory judge sends no prompt cache request, so its calls pay no cache write premium.
- Code agents: the advisor tool is always visible (not behind the tool search), and the instructions say when to ask it. A new instruction line asks the agent to delegate bounded tasks to the lightest model that can do them.

- A provider call that the provider refuses before it processes it (a spent quota or spend limit, a rate limit, or another HTTP 4xx status except 408) now costs 0 with the cost source `refused`.
- A stream that a cancel, a timeout or a cut connection ends after its first chunk, or a stream with no usage event, now costs an estimate, not the full reservation: the reserved input at the uncached input rate plus the streamed output estimate, at most the reservation. The cost source is `estimated`, and the trace shows the estimated tokens. Older calls keep their stored cost.
- A code agent turn that a spent provider quota or a provider rate limit stops now keeps its wake reasons and resumes with the cause `provider` after a wait: 1 minute, doubled after each such turn in a row, at most 1 hour, or the `retry_after` of the provider when longer. No turn starts in the wait, and the turn does not count toward the chat retries.
- A code agent turn that a provider quota, a rate limit or the daily budget stops in its first model request now puts each wake reason back for the next turn. Before, a budget stop lost its triggers. A turn that stops later puts back only its chat messages, because the next turn continues its history.
- A chat message that waits for the provider now frees the chat queue, as a message that waits for the budget does.

## 0.5.54

- The UI shows the plan apart from the goal. `/goal` shows only the goal: its text, done criteria, status, verdicts and blocker. The new `/plan` view shows the plan steps, their status and their waits, with the count of completed plan steps. It works with the goal capability off. The new route `GET api/agents/{id}/conversation/plan` gives the plan; the goal route keeps `milestones` and `progress` for compatibility.

- The steps of a turn group the goal tools ("Worked on the goal") apart from the plan tools ("Updated the plan"). The UI says "plan step", never "milestone". The help of the Planning capability now says that the plan persists across turns. A stalled goal now gives the reason "no plan step completed in N turns".

## 0.5.53

- The chat names more notes of the app in the steps of a turn: plan reminder, memory snapshot, repeated tool call, new wake reasons and an answer sent back to the agent. An empty memory snapshot does not show.

- A budget refusal no longer holds a code agent for the rest of the day while its budget has money left. Every 30 minutes a silent budget check estimates the next call of each held agent, with no turn and no provider call. It uses the model of the next turn and the newest request of each agent, also of an ok turn, an operator turn or a compaction call. When the call fits, the hold ends and the turn starts. Agents that share a budget start only when their next calls fit together. Else the hold stays, with no new stop message in the chat. An app start deletes all refusals, so a release with a new cost estimate does not inherit old ones.

## 0.5.52

- The chat text fades out above the message box. A mask fades the text itself, with no fill over the page background.

## 0.5.51

- The chat composer has no fill around its box any more. The fill showed as a dark strip behind the message box in the dark theme.

## 0.5.50

- Fixed: the composer box was 16 px wider than the chat column on each side on a desktop, and 8 px on a phone. It now lines up with the text column (TASK-162).

## 0.5.49

- The chat shows one pill for each turn. The pill names every source of the turn: the operator, a trigger, a commit reminder, a resume, an app update, a code error, an invalid result, attention, a warning or dropped wake-ups. The pill opens one card with a section for each source. A goal follow-up alone shows the plain pill "Resumed · goal follow-up".
- An app update shows each change of `agent.toml` with an Added, Changed or Removed chip. Long lists fold behind "Show N …". The update events of the transcript have `items` and `commit` for this. A note of the file (a line with no change) shows as a row with a Note chip; the applied event has `notes` for this.
- The notes of a turn (progress texts, course corrections of the reviewer, app reminders and stale-file notes) show inside the opened steps, in time order. The grey interim paragraphs are gone. The step count counts only the tool calls.
- A stopped or failed turn shows a red box with one plain sentence and a Stopped chip. The raw error shows only in the trace.
- The status next to Send shows the context and the spend of the agent today against its budget. A mouse over the button, a focus from the keyboard, a click or a tap opens a popover with the context, the used part of the budgets of the agent and of the installation, and the calls and tokens of today. A second click or tap closes it. The bar shows the reserved part of a budget as a lighter segment. The new route `GET /api/agents/{id}/usage/today` gives these numbers.
- The UI bundles the fonts Inter and JetBrains Mono. The chat shows clock times as 24-hour HH:MM. A time on another day also names its day, for example "Mon 09:15" or "1 Dec 09:15". The inspect screens keep the seconds. The composer is as wide as the chat column, also on a phone.
- The dark theme is lighter, with glass cards, soft colour glows and a faint grain. Only the top bar, the tab pill, the pin bar, the composer, the popovers and the menus blur the page behind them, so that a long chat scrolls smoothly. The glass style applies to every card of the app in the dark theme, not only to the chat. The light theme does not change.

## 0.5.48

- Fixed: the reservation of a chat call counted the instructions of every earlier request of the history, although the provider gets them once. On a long code agent conversation a call that cost about USD 0.03 reserved about USD 17, so a turn stopped on its budget with much of the budget left. The reservation now counts the instructions once, and its input is at most the context window of the model (TASK-163).
- A budget refusal now gives the spend, the open reservations, the limit and the amount that did not fit, for example `daily budget of the installation is spent: 51.94 USD spent and 0.44 USD reserved of 70.00 USD; the call needs 17.71 USD` (TASK-163).
- With a prompt cache, the reservation of a chat call now prices the input as cache writes when a cache write costs more than uncached input, for example 2.5 times the input rate for the OpenAI 12h lifetime. A call on a cold cache then stays within its reservation. The reservation also counts the output tool definitions and the instructions that a compaction call gives in place of the agent instructions (TASK-163).

## 0.5.47

- The management UI has a new frame. One top bar holds the logo, an agent drop-down (mode, kind and today's cost), the Chat, Code and Report tabs, the connection status and a settings gear. The sidebar, the Inspect area and the Test screen are gone.
- The Goal, Outputs, Triggers, Definition, Permissions, Knowledge and Skills tabs are slash commands in the chat. `/shadow`, `/live`, `/enable`, `/disable` and `/compact` run from the composer. The old routes redirect.
- The Report tab replaces the Invocations and Cost tabs: the totals of the last 24 hours, the cost of each day and the runs with their traces.
- The chat shows what started each turn ("Responding to operator", "Trigger", "Resumed") as a marker. The trigger marker opens a card with the full trigger details.
- The steps of a turn are one bar: the work time, the step count, the failed steps, the model and the cost. Open, the bar shows groups of steps with their durations, the changed files, the failed tests and the running command. While a turn runs, the bar shows the current step, the cost so far and Stop.
- The pinned bar shows one pin at a time with Reply and Unpin. A pinned message has a ring and its own Reply and Unpin. A reply to a pin has a reply line, and "Unpin after sending" is in the composer toolbar.
- The transcript gives each step the time of its response and of its result (`at`, `ended_at`), and the reply source of a pin reply gives the pin time and whether the reply closed the pin.
- The operator can choose the model and the reasoning effort of a chat message. The app checks the choice: an unknown or disallowed model, or an effort that the model does not take, gets 422.
- Settings has a theme setting: Light, Dark or System, kept in each browser.
- Stop (`POST api/agents/{id}/conversation/stop`) returns `stopped: false` with a `reason` (`idle`, `ending` or `compacting`) when it stops nothing. It does not cancel a cache expiry compaction. A chat message that joined the stopped turn starts the next turn.
- The cache expiry compaction after a turn on a chosen model uses that model. A pipeline agent chat shows the trigger card of a conversation trigger, and the chat timeline gives its `trigger` block.

## 0.5.46

- Removed: approvals. The definition field `approval`, held calls, the phone accept and reject flow, the approver settings, the API routes `api/approvals` and the Approvals and Requests screens are gone. The scope of the definition decides each tool call, and no call waits for a person. An old definition or `agent.toml` with `approval` still loads: the app drops the field (TASK-159).
- Removed: change requests of code agents (`requests/` files and the routes `api/agents/{id}/requests`). A code agent edits `[core]` of `agent.toml` and `[project].dependencies` of `env/pyproject.toml` directly (TASK-159).
- Removed: the guard judge and the setting `guard_judge_model`. Fixed rules of the app check each change of a guarded file: the operator section of `AGENTS.md` stays as it is, a changed `[core]` must pass the definition checks, `env/uv.lock` does not change, only the dependencies of `env/pyproject.toml` change (the entries of `hagent`, `pip` and `uv` stay as the app sets them), and a private skill cannot take the name of a library or app skill. An old `[judge]` table has no effect. The guarded changes are now in the Code tab (TASK-159).
- Change: when a goal stalls, the app pins a chat message for the operator in place of an approval question. A reply to the pin or an unpin by the operator resumes the goal. The agent cannot unpin the stall pin, and the stall pin does not count against the limit of 20 open pins (TASK-159).
- Change: `operator.request_call`, `manage.list_approvals` and `manage.get_approval` fail with `tool_removed`. The functions stay in the client library (TASK-159).
- Change: the app sends an empty approval delivery list to the HA integration, so the repair issue "hagent approval notifications do not reach an approver" clears. The pin notices keep their setting `pin_notify` (TASK-159).
- Upgrade: migration `20261205123517_remove_approvals` drops the approval and change request tables and the settings `approvals` and `guard_judge_model`, with backup tables. It writes a denied audit row for each pending request and moves a pending stall question to a pin. A revert file restores the old tables (`app/README.md`, "How to revert a migration") (TASK-159).
- Change: `manage.update_agent` refuses a change of `operator_instructions` or `tools.manage` of another agent (`person_only_field`). Only a person changes these fields (TASK-159).

- Removed: the code wake reason `request_decision`. TASK-159 removed the change requests, so nothing made it. A wake stored before still loads: the app ignores its `request_decisions`, and the conversation transcript does not show them (TASK-159).

- New: triggers. One concept replaces schedules, subscriptions, the minimum wake-up and the wake of a code agent. A trigger has the type `time` (cron, interval or one run time) or `event` (state changes of named entities, or another HA event type), optional `instructions` (at most 4,000 characters) that go with the message of each fire, and a delivery: `code` (the default: the handlers of a pipeline agent, or `handle()` of a code agent) or `conversation` (a turn of the agent model; the code does not run). The minimum interval and the skip of a turned-off agent apply to both deliveries, also to an event trigger that delivers to the conversation: its events wait in one buffer until the slot is free. A code delivery that is more than 10 minutes late at the start of the app is skipped; a conversation trigger runs once, whatever the delay. A further fire of a conversation trigger joins its turn that still waits, with its changes and counts, so a busy agent does not get a stack of the same turn.
- New: code agents get `invocation.trigger` (ID, type, delivery, instructions, the time or the event, the debounce period and the data) and `invocation.instructions` in the client library. The trigger block of a conversation turn holds the same fields. The invocation data of a code delivery has the block `trigger` and keeps the blocks `schedule` and `subscription`, so rules and code that match on them keep working.
- Change: `agent.toml` declares `[[triggers]]`. A new repository has the wake trigger: every 24 hours, to the conversation, with instructions to check and improve the code. The app still reads `[[schedules]]`, `[[subscriptions]]` and `[wake]`, and writes the file again with `[[triggers]]` at the next repository sync. A file of an earlier release with no `[wake]` gets the wake trigger once, also with no schedule and no subscription, so the default wake of 24 hours stays. An agent that deletes the wake trigger later does not get it back, also when it adds a `[[schedules]]` table. A file that the rewrite cannot write (for example one with a date) stays as it is, and the sync goes on.
- Change: the self and manage tools use the kind `trigger`, and `manage.list_schedules` is now `manage.list_triggers`. A call with the kind `schedule` or `subscription`, or with the old tool name, fails with the code `renamed` and names the new kind or tool.
- Change: the Schedules tab is now the Triggers tab. It shows the type, the time or event, the delivery, the start of the instructions, whether the trigger is on, the last run and the next due time. The route `GET api/inspect/schedules` is now `GET api/inspect/triggers`, and the old UI paths go to the new tab. `GET api/agents/{id}/pipeline` returns `triggers` in place of `schedules`, `subscriptions` and `wake_up`.
- Removed: the minimum wake-up of the core (`wake_up.min_interval_seconds` and `wake_up.note`). A definition that still holds `wake_up` loads, and the app drops the field. The wake-up note of the settings (`review_prompt`) stays: a conversation trigger without instructions uses it.
- Upgrade: migration `20261205122555_triggers` changes each stored schedule and subscription into a trigger with the same ID and fields. A subscription of a code agent whose ID is also the ID of a schedule gets the suffix `_event`, or `_event_2` and so on when that ID is taken; `agent.toml` gets the same IDs. Each live pipeline agent with a minimum wake-up gets the trigger `wakeup-<agent ID>` with the same interval, delivered to the conversation, with its old wake-up note as instructions. A note longer than 4,000 characters is cut to the instructions limit. Backup tables keep the old rows, and the revert file puts them back.
- Upgrade: a schedule with `review: true` becomes a time trigger that delivers to the code and keeps `review: true` (the review mark). Its fires keep the source `schedule` and `data.review` with the reason `schedule`, so a handler that matches `data.review` still answers them. When no handler answers, the fallback gets the wake-up note of the settings or the default. A time trigger with code delivery can set `review: true` through the self and manage tools and `agent.toml`; with conversation delivery the field fails.
- Upgrade: a wake-up interval now counts from the start of the app and from each fire, not from the last fallback invocation, so a busy fallback still gets its wake-up turns. A wake-up that is due while the app is stopped runs once when the app starts, whatever the delay. A sub-agent no longer has a wake-up bound against its parent. A migrated wake-up trigger counts toward `scheduling.max_schedules`.

## 0.5.45

- Agents can use `gpt-6.2-sol` with the 30-minute and 12-hour prompt cache lifetimes.

- Model catalogue: the app now lists the chat models of OpenAI and OpenRouter from genai-prices, the daily OpenRouter model list and the Pydantic AI model profiles. `GET api/models/catalogue` lists each model with its context window, prices, reasoning support and first-seen time. `POST api/models/catalogue/refresh` fetches the OpenRouter list now. The model fields of the settings offer the catalogue models as suggestions. The catalogue never permits a model: `allowed_models` does.
- Cache lifetimes come from family rules on the model ID, not from a hand list. A new OpenAI GPT-5.6 or later model (for example `gpt-6.2-sol`) gets the 30-minute and 12-hour lifetimes with no code change. A rule covers only the base model, the `-mini` and `-nano` sizes, a one-word tier of GPT-5.6 and later (`-sol`, `-luna`) and dated snapshots, and only a model of the catalogue. Variants such as `-pro`, `-codex` and `-search-api` get no lifetime choice, and the Anthropic rule covers Claude 3 and later. `cache_lifetime_overrides` still wins.
- When genai-prices has no price for an OpenAI model, the price table uses the OpenRouter price of the same model. A price with a zero or missing input or output rate stays unknown. When the model profile gives no context window, the app uses the catalogue window before the 200,000-token fallback.
- The option `genai_prices_auto_update` is now on by default, so a new OpenAI model reaches the catalogue without an app release. An installation keeps its stored value of the option: turn it on in the app options or on the Settings page.
- An OpenRouter price with no input or output rate is unknown, not zero. A failed OpenRouter refresh of any kind (also a database error) no longer stops the hourly refresh.

- Agents can call any model that the app knows and that `allowed_models` allows. A known model is in the model catalogue, has a cache lifetime override, is a decision model of the settings, or has a price in the price table. A call to a model that the app does not know fails with `model_unknown` before any request.
- The core has no model allowlist and no price limits: `guardrails.models` is removed. A migration removes the field from each stored definition version and keeps a backup for the revert file. A definition, a PUT or an `agent.toml` that still has the field is valid: the app drops it and logs it once. A rollback no longer checks the models of the target version.
- New tool `self.list_models` (`hagent.llm.list_models` for code agents): it lists the known models with their context window, prices, reasoning support and first-seen time, and whether `allowed_models` allows each one. It makes no model call and costs nothing.
- The `delegate_task` model menu of a code agent holds the chat model and each job model.
- A save refuses a model that the app does not know (`model_unknown`): an agent definition (chat, summary, job and refusal fallback models), `self.set_pipeline_settings`, a model or decision handler (`self.change_pipeline`, `self.create`, `self.update`) and the settings `refusal_fallback_model` and `guard_judge_model`.
- A refusal fallback model that the app does not know or that `allowed_models` refuses no longer fails each turn of a code agent: the turn runs with no fallback, and the app logs one warning.
- An OpenRouter model ID that is not in the catalogue is unknown, also when genai-prices has a price of the vendor model (for example a typing error in `anthropic/claude-opus-5.5`).
- `self.list_models` and `GET api/models/catalogue` show `price_known` for each model: a call to a model with no known price fails.

- New: a code agent pins a chat message that needs a response from the operator, with a short title (`self.pin`, `self.unpin` and `self.list_pins`; in code `hagent.self`, and `hagent self pin`). Nothing waits: the agent goes on with its work. The chat shows a pinned bar with the title and the message text of each open pin, and each pinned message has Reply, Reply and unpin, and Unpin. A message that handler code posts shows between the turns in time order. A reply shows the quoted pin, and the next turn gets the pin and the quote. The agents list shows the open pins of all agents and a badge on each agent. An agent has at most 20 open pins (TASK-158).
- New: the routes `GET api/pins`, `GET api/agents/{id}/pins`, `POST api/agents/{id}/pins/{pin_id}/reply` and `POST api/agents/{id}/pins/{pin_id}/unpin`. Each new pin sends one HA notification with the agent name and the pin title to the targets of the new setting `pin_notify`. The title is text of the agent model. The app replaces each secret value in the title. At most 10 notices go out for each agent in one hour (TASK-158).
- Change: the link protocol is revision 11. The snapshot of a code agent has the field `pins`, and the integration adds the sensor "Open pins" with the titles as an attribute. An integration before revision 11 ignores the field, and the sensor shows unknown for an app before revision 11 (TASK-158).
- Upgrade: `operator.ask` is removed. A call fails and names `self.pin`. Migration `20261205011418_code_pins` turns each pending question of a code agent into a pinned chat message, apart from a question about a paused goal, and copies the phone approvers into `pin_notify` one time (TASK-158).

## 0.5.44

- Change: the HA integration gives agent outputs clean names. A managed device loses a leading name of its HA area, so the device "Utility Room Climate Fusion" in the area Utility Room shows as "Climate Fusion". An output loses a leading area name or device name, so "Utility Room Absolute Humidity" shows as "Absolute Humidity". New entities get IDs such as `sensor.utility_room_climate_fusion_absolute_humidity` in place of `sensor.utility_room_utility_room_climate_fusion_utility_room_absolute_humidity`. The match ignores case, takes whole words only, and never leaves an empty name (TASK-154).
- Change: the integration renames each existing output entity once to its clean entity ID, and only while the entity ID is still the ID that HA made from the old names. An entity ID that the user changed stays. When another entity has the clean ID, the old ID stays. HA keeps the history of a renamed entity. The HA log names each rename at WARNING, with the old and the new ID. An automation or a dashboard that uses an old ID needs the new ID (TASK-154).
- Change: the skill `hagent-outputs` and the API docs tell agents to keep the room out of a device name when HA has the area, and the room and the device name out of an output name. Agents do not rename existing devices or outputs only to clean their names (TASK-154).

## 0.5.43

- New: each agent device in HA has the sensor "Last run duration": the duration of the last finished invocation of the agent (a handler run of a code agent or a pipeline run), in seconds. A code agent also has the sensor "Last turn duration" for its conversation (model) turns, so a slow model turn does not hide the time of the handler. Both sensors have the device class `duration` and the state class `measurement`, so HA keeps long-term statistics. The attributes give the kind (for example `schedule`, `event` or `chat`), the status, the end time, and the mean and the 95th percentile of the last 100 runs (TASK-153).
- Change: the app updates the duration sensors of an agent at most once in each 10 seconds. So an agent that runs every few seconds does not fill the HA recorder. The status and the last result of the agent still change at once (TASK-153).
- Change: the link protocol is revision 10. The agent snapshot has the fields `last_invocation` and `last_turn`. An integration before revision 10 ignores them, and the duration sensors show unknown for an app before revision 10 (TASK-153).

## 0.5.42

- Change: in shadow mode, the run mode of a code agent is now an operator record of the app database only. `[core]` of `agent.toml` no longer holds `mode`, and the judge question on a wider reach no longer names it. The sync at the next start writes the `[core]` of each code agent without the mode, as an operator commit, and each agent keeps its mode. A change of the mode in the UI or the API makes no commit in the agent repository (TASK-147).
- Change: in shadow mode, a call that needs approval now takes the approval flow of live mode. A call of a code turn and `operator.request_call` file an operator request, and the accepted call runs later. For a recorded write, the request has `recorded` `true` and its summary tells the approver that the app records the write and does not carry it out. The accepted call stays recorded only, also after a switch to live mode. `output.set` runs for real, so its request is a normal request. The agent gets the same results as in live mode. Migration `20261204160511_approval_recorded_only` adds the column. Its revert file closes each open recorded request before a downgrade (TASK-147).

- Fix: a goal write of a code agent no longer fails when a read of the goal file or the plan file runs at the same time. Before, each read and each write of the goal file or the plan file removed every temporary file of that file. A read during a write thus removed the live temporary file, and the rename failed with FileNotFoundError. Now a read removes no temporary file. A lock serialises the writes of each brain file, and only the writer that holds the lock removes the temporary files of a stopped write. A write tries again with a new temporary file when its temporary file is gone. The brain commit skips the temporary files. The saves of one turn run in order. The file thus holds the newest goal, also when goal tools run in parallel. A failed goal write is no longer only logged. The goal tool tells the agent. The turn prompt names a failed write at the turn start. The transcript of the turn shows a note to the operator (repository event `goal_write_failed`) (TASK-148).

- New: `output.set` (and `hagent.output.set` of the client library) takes optional `attributes` for each output key: at most 16 flat attributes with text, number, bool or null values, at most 2048 bytes as JSON. HA shows them as the state attributes of the output entity, so an agent no longer needs an extra entity to qualify a value. The app refuses the names that HA sets itself, for example `friendly_name`, `unit_of_measurement`, `device_class`, `state_class`, `options` and `icon` (TASK-152).
- Change: the attributes are part of the value. A write without attributes clears them, and a write of the same value with other attributes is a change, not a confirmation. The outputs of a code result carry no attributes, so they clear the attributes of their keys (TASK-152).
- Change: the write history, the outputs route, `self.list` and the Outputs tab show the attributes of each value (TASK-152).
- Change: the link protocol is revision 9. Each output has the field `attributes`. An integration before revision 9 ignores it, and the integration shows no attributes for an app before revision 9 (TASK-152).
- Upgrade: the migration adds the column `attributes` to the tables `managed_outputs` and `output_writes`. The release before it ignores the column and needs no revert (TASK-152).

## 0.5.41

- Fix: a chat message of a code agent that waits for the budget no longer blocks the later chat messages. When the budget holds a message, the router frees the chat queue of the agent. A later message from the chat route then starts an operator turn. The held messages run in their order when the budget is free. The chat shows a held message as waiting for the budget, also when it arrives during an operator turn (TASK-151).

## 0.5.40

- Change: in shadow mode, a code agent keeps its managed outputs and managed devices in HA. They are the agent's own entities, not external entities, so they work as in live mode. `output.set` and the outputs of a valid result set the values in HA, and the write history gets live writes. A switch between live and shadow mode no longer removes or recreates the output entities: the entity IDs, names, areas and the HA history stay. Shadow mode still records HA service calls, admin changes, peer messages and writes to shared stores, and the shadow writes route and the audit log still list them (TASK-150).
- Change: the staleness rule of required outputs and the Outputs tab no longer depend on the mode. The current write is the newest live write in both modes. A mode switch no longer gives each output a full staleness duration. A shadow write from before the upgrade stays in the history (`last_shadow`) and counts as a write for the staleness, but is never the current write (TASK-150).
- Change: the link protocol is revision 8. The app sends the outputs and devices of a shadow agent as for a live agent. The revision adds no field, so each integration version accepts it. An app before revision 8 still sends empty lists for a shadow agent, and the integration then removes the entities (TASK-150).
- Upgrade: an agent that is in shadow mode at the upgrade shows its last live value in HA until its next write. The would-be values from before the upgrade do not reach HA (TASK-150).

## 0.5.39

- Change: the chat of a code agent no longer shows the goal line. The goal, its criteria and the milestones are in the Goal tab only.

- Change: approval answers use only the current approver lists of the settings. A user that the settings add to `approvers` or `api_approvers` can answer requests that already wait. The approver list that a request stores at its creation is a record only. A removal still stops the answers of that user at once. Phone answers still come only from the phone approvers, and a chat request still takes only answers through the management API. The `can_answer` flag of each pending request uses the same rule (TASK-149).

## 0.5.38

- Change: a `state_changed` delivery gives `last_updated` and `last_reported` for `old_state` and `new_state`, next to `last_changed`. An agent can tell an attribute-only update from a value change, and can merge event times with state reads. When HA sends no `last_reported`, the delivery gives `last_updated` in its place, as the state cache does (TASK-141).
- Change: in shadow mode, an overlaid state also moves `last_reported` to the time of the would-be write, unless a live report is later. Before, `last_reported` could be before `last_updated` (TASK-141).

- New: a person can talk to an agent whose daily budget is spent. An **operator turn** is a turn that a person starts from the management UI or API: a chat message or a manual compaction ("Compact now"). An operator turn now runs when the daily budget of the agent (or of a parent agent that pays for it) is spent. The chat route sets a typed `operator` flag on the invocation; the app never infers it from text. The meter still reserves and records each call of the turn, so its cost counts toward the spend of the agent and of the installation. The installation budget still stops an operator turn. For a code agent, the chat message keeps the flag, and the operator turn holds the flagged chat messages only. A chat message with no flag (for example one from before the upgrade) waits for the budget. A background task of the code agent runtime, for example the reload after a change of the agent definition, does not inherit the operator turn, so its guard judge call pays from the agent budget. In an operator turn, events, schedules, errors, request decisions, `resume` and goal follow-ups stay pending until the budget is free, also when they arrive during the operator turn or follow it. The chat shows a running message with a note that the budget is spent and the message runs because a person sent it (TASK-142).
- Change: the repair issue of a spent agent budget now says that the turns of the agent wait, and that chat messages and compactions that a person starts still run. The budget stays spent, so the link status stays `budget_spent` (TASK-142).

- Change: a code agent has a model for each job. The new table `models.jobs` (`[core.models.jobs]` of `agent.toml`) holds an optional model for each job: `compaction` (the turn compaction), `chat_compaction` (the manual epoch summary), `advisor`, `trajectory_judge`, `smart_search`, `file_understanding` and `goal_verify`. A job with no model runs on the chat model. A job model passes the same checks as the summary model did (`allowed_models`, sub-agent bounds, the `[core]` judge), and each job keeps its own meter purpose. Only the window of the `compaction` model limits the history of a turn. The Definition tab shows each job model. Pipeline agents keep `models.summary` and have no job models (TASK-143).
- Change: a code agent has no summary model now: a save refuses `models.summary` for a code agent. Migration `20261204124430_code_job_models` sets `models.summary` to null in each stored version of each code agent. The revert file `storage/revert/20261204124430_code_job_models.sql` removes `models.jobs` and puts the old summary models back (TASK-143).
- Change: each job of an existing code agent that had a low-cost summary model now runs on its chat model, until the agent or the operator sets a job model. The calls of the compaction summaries, the advisor, the trajectory judge (one review each 10 requests), the smart search (up to 128 calls for each search), the file understanding and the goal verifier now cost the chat model price. To keep the old cost, set each job to the old summary model in `[core.models.jobs]` (TASK-143).

- New: **API-only approvers**. An API-only approver is an HA user that answers approval requests and agent questions only through the management API, for example the HA user of an automation client. The new approval setting `api_approvers` lists them. On the Settings page, select the user as an approver and mark it **API only (no phone)**. An API-only approver can answer each request kind, also a chat request. It gets no notification, and it makes no delivery problem or repair issue. A notification action from it has no effect (`not_approver`): phone answers come only from the phone approvers. A request that only API-only approvers can answer sends no notification and waits for an API answer. A user cannot be in `approvers` and `api_approvers`, and the HA user of the app never counts. A removal from the setting stops the answers of that user at once, also for pending requests. The Approvals tab, the approval view and the chat card of a decided request now show the HA user that answered, and the answers table has a User column (TASK-144).

- Change: the agent screen of a code agent has a Goal tab. The tab shows the goal, its done criteria, its status, the last verdict and the milestones. The chat no longer shows the goal panel. It shows one goal line with a link to the tab. A pipeline agent has no Goal tab (TASK-145).

- Change: shadow mode is invisible to code agents. A recorded write returns the result of a live write, with the same keys, and `output.set` reports an unchanged value as a confirmation, as in live mode. A read of HA shows the agent's own would-be writes without the `shadow` marker. The invocation data says `mode` `live`, and the logs tools show a shadow invocation as live. The prompt, the judge focus, the skills, the tool descriptions and the client library do not name shadow mode. The operator UI, the management API and the audit log still show it (TASK-146).
- Change: the skill `hagent-outputs-and-shadow` is now `hagent-outputs`, without the parts on shadow mode and on going live. An agent file that names the old skill does not find it (TASK-146).
- Change: the error codes of a shadow write are now `read_only` (a shared store) and `write_unavailable` (the app cannot record the write), in place of `shadow_read_only` and `shadow_unavailable` (TASK-146).

## 0.5.37

- Fix: an approval delivery problem is no longer silent. A **delivery problem** is a reason why an approval notification, an operator request or a notice did not reach an approver: no notify target, a notify service that matches two or more mobile_app devices, or a send that HA refused. The app keeps the problems of the last send or check. It checks the notify targets of the approvers when HA connects, when the approval settings change, and every 5 minutes while a problem stays. A check waits for the end of an HA outage and its grace time, so an HA start raises no false problem. The integration raises one HA repair issue for them (`approval_delivery`, severity error), and the issue clears when a check or send reaches each approver. `GET api/approvals` returns them in the new field `delivery_problems`. The Approvals tab and the requests that wait for the operator show them, and a request row with a problem shows "not delivered" or "not delivered to every approver". DOCS.md has the new section "Approval notifications" (TASK-138).
- Change: two phone registrations with the same device name (for example an old phone that is still in HA) still get no approval notification. HA sends the service `notify.mobile_app_<name>` to one of them only, and the app cannot see which one, so the app sends nothing. The problem text now names each device with that name (name, model and device ID) and the fix: remove the Mobile App entry of the old phone in HA, or give one phone a new device name in the Companion app. A new name on the device page of HA does not change the service name. An approver can also name another phone in `notify_services` (TASK-138).
- Change: the integration link has revision 7: the `hello` field and the message `approval_delivery`. An older integration ignores them and raises no delivery issue. With an older app, the integration changes no delivery issue (TASK-138).

## 0.5.36

- Fix: the Approvals detail view answers an operator question with its options and text, as the Waiting for you list does. Before, it offered Accept and Reject for each request, and the app refused Accept for a question (`invalid_body`) (TASK-139).

## 0.5.35

- New: an agent can define its own HA devices and put its managed outputs on them. A **managed device** has a key, a name, an optional suggested area (an HA area ID or name) and an optional model text. The `self` tools take the new kind `device`, and a code agent declares its devices in `agent.toml` (`[devices.<key>]`). The output spec has the new optional field `device`, the key of one device of the agent. An output without it stays on the agent device. The integration creates each device below the agent device, so HA shows "Bedroom Climate Temperature" for the output "Temperature" on the device "Bedroom Climate". It sets the area only when it creates the device, and only from an area that HA already has: a later change of the area in HA wins. A change of `device` moves the entity. A device that outputs still use cannot be deleted (`device_in_use`): move the outputs first. An agent has at most 50 devices. The Outputs tab groups the outputs by device (TASK-137).
- Change: the integration link has revision 6: the snapshot field `devices` and the output field `device`. An older integration ignores them, and its outputs stay on the agent device. With an older app, the outputs stay on the agent device. The integration now removes devices with `async_remove_device`, because HA Core 2026.11 deprecates the removal through `remove_config_entry_id` (TASK-137).

## 0.5.34

- Fix: the app now stops in a few seconds after SIGTERM, with exit code 0. Before, each stop (each deploy and each backup) took longer than the stop time of the Supervisor, and the Supervisor killed the app (exit code 137). The cause was the HTTP server: it waited up to 60 seconds for open WebSocket connections (the integration link and the UI event stream). Now it waits 1 second. Each component stop has 5 seconds at most, and the whole stop 15 seconds after the signal, also when the signal comes during the start. The log line `hagent stopped in N s` names the slow components. The code workers stop at the same time. A watchdog ends the process 20 seconds after the signal. `config.yaml` sets `timeout: 40` (TASK-135).
- Change: the backup is now hot. A backup no longer stops the app. `backup_pre` pauses the git writes of the agent repositories, writes a marker and makes a consistent snapshot of each database in `/data/backup`. The backup holds the snapshots and the live database files. `backup_post` removes the snapshots and resumes the git writes. At the first start after a restore, the app moves each snapshot into the place of its database file. After a crash or a restart during a backup, the app keeps its live database and renews the snapshots. DOCS.md, "Backup and restore", gives the details (TASK-135).

- Fix: an HA outage is no longer an agent error. Before, a handler that failed during an HA restart (the state cache refused its reads) woke the code agent with an error, and the agent spent a paid turn on the restart. Now an HA outage is a time when the HA state cache or the HA registry is not current after a connect, plus a 2-minute grace time after it ends. A load that fails while the app is connected runs again with a backoff. A code agent handler failure in an outage ends with the fallback reason `ha_unavailable`: it wakes no agent, does not count toward an issues turn, a repair issue, the turn state or `logs.errors`, and does not count in the rollback rates. The record gets the failure `ha_unavailable` and keeps the fingerprint. A pipeline agent starts no fallback turn when its handler fails while the cache is not current, or for an HA outage cause. The stale-outputs check counts from the end of the grace time at the earliest. An outage episode (outages with less than the grace time between them) longer than 15 minutes logs one warning, and then failures count as agent errors again. A handler bug while HA is up counts as before (TASK-136).
- Change: event, schedule and input invocations of code agents wait for the end of an HA outage before the handler runs, at most 5 minutes. The invocations that arrive in this time merge by the concurrency mode of the agent. After 5 minutes the invocation ends with the fallback reason `ha_unavailable`. After an outage episode of 15 minutes, invocations do not wait (TASK-136).
- The 15-minute bound of an outage episode applies only to a load of the states or the registry that keeps failing while HA is connected (counted from its first failure) and to a connection that keeps dropping. A single long disconnect, such as an HA update or a restore, stays an outage for its whole length.

## 0.5.33

- Fix: the history prune of a code agent no longer removes a turn that git holds only in part. Before, the prune removed a turn when `main` held its `run.json`. The brain commit skips each file above 16 MiB, so a large conversation snapshot could leave the tree with no copy in git. Now the prune removes a turn only when `main` holds each file of the turn with the same size. A turn with a skipped file stays in the tree, up to the newest 3 such turns. The app removes an older one all the same, so that the folder size stays bounded, and records the repository event `brain_run_dropped` with the files that git lacks (TASK-134).
- Change: the brain commit of a code agent now stores a conversation snapshot file (`.hagent/history/<run>/snapshots/<file>`) of up to 64 MiB. Before, the limit was 16 MiB, so the snapshots of a long conversation did not reach git. Each other brain file keeps the limit of 16 MiB (TASK-134).

## 0.5.32

- Fix: the brain folder of a code agent no longer grows past the 256 MiB bound of its commit. Before, the tree kept the newest 50 turns, and each turn holds a snapshot of the full conversation (often more than 10 MiB). 50 turns then went past the bound, and each brain commit failed. Now the app also removes the oldest turns until the folder holds at most 192 MiB. The turn that the next turn continues from stays. The app commits each old turn to git first, so git keeps every turn. An agent that is already above the bound comes back below it at its next turn, with no operator action. A commit that still fails on a bound records the repository event `brain_commit_failed` (TASK-130).
- Fix: a turn that stops before its first provider call (for example when the daily budget is spent) no longer writes a copy of the conversation into `.hagent/history/`. Before, each budget retry added a run folder of the full history. The chat shows such a turn with no step history (TASK-130).

- A spent daily budget raises an HA repair issue (TASK-131). The issue names the agent (or the installation), the budget, the spend and the reset time. It is a notification only, and it clears when the budget is free again: a new budget day or a higher budget. Link revision 5 adds the agent snapshot field `budgets`. Migration `20261202195523_budget_holds` stores the refusals of a budget.
- A code agent with a spent budget no longer starts a failed resume turn every 10.5 minutes (TASK-131). The check now covers the installation budget and a rest that is too small for the next call. While the budget stays spent no turn row starts. The resume starts one turn when the budget is free, at once after a budget increase.

- `ha.find_entities` with `area_id` now finds every member of the area: an entity with its own area, or an entity of a device in the area. Hidden entities and entities with an entity category are members. Disabled entities are not. Service targets keep the HA rules. (TASK-132)

## 0.5.31

- Code agents get one issues digest (TASK-82.4). Errors, invalid results, attention requests and warnings that arrive together reach the agent in one turn, merged by fingerprint with counts, first and last time and one example. Fixed pacing replaces six turn settings: at most one issues turn in 10 minutes, a fingerprint that the agent already saw waits 10 minutes x 1.5 per delivery (at most 2 hours), and a new fingerprint goes into the next issues turn. The settings `turns.error_interval_minutes`, `turns.error_turns_per_day`, `turns.fix_attempts`, `turns.fix_quiet_hours`, `turns.attention_interval_minutes` and `turns.attention_turns_per_day` are gone. Old definitions with them still load, and the next save drops them.
- The worker of a code agent captures the warnings of the code (the `logging` module at level WARNING or higher, and the `warnings` module) for each invocation. The invocation record keeps them, the chat shows them as a wake reason, and they join any turn. A turn of warnings alone starts at most once a day.
- After three issues turns that did not fix a fingerprint, the app raises one HA repair issue (severity warning) and keeps going. An issues turn counts when the fingerprint fails again after it, also when the turn did not change the code. The fingerprint is no longer blocked: it still wakes the agent. The issue clears after 24 hours with no failure, or when the operator clears it.
- A warning of the `warnings` module that repeats in one invocation goes to stderr once; the captured item counts each repeat. A lone surrogate in a warning text or an exception message no longer stops the worker.

- Code agents: a command of `run_command` now runs in place on the working tree, so its file changes stay. Before, a command ran on a copy of the tree. `ruff format`, `ruff --fix`, code generators and scripts that write results then changed nothing. The sandbox mounts the tree read-write at `/repo`, as the worker sandbox does. The result lists the files that changed during the command. `.hagent/` stays read-only. A change to a guarded path (`agent.toml`, `AGENTS.md`, `env/`, `.agents/skills/` and the `[judge]` paths) goes through the diff-then-judge check of TASK-109. The check now runs before and after each command. The app writes a rejected change back. The run tree and the live worker change only at a reload point. A command runs as the outer UID of the worker. Its process limit is its own limit plus the tasks of that UID at its start. Each process of a command ends with the command. The caches of Python, pytest, ruff and mypy go to the private `/tmp` of the command. `code.test_invoke` still runs on a copy (TASK-87).
- Code agents: a worker now checks the tree quota before it starts. When the working tree is over its quota, the start fails with `workspace_quota` (or `workspace_entries`), and no invocation runs. Before, a new worker ran a short invocation and then stopped at the first walk of its guard, on each event. A command can put the tree over the quota. Remove files with `remove_path` to start the worker again (TASK-87).

## 0.5.30

- Fix: an agent turn that stops while the approval notification is on its way now clears that notification on the phone. Before, the app cleared it only when the send had already returned, so a phone could keep a request that no longer existed (TASK-102).

- Code agents: a `[wake]` cron fire is no longer lost when a schedule check runs in the last second before the fire. Before, the check started the search for the next fire one second after the last check, and the cron library rounded that start up to a whole second. A check at 10:59:59.4 thus skipped the 11:00 fire. A restart 61 seconds before a fire put the first check in that second. The cache expiry compaction used the same search and could start just before a wake (TASK-128).

## 0.5.29

- The management UI works on a phone (TASK-106). At 720 px wide or less, the five sections are a fixed bar at the bottom of the window, in reach of one thumb, and the top row with the status and Refresh scrolls away. Each control is a touch target of at least 44 by 44 px: buttons, fields, selects, tabs and collapsible lines grow, and small controls (About buttons, switches, text links) get a larger invisible tap area. The invocation log shows each row on three lines, so that the agent name and the numbers are not cut. The screenshot harness taps each control at phone width and reports each tap area under 44 px and content cut at the right edge.

- Each provider call records its stream statistics: the count of stream events, the times of the first and the last event, the silent seconds at the end, the parts by kind, the received bytes and an estimate of the output tokens, also when the call fails. An unstreamed call (a native compaction) is marked as not streamed. The error line of a failed call in the trace shows them, for example "after 15 min 0 s; last output 2.0 s before the end; about 40k tokens streamed in 3 parts", "no output received" or "not streamed". A new nullable column `provider_calls.stream_stats` holds them; an older release ignores it, so it needs no revert file (TASK-110).

## 0.5.28

- The turn prompt of code agents is shorter (about 2.9k characters instead of 6.8k). It holds the identity, the contract, the layout, the trust frames, the safety rules and decisive work defaults: shadow mode is the test environment, so the agent changes, tests and commits code, and asks the operator once with `operator__ask` only for what only the operator can give. The how-to detail moves into app skills that each release updates: new `hagent-testing`, `hagent-goals`, `hagent-repository`, `hagent-outputs-and-shadow` and `hagent-definition`, and revised `hagent-cli` and `model-calls` without the old `OPERATOR.md` and `core.toml` terms. The prompt tells the agent to load `hagent-testing` before it changes the entry function (TASK-114).
- Less caution bias in code turns: the review round (`RefineOutput`) is off by default for new code agents, and when an agent turns it on it fixes real errors only and adds no hedges, the goal text no longer says "nobody is available to answer", the trajectory judge steers towards delivery in each turn, and the plan guidance puts the goal milestones in the plan (TASK-114).

## 0.5.27

- Code agents load library skills: advice on how to build and run an agent, from a read-only skill library that ships with the app (`skills-library/`). The definition field `library_skills` (in `[core]` of `agent.toml`, so the judge checks each change) selects them. A new code agent gets the new operator setting `library_skills_default`, which is each library skill by default. A migration gives this set to each existing code agent. The Definition tab shows the library skills with a checkbox for each, and `GET api/agents/library-skills` lists them (TASK-115). To install an older release, run the revert file `20261202120832_library_skills.sql` first (app/README.md).

- The chat of a code agent numbers the turns within the agent: 1, 2, 3
  (TASK-119). The turn ID comes from one counter for all code agents, so it
  had gaps (285, 292, 294). The chat, the turn view and the goal panel show
  the per-agent number. The links, the traces, the run IDs and the commit
  messages keep the turn ID. A migration numbers the earlier turns. The
  conversation routes give `number` for each turn, and the goal route gives
  `turn_numbers`.

## 0.5.26

- Requests to the operator no longer block the agent (TASK-86). A call
  of a code turn that needs approval files the request and returns
  `approval_pending` at once; the decision arrives later as a
  `request_decision` wake reason. The new tool `operator.ask` asks the
  operator a question (free text, or 2 to 6 options with an optional
  text). The handler code files a held call with `operator.request_call`
  and gets the decision as an invocation of the new kind `operator`.
  Requests survive the turn end and an app restart, and the same open
  request is never filed twice. After an accept, the app runs the stored
  call one time through the normal checks. A shadow agent asks questions
  for real, but files no held call. An agent can have at most 50 open
  requests.
- The goal tool `report_blocked` is gone. An open request to the operator
  ends a goal turn, so the agent does not ask again in each turn. The
  stall pause also asks the operator one question. An answer to it, or a
  Decline of it, resumes the goal.
- The Requests tab of an agent starts with "Waiting for you": one-tap
  answers to questions, and Accept or Reject for held calls. The agents
  list marks each agent with waiting requests. `POST
  api/approvals/{id}/answer` takes `{"decision": "answer", "selected",
  "text"}` for a question.

- Code agents: a sub-agent (`delegate_task`, `run_workflow`) now runs on the chat model of the agent by default, not on the summary model. `delegate_task` takes an optional `model` from a menu: the chat model, the summary model and each model of `guardrails.models` that the installation setting `allowed_models` allows. The tool refuses a model off the menu before any request. The turn footer and the step show the model of each delegation (TASK-123).

## 0.5.25

- New installation setting `allowed_models`: the models that agents may use, as `<provider>/<model>` patterns with wildcards (for example `openai/*`). A definition save with another model fails, and the app refuses a model call of an agent with another model. The list has no price limits. Unset: each model.
- An agent can no longer change the installation daily budget, the approvals, the sandbox limits or the allowed models, also with the manage tools and an approval.
- The core of a code agent is now the `[core]` table of `agent.toml`, and the operator instructions are the operator section of `AGENTS.md`. The app removes `core.toml` and `OPERATOR.md` at the first sync. The definition and the operator text do not change, so no goal goes stale.
- `requests/OPERATOR.md` is gone. A stalled goal escalates with one helper: the goal panel shows "needs operator" with the reason, and "Resume goal" ends the escalation.
- The count limits are runaway detectors only; the cost budget is the guardrail. New defaults: `worker.model_calls` 1000 (up to 100000), `worker.tool_calls` 100000, `budget.max_tool_calls` 10000, `turns.fix_attempts` 50 (up to 1000), the `sandbox_limits.runs_per_turn` ceiling 1000 (up to 10000), and `guardrails.max_model_calls` up to 100000. A migration lifts each stored value that equals the old default.
- A judge model now guards the definition files of a code agent in place of the read-only files: `agent.toml`, `AGENTS.md`, `env/`, `.agents/skills/` and writes of `.hagent/goal.json`. It checks each file tool call on these paths, and a diff check runs after each command, before each commit, at the start of each turn and before each reload. A rejected change goes back. The `[judge]` table of `agent.toml` adds paths and questions to the defaults and never removes one; an invalid table adds nothing. One check makes at most 2,000 judge calls; at the limit it rejects the remaining changes.
- An accepted change of `[core]` or of the operator section is a new definition version. An accepted change of `[project].dependencies` in `env/pyproject.toml` goes through the steps of a package request; the app writes `uv.lock`. The intake no longer reads `requests/core.toml`, and the pending core and operator requests close as superseded.
- The Requests tab of a code agent shows the guarded changes with the verdicts of the judge. A change that widens the reach of the agent shows first. New route: `GET api/agents/{id}/code/guarded`.
- A blocker that a code agent reports (`report_blocked`) now escalates its goal at once, with the blocker as the reason: no follow-up turn comes until the operator resumes the goal. A wait for time or outside data stays `wait_for_milestone`.
- A new installation setting `guard_judge_model` names the judge model of the guarded files; only the operator sets it. A judge model that the app cannot build rejects each change of a guarded file.
- Each guarded change record keeps the hash of the operator instructions after the decision (`operator_sha`). The Requests tab shows the marker "operator section changed" first on an accepted agent change of the operator section.
- The migration that raises the runaway limits keeps a copy of each row that it changes (table `runaway_limits_backup`). A revert file puts the old values back before an install of an older release; `app/README.md` ("How to revert a migration") gives the steps.

- Code agents: a decision of the operator on an operator request ends a goal escalation also when the decision joins a running turn. Before, a chat message sent just after the decision started the turn. The decision then joined that turn, and the goal stayed escalated. Now the goal resumes before the next model request, and that request shows the new goal status.

## 0.5.24

- Outputs tab: a shadow agent shows its last shadow write with a shadow mark and its time, never the HA value. An output that is not required shows no fresh or stale state, only the age of its value ("unchanged for 8 h, last written 00:28:22"). An empty value is unavailable. The outputs list gives `mode`, `last` and `changed_at`.
- Outputs tab: "Other HA actions" lists only calls that changed HA or would change it (shadow writes have a mark). Reads, calls that do not reach HA and `output.set` stay out. Refused attempts show in a closed "Refused" group, each with its reason. The audit view `actions` applies the rule.

- Code agents: each output in `agent.toml` is required unless it sets `required = false`. A required output must get a write or a confirmation within its staleness duration: `stale_after_seconds` of the output, else of the new `[freshness]` table (default 300 s). The old list of invocation kinds loads as required, with a note. Every 60 s, the app checks the required outputs in live and in shadow mode. A set of stale outputs with a new key adds one `error` wake reason (`stale_outputs:<keys>`) that tells the agent to keep its required outputs up to date or mark them optional. The reason clears when the outputs get writes again. A cleared set with no new key warns again only after one hour. A fix attempt on the reason fails when the set is still stale one staleness duration after the reload. A switch between live and shadow mode gives each output a full duration. The per-invocation check of TASK-108 (`missing_output`) is gone.
- Outputs tab: a required output is fresh within its staleness duration and stale after it. The Required column shows the duration. The outputs list gives `required` (true or false) and `stale_after_seconds`.

## 0.5.23

- Code agents: the model manages its context. It gets the tools `compact_context` (with a focus) and `prune_tool_result`. A requested compaction runs the cheap tiers first and summarizes only above 40% of the context limit. A compaction blanks a full file read when a later full read of the same file exists. The app clamps one runaway part of a response (above 50,000 tokens) to its head and tail.
- Code agents: the automatic compaction starts at the context limit, not at a fixed 200,000 tokens. The limit is the lower of 80% of the context window and 12,000 tokens below a long-context price tier (260,000 tokens for gpt-6.1-terra and gpt-6-luna). It is the lowest limit of the chat, summary and refusal fallback models. A model with no known window uses a window of 200,000 tokens. The cache expiry compaction prices the next turn with the same limit.
- Chat: a context gauge shows how full the context is, as a share of the context limit: 100% is where the automatic compaction starts. The hover text gives the tokens, for example "190k of 260k before compaction".

## 0.5.22

- Development tooling: `scripts/compaction_eval.py` compares the compaction strategies on recorded histories. For each strategy, it records the tokens before and after, the cost, the time and a recall score (TASK-122).

- Code agents: each core tool (`ha.*`, `knowledge.*`, `llm.*`, `output.set`) is now also a direct tool. It stays a function of `run_code` for a batch of calls. Each call still goes through the tool executor: the scope check, the meter, shadow mode and the audit log.
- Code agents: each request sends only the eager set in full: the most used tools of 326 live turns and the tools of the turn contract. The `logs` tools are now in the eager set. The tool search defers each other tool, also the direct core tools, until the model searches for it.
- `llm.decide` has a new description, so that a tool search finds it for each yes or no question, choice, rating or score.

## 0.5.21

- UI: a turn with no steps yet shows no "No steps yet" label.

- Code agents: the goal verifier no longer accepts a final answer after 3 rejections. It accepts the answer only after milestone progress, a wait mark on each open milestone, a blocker that the agent reports with the new tool `report_blocked`, or a judged claim. Each rejection names these ways out. The output retries (now 50) and the loop stop are runaway limits only. A runaway turn is not ok, and it counts as an idle turn toward the goal escalation. The goal panel shows the reported blocker. A turn that a chat message, a request decision, an error or an attention text woke still ends at its answer and does not count as an idle turn. After a rejected claim, a new claim waits for the next turn. A turn that must distil the goal can also end with `report_blocked`, and a distil turn that ends with a blocker or a runaway counts toward the escalation.

## 0.5.20

- Code agents: a conversation turn compacts its context from 200,000 tokens on, not 60,000 (operator decision). A normal turn now finishes without a compaction; prompt caching keeps the longer context cheap.

## 0.5.19

- Agents: the Outputs tab replaces the "Changes to HA" tab (TASK-111). It
  lists each managed output with its type and unit, the invocation kinds
  that must write it (TASK-108), the latest value, the time of the last
  write with a link to its invocation, live or shadow, and a state:
  fresh, stale, missing or unavailable. A press on an output opens its
  write history: a chart for a numeric output, and a list of the writes
  with their invocations. A shadow write has the mark "shadow". The
  service calls and the HA config changes of the agent follow in the list
  "Other HA actions". An old link to the "Changes to HA" tab opens the
  Outputs tab. The inspect area keeps the "Changes to HA" view of all
  agents.
- API: `GET api/agents/{id}/outputs` gives the state of each output
  (`required`, `last_live`, `last_shadow`, `freshness`). The new route
  `GET api/agents/{id}/outputs/{key}/history` gives the writes of one
  output in pages. The new table `output_writes` keeps each live write
  (also a write of the same value) and each shadow write, at most 2000 for
  each output and mode. The audit log has the view `actions`: the changes
  to HA without the writes of `output.set`.

- Skill library, phase 1 (TASK-115): the new folder `skills-library/`
  holds nine library skills in the Agent Skills format. Five are adapted
  from public MIT sources, with attribution: `karpathy-guidelines`,
  `systematic-debugging`, `verification-before-completion`,
  `writing-plans` (a goal broken into milestones that span turns) and
  `test-driven-development`. Four are new: `commit-messages`,
  `agent-notes`, `validating-against-independent-evidence` and
  `choosing-a-model`. No skill names a hagent tool. A test checks that
  each skill loads, passes the artifact scanner and appears in the
  README. The app does not serve the library skills yet.

- Code agents: the transcript keeps the steps that a compaction removes
  during a turn (TASK-116). A provider compaction replaces the older
  messages of the history with one compaction part, so the snapshot of
  the turn lost its start. A delegation (`delegate_task`, `run_workflow`)
  in that start was hidden, but the turn still listed the helper calls
  (`code_sub_agent`). The new capability `CompactionSteps` appends the
  summarized messages of the turn to the steps file of its run
  (`.hagent/history/<run ID>/compacted-steps.jsonl`). The summary tier of
  `TieredCompaction` (`StepsSummarizingCompaction`) also appends them. On
  that path, a tool result that `ClearToolResults` cleared stays cleared. The transcript shows
  them before the compaction marker, with the task and the answer of each
  delegation. `start_lost` is now false when the steps hold the prompt.
  Turns before this change keep their lost start.

- Code agents: the count and time limits inside a turn are runaway detectors only (TASK-117). The cost budget is the real guardrail. A helper run (sub-agent or workflow) may make 1000 requests, 100 delegations and 100 workflow helper calls, for at most 2 hours; the advisor 100 uses; 25 tool failures in a row; 100 goal follow-up turns in a row; 20 resume and requeue attempts. A two-helper workflow no longer fails at a shared limit of 20 requests.

## 0.5.18

- Code agents: the agent distils its goal from the operator instructions
  (TASK-100). The goal tool `set_goal` writes the goal text and the done
  criteria, each with a quote of the operator instructions, to the
  app-owned `.hagent/goal.json`. A change of the operator instructions
  makes the goal stale, and the next turn distils it again. Only a
  verifier marks the goal done: after `claim_goal_done`, the summary model
  checks each criterion against the operator instructions and the
  evidence files (meter purpose `code_goal_verify`), and a rejection goes
  back to the agent. The turn check counts completed milestones of the
  persistent plan instead of an empty plan. The agent can mark a
  milestone as waiting for time or outside data; such turns do not count.
  After `turns.goal_stall_turns` turns (default 6) with goal work and no
  progress, the agent must ask the operator with `requests/OPERATOR.md`.
  After a rejection, the agent cannot change the criteria in the same turn,
  and the verifier sees the criteria of the rejected claim, so a weakened
  criterion is not accepted. The chat screen shows the goal, its criteria,
  the verdicts, the milestone progress and since when a milestone waits.
- Removed: the definition field `turns.goal` and the `[goal]` table of
  `agent.toml` (TASK-100). Old definitions load without the field, and an
  old table is ignored with a note. Each agent distils its goal at its
  next turn.

## 0.5.17

- Fix: a conversation row in the Invocations view opens the side panel
  (TASK-101). The trace route `GET api/inspect/invocations/{id}`
  took only IDs of 32 hex characters, so a conversation turn
  (`code-<agent ID>-<turn ID>`) gave 404, and the UI dropped such an ID.
  The route and the UI now take the three ID forms. The panel shows the
  tool calls of the turn with their arguments and results, and the
  provider calls with their cost. Each provider call shows its start time
  and its duration. A failed call shows how long it ran and the output
  tokens that the meter recorded. A text argument with more than one
  line, for example code, shows as plain text. When the trace holds only
  a preview of a call, the panel loads the full arguments and result
  from the conversation routes. The Changes view links a change of a
  conversation turn to its trace.
- A cache compaction run (`code-<agent ID>-<turn ID>-cache`, TASK-99) has
  a trace too. The run has no invocation row: its trace holds its
  provider calls, the result of its compaction and a link to the turn
  that it compacted.

- Chat: the chat of a code agent now reads like a coding agent. Each wake reason is a bubble on the user side, with a colour for each kind: schedule, error, attention request, request decision, agent.toml update and app note. The steps between two texts of the model show as one summary line, for example "Searched for 1 pattern, ran 1 shell command, edited 2 files". Select the line to open the steps. The line keeps the count of failed calls. The UI builds the line. The recorded history does not change (TASK-104).
- Chat: each tool call in the chat shows a friendly name, for example "Show diff" for `git__diff` (TASK-104).
- Chat: the chat of a code agent shows the model of each turn, and the model of each call on another purpose (sub-agent, judge, compaction). A step on another model, for example the refusal fallback model, shows that model. The conversation API gives `model` for each turn and response part, and `models` for each turn (TASK-104).
- Chat: the chat of a code agent has no "Start a new conversation" button and no long text blocks. The API route stays (TASK-104).

- UI: the Definition tab is a read-only view of the agent definition
  (TASK-105). The agent changes its own definition. The operator changes
  only the on/off state and the operator instructions of a code agent. A
  save of the operator instructions sends the current definition with only
  that field changed. After a version conflict, the text stays and the view
  loads the newer version. The definition form, "Reset to default" and the
  Versions "Restore" action are gone. "New agent" asks only for the name,
  the kind, and the operator instructions of a code agent or the
  instructions of a pipeline agent. The other fields take their defaults.
  The API routes do not change.
- UI: raw JSON shows only behind a "Show raw" toggle, which starts closed
  (TASK-105). By default, specs, payloads, results and definitions show as
  named values and lists. This applies to the trace, rules, approvals,
  permissions, changes, schedules, versions, requests and test screens.
- UI: each screen introduction is one short sentence, with no "More"
  (TASK-105). The help text of a form field or a settings section shows in
  a "?" toggletip, not under the control. The line under a control shows
  only its default. Long notes on the code, workspace, store, settings,
  pipeline and requests screens are one short sentence.

- Code tab: Files shows the repository in one column (TASK-107). The
  folder tree is gone. A path at the top opens each folder above. The
  list shows the open folder. A file opens in place of the list, and the `Up to <folder>`
  button returns to the folder. The URL holds the folder and the
  file, so the browser back and forward buttons and links work. A long
  line scrolls inside the code box, also at phone width.

- Code agents: required outputs (TASK-108). An output table in
  `agent.toml` takes `required = true`, or a list of invocation kinds
  (`event`, `schedule`, `call`, `peer`, `input`) as a source filter. After
  each valid result, the app checks that the invocation wrote each
  required output: a value in `outputs` (`None`, which HA shows as
  unknown, counts; an unchanged value keeps the current state) or an `output.set` call. A miss keeps the status
  `ok`, records the failure `missing_output` with the fingerprint
  `missing_output:<keys>:<kind>`, and wakes the agent as an `error`
  reason, merged and rate-limited like other code failures. Shadow
  invocations get the same check. Test invocations and `code.test_invoke`
  report `missing_outputs` and a `warning`, and add nothing to the wake.
  An invalid `required` value makes `agent.toml` invalid, and the last
  valid version stays. A migration rebuilds `code_invocations` for the new
  failure value.

- UI: clock times show seconds (TASK-112), for example 14:05:09.

- Code tab: a file of a known type shows with syntax highlighting, in the
  light and the dark scheme. The supported types are Python, TOML, JSON,
  YAML, Markdown, shell, SQL, TypeScript, JavaScript, CSS and HTML. Other
  types and files above 100,000 characters stay plain. The highlighter
  loads only when a file opens, so the first load of the UI stays fast.

## 0.5.16

- Chat: OpenAI requests that reason ask for detailed reasoning summaries
  (TASK-103). `auto` often gave no summary text. A model that refuses
  `detailed` falls back to `auto`, then to no summary. A request that does
  not reason gets no summary setting. In the transcript, a thinking part
  without text shows only the label "Thinking", with nothing to open. An
  opened reasoning summary shows as Markdown, with the safe renderer of
  the chat reply, in a muted style.

## 0.5.15

- Development: the app test suite runs in parallel (TASK-95). `mise run
  test` runs pytest-xdist with 4 workers (`HAGENT_TEST_WORKERS` changes
  the number; 0 runs in one process). Each worker has its own temporary
  folder. A passing test keeps no temporary folder, so a run needs about
  50 MB in place of 2.4 GB. A test database starts as a copy of a
  migrated template, not with all migrations. Slow tests no longer wait on
  real time or start hundreds of interpreters. The conversation and
  shadow scope tests run one case per error code; the full set stays in
  the executor and code-call tests. A full run takes under 2 minutes, down
  from about 11.

- Development: CHANGELOG entries and migration versions no longer conflict
  between parallel branches (TASK-96). Each change adds its own fragment
  file to `changes/` instead of an `## Unreleased` section. The release
  step `mise run release X.Y.Z` writes the version section from the
  fragments, sets the version in `hagent/config.yaml` and deletes the
  fragments. A new migration uses the UTC time of its creation as its
  version (14 digits, `YYYYMMDDHHMMSS`). The existing migrations keep their
  four-digit versions, so the database needs no change.

- Code agents: compaction before the prompt cache expires (TASK-99). When
  no turn is due before the provider prompt cache of the conversation
  expires, the app compacts the conversation shortly before that time.
  The compaction request is the request of the conversation, so the
  provider reads the history at the cached price, and the next turn
  starts from a smaller history. A cost model with the prices of the
  meter decides for each conversation. Only the provider compaction
  (OpenAI Responses) reads the cache, so only it runs before the expiry.
  The compaction never runs during a turn or before a due wake, goes
  through the meter and the daily budget, and shows as the event
  `cache_compaction` and a chat note. The capability flag
  `capabilities.cache_expiry_compaction` turns it off.

## 0.5.14

- Code agents: a turn recovers from a provider refusal automatically
  (TASK-90). When a provider refuses a request (for example "This request
  was blocked by our safety systems"), the app finds the message that
  causes it with at most about log2(n) + 2 short probe requests, replaces
  its content with a note in the stored history, and sends the request
  again. When the provider refuses again, or no single message causes it,
  the request goes to the refusal fallback model. The new setting
  `refusal_fallback_model` sets it for the installation (default
  OpenRouter `anthropic/claude-opus-5.5`, or `off`). An agent can replace
  it with `models.refusal_fallback` (the agent form has a control for
  it). The probes and the fallback model are
  metered, so the budgets apply. The chat shows each step as a note, also
  each turn that runs on the refusal fallback model. The conversation stays
  on the refusal fallback model only while its prompt cache is warm (the
  cache lifetime that the app uses for it: 5 minutes for an Anthropic model
  through OpenRouter, or 1 hour with `default_cache_lifetime` `1h`; 5
  minutes for a model with no known cache lifetime). Then
  the chat model gets the requests again. When the refusal fallback model
  fails in a later turn, the request goes back to the chat model. A probe gets the
  retries of the app and sends no thinking; when a probe fails with a
  temporary error, the turn ends with the refusal and the next turn
  searches again. The new conversation stays the manual last resort.

## 0.5.13

- Code agents: the environment of each code agent now gets the client
  library `hagent` of the app (TASK-93). Before, an app update did not
  change the approved lock of an agent, so an existing agent kept the old
  client: since 0.5.12 it had no `hagent` program to test-invoke its code.
  At app start, the app writes the wheel hash of the base template into
  the `hagent` entry of each approved lock. The other pins do not change.
  Then the app builds the environment again. A good build stores the lock,
  renders `env/uv.lock` with the author `operator`, reloads the worker and
  records the event `client_updated`. The next turn prompt and the chat
  show that event as an app note. A failed build keeps the old lock and
  the old environment, records `env_build_failed`, and the next start
  tries again. The update is no package request and needs no approval. An
  agent with a package request in `applying` keeps its lock until the next
  start.

- Code agents: a failed tool call no longer ends a turn at the second
  failure in a row (TASK-94). A turn, its sub-agents and a goal turn allow
  5 failures of one tool in a row. The model gets each error and can
  correct the call. The sixth failure in a row ends the turn. A success of
  the tool resets its count.

## 0.5.12

- Code agents: a code agent can have a goal (TASK-80.1). The operator sets
  `turns.goal`, or the agent declares `[goal]` in `agent.toml`. The
  operator goal wins. The `goal` capability must be on. With a goal, a
  turn handles its wake reasons first, then keeps working on the goal. The
  final text is a progress report. The check of the goal is the plan of
  the agent: a final answer goes back to the model while the plan is
  empty or has open steps. The plan is self-reported: the agent writes it
  with the plan tools. With the `planning` capability off, the goal has no
  check. After 3 rejections, the turn ends ok with its last answer as the
  progress report. The goal then stays active. When the turn moved the
  plan on, the next turn continues the goal at once. A turn moves the plan
  on when it closes a step (`completed` or `cancelled`) or adds a step
  with new content. Otherwise the goal waits for the next wake reason: a
  schedule, an event or a message. After 5 follow-up turns in a row, the
  goal also waits. A step that waits for time or for outside data
  stays `pending`, because the plan tools accept `blocked` only for a step
  that depends on another step. The plan of the turn now persists in
  `.hagent/plan.json`, so the next turn sees it. With a goal, the
  trajectory judge reviews the work against the goal and the plan.
- Code agents: a conversation turn has no stop limit of its own any more
  (TASK-80.2). `turns.max_minutes`, `turns.max_tokens`,
  `turns.max_tool_calls` and `turns.turns_per_day` are gone. The daily
  budget of the agent, the budget of the installation, the loop check and
  the error and attention limits stay. A turn that repeats the same tool
  call 12 times in its last 30 calls now ends with `LoopDetectedError`. A
  loop in one response gets a warning only. An old definition with a
  removed field still loads, and the next save drops the field.
- Code agents: a wake reason that arrives during a long turn (a chat
  message, an error, a schedule, an attention request, a request decision)
  now joins the running turn before its next model request (TASK-80.3). It
  no longer waits for the end of the turn. The error and attention limits
  still apply. A chat message that joins a turn gets the final text of the
  turn as its reply.
- Code agents: a turn that an app stop, a crash or a budget (of the agent
  or of the installation) stopped now continues in the next turn
  (TASK-80.4). The new wake reason `resume` starts that turn, and the turn
  continues from the last safe step of the history. The reason lists each
  tool call that started and did not end, with its arguments. It also
  lists each write call that ended after the last safe step, with its
  status, because the history does not hold its result. The agent then
  checks the state before it repeats a write. The lists cover each stopped
  turn in a row. A budget stop resumes
  when the budget is free again. A turn that fails for another reason does
  not resume.
- Code agents: when the operator turns an agent off or deletes it, or turns
  the setting `code_agents` off, the running turn of the agent now stops.
  It puts its chat messages and request decisions back, and it does not
  resume (TASK-80). A write call of a turned-off agent is a shadow call.
- Code agents: commands of the conversation (`run_command`) now reach the
  app through a channel for each command (TASK-84). The sandbox keeps its
  network block and its seccomp filter. The new `hagent`
  program in the sandbox calls the tools of the agent: `hagent ha state`,
  `hagent ha call`, `hagent llm ask`, `hagent logs errors`, `hagent invoke`
  and more. `hagent --help` lists them. The client library in a Python
  program of a command (`python`, `pytest`) uses the same channel.
- Code agents: each call from a command goes through the tool executor:
  scope check, audit row, budget. A call that needs approval fails. A write
  is a dry run unless the command asks for `--live` (or sets
  `HAGENT_LIVE=1`). A shadow agent stays in shadow mode. The audit request
  of each call records the choice (`live`).
- Code agents: `hagent invoke` replaces the tool `code.test_invoke`, and
  the `hagent` program and the client library in commands replace
  `python.run`. The model no longer has these two tools.
- Code agents: two read-only skills come with the app for each code agent:
  `hagent-cli` (the program, its safety rules and workflows) and
  `model-calls` (how and when the code calls `llm.ask` and `llm.decide`).
  A private skill with the same name wins.
- Code agents: the client library has a new version. An agent keeps its
  current environment until the operator approves the new lock. Until
  then, `hagent` in a command says that the program is missing.
- Code agents: the channel of a command serves 8 processes at the same
  time. Other processes wait in a queue of up to 64. A process above the
  queue, or that waits more than 10 s, gets the error `channel_busy`, and
  the client tries the call again for up to 30 s. A command has no cap on
  its streams in all: `worker.tool_calls` counts its calls. A control
  message without a descriptor no longer stops the channel. The errors of
  the client name the cause: a `subprocess` child without `pass_fds`, or a
  stream that the app closed.
- Code agents: the stdout and the stderr of a command are in `hagent_data`
  frames for the model, because they can hold text of HA, of the logs and
  of model replies.
- Code agents: the operator can start a new conversation (TASK-88). The
  chat of a code agent has the button "Start a new conversation", and the
  API has `POST api/agents/{id}/conversation/new`. The next turn sends no
  earlier message. It keeps the instructions, `AGENTS.md`, the plan,
  `knowledge/` and `state/`. The old turns stay in git, in the chat and in
  `search_conversation_history`. When the provider refuses two turns in a
  row (a content refusal), the chat shows a hint with this action.
- Providers: a failed provider request now records the provider request ID
  (TASK-91). OpenAI and OpenRouter send it in the response header
  `x-request-id`. The support of the provider finds a request by it, for
  example a request that the provider refused as unsafe. The ID goes into
  the provider call record, the failed conversation turn of a code agent
  and its invocation. The chat of a code agent and the invocation trace
  show the ID next to the error, with a copy button. The API adds
  `request_id` to the invocation, the provider calls of a trace and the
  conversation turns. Pipeline agent invocations show the ID only on their
  provider calls.

## 0.5.11

- Providers: chat requests that reason ask OpenAI for a reasoning summary (TASK-81): a model with a reasoning effort, or a code agent turn with the Thinking capability. The chat of a code agent shows the summary as a Thinking step, not "Thinking (hidden by the provider)". When OpenAI refuses summaries (an organization that is not verified), the request runs again without the summary, and later requests to that model do not ask for it until the app restarts. The cost record does not change.
- Code agents: an agent can declare its own input entities in `[inputs]`
  of `agent.toml` (TASK-83). The kinds are button, select, number, text
  and switch. The integration creates them on the agent device. A press or
  a change starts one invocation of the agent code with the kind `input`,
  the input ID, the value and the HA user who acted. Each invocation also
  gets the current input values (`inputs`). The inputs count toward
  `guardrails.max_outputs` with the outputs and pass the outputs
  allowlist. A removed declaration removes the entity. Inputs also work in
  shadow mode. A user who is not an admin can use an input. The link
  protocol is now at revision 4: update the integration with the app.
  A press or a change that the app or the router refuses (for example
  `agent_off` or `queue_full`) raises an HA error.
- Code agents: the app now owns `data.input` for each source, as it owns
  `peer` and `review` (TASK-83). An `hagent.invoke` call or a schedule
  that sends `data.input` loses that field without an error. Use another
  field name.
- Code agents: change requests (TASK-66.9.1). An agent asks for a change of
  its core settings with `requests/core.toml` (a merge patch), or of its
  operator instructions with `requests/OPERATOR.md`, and commits the file.
  The app checks each request, notifies the approvers (a notice with no
  buttons) and shows it in the new Requests tab of the agent: the changed
  fields, or a text diff for `OPERATOR.md`. You can edit the request text,
  then approve or reject it. An approval makes a new definition version.
  Each decision goes to `requests/decisions/` in the repository and starts
  a turn of the agent.
- Code agents: package requests (TASK-66.9.2). An agent adds Python
  packages with `requests/packages.toml`, with no approval. The app adds a
  package only when the version is at least 7 days old, it installs from
  wheels only, and `uv.lock` pins each wheel by its hash. A `[tool.uv]`
  table of the agent is dropped. The app builds and checks the new
  environment, and the agent keeps the old one until the check passes.
  You get a notice with the new packages, and you can revoke the request
  in the Requests tab: the app then restores the earlier packages.
- Code agents: the column Changed of the agents list now shows the time of the last commit by the agent, when it is later than the last definition change (TASK-85). Commits of the app and of the operator do not count. The agent page shows the time and the short SHA of that commit next to the version. The API adds `changed_at` and `code_commit` to the agent object.
- Providers: an agent run retries a failed chat request with the Pydantic AI capability `RetryOnModelErrors` (TASK-77). The options `router.retry_attempts`, `retry_base_delay` and `retry_max_delay` stay. In an agent run, each wait now has a random part (up to half of it). When the provider asks for a wait (`retry_after`), an agent run waits that long. It does not retry when that wait is longer than `retry_max_delay`. The models that Pydantic AI capabilities give to agents of their own (for example Advisor) keep the old waits. The cost records of the attempts stay the same.
- Safety: the tool executor refuses a call whose arguments hold `NaN`, `Infinity` or `-Infinity` (`invalid_arguments`, TASK-67). The rule applies to calls from a model turn, from code and from a rule, and the audit log records each refusal. Before, a model call ran with such a number, but its audit row recorded `null`. The rule store refuses such a spec (`invalid_spec`), and an invocation refuses such caller data. The API refuses a body with these tokens (`invalid_json`), and no API response holds them.
- Scheduler: a schedule run or a minimum wake-up of a turned-off agent no longer goes to the router (TASK-78). Each one records a run with the status `skipped_agent_off`. Before, each run showed as a refused invocation with the error `agent_off`. When the agent is on again, the next due run fires normally.
- Code agents in shadow mode read their own would-be writes (TASK-79).
  `ha.get_state`, `ha.find_entities` and the `latest` map of an event
  show the value that a would-be service call would set, with the key
  `shadow`. Before, a shadow agent read the value of the live agent on
  each run, so a control loop that steps from the current value made the
  same step again and again. A change to live ends the overlay at once.
  Other agents never see it. The app resolves a relative service (`toggle`,
  `increment`, `decrement`, `select_next`, `select_previous`) when it
  records the call. The overlay value stays after a later real HA change,
  for up to 24 hours; the key `live` of the marker shows the real value.

- Integration 0.5.0: link revision 4 (input entities of code agents). Copy it to `custom_components` and restart Home Assistant to get the input entities. The app and the integration work in either order.

## 0.5.10

- Code agents: the sandbox now has ripgrep (`rg`). The `smart_search` tool needs it and failed without it.

## 0.5.9

- Code agents: the default of `turns.turns_per_day` is now 288 (was 24), and the maximum is 1440. The hourly schedule plus chat and failed turns used up 24 turns, and the agent then skipped its schedule. The budget limits the cost; this limit only stops a runaway wake loop.

## 0.5.8

- Providers: each chat request is a streamed request (TASK-76). A
  reasoning model that thinks for more than 60 s before its first output
  no longer fails the turn. The read timeout now limits the wait for each
  chunk (`providers.chat_read_timeout_seconds`, default 120 s). A new
  limit ends a request that takes too long in total
  (`providers.chat_request_timeout_seconds`, default 900 s), with its
  retries included. The connect timeout stays 10 s. The runtime retries a
  stream that fails before its first event. A native compaction request
  now has the request limit as its read timeout (it was 60 s).
- Providers: the cost record of a successful chat request stays the same.
  A stream that fails after the first chunk with no usage (a read timeout,
  a cancel, the request limit) now costs the reservation, because the
  provider can bill the tokens that it made. A stream that fails earlier,
  or with a provider error before any output, costs nothing, as before.

## 0.5.7

- Management UI: a new look of its own (TASK-73). The UI no longer copies
  the HA frontend, but it still follows the light or dark mode of HA. It
  has a small design system: colour tokens for light and dark, a type
  scale, spacing, radius, elevation and motion tokens, and shared
  components (navigation, tabs, cards, tables with a header that stays in
  view, status pills, buttons, inputs, code and diff blocks,
  collapsibles, empty, loading and error states).
- Management UI: the navigation has icons, and at phone width it is one
  top bar where each section shows. The agent header shows the agent kind
  and the shadow mode. The agent tabs are one row.
- Management UI: the chat of a code agent shows each turn as one-line
  steps, then the reply in full size. A schedule, an error or a reminder
  is an event line, not a bubble of the operator.
- Management UI: the invocation list shows the path as a coloured word
  (code and conversation have their own chart colours), the filters on one
  line, and no token counts for a run without a model call. The provider
  call table of a trace keeps each row on one line. A commit diff tints
  each added and removed line and no longer makes the page wider at phone
  width. The approval list shows the summary of each request. Settings and
  the agent definition have a section index at a wide window.

- Code agents: the chat screen shows the conversation turns only, as a
  coding agent transcript. Each turn starts with what woke it: a message
  of the operator, a failed code invocation (with a link to it), an
  attention request, a schedule, a request decision or an agent.toml
  update. Then it shows each step of the model run, closed by default:
  the prompt, thinking, tool calls with their arguments and results,
  background tasks, compaction markers and the reply as Markdown. A
  running turn shows its steps as the step store saves them. Pipeline
  agents keep their chat.
- New read-only routes: `GET api/agents/{id}/conversation`,
  `GET api/agents/{id}/conversation/turns/{turn_id}` and
  `GET api/agents/{id}/conversation/turns/{turn_id}/parts/{index}`.
- Code agents: each conversation turn is an invocation in the Invocations
  screen, with the ID `code-<agent ID>-<turn ID>`, the source `wake:` and
  its wake reasons (for example `wake:chat+schedule`), and the path
  `conversation`. It shows the status, the cost, the tokens, the provider
  calls and the tool calls of the turn. Before, the turns of the reasons
  schedule, error and attention showed only in the Cost view.
- Code agents: a chat message to a code agent has the path
  `conversation`, not `code`. Its trace links to the turns that answered
  it and shows the sum of their cost and tokens. Before, the trace showed
  $0 and "code".
- Migration 1480 writes an invocation row for each earlier turn, with the
  cost from the provider calls, and gives the earlier chat messages of
  code agents the path `conversation`. The earlier turns have no tool
  calls in the trace. A dry run of a chat message keeps the path `code`.
- The trace of a conversation turn shows a preview of each tool call: at
  most 2,000 characters of the arguments and of the result. The full call
  stays in the tree of the agent. The trace gives the run in
  `.hagent/history/` and the brain commit of the turn (`history`).
- The Cost view shows the cost of the conversation turns under the path
  `conversation`, not `none`. The totals and the daily budget do not
  change.

## 0.5.6

- Code agents: fix a turn that failed at the provider compaction with
  "`InstructionDeltaPart` and `InstructionBaselinePart` must be projected
  before calling this model". The compaction of the OpenAI Responses API
  got the history with its instruction records, not the projected
  instructions. The metered model now projects the history before the
  compaction. The stored history does not change.

## 0.5.5

- Code agents: the app repacks the git directory of each agent repository
  once a day at 03:00 local time, and after 100 new commits. The repack
  holds the repository lock, has a time limit of 120 seconds and removes
  no object. Before, the git directory kept each object loose and grew by
  about one compressed snapshot for each turn.
- Code agents: the new route `GET api/agents/{id}/code/storage` shows the
  git size and the last repack. The Code tab shows them in its footer,
  with the error text of a failed repack.
- The new setting `repo_git_warning_mb` (default 512) sets the git size
  warning of an agent repository. Above it, the Code tab shows a warning,
  and the app logs a warning.

## 0.5.4

- Code agents: pydantic-ai-slim 2.77 and pydantic-ai-harness 0.77.
- Code agents: the conversation turns get the Pydantic AI and harness
  capabilities of `docs/design-code-first.md` section 19.1: thinking, the
  working directory, changed files, the current time, a goal, tool errors,
  refused deferred calls, planning, smart search, tool search, a thread
  pool, provider compaction, a memory notebook, an advisor, background
  tools, file understanding, web search and web fetch, sub-agents, a
  dynamic workflow, code mode, a trajectory judge and a refine round. Each
  one is on by default. The new definition table `capabilities` (in
  `core.toml`) turns each one off.
- Code agents: each tool call of code mode, of a sub-agent, of a workflow,
  of a background tool and of a searched tool goes through the tool
  executor, so the scope check, shadow mode and the audit log apply. Each
  model call of a capability counts against the daily budget with its own
  purpose (`code_<capability>`).
- Code agents: the code mode is the harness `CodeMode` (Monty), not
  `IPythonCodeMode`, which is not a sandbox. `python.run` stays.
- Code agents: the memory notebook is `knowledge/memory/`, behind the tool
  executor.
- Code agents: the context of a long turn stays at its compaction target.
  Before, the arguments of old file writes stayed in the history, and a
  turn could reach the token limit of the turn.
- Provider compaction goes through the meter.
- Code agents: the new definition field `turns.max_tool_calls` (default
  400) limits the tool calls of a conversation turn. The tool calls of the
  capabilities count too. `budget.max_tool_calls` (default 20) now applies
  only to pipeline turns.
- Code agents: with no reasoning effort set, the `thinking` capability
  sends `medium`, and the meter records `medium`.
- Code agents: a turn no longer offers `read_tool_result` and
  `grep_tool_result`. They read only spilled results, and a turn spills
  none.

## 0.5.3

- Code agents: the repository holds the full brain of the agent. The
  conversation history moves from the app database into `.hagent/history/`
  of the tree (the harness `FileStepStore`), and the chat transcript into
  `.hagent/chat.jsonl`. A restart continues from the tree. At the end of
  each turn the app commits the folder with the author `app`. The commit
  holds no other file, so the uncommitted files of the agent stay
  uncommitted. The tree keeps the newest 50 turns; git keeps the older
  ones.
- Code agents: only the app writes `.hagent/`. The file tools, the remove
  tool and `git.restore` refuse it (`protected_file`), the commit of the
  agent keeps its content, and the worker sees it read-only. A test run
  and a one-off run get no copy of it. The tree quota does not count it.
- Code agents: at start, the app copies the history of each code agent
  from the app database into the tree once, records the event
  `history_migrated` and commits the folder. A failure does not stop the
  start. The turns of that agent fail until a copy works.
- Code agents: `knowledge/` is the memory of the agent. The preamble says
  so, and names `.hagent/`.
- The app no longer has a built-in admin agent (TASK-69). A new
  installation creates no agent.
  - On start, the app deletes the admin agent of an earlier version once,
    with the normal agent delete. Its private store, its managed outputs
    and the history entries of it and its sub-agents go. The invocation
    records stay for the audit trail. The integration removes its HA device
    and entities. The app logs the removal. If another agent attaches the
    private store, the store stays as a normal store. If the removal
    fails, the app logs the error, starts, and tries again on the next
    start.
  - The reference store `hagent-reference` stays as a built-in, read-only
    store. Agents that attach it keep it.
  - Removed: `POST api/agents/builtin/admin`, the `builtin` and
    `builtin_key` fields of an agent, the `builtin` field of the reset
    defaults and preview, and the reset to a built-in definition. The UI
    has no "Create the admin agent" or "Ask the admin agent" actions.
  - Removed: the `about` search parameter of the chat route. Only "Ask
    the admin agent" used it.
  - The `manage` tool group and the HA level `admin` stay: any definition
    can use them.

## 0.5.2

- A new code agent gets no private store. `knowledge/` in its tree
  replaces the store. Pipeline agents keep their private store. The copy
  of a code agent does not attach the private store of the source.
- At start, with `code_agents` on, the app removes the private store of
  each code agent from an earlier version. An empty store goes. A store
  with data stays as a shared store, attached with read access. The app
  logs each store.
- A data tool refuses `output_file` for a code agent
  (`output_file_retired`), so no data goes into the analysis workspace.
  The message names the tree tools.
- `DELETE api/agents/{id}/workspace` removes the workspace folder of a
  code agent.
- Code agents: the Code tab shows the repository of a code agent,
  read-only. It lists the files of the working tree, shows a file, the
  commits of `main` with their diffs, and the uncommitted changes. For a
  code agent it replaces the Workspace tab. The new routes are below
  `api/agents/{id}/code/`. They refuse absolute paths, `..` parts, `.git`
  paths, symlinks out of the tree and hard links, and never read through
  a symlink.
- Code agents: the agent screen of a code agent leaves out the retired
  pipeline features (design-code-first section 18): the Pipeline, Rules
  and Versions tabs, the review and compaction actions of the chat, and
  the definition fields that the code runtime does not read (rollback,
  pipeline change limit, sub-agent depth, the memory, manage, skill,
  workspace and sandbox tool groups, tool results, history, retrieval,
  skills, the main-turn injection, the token budget of a pipeline turn,
  the minimum wake-up and the summary instructions). A save keeps their
  values. Pipeline agents keep the full screen. The editor keeps
  `sandbox.runs_per_turn` for a code agent: each test run and one-off run
  counts toward it.
- Code agents: the scheduler makes no minimum wake-up job for a code
  agent. Before, each interval stored a refused invocation.
- Code agents: the repository view reads at most 512 KiB of a diff and
  4 MiB of a log page from git, then stops git. Above 200 uncommitted
  files, the view lists the names only and makes no diff.
- Code agents: the repository view refuses a FIFO, socket or device file
  before it opens the file.
- Code agents: the chat of the management UI talks to the conversation of
  a code agent. Each message is a `chat` wake reason; the final text of
  the turn is the reply in the chat. A message that waits for a turn shows
  as pending with the reason. A spent daily budget holds the message, and
  a restart keeps it. A message runs at most once, also after a stop or a
  crash. A message of an agent that goes off ends with an error.
- Code agents: the test panel runs the code once on a one-off worker as a
  dry run. It shows the result, the planned and denied calls, and the
  output and traceback of the code. At most 2 tests of one agent run at
  the same time.

## 0.5.1

- Code agent workers start on kernels without CONFIG_PROC_CHILDREN, such
  as HA OS.

## 0.5.0

- Code agents (preview, behind the installation setting `code_agents`,
  off by default; only a person can turn it on). A code agent is a git
  repository with a Python entry function that runs in a warm, sandboxed
  worker for each invocation. Its LLM conversation runs only for wake
  reasons (failures, attention, change-request decisions, commit
  reminders, its own schedule) and writes, tests and commits the code.
  - Repository: hardened git, protected `core.toml`, `OPERATOR.md` and
    `env/`, rendered from the definition and restored when changed.
  - Environment: one uv environment per agent, wheels only, built from the
    operator-approved lock; CPython 3.14 in the sandbox.
  - Worker: limits for wall time, CPU, memory, threads, disk and quota from
    the start of the worker; no child processes; SysV IPC denied.
  - Client library `hagent`: the same tools as the LLM, through the tool
    executor with scope checks, budgets and audit.
  - `agent.toml` declares subscriptions, schedules, outputs and the entry.
  - Shadow mode: every write is recorded, not carried out.
  - Wake intake with rate limits, fix attempts and blocked fingerprints
    (an HA repair issue with integration 0.4.0).
  - Migrations 1390 to 1460.
- Safe JSON schema checks for every schema in the app: no remote
  references, a non-backtracking pattern engine (no look-around,
  back-references or `\Z`), size, depth and step limits. A schema that
  uses these features is now refused when the definition is saved.
- Integration 0.4.0: shows the repair issue for blocked fingerprints of a
  code agent. Optional: the app works with integration 0.3.0. Copy it to
  `custom_components` and restart Home Assistant to get it.

## 0.4.9

- Agent-defined output entities. An agent creates, changes and deletes its
  own read-only `sensor` and `binary_sensor` entities with its `self`
  tools (kind `output`), and sets their values with `output.set` or rule
  writes. The hagent integration shows them under the agent's device. Only
  the owning agent can write them; other agents read them as normal HA
  entities. An unchanged value counts as a confirmation. Limits:
  `guardrails.max_outputs` (default 100), option and link sizes, and 120
  value changes per agent per minute; a rate-limited rule write fails the
  invocation without a paid fallback turn. Migration 1380 adds the store.
  The link keeps protocol 1 and adds revision 2, so the app and the
  integration can be upgraded in either order.
- Integration 0.3.0: creates the output entities. Copy it to
  `custom_components` and restart Home Assistant to get them.

## 0.4.8

- Carried reasoning. Each later turn of an epoch gets the encrypted
  reasoning of the earlier turns of the same agent, for the same provider
  and model (OpenAI only for now), through the Pydantic AI message
  history. The prompt stays append-only, so the provider cache still
  covers it. Settings: `history.reasoning_turn_max_chars` (default
  20,000) and `history.reasoning_epoch_max_chars` (default 100,000); 0
  turns the feature off. If the provider refuses a replay, the turn runs
  once more without replays and the epoch then sends text entries only.
  Each turn records its replays, and traces show the OpenAI
  `input_transformations`. Migration 1370 adds the storage.

## 0.4.7

- Reviews are a convention. The fallback is the only special handler, and
  the minimum wake-up is the only special trigger. The instruction-change
  review and the manual review now have the source `system`, and a
  schedule with `review: true` fires as source `schedule` with
  `data.review`. All of them pass the handler chain, so a review handler
  (also with `fork: true`) can answer them. Only the wake-up still goes
  straight to the fallback. The app drops a `data.review` key that it did
  not write. The automatic rollback counts every review in the failure and
  fallback rates, and leaves only app reviews out of the cost mean.

## 0.4.6

- Coalescing. In `queued` mode, waiting `event` and `schedule`
  invocations of one agent with the same subscription or schedule merge
  into one invocation, so a burst of events costs one call and no longer
  fills the queue. The merged input lists the changes in order and the
  latest state of each entity. Merged invocations end as `coalesced`, at no
  cost, with a link to the invocation that answered them. Settings:
  `concurrency.coalesce` (default on), `concurrency.coalesce_sources` and
  `concurrency.coalesce_max_changes` (default 100). Migration 1360 rebuilds
  the invocations table to add the status.
- Forks. The new `self.fork` tool, and `fork: true` on a model-call
  handler, run work in a forked turn outside the agent's queue. A fork
  starts from a snapshot of the main conversation, uses the agent's own
  core and budget, and keeps its own history: the main history gets only a
  short marker, and memory search and the chat still find the fork. At
  most 2 forks per agent run at once (`router.max_forks_per_agent`).

## 0.4.5

- Peer messages. An agent can send a short text message to another top-
  level agent with the new `peer` tools (`peer.list`, `peer.send`). Both
  agents must allow the link: `peers.send_to` on the sender and
  `peers.accept_from` on the receiver. The message starts an invocation of
  the receiver with the source `peer`; the sender does not wait. The
  receiver sees the text as data from that agent, not as an instruction,
  and pays from its own budget. A depth limit (`peers.max_depth`, default
  3) stops reply chains, and a limit per sender and receiver
  (`peers.max_per_hour`, default 12) bounds the rate. The link is checked
  again when a queued message starts. The chat timeline shows sent and
  received messages.

- Management UI redesign, checked in a real browser at phone and desktop
  width in light and dark mode. Each agent page shows its location and
  groups its tabs (Talk, Activity, Automation, Setup). The chat fills the
  window, shows tool calls before the reply and keeps its place while
  older pages load. The agent list shows today's cost. The cost,
  invocation, trace and pipeline views have aligned and formatted numbers,
  summary tiles and readable labels. No page scrolls sideways at phone
  width.

## 0.4.4

- Sub-agents. A parent agent whose core sets `guardrails.sub_agent_depth`
  can create, change, delete and message sub-agents with new `self` tools,
  and use a `sub_agent` handler in its pipeline. A sub-agent's core always
  stays inside every ancestor's core (scopes, services, tools, models and
  prices, budgets, quotas, rollback, concurrency, wake-up, scheduling),
  checked on every write and again at run time; its spend counts toward
  each ancestor's budget. Cancelling a parent cancels its sub-agents. Sub-
  agents have no HA entities. A core that allows sub-agents needs a daily
  budget. At most 20 sub-agents per parent and 50 per tree.

## 0.4.3

- `ha.get_state` reads up to 50 entities in one call. Any entity outside
  the agent's scope refuses the whole call. New options `attributes`
  (true, false, or a list of keys) and `times` keep bulk reads small. A
  model-call handler gets a long state list cut at whole items, as valid
  JSON.

## 0.4.2

- Pipeline tab for each agent: a short view of the core, the handlers in
  order with their statistics, the version history with the changes of each
  version and a rollback action, and the automatic rollbacks. The trace of
  an invocation shows its handler chain. New route
  `GET api/agents/{id}/pipeline/stats`.
- `guardrails.max_model_calls` is optional and has no default limit; the
  daily budget, the model allowlist and the price limits still apply.
  Migration 1350 clears the old default of 10.

## 0.4.1

- Knowledge stores: a file that arrives in parts can be loaded whole and
  edited. The editor reads every part again, checks that they belong to
  one version and add up to the file, and saves the whole text with the
  usual version check. A change of line endings alone does not count as an
  edit. Partial views stay read-only, with a clearer note.

## 0.4.0

Self-configuring agents (see `docs/decisions/`).

- The definition is now the user-owned core: the fallback model,
  instructions and skills, guardrails (an allowlist of models with price
  limits, and limits on handler chain depth, model calls per invocation,
  pipeline changes per day and sub-agent depth), and a minimum wake-up
  interval. No agent tool can change its own core.
- Each agent owns a versioned pipeline of handlers with history, diff and
  rollback. Rules are handlers. New handler types: a model call with its
  own model, instructions, skills and tools, and a decision-model call.
  New tools: `self.change_pipeline`, `self.ask_model`, `self.decide` and the
  pipeline history tools.
- The minimum wake-up replaces reviews. The upgrade turns each old review
  loop into a review schedule at the old cadence. Where the old review
  model differed from the chat model, a scheduled model-call handler on the
  old review model takes the review over at the first start.
- Guardrails run outside the agent. The app rolls the pipeline back
  automatically after a clear rise in pipeline failures, fallback share or
  cost, and tells the agent why.
- A schedule run that comes too soon now waits instead of being skipped.
- `fallback` in the definition is now `on_failure`.

## 0.3.10

- Tool results collapse early within a turn: each result goes in full on
  the next model request only, then a fixed short form (tool, arguments,
  status, summary and the workspace path of the full result) replaces it.
  Long turns stay small. For Anthropic through OpenRouter, the cache
  breakpoint moves to the newest collapsed result, so the newest full
  result is never written to the cache. The collapse is skipped for cache
  forms that are not yet verified (OpenAI models with explicit cache
  lifetimes, and routes without trailing breakpoints); the definition
  setting `tool_results.collapse_unverified_providers` forces it for a live
  check. New settings `tool_results.collapse` and `tool_results.keep_full`.

## 0.3.9

- Agent workspaces evict the least recently used files when a write would
  pass the quota or the entry limit, instead of refusing the write. Files
  under `keep/`, pinned files, the file being written and the current
  turn's tool results are never evicted. A write that evicted files lists
  them. New tools `workspace.pin` and `workspace.unpin`, pin routes, and a
  Last used column and pin action in the workspace explorer. The
  definition setting `workspace.eviction` (`lru` or `off`) keeps the old
  behaviour when set to `off`.

## 0.3.8

- Skill library: skills in the Agent Skills format (`SKILL.md`) with
  versions and history. The operator can write skills, import them from an
  HTTPS URL or a Git repository (with a preview, size and time limits, and
  public addresses only), update them from their source, and promote an
  agent's skill to the shared library. Agents can list, load and write
  skills with the new `skill` tool group (off by default). A definition can
  name skills that load into the agent's main prompt. Imported and
  agent-written skills are marked as untrusted guidance.
- The app image now contains `git`.
- Proposed architecture decision: self-configuring agents, a skill library
  and sub-agents (`docs/decisions/`).

## 0.3.7

- An agent at the read level can call a small allowlist of data-only HA
  services, for example `weather.get_forecasts` and
  `calendar.get_events`, when HA declares the service response-only, the
  call asks for the response, and every target is in the read scope. The
  `services` list of the HA scope can add more response-only services.
  Rules can use these services as context. Approval by service or entity
  now also works at the read level.

## 0.3.6

- Knowledge stores use the shared file explorer: a folder tree, a sortable
  and paged folder table, breadcrumbs, the open folder and item in the URL,
  and a preview that reads large items by part, page or heading. Editing
  checks the version and opens only on the whole text of an item. New
  per-folder listing route.
- Invocations: collapsed details load only when opened.

## 0.3.5

- Chat screen: a conventional chat. The newest entry is at the bottom,
  older pages load on scroll up, and the list stays fast with thousands of
  entries. Turns from other sources and tool calls are collapsed until
  opened. Replies render as Markdown. One Markdown renderer now serves the
  chat and the workspace preview.
- Invocations screen: an activity log with a chart of invocations per hour
  or day by path, totals, filter chips, date ranges, infinite scroll and
  the trace in a side panel. New summary route and an index on the
  invocation time.

## 0.3.4

- Rule simulation: backtests report coverage and show why cases did not
  match. A new tool tests one rule template against the current state or a
  past invocation. A new rule state, shadow, runs a rule next to the agent
  turn and records agreement, without any effect. Rule coverage (the share
  of invocations answered by rules) shows in the rule statistics and in
  Inspect.
- Flexible review schedule: a definition can set reviews to a default
  interval with a minimum and a maximum. The agent can move its next review
  inside the bounds and give it a brief. A review runs at least once per
  maximum interval. The Schedules tab and the definition editor show the
  review schedule and the next review.
- Workspace screen: a file explorer with a folder tree, a sortable folder
  table, breadcrumbs and a preview of text, Markdown, JSON and CSV files,
  with download.

## 0.3.3

- Reasoning effort: the chat, summary and review models of an agent can
  each set a reasoning effort (minimal, low, medium or high). Unset keeps
  the provider default. The trace shows the requested effort of each
  provider call, and the Cost view shows reasoning tokens.
- Agents see when each HA entity last reported (`last_reported`), also when
  its value did not change. The app refreshes it from HA every 5 minutes
  (new option `states.report_refresh_seconds`, 0 turns it off). HA read
  tools, the input times in the prompt and rule templates show it.

## 0.3.2

- Python rules: a rule action can now be a Python script. The app runs it
  in the code sandbox, in a new empty folder for each run. The script reads
  one JSON document on stdin and prints one JSON document on stdout. The
  result template and the writes of the rule use that output. Any failure
  makes the rule decline, with the reason in the rule statistics and the
  trace. A python rule needs a working sandbox and the sandbox tool group.
  New settings `rule_backtest_cases` and `rule_backtest_seconds` limit the
  backtests of python rules.
- The management UI has a refresh button in the sidebar. It loads the data
  of the current page again. After a browser refresh, the UI opens the last
  page again.

## 0.3.1

- Fix: HA OS could not load the app AppArmor profile. HA OS ships AppArmor
  parser 3.1.7, which has no abi 4.0. The profile now uses abi 3.0 and has
  no "userns" rule. The code sandbox needs a kernel that does not restrict
  unprivileged user namespaces. HA OS does not restrict them.

## 0.3.0

- One chat for each agent. The chat screen shows the whole history of the
  agent: chat messages in full, and turns from other sources as collapsed
  entries. Chat messages run one at a time. The setting
  `router.chat_max_lanes` is removed.
- Analysis workspace: each agent has a private folder with a quota. The
  data tools (`ha.get_history`, `ha.get_statistics`, `memory.*`,
  `knowledge.read`, `knowledge.list`) can write their full result to a
  file in it. New `memory.export_invocations` tool and `workspace` tool
  group. The agent view has a Workspace tab.
- Large tool results: the runtime writes the full result to the workspace
  and gives the model a summary from the summary model. Each agent can turn
  this off. A tool call can ask for the full result or for a file only.
- Code sandbox: the new `sandbox` tool group runs bash and Python code
  (pandas, numpy, scipy) on the agent workspace, with no network and a
  separate user for each workspace. The app ships an AppArmor profile for
  it. The Settings page shows whether the sandbox works and sets its
  default limits.

## 0.2.0

- One append-only history for each agent, in epochs. A change of the base
  prompt starts a new epoch with a summary of the old one. A change of the
  instructions also starts a review.
- New tools: `memory.read_turn`, and a search index that covers tool calls,
  summaries and update entries.
- Optional review model. Overridable review prompt and summary instructions.
- Prompt cache lifetime for each agent, and cache-write prices for each
  lifetime.
- Chat with an agent in the management UI. Approvals for chat turns appear in
  the chat. Manual review and compaction.
- Built-in admin agent with the new `manage` tool group and a read-only
  reference store.
- Management UI: a new look that follows the HA theme, inspect tabs on the
  agent view, token detail for each invocation, help text for every setting,
  and marks and reset actions for settings that differ from their defaults.
- Settings history with restore.

## 0.1.0

- First package of the hagent app for a local app install (amd64).
