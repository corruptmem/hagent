# Remove approvals, change requests and the guard judge

## Context and Problem Statement

hagent had three ways to put a person or a model between an agent and a
change:

- **Approvals** (`docs/design.md` section 8). The definition marked tools,
  services or entities for approval. The app held each such call. It sent
  an HA notification with accept and reject actions to the approvers. A
  chat turn showed a card. Code agents got **held calls**: a call that
  waited in the Requests tab and came back later as a decision
  ([Ask the operator without blocking the agent](2026-12-02-ask-the-operator-without-blocking-the-agent.md)).
- **Change requests** (TASK-66.9). A code agent wrote a file in
  `requests/` to ask for a change of its core, of its operator
  instructions or of its packages. The operator decided each one.
- **The guard judge**
  ([Guard the agent definition with a tool call judge, not with read-only files](2026-12-02-guard-the-agent-definition-with-a-tool-call-judge.md)).
  A model answered yes or no questions about each change of a guarded
  file. A "yes", an "unsure" or a model failure rejected the change.

The operator decided (2026-12-05): "Remove approvals and guard judging
entirely - it's too unreliable." These facts support the decision:

- An approval depended on the delivery of a phone notification. TASK-138
  had to add a repair issue for notifications that reached no approver.
- A model verdict is not deterministic. The same change can get a
  different verdict on a second run.
- Each flow needed its own screens, settings, routes, tables and tests.

The pin notifier must keep working. TASK-158 moved the questions of code
agents to pins.

### Terms

- **Pin**: a chat message of an agent that waits for the operator
  (TASK-158). A new pin sends an HA notification with no actions.
- **Stall pin**: the pin that the app posts when a goal of a code agent
  stops with no progress (`docs/design-code-first.md` section 11.2).
- **Path rule**: a fixed rule of the app for a change of a guarded file.

## Decision

The app has no approvals, no change requests and no guard judge.

- The scope of the definition decides each tool call. No call waits for
  a person. The definition field `approval` goes. An old definition with
  it still loads, and the app drops the field.
- The tools `operator.request_call`, `manage.list_approvals` and
  `manage.get_approval` stay in the registry. Each call fails with
  `tool_removed` and says what to use instead. `operator.ask` already
  failed this way (TASK-158).
- A code agent edits `[core]` of `agent.toml` and
  `[project].dependencies` of `env/pyproject.toml` directly. Fixed path
  rules of the app check each change of a guarded file
  (`docs/api.md`, "List the guarded changes"):
  - the operator section of `AGENTS.md` stays byte for byte;
  - `agent.toml` stays valid, and a changed `[core]` passes the
    definition checks;
  - `env/uv.lock` does not change, and in `env/pyproject.toml` only the
    dependencies change, under the requirement rules;
  - a private skill does not take the name of a library or app skill.
- The app still records each change of a guarded file with its flags,
  for example `reach`. The flags do not decide. The operator reads them
  in the Code tab.
- The stall question of a goal is a stall pin. A reply or an unpin of
  the operator resumes the goal.
- The settings `approvals` and `guard_judge_model` go. The pin notifier
  keeps its own setting `pin_notify`.
- A migration backs up the removed tables and settings. It writes a
  denied audit row for each pending held call, question and change
  request. It moves a pending stall question to a stall pin.
- The integration keeps its approval delivery code. The app sends an
  empty list, which clears the old repair issue.

These safeguards stay: the scope check of each tool call, the budgets,
the runaway limits, the path rules, the automatic rollback of pipeline
changes, the audit log and the pins.

Tradeoffs:

- An agent with the `manage` group changes other agents with no person in
  between. Two limits stay:
  - `manage.update_agent` refuses a change of `operator_instructions` or
    of `tools.manage` of another agent (`person_only_field`). Only a
    person changes these fields. So two agents with `manage` cannot
    widen each other, and an agent cannot rewrite the operator section
    of a code agent.
  - An agent cannot change its own core (`core_owned_by_user`).
- The remaining risk: each other `manage` change (for example a wider
  scope of another agent) takes effect with no person in the loop. The
  audit log records each change. The rollback still treats a `manage`
  change of another agent like a user change and does not watch it.
  `manage.create_agent` and `manage.copy_agent` can still make an agent
  with the `manage` group. The operator gives the `manage` group only to
  agents that the operator trusts.
- A change of `[core]` that widens the reach of the agent is in force at
  once. The operator instructions ask the agent not to do this. The
  `reach` flag shows it after the fact.

## Alternatives Considered

- **Keep the approvals and fix the delivery.** The phone delivery depends
  on the HA Companion app and on the person links of each user. The app
  cannot make it reliable.
- **Keep the judge with a stronger model.** A model verdict stays
  non-deterministic. The deterministic rules covered the cases that
  matter most: the operator section and the files that the app writes.
- **Keep the change requests for the core.** The agent already edits
  `[core]` directly since TASK-109. The requests added a second path with
  its own screens.

## More Information

- This record replaces
  [Guard the agent definition with a tool call judge, not with read-only files](2026-12-02-guard-the-agent-definition-with-a-tool-call-judge.md)
  for the judge, and the held calls of
  [Ask the operator without blocking the agent](2026-12-02-ask-the-operator-without-blocking-the-agent.md).
- Migration `20261205123517_remove_approvals` and its revert file
  (`components/hagentd/README.md`, "How to revert a migration").
- `docs/design.md` section 8, "No approvals".
- `docs/design-code-first.md` sections 7.3, 8.3 and 11.6.
