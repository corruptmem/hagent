# Make agents self-configuring, with a skill library and sub-agents

## Context and Problem Statement

An agent definition (the user-owned configuration of one agent) now holds
many fixed parts:

- the instructions;
- a review prompt and a review schedule (fixed or flexible);
- separate models for chat, review, decisions, summaries and tool-result
  summaries, each with its own reasoning effort;
- cache, compaction, tool-result and sandbox settings.

The app adds a new fixed part for most new needs. For example, the review
schedule became "flexible" because one agent needed to move its own
reviews. Each part needs code, settings, help text and tests. The rule in
`AGENTS.md` says that agents build use-case logic from generic primitives,
and these parts move away from that rule.

A live heating agent shows the same problem from the other side. It must
answer most invocations with rules, but rules are a separate, limited
mechanism next to a fixed review loop. The agent cannot choose a cheaper
model for one kind of event, cannot write its own processing steps, and
cannot share what it learns as reusable instructions.

The user also wants:

- a skill library: skills that an operator imports (also from the
  internet) and skills that agents write, which agents reference by name;
- sub-agents: agents that an agent defines and controls, with the same
  structure, under the same guardrails.

### Terms

| Term | Meaning |
|---|---|
| Core | The part of an agent that the user defines and the agent cannot change. |
| Fallback | The model, instructions and skills of the core. An invocation that no handler answers goes to the fallback. This replaces the result-only fallback of the current design (section 9.7). |
| Guardrails | The limits in the core: budgets, HA and knowledge scopes, approval rules, the models the agent may use, and the limits on recursion. |
| Handler | One step that the agent defines. A handler can answer an invocation, decline it, or fail. |
| Pipeline | The ordered list of handlers, with the schedules and subscriptions, that the agent owns. |
| Skill | A named, versioned document of instructions, with optional files, that an agent can load into a model call. |
| Sub-agent | An agent that another agent (its parent) defines, with its own core and pipeline, under the guardrails of the parent. |

## Decision

Split each agent into a small user-owned core and a large agent-owned
pipeline. Add a skill library and sub-agents on the same model.

### Core (user-owned)

The user defines only these:

- the fallback model, fallback instructions and fallback skills;
- the guardrails: daily budget, HA scope, knowledge scope, approval rules,
  an allowlist of models with a price limit for each, and recursion limits
  (handler chain depth, model calls per invocation, pipeline changes per
  day);
- the minimum wake-up interval. If the fallback has had no invocation
  for this interval, the app invokes it. This replaces the review
  schedule. The interval is set per agent; the app supplies no global
  value.

The agent cannot change the core. The fallback cannot widen a guardrail
through any tool.

### Pipeline (agent-owned)

The agent owns everything else, as one versioned configuration with
history and rollback:

- handlers, in order. A handler type is one of: a rule (the current
  template or Python action), a decision-model call, a model call with its
  own model, instructions, skills and tools, or a call to a sub-agent;
- schedules and subscriptions;
- the model and settings for each handler, and the settings for tool-result
  summaries and compaction.

An invocation goes through the handlers in order. The first handler that
answers ends it. A handler that declines or fails passes the invocation to
the next one. The fallback gets every invocation that no handler answers,
with the reason from each handler that declined or failed.

The existing rule-quality mechanisms apply to every handler: draft,
backtest against past invocations, shadow runs with agreement records,
then active. Model calls that a handler makes use the agent's budget and
appear in its trace.

New tools let the fallback build and use the pipeline: change the
pipeline, ask another allowed model a question, call a decision model, and
load a skill.

### Protection outside the agent's control

- Every handler runs with the agent's scopes. No handler gets a wider
  scope, a model outside the allowlist, or a budget of its own.
- The app rolls back to the last good pipeline version when a change is
  followed by a rise in failures, cost or fallback invocations past a
  limit. It tells the fallback the reason in its next invocation.
- The management UI shows the current pipeline, each change with its
  reason, and which handler answered each invocation.

### Skill library

- A skill has a name, a description, a version and Markdown instructions,
  with optional files. Its format follows the published Agent Skills
  format (a `SKILL.md` file with a name and description), so that an
  operator can import existing skills.
- An operator can browse and import skills from a public source, for
  example a URL or a Git repository. An imported skill is read-only for
  agents and keeps its source and version.
