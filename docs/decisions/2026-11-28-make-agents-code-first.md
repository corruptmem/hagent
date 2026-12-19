# Make agents code-first

## Context and Problem Statement

A pipeline agent answers an invocation with a handler or with an LLM
turn. The agent writes handlers as rules: Jinja templates, decision
calls, model calls and small Python scripts, inside JSON specs (ADR
2026-11-22). A heating controller agent on the live system showed these
problems in November 2026:

- An LLM turn took from seconds to minutes. Each invocation that no rule
  answered paid for a turn.
- Control logic with numbers was hard to express, test and review in
  rule specs. The agent guessed values where code would compute them.
- The interaction of rule versions, automatic rollbacks and reviews was
  hard for the agent to see. After a rollback, it repeated failed
  changes.

The user decided (2026-11-28) to evolve hagent so that each new agent
keeps its logic as ordinary Python code in its own git repository. The
LLM writes and fixes the code. It does not answer invocations.

### Terms

| Term | Meaning |
|---|---|
| Code-first agent | An agent whose logic is a Python entry function in its own git repository. |
| Agent repository | The git repository of one code-first agent, with a working tree on the HA host. |
| Worker | A long-lived Python process in the code sandbox that runs the entry function. |
| Conversation | The LLM side of a code-first agent. It edits, tests and commits the code. |
| Protected file | A file in the agent repository that only the operator changes, through the app. |
| Shadow mode | A mode in which the code runs on real invocations, and the app records each write but does not carry it out. |

## Decision

hagent gets a second kind of agent, `code`, next to the current kind,
`pipeline`. `docs/design-code-first.md` holds the design. Its main
points:

- **Repository.** Each code agent has a git repository. Only the app
  runs git, with a hardened configuration, on a git directory that the
  sandbox never sees. The app can push to a remote after each commit. It
  warns when the remote is public.
- **Contract.** Each invocation calls one entry function,
  `handle(invocation) -> Result`, with typed values. `agent.toml`
  declares subscriptions, schedules, outputs and the wake schedule.
- **Runtime.** A warm worker in the existing bwrap sandbox runs the
  function. It loads code from a read-only copy of the working tree. The
  copy changes only at reload points, so a half-done edit never runs.
  The function keeps its state in `state/` in the repository. The agent
  commits durable results and ignores high-churn files. One branch,
  `main`, holds the work. A tool call from Python that needs approval
  fails with `approval_required`.
- **Tools.** A client library sends each tool call over two pipes to the
  app. The app runs the scope check, the approval check, the budget and
  the audit, as for a tool call of a turn. The sandbox has no secrets.
- **Environment.** Each agent has its own uv environment with a curated
  set of libraries. The operator owns it. The agent asks for packages
  with a request file.
- **Operator settings.** Guardrails, models, budgets, limits, scopes,
  the outputs allowlist, concurrency and the mode are in a protected
  `core.toml`. The instructions of the operator are in a protected
  `OPERATOR.md`, next to the agent-owned `AGENTS.md`. The app database stays the source of truth. The app
  restores a protected file that differs, and only the app commits. The
  agent asks for a change with a request file, and the operator decides.
- **Conversation.** The LLM runs on the agent's own schedule (daily by
  default), on errors, on invalid results, on an attention request of
  the function, on commit reminders, on a decision of a change request
  and on chat. The app merges
  error wake-ups by fingerprint, limits their rate, and stops after three
  failed fix attempts for one fingerprint.
- **No deploy step.** The code at the end of each turn runs, committed or
  not. Tests are tools, not a gate.
- **Built-in features.** Pydantic AI and pydantic-ai-harness carry the
  conversation: `FileSystem`, `Shell`, `RepoContext`, `Skills`,
  `StepPersistence`, `ConversationSearch`, compaction and caching.
- **Shadow mode.** hagent records the outputs and the writes of a
  shadow agent only in its own logs and in the comparison report. It
  makes no shadow entities in HA.
- **Migration.** Both kinds run side by side behind the installation
  flag `code_agents`. A heating controller agent moves to a new code
  agent, which runs in shadow mode beside the old agent until the
  operator switches.

Tradeoffs:

- Bugs in code run live, because no test gate exists. The on-failure
  result, shadow mode and the fix-attempt limit reduce the harm. An
  automatic rollback to an older commit comes later.
- Each agent costs disk space for its environment and repository. A
  shared uv cache limits the environment cost.
- The repository holds details of the home. A remote push can expose
  them, so the app checks the remote and warns.
- The app keeps two agent kinds for a period. The pipeline code stays
  until no pipeline agent remains.

## Alternatives Considered

- **Keep pipeline agents and add a better Python action.** Python rules
  exist already (`docs/design.md` section 10.8). They stay pure functions
  inside a JSON spec, with no files, no tests and no history that the
  agent can work with. The other problems stay. Rejected.
- **A new project.** A clean start, but it loses the link, the sandbox,
  the scopes, the meter, the outputs and the UI. The user chose to evolve
  hagent in place.
- **Python in the app process.** Fast, but the code of the agent would
  get the HA token and the API keys. Rejected.
- **A new sandbox process for each invocation.** Simple, but a start
  with pandas takes about 1 s. A warm worker meets the 100 ms target.
- **A Unix socket for the channel.** The seccomp filter of the sandbox
  refuses `connect` on each socket. Pipes need no change of the filter.
- **Agent-owned settings in one file.** One `agent.toml` for all
  settings would let the agent widen its own budget or scope. ADR
  2026-11-22 keeps the core with the user. The protected `core.toml`
  keeps this rule and still puts the settings in the repository.
- **A deploy gate with tests.** Safer, but the user chose speed of
  fixes for now. It can come later without a change of the contract.

## More Information

- Design: `docs/design-code-first.md`.
- Backlog: the code-first epic and its subtasks.
- This decision partly replaces ADR 2026-11-22 "Make agents
  self-configuring, with a skill library and sub-agents" for code agents
  only: the pipeline, rules and fallback do not apply to them. The core
  stays with the user. Pipeline agents keep ADR 2026-11-22 unchanged.
- Revisit when the shadow comparison of the first migrated agent shows
  worse control or higher cost than the pipeline agent.

**Update 2026-12-05.** [Replace the minimum wake-up with triggers](2026-12-05-replace-the-minimum-wake-up-with-triggers.md)
replaces the subscriptions, schedules and wake schedule of `agent.toml`
with `[[triggers]]`. The wake schedule is a time trigger that delivers to
the conversation.

**Update 2026-12-09.** [Keep the app brain commits off the agent branch](2026-12-09-keep-app-brain-commits-off-the-agent-branch.md)
moves the brain commits of the app from `main` to a separate brain
repository. Each commit of the agent carries the brain folder. The
repository stays the full agent brain.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`).
