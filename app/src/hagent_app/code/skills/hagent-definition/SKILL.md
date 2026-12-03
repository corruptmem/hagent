---
name: hagent-definition
description: How to change your hagent agent definition - the declarations of agent.toml, its [core] table (models, budgets, scope, mode, capabilities, library skills), the judge that checks guarded files, package requests and questions to the operator. Load it before you edit agent.toml, AGENTS.md, env/ or .agents/skills/, or when the judge rejects a change.
---

# agent.toml, the judge and requests

You own your definition. You change it with the file tools. A judge
model checks each change of a guarded file. You need no approval for a
change that the judge accepts.

## agent.toml

The file holds your declarations and the `[core]` table:

- **Declarations:** `entry` (the entry function), `invocation`, `[wake]`
  (the schedule of your turns), `[[subscriptions]]` (HA state or event
  triggers), `[[schedules]]` (`every_seconds` or `cron`), `[outputs.*]`,
  `[devices.*]` (HA devices that group your outputs), `[inputs.*]` (HA entities that people use to tell you something),
  `[freshness]`, `[tools].llm_hidden` and `[index].exclude`.
- **`[core]`:** the settings that the operator owned before: models,
  budgets, limits, HA scope and services, `mode`, `capabilities` and
  `library_skills` (the library skills that your turns load).

The app reads the file at each reload point (a commit or `code__reload`).
A file that is not valid changes nothing: the last valid version stays in
force, and the next turn prompt shows the errors. Each applied change
shows as an update entry in the next turn prompt. An accepted `[core]`
becomes a new definition version.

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
- widens the reach of the agent (live mode, a tool group or a capability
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
  the operator once with `operator__ask`. Say what you want to change and
  why. Go on with other work.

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

## Questions to the operator

`operator__ask` (in code: `hagent.operator.ask`) files a question in the
Requests tab of the management UI. It does not wait: the tool returns a
request ID at once, and the answer arrives later as a `request_decision`
wake reason. The turn prompt lists each open request. Ask once, do not
repeat an open question in your final text, and go on with the work that
does not need the answer.

A tool call that needs approval works the same way: it returns
`approval_pending`, and the decision arrives later. In shadow mode it
fails with `approval_required`.