- An agent can write skills. A skill that an agent writes belongs to that
  agent and its sub-agents only. The operator can promote it to the shared
  library.
- A core, a handler or a model call references a skill by name and
  version. The fallback can load any skill that it can see with a tool.
- The app treats skill text as data from an untrusted source when it
  comes from the internet or from an agent, in the same way as knowledge
  store text. A skill never grants a scope or a tool.

### Sub-agents

- A parent agent can create, change and delete sub-agents. It sets the
  fallback instructions, model and skills of each sub-agent. Each
  sub-agent owns its own pipeline.
- Sub-agents share the guardrails of the parent. Their spend counts toward
  the parent's budget. Their scopes and model allowlist are at most those
  of the parent. A sub-agent cannot create sub-agents unless the parent
  core allows a nesting depth for this.
- The parent sends messages to a sub-agent and reads its results and
  trace with tools. A sub-agent can also be a handler in the parent's
  pipeline.
- A failure in a sub-agent goes up to the parent's next handler and, at
  the end, to the parent's fallback.

### Scope and non-goals

- In scope: the core, pipeline, handlers, guardrails, rollback, skill
  library, sub-agents, and the migration of existing agents.
- Not in scope: access to agents from outside HA (MCP or A2A), and agents
  that call agents they did not create. These stay out of scope as in
  section 21 of the design.
- Migration: the app converts each existing definition. The instructions
  become the fallback instructions. The review prompt becomes a skill that
  the fallback loads on a wake-up invocation. The chat model becomes the
  fallback model. Rules become rule handlers in their current order and
  states. The other models become handler settings or allowlist entries.

### Accepted costs

- One large change to definitions, storage, the runtime, the API, the UI
  and the docs. The change replaces several current features rather than
  adding to them.
- The agent's behaviour depends on a pipeline that it changes itself. This
  is harder to predict than a fixed loop. The rollback, the shadow and
  backtest gates, the recursion limits and the UI view are the
  counter-measures.
- A weak fallback model can build a poor pipeline. The design does not
  solve this. It limits the damage to the guardrails and makes the
  pipeline visible.
- Imported skills add a supply-chain risk. A skill is text, not code, and
  grants no scope, but it can still steer a model. The operator chooses
  each import.

## Alternatives Considered

- Keep the current definition and add parts when needed: no migration
  and predictable behaviour. Each new need still adds fixed code, and
  agents still cannot choose cheaper paths for their own events. Rejected
  because the definition keeps growing with special cases.
- Agent-owned pipeline without a fixed core: the most flexible option.
  An agent could remove its own fallback or widen its own limits, and
  nothing would catch an invocation that every handler declines.
  Rejected for safety and reliability.
- Skills as knowledge store files: no new concept, and stores already
  have sharing and history. Stores do not have versions that a handler can
  pin, an import from public sources, or the per-agent and sub-agent
  visibility that skills need. Rejected; stores stay for notes and
  documents.
- Sub-agents as ordinary agents created by the user: no new ownership
  rules. The parent could not set their instructions or share its budget
  and limits, and the user would have to manage each one. Rejected.

## More Information

- Design: `docs/design.md` sections 7 (ownership), 8 (scopes), 9
  (invocation), 10 (rules), 12 (self-scheduling), 14 (review), 16
  (providers), 17 (cost controls) and 21 (out of scope) change when this
  decision is implemented.
- Revisit when an agent built on this model cannot reach the cost or
  reliability of the current fixed loop, or when the rollback triggers
  often in normal use.
- 2026-11-24: [Let peer agents send asynchronous messages](2026-11-24-let-peer-agents-send-asynchronous-messages.md)
  narrows the non-goal "agents that call agents they did not create": a
  top-level agent can message a peer when both cores allow it.
- 2026-11-28: [Make agents code-first](2026-11-28-make-agents-code-first.md)
  adds a second agent kind. For code agents it replaces the pipeline,
  rules and fallback of this decision. The core stays with the user.
  Pipeline agents keep this decision.
- 2026-12-05: [Replace the minimum wake-up with triggers](2026-12-05-replace-the-minimum-wake-up-with-triggers.md)
  removes the minimum wake-up interval from the core. A wake-up is now a
  time trigger that delivers to the conversation, and the agent owns it.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`).
