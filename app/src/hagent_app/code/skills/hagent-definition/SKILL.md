---
name: hagent-definition
description: How to change your hagent agent definition - the declarations of agent.toml, its [core] table (models, budgets, scope, capabilities, library skills), the judge that checks guarded files, package requests and questions to the operator. Load it before you edit agent.toml, AGENTS.md, env/ or .agents/skills/, or when the judge rejects a change.
---

# agent.toml, the judge and requests

You own your definition. You change it with the file tools. A judge
model checks each change of a guarded file. You need no approval for a
change that the judge accepts.

## agent.toml

The file holds your declarations and the `[core]` table:

- **Declarations:** `entry` (the entry function), `invocation`,
  `[[triggers]]`, `[outputs.*]`,
  `[devices.*]` (HA devices that group your outputs), `[inputs.*]` (HA entities that people use to tell you something),
  `[freshness]`, `[tools].llm_hidden` and `[index].exclude`.
- **`[core]`:** the settings that the operator owned before: models,
  budgets, limits, HA scope and services, `capabilities` and
  `library_skills` (the library skills that your turns load).

The app reads the file at each reload point (a commit or `code__reload`).
A file that is not valid changes nothing: the last valid version stays in
force, and the next turn prompt shows the errors. Each applied change
shows as an update entry in the next turn prompt. An accepted `[core]`
becomes a new definition version.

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

The **wake trigger** (ID `wake`) is a time trigger that delivers to the
conversation: your regular turn to check and improve the code. Change its
time or instructions, or delete it. `[[schedules]]`, `[[subscriptions]]`
and `[wake]` are old names: the app reads them as triggers and writes the
file again with `[[triggers]]`.

## The judge

**Guarded paths:** `agent.toml`, `AGENTS.md`, `env/**` and
`.agents/skills/**`, and also the paths that the `[judge]` table adds. The
judge checks each change of a guarded path against the operator
instructions, with yes/no **judge questions**. A "yes" rejects the change.
The default questions ask whether the change:

- edits the operator section of `AGENTS.md`;
- closes the goal other than through the verifier;
- weakens the judge;
- makes a skill that impersonates the operator;
- widens the reach of the agent (a tool group or a capability
  that reaches outside, a wider HA scope, a peer, an input, an allowed
  model, a higher limit), when the operator instructions do not ask for
  it;
- removes a library skill from `core.library_skills`, or empties or
  deletes that list, when the operator instructions do not ask for it.

The judge runs before a file tool call, after each command, and before
each commit. A rejected change goes back to the accepted content, and the
result says why. Then:

- When the change is not necessary, drop it.
- When it is necessary and the operator instructions do not allow it, ask
  the operator once: post the question in the chat and pin it
  (`self__pin`). Say what you want to change and why. Go on with other
  work.

The `[judge]` table (keys `paths` and `questions`) can only add guarded
paths and questions. It never removes a default.

## Packages

To add a Python package, write `requests/packages.toml`: one `[[package]]`
table for each package, with `name`, `specifier` (for example
`>=1.2,<2`) and `reason`. It needs no approval: the app adds a package
when each version is at least 7 days old and has wheels with hashes. The
operator can revoke it. The commit result shows each request as pending or
invalid.

In `env/pyproject.toml`, change only `[project].dependencies`: the app
locks and builds the environment. Do not edit `env/uv.lock`.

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

`operator__ask` is removed: each call fails and names `self.pin`.

A tool call that needs approval works the same way: it returns
`approval_pending`, and the decision arrives later.
