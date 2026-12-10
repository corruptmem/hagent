# Add a sandbox harness with a minimal outer shell

## Context and Problem Statement

The code harness (ADR 2026-11-28) puts most of the agent harness in the
app: the conversation loop, the tools, compaction, the plan, the goal,
the judge, the commit reminders and the worker contract. Each new agent
behaviour needs app code, a release and a deploy. The agent cannot change
how it manages its own context, its tools or its schedule.

Recent work on context self-management, and harnesses where the model
runs its own loop from inside a computer, point the other way: give the
agent a computer and a narrow channel to the outside, and let the code in
the computer be the harness.

The operator proposed (2026-12-08) a third harness of this kind:

- a sandbox (a container or a microVM) with a normal Linux system and a
  package manager;
- one channel from the sandbox to hagent;
- a program at `/bin/hagent` that uses the channel;
- a default agent in the sandbox that the agent can change or replace;
- limits only from outside the sandbox: budget, memory, CPU, network and
  HA permissions;
- operator revert to an earlier version, with the broken version
  available to the reverted agent.

### Terms

| Term | Meaning |
|---|---|
| Machine harness | The third harness. "machine" is the working name of the kind. |
| Machine | The sandbox of one machine-harness agent: a container or a microVM with its own root file system. |
| Outer shell | The app side of the machine harness: it starts and stops the machine, serves the channel and enforces the limits. |
| Channel | An HTTP server on a UNIX socket that the app binds into the machine at `/run/hagent/hagent.sock`. |
| Version | A saved state of a machine: its root file system changes and its data, with a time and a label. |
| AG-UI | Agent-User Interaction Protocol: an open event stream between an agent and a UI (messages, status, tool progress, state). |
| MCP Apps | An extension of the Model Context Protocol for interactive UI resources that a host renders in a sandboxed frame. |
| A2A | Agent2Agent: an open protocol for calls between agents. |

## Decision

Add the **machine harness** behind the harness interface (ADR 2026-12-08
"Host several agent harnesses behind one surface"). The outer shell is
small. The harness logic runs inside the machine.

### The machine

- Each agent gets one machine. The image is Debian slim with systemd and
  the default agent. The agent can install packages and change any file
  in its machine.
- The runtime is a microVM if the sandbox host supports it, else a system
  container. A spike on the sandbox host decides (backlog). Both must run
  systemd as the init, give each machine its own root file system, and
  allow fast snapshots of that file system.
- The app does not mount any app data, key or token into the machine.

### The channel

The channel serves standard APIs where one exists, so that normal
libraries work in the machine with no hagent code:

| Path | Function | Model |
|---|---|---|
| `/llm/openai/v1/...`, `/llm/anthropic/v1/...` | Model calls | OpenAI and Anthropic compatible APIs. The surface adds the keys, meters each call and applies the budget. |
| `/ha/api/...`, `/ha/websocket` | Read states, stream events, call services | A subset of the HA REST and WebSocket APIs. The runtime scope check applies to each call. |
| `/outputs/...` | Output entities through the integration | The output model of ADR 2026-11-26. |
| `/self`, `/agents/...` | Facts about the agent, its harness parameters, and the agents it may see | JSON. |
| `/a2a/<agent>/...` | Calls to other agents | A2A. The peer allowlists of both agents apply. |
| `/ports` | Exposed ports of the machine | JSON declarations. See below. |
| `/ui/...` | Operator chat | AG-UI events in both directions. MCP Apps resources for interactive views. |
| `/versions`, `/backup` | Version labels and backup exclusions | JSON. |

`/bin/hagent` is a small static program that wraps these calls for shell
use. It is not the API. The app bind-mounts it read-only, and each
release of the app can update it.

### Exposed ports

