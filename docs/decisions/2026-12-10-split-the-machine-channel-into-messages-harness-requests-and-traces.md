# Split the machine channel into messages, harness requests and traces

## Context and Problem Statement

ADR 2026-12-08 "Add a sandbox harness with a minimal outer shell" and the
protocol spec `docs/design-machine.md` (TASK-210.2) chose AG-UI for the
operator chat of a machine agent. AG-UI (Agent-User Interaction
Protocol) is an open event stream between an agent and a user
interface. The app sends a run request to the `agui` port of the agent.
The agent streams the events of that run: text, tool calls, reasoning,
state and interrupts. TASK-210.5 built this path.

Use on the hagent VM (2026-12-10) showed these problems:

- **AG-UI is built around runs that the client starts.** It has no
  standard and no draft for a message that the agent starts. The
  reserved `pushNotifications` transport only calls back after a run
  that the client started (ag-ui issue 2106).
- **An interrupt ends the run.** The interrupt rules of AG-UI 1.0 say
  that one resume must answer every open interrupt of a thread. While a
  thread has open interrupts, each new run on that thread must hold a
  resume. So the operator cannot chat while a question waits, and cannot
  answer one question of several.
- **AG-UI mixes three different flows into one stream.** Chat text, the
  requests of the agent to its harness, and the trace of tool calls all
  travel as events of one run.
- To get the behaviour that hagent needs, hagent had to add rules on top
  of AG-UI (a thread for each question, runs that the agent posts). A
  model knows AG-UI from its training data. It does not know these added
  rules. So an agent that builds its own harness can follow the public
  spec and break the hagent rules.

hagent controls the app side. The agent side is code that the agent
writes or a framework that it chooses. So each interface must be easy to
use from plain HTTP, and must not contradict a public spec that the
model knows.

### Terms

| Term | Meaning |
|---|---|
| Message | One item in the operator chat of an agent. The operator or the agent writes it. |
| Inbox | The queue of messages and events for an agent. The agent reads it from the channel. |
| Harness request | A request of the agent to the outer shell, for example more HA scope. The outer shell decides it, or the operator decides it. |
| OpenTelemetry (OTel) | An open standard for traces, metrics and logs. A trace is a tree of spans. A span is one timed step, with attributes. |
| GenAI conventions | The OTel semantic conventions for model calls, agent runs and tool calls. |

## Decision

Remove AG-UI from the machine harness. The channel gets three separate
interfaces. Each interface has one job.

### 1. Messages: operator and agent

- The agent posts a message to the channel. A message holds text and
  optional fields: `in_reply_to` (the message it answers), `choices` (a
  multiple-choice question), `pin`, `notify` (with the level `critical`
  for a phone notification), `expires_at`, and `started_by`.
- The agent can post a draft message and add text to it. The chat then
  shows a long answer while the agent writes it.
- The operator writes messages and answers in the hagent UI. The app
  puts them into the inbox of the agent.
- Triggers, schedules, wakes and peer messages also go into the inbox.
- **The agent pulls.** The agent reads its inbox from the channel, with a
  long poll or a stream. The app does not call into the machine. It only
  starts and stops it. So a machine has no inbound port for chat. The
  agent decides when it reads and when it answers.
- An open question does not block the chat. Each question gets its own
  answer, at any time, until it expires.
- Machine agents use the pins and notifications of code agents (ADR
  2026-12-02 "Ask the operator without blocking the agent", TASK-158):
  the same tables, the same UI, the same HA notification and sensor.

### 2. Harness requests: agent and outer shell

- The agent uses the channel REST routes for its harness: `/self`,
  `/ha/...`, `/llm/...`, `/versions` and `/ports`.
- A new route lets the agent request a change of its limits, for example
  read access to an HA entity, with a reason. The outer shell owns the
  request. The chat shows it to the operator as a message with Approve
  and Deny. The decision goes into the HA scope of the agent through the
  app, never through the agent.

### 3. Traces: OpenTelemetry

- The agent sends OTel traces to an OTLP endpoint on the channel. OTLP
  is the OTel transport protocol. The traces show tool calls,
  sub-agents, background work and model steps, with the GenAI
  conventions.
- The app stores the spans. The trace view of the app shows them, and
  links each span to the message or inbox item that started it.
- The traces are not trusted. The app keeps its own records of each
  model call, HA call and output that crosses the channel. These records
  stay the source of cost, budget, audit and security data.

### The default agent

The default agent gets a small Python library for the three interfaces:
post a message, ask a question, read the inbox, make a harness request.
It sends OTel traces with the instrumentation of Pydantic AI. `GET /self`
names the routes, and the instructions of the default agent explain
them.

### Scope

- This decision applies to the machine harness only. The code and
  pipeline harnesses keep their own chat.
- Rich views (MCP Apps) need a new carrier. A later decision chooses it,
  probably a view attached to a message.
- Mid-run input stays out of scope: the agent reads its inbox when its
  own loop chooses.

Accepted costs:

- No framework speaks these interfaces. An agent that uses its own
  framework must call the message routes itself. The library of the
  default agent and the docs of `GET /self` reduce this cost.
- The work of TASK-210.5 on AG-UI goes: the `agui` port, `/ui/events`,
  the AG-UI run view and the AG-UI adapter of the default agent.
- Three interfaces need three sets of docs and tests.

## Alternatives Considered

- **Keep AG-UI and add hagent rules on top.** For example a thread for
  each question, and `/ui/events` for runs that the agent starts. All
  events stay valid AG-UI 1.0. But the rules are hagent-only and
  conflict with what a model expects from the public spec. Each future
  need (agent messages, steering, notifications) adds another rule.
- **Wait for AG-UI to grow.** The interrupt rules of AG-UI 1.0 end the
  run on purpose. Agent-started runs and mid-run input have no draft.
  hagent cannot wait for them.
- **One custom protocol for all three flows.** It fits hagent exactly.
  But it repeats the AG-UI problem: one stream with three jobs, and a
  model that knows nothing about it.
- **Our own trace format instead of OTel.** It is simpler to store. But
  frameworks already send OTel, and models know it. A custom format
  needs custom code in every agent.
- **The app pushes messages to an agent port.** The agent must then run
  a server and keep it up. A missed push needs retries in the app. When
  the agent pulls, it controls its own pace, and the inbox keeps each
  item until the agent reads it.

## More Information

- Replaces the AG-UI parts of ADR 2026-12-08 "Add a sandbox harness with
  a minimal outer shell" (the `/ui/...` row of the channel table, the
  `agui` port and the AG-UI choice of the default agent).
- ADR 2026-12-02 "Ask the operator without blocking the agent": the
  model for questions and pins.
- AG-UI interrupts: `docs/concepts/interrupts.mdx` in the ag-ui
  repository (from pull request 1555). Push notifications: ag-ui issue
  2106. Steering of a running run: ag-ui issue 2148.
- OpenTelemetry GenAI semantic conventions:
  https://opentelemetry.io/docs/specs/semconv/gen-ai/
- Backlog: TASK-210 and its subtasks.
- Revisit if AG-UI adds agent-started messages and non-terminal
  interrupts, and frameworks implement them.
