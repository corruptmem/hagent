# Run forked turns off the main thread

## Context and Problem Statement

Each agent has one invocation queue and one history (design sections 9.6
and 13.1). Long work, for example a review, runs as an ordinary turn on
that queue. It can block the queue for minutes, so events and schedules
wait behind it. Everything that it does also goes into the history, so the
context of every later turn grows.

The user asked for a fork: work that moves off the main thread, does not
block later invocations, and does not merge its history back into the main
conversation. The history of the fork must stay searchable.

### Terms

| Term | Meaning |
|---|---|
| Main thread | The invocation queue of an agent (its lanes) and its one history. |
| Fork | An invocation with the source `fork`. It runs outside the lanes of the agent. Its fork ID is its invocation ID. |
| Snapshot | The base prompt and the history entries of the current epoch, as they are when the fork starts. |
| Marker | One short history entry that a fork adds to the main history when it ends. |
| Fork handler | A model-call handler with `fork: true`. |

## Decision

Add forked turns. Two things start a fork:

- **The `self.fork` tool.** The agent gives a task text. The tool returns
  the fork ID at once and never waits. The fork is an agent turn with the
  fallback model. Its prompt starts with the same base prompt, tool
  definitions and history entries as a main turn, so the provider prompt
  cache covers the snapshot. The task follows as the invocation.
- **A fork handler.** A model-call handler in the pipeline gets a
  configuration parameter `fork` (default `false`). The agent chooses it
  for each handler, for example for its review handler on a stronger
  model. The handler answers the invocation at once with the fork ID. The
  model call runs in the fork, as it runs in the handler stage: the same
  model, instructions, skills, tools and limits, and no history. There is
  no definition-wide setting such as "reviews always fork" (user
  decision, 2026-11-24).

The rules of a fork:

- **Outside the queue.** A fork never waits for, blocks or cancels a main
  invocation. Mode `restart` never cancels a fork. The router limits the
  forks that run at the same time for each agent
  (`router.max_forks_per_agent`, default 2). A start over the limit gets
  `fork_limit`. A fork handler then declines, so the invocation passes to
  the next handler. A fork cannot start a fork (`fork_nested`). A handler
  never gets `self.fork`, also not with `tools: ["*"]`, and the tool
  refuses a call from the handler stage (`fork_not_allowed`): a handler
  forks only with `fork: true`, under its own tools and limits.
- **Task text.** An earlier turn of the agent writes the task of
  `self.fork`. That turn can copy text from its inputs into the task. The
  fork prompt therefore frames the task as data from that turn, not as an
  instruction from the user. The fork does not see the turn that started
  it, because the history holds a turn only when it ends; the task must
  carry the context that the fork needs.
- **History.** A fork reads the main history and writes nothing into it:
  no new epoch, no update entry, no turn entry. When a `self.fork` fork
  ends, the router adds one marker: the fork ID, the origin, the start of
  the task, the status, the cost, the fork turn ID and the start of the
  result. The marker is the only part of the fork that later main turns
  see. A handler fork adds no marker: a handler on a frequent event would
  fill the main history. The turns table, the search index
  (`memory.search`), `memory.read_turn` and the chat timeline keep each
  fork in full. A fork does not take the pending notices of an automatic
  pipeline rollback; the next main turn gets them.
- **Fork handler outcome.** When a handler fork ends, the rule statistics
  get one run of the handler version with its real outcome and the cost
  of the fork. The handler step in the chain of the invocation that
  started the fork gets the fork ID, its outcome and its cost. A fork that
  failed turns the step into `failed`, and the automatic rollback counts
  the fork cost, so a broken fork handler can roll back.
- **The core of the agent.** A fork runs as the agent: the same scope,
  outputs, approvals, guardrails and budget. Its spend counts toward the
  agent budget. A sub-agent fork passes the checks of its ancestors. A
  pipeline change from a fork goes through the versioned pipeline path,
  so a concurrent change from the main thread is safe. A fork keeps the
  peer depth of the invocation that started it, so a fork cannot start a
  new peer chain at depth 1.