The agent declares a port with one mode: `ui` (a view in the operator
UI), `api` (calls from the operator or other agents), `a2a` (an A2A
endpoint) or `webhook` (calls from outside services). The app forwards
`ui`, `api` and `a2a` ports through its own HTTP port, so the address
guard of the app applies (ADR 2026-12-08 "Run hagent on a dedicated VM
next to HA", note of 2026-12-09). A `webhook` port needs an explicit
operator opt-in for each port.

### The default agent

A systemd unit runs a small Pydantic AI agent. It uses the model API of
the channel, talks to the operator through AG-UI, and runs commands in
the machine with a shell tool. Everything else is up to the agent: its
own services, timers, web servers, and a pure Python handler that
replaces the model loop for routine work.

### Limits from outside

The outer shell enforces each limit outside the machine. The machine can
change nothing about them:

- budget: at the model API of the channel;
- memory, CPU and disk: in the machine runtime;
- network: no direct route out. An egress proxy with an allowlist for
  each agent, default empty;
- HA: the runtime scope check on the channel.

### Versions and revert

- The app saves a version at each agent request (`/versions`), before
  each operator-approved change of the definition, and on a schedule.
  Versions are snapshots of the machine root file system.
- The operator can revert a machine to an earlier version. As an option,
  the app mounts the broken version read-only at `/mnt/broken` in the
  reverted machine, so the agent can copy data out of it.
- A retention rule and a disk cap limit the versions.
- Later work can add health checks and an automatic revert.

### Observability

Every model call, HA call, output write, UI message and agent call
crosses the channel. The surface records them as it does for the other
harnesses, so Inspect, Report and the cost views work without trust in
the agent's own records.

Accepted costs:

- The app does not control compaction, tools or the plan of a machine
  agent. A machine agent can waste its budget in ways that the code
  harness prevents. The budget is the guardrail (limits are for
  runaways only).
- A machine with a package manager and a shell is a larger attack
  surface for prompt injection. The egress allowlist and the scope check
  are the defences, and the default allowlist is empty.
- Each machine uses more memory and disk than a code worker.

## Alternatives Considered

- **A custom RPC protocol for the channel.** Smaller, but every model and
  HA library in the machine would need a hagent adapter. Standard APIs
  let the default agent use Pydantic AI and HA libraries unchanged.
- **bubblewrap with a Debian root, as the code harness uses.** It works
  in an app install, but it has no real init, no persistent package
  state and weak snapshot support.
- **Extend the code harness.** The code harness keeps the loop in the
  app by design, so the agent cannot replace it.
- **A2UI instead of MCP Apps for rich views.** Both are young. MCP Apps
  uses web content in a sandboxed frame, which the agent can build with
  normal web tools. The choice is open to change in the protocol spec.

## More Information

- 2026-12-09: the operator accepted the protocol spec
  `docs/design-machine.md` (TASK-210.2). It changes this record in these
  points: the channel also has a TCP address in the machine; the HA
  WebSocket path is `/ha/api/websocket`; chat, wakes and triggers reach
  the agent over AG-UI on its `agui` port, and peers over A2A 1.0
  HTTP+JSON; the port modes `agui` and `mcp` are reserved; the program is
  in `/opt/hagent` with a `/usr/bin/hagent` link; the runtime is an
  unprivileged Incus system container (spike TASK-210.1). Operator
  decisions: the app uses the Incus admin socket with an allowlist;
  containers only for now.

- 2026-12-10: ADR 2026-12-10 "Split the machine channel into messages,
  harness requests and traces" replaces AG-UI. The `/ui/...` row, the
  `agui` port and the AG-UI choice of the default agent no longer apply.
  The agent reads an inbox and posts messages, makes harness requests,
  and sends OpenTelemetry traces.

- ADR 2026-12-08 "Host several agent harnesses behind one surface".
- ADR 2026-12-08 "Run hagent on a dedicated VM next to HA".
- ADR 2026-11-24 "Let peer agents send asynchronous messages" (A2A
  replaces the free-text peer message for machine agents).
- Backlog: TASK-165 (agent APIs) overlaps with the `api` and `a2a` port
  modes.
- Backlog: TASK-210 and its subtasks.
