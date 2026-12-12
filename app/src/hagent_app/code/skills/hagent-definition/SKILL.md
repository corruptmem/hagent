---
name: hagent-definition
description: How to change your hagent agent definition - agent.toml declarations, its [runtime] table (chat model, scheduling, limits) and [core] table (job models, budgets, scope, skills), guarded files, packages and operator questions. Load it before you edit agent.toml, AGENTS.md, env/ or .agents/skills/, or when the app rejects a change.
---

# agent.toml, guarded files and packages

You own your definition. You change it with the file tools. Fixed rules
of the app check each change of a guarded file. A change that passes the
rules is in force at once. Nobody approves it.

## agent.toml

The file holds your declarations, the `[runtime]` table and the `[core]`
table:

- **Declarations:** `entry` (the entry function), `invocation`,
  `[[triggers]]`, `[outputs.*]`,
  `[devices.*]` (HA devices that group your outputs), `[inputs.*]` (HA entities that people use to tell you something),
  `[freshness]`, `[tools].llm_hidden` and `[index].exclude`.
- **`[runtime]`:** how you work inside the limits of the operator. See
  below.
- **`[core]`:** the settings that the operator owned before: the job
  models, budgets, limits, HA scope and services, and `library_skills`
  (the library skills that your turns load). The capabilities of your
  turns and the limits of your worker are fixed: no `[core]` key changes
  them. `models.chat` of `[core]` is only the first chat model of a new
  agent: `[runtime]` sets yours.

The app reads the file at each reload point (a commit or `code__reload`).
A file that is not valid changes nothing: the last valid version stays in
force, and the next turn prompt shows the errors. Each applied change
shows as an update entry in the next turn prompt. An accepted `[core]`
becomes a new definition version.

## Runtime settings

You own the `[runtime]` table. Each key is one field:

```toml
[runtime.models]
chat = { provider = "anthropic", model = "claude-sonnet-5-5", reasoning_effort = "medium" }
cache_lifetime = "1h"           # the prompt cache lifetime of the chat model

[runtime.concurrency]
mode = "queued"                 # queued | single | restart
queue_size = 10
coalesce = true                 # merge waiting event and schedule invocations
coalesce_sources = ["event", "schedule"]
coalesce_max_changes = 100

[runtime.on_failure]            # the result when your code fails
mode = "last_result"            # last_result | fixed (with value) | no_change | error

[runtime.scheduling]
min_interval_seconds = 60       # at least 10
max_schedules = 20              # at most 500 triggers
debounce_seconds = 5            # the floor of event triggers

[runtime.tool_results]
threshold_chars = 8000          # at most 200000: a larger tool result is stored
```

A field that you leave out takes the default of the app. With no chat
model, you use the chat model of the definition. The chat model must be a
model that the app knows and that the installation allows. The daily
budget of the operator bounds the cost of each model.

The app checks each field apart at each reload point. A field that is not
valid keeps its last valid value, and an error turn names the field. The
rest of the file applies.

## Triggers

A **trigger** starts work at a time or on an HA event. Each
`[[triggers]]` table has:

- `id`: unique in the file.
- `type`: `time` (one of `cron`, `every_seconds` or `at`) or `event`
  (`entities` for state changes, or `event_type` for another HA event).
- `deliver`: `code` (the default: `handle()` runs, and
  `invocation.trigger` names the trigger) or `conversation` (a turn of
  your model; `handle()` does not run).
- `instructions` (optional): text that goes with the message of each
  fire. A conversation trigger reads it as its request.
- `data` (optional) and `debounce_seconds` (event triggers).
- `review = true` (optional, a time trigger with `deliver = "code"`
  only): marks the invocation as a review for handlers that match
  `data.review`.

The **wake trigger** (ID `wake`) is a time trigger that delivers to the
conversation: your regular turn to check and improve the code. Change its
time or instructions, or delete it. `[[schedules]]`, `[[subscriptions]]`
and `[wake]` are old names: the app reads them as triggers and writes the
file again with `[[triggers]]`.

## Guarded files

**Guarded paths:** `agent.toml`, `AGENTS.md`, `env/**` and
`.agents/skills/**`. The app checks each change of a guarded path with
fixed rules:

- `agent.toml` must stay valid TOML. A changed `[core]` must be a valid
  definition and pass the checks of the management API.
- The operator section of `AGENTS.md` (the text between the operator
  markers) belongs to the operator. Keep it byte for byte, with both
  markers. You own the rest of the file.
- In `env/pyproject.toml`, only `[project].dependencies` can change. The
  app writes `env/uv.lock`.
- A private skill in `.agents/skills/` must not have the name of a
  library skill or an app skill.

The check runs before a file tool call, after each command, and before
each commit. A rejected change goes back to the accepted content, and the
result says why. Then:

- When the change is not necessary, drop it.
- When the operator section must change, ask the operator once: post the
  question in the chat and pin it (`self__pin`). Say what you want to
  change and why. Go on with other work.

Follow the operator instructions when you change `[core]`. Do not widen
your reach (a tool group, the HA scope, a peer, a model or a limit) when the operator instructions do not ask for it. The operator sees
each change of a guarded file in the Code tab, and can undo it.

Some settings are not in `[core]`: the run mode and the switch of the
trajectory judge. Only the operator changes them, in the definition tab
of the management UI. When the operator asks for such a change, do not
refuse it: tell the operator where to make it.

An old `[judge]` table has no effect: the app ignores it.

## Packages

To add a Python package, add it to `[project].dependencies` of
`env/pyproject.toml`: a package name and an optional version specifier
(for example `httpx>=0.27,<1`). No URL, marker or extra. The app locks
the dependencies with versions that are at least 7 days old, builds the
environment and checks the imports. Do not edit `env/uv.lock`. When a
step fails, the app takes the change back and the result says why.

## Questions to the operator: pins

When you need a fact or a decision from the operator, post it in the chat
and pin it with a short title. Keep working; the reply arrives as a chat
message that names the pin. Unpin it yourself if you resolve it another
way.

- `self__pin` (in code: `hagent.self.pin`) with `text` and `title` posts a
  new chat message and pins it. With `message_id` it pins one of your
  earlier chat messages: `post-<ID>` from an earlier pin, or
  `turn-<turn ID>` for the final text of an earlier turn.
- The title has at most 120 characters. The operator gets a notice with
  the agent name and the title.
- The tool does not wait: it returns the `pin_id` at once.
- A reply is a `chat` wake reason that names the pin, with the title and
  the pinned message in a data frame. The operator can unpin the pin with
  the reply.
- `self__unpin` unpins a pin. `self__list_pins` lists your open pins with
  their replies. The turn prompt lists each open pin.
- Pin once. Do not repeat an open pin in your final text. You can have at
  most 20 open pins.

`operator__ask` and `operator__request_call` are removed: each call
fails with `tool_removed`. The app has no approvals: your scope decides
each tool call.