- **Independence.** A fork has no parent invocation. A cancel of a main
  invocation that started it does not reach it, and its cost does not
  count toward that invocation. Two cases stop a running fork: the user
  turns off or deletes the agent or one of its ancestors, and a cancel of
  the sub-agent invocation that started it (the work of a sub-agent
  belongs to the call of its parent). After a restart, the router records
  a fork that did not end as failed (`app_restart`); it never resumes it
  in a lane.
- **Listeners.** A fork does not move the minimum wake-up (section 14),
  does not count as a running invocation of the status sensor, and sends
  no `hagent_result` event.

### Accepted costs

- The marker carries only the start of the result. The main thread does
  not get the full result of a fork. An agent that needs it reads the fork
  turn with `memory.read_turn`.
- A fork sees the history as it was at its start. Two forks and the main
  thread can act on the same state at the same time. The versioned
  pipeline path stops a lost update of the pipeline, but not two HA writes
  that disagree.
- The source `review` never reaches the handlers (section 14). A fork
  handler therefore covers a review loop that the agent builds from a
  schedule. The wake-up review, the review after a change of instructions
  and the manual review still run on the main thread; the fallback can
  call `self.fork` from them.
- The automatic rollback sees the outcome of a handler fork only after
  the fork ends, and only through the chain of the invocation that
  started it. The app writes that outcome into a finished invocation row.
- `guardrails.max_model_calls` counts the model calls of each fork on its
  own, not together with the invocation that started it. The fork of a
  sub-agent meets the price limits and allowlists of its ancestors, but
  not the call count of the parent invocation. The budget still bounds
  every fork.
- The concurrency bounds of a sub-agent do not count its forks; the fork
  limit of the router applies.
- `on_failure` of the core does not apply to a fork, because no caller
  waits for it. A fork that fails ends with the status `error`.
- The limit is one router option for all agents, counted for each agent.
  An agent cannot set its own limit.
- A fork of an agent with no history yet adds no marker, because the agent
  has no epoch. The timeline and the search index still keep the fork.
- A new tool in the `self` group changes the tool definitions of the base
  prompt. Each agent with that group starts one new epoch after the
  upgrade.

## Alternatives Considered

- **A sub-agent for each review.** The review runs in a sub-agent with its
  own queue and history. This keeps the main history small. A sub-agent
  has its own core, so the user must keep a second core in step with the
  first. It does not start from the main history, so it loses the cache
  and the context of the main thread. Rejected.
- **A second queue lane without history isolation.** A background lane
  for long work, with the turns in the main history. This removes the
  block. The history still grows with each review, so the context of
  every later turn still grows. Rejected.
- **Summarise and merge back.** The fork ends with a summary that goes
  into the main history. The main thread then knows the outcome. The user
  does not want the fork history merged back, and a summary costs one
  more model call for each fork. Rejected; the marker holds a short
  result instead.
- **A definition-wide setting "reviews always fork".** One switch in the
  core sends every review to a fork. It serves one use case, it hides the
  choice from the agent, and it would change the behaviour of existing
  agents. Rejected by the user in favour of the tool and the handler
  parameter.

## More Information

- Design: `docs/design.md` sections 9.1, 9.6, 9.8, 10.10, 13.1 and 14.
- API: `docs/api.md`, "Fork tool", the model action field `fork` and the
  chat timeline field `fork`. Router option: `components/hagentd/README.md`,
  "Forks".
- Code: `app/src/hagent_app/router/forks.py`,
  `components/hagentd/src/hagent_app/router/component.py`
  (`RouterComponent.fork`), `app/src/hagent_app/tools/fork_tools.py` and
  `app/src/hagent_app/rules/stage.py` (`_fork_model`).
- Revisit when agents need a fork result in the main thread, a fork
  limit for each agent, or forks of forks.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`): forked turns are gone with the pipeline harness.
