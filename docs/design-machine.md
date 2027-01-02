# hagent design: the machine harness

Status: accepted on 2026-12-09 (TASK-210.2). TASK-210.3 settled details of
sections 3, 5, 6, 14 and decision D3. TASK-210.15 (2026-12-10) replaced
AG-UI with messages, the inbox, harness requests and OTel traces
(sections 5.7, 5.10, 5.11, 7, 13 and 18). The operator decided D4 to D10
on 2026-12-10 (section 17). The operator has not accepted the other
TASK-210.15 parts yet.

**The machine harness is the only harness since TASK-255** (ADR 2026-12-18
"Run machine agents only"). This document names three removed parts where a
rule or a data shape comes from them: the **code harness** ran the
repository of a **code agent** in the app, a **pipeline agent** ran
handlers and rules in the app, and the **`manage` tools** let one agent
change another. Section numbers of removed parts of `design-code-first.md`
are in the table of that document.

**The channel API is the only contract with an agent** (ADR 2026-12-23 "Keep
agent programs out of this repository"). Sections 3 to 7 specify it: the
socket, the environment file, the metadata files and the routes. `GET /self`
lists the routes. A machine image must follow the image contract (section 3.5).
The app needs no other program, library or file format of an agent. It uses
only these names of units, for the logs panel and for the notice of an agent that does
not start (section 18.8): `agentd.service`, `hagent-agent.service` and
`hagent-template-agent.service`. For this notice, it also knows the start of one log
line of `agentd`. An agent
with a testing mode can use the output format of section 20.6.

**The default agent is a client of the channel.** Its source and image build
are in [components/default-template](../components/default-template/README.md).
The image has its own releases (section 19). The default agent shows how a
client can use the channel. Other agents can implement it differently.

This document specifies the interface and the rules of the machine
harness. It does not plan the implementation. The backlog tasks
TASK-210.3 to TASK-210.8 and TASK-210.16 to TASK-210.19 implement it. Each
section of TASK-210.15 names the task that builds it.

Sources:

- ADR 2026-12-08 "Add a sandbox harness with a minimal outer shell"
  (`decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md`).
- ADR 2026-12-08 "Host several agent harnesses behind one surface"
  (`decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md`).
- ADR 2026-12-08 "Run hagent on a dedicated VM next to HA"
  (`decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md`).
- ADR 2026-12-10 "Split the machine channel into messages, harness
  requests and traces"
  (`decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md`).
- ADR 2026-12-02 "Ask the operator without blocking the agent"
  (`decisions/2026-12-02-ask-the-operator-without-blocking-the-agent.md`)
  and `design-code-first.md` section 11.7: the pin model.
- The runtime spike (`research/2026-12-09-machine-runtime-spike.md`).
- `design.md`: section 6.3 (surface and harnesses), section 7.7 (peer
  messages), section 8 (tools and scopes), section 11 (outputs) and
  section 17 (cost controls).

## 1. Terms

| Term | Meaning |
|---|---|
| Machine harness | The third harness of the app (kind `machine`). |
| Machine | The sandbox of one machine agent: an unprivileged Incus system container with its own root file system and systemd as process 1. |
| Machine agent | An agent of the kind `machine`. |
| Incus | A manager for system containers and virtual machines, with one REST API for both. Debian 13 ships version 6.0 (long-term support). |
| Metadata directory | The read-only directory `/hagent/run` in the machine. The app writes the facts of the agent into it as files (section 3.6). |
| Outer shell | The app side of the machine harness. It starts and stops machines, serves the channel and applies the limits. |
| Channel | The HTTP server of the app that one machine reaches. It serves the paths of section 5. |
| Host endpoint | The socket on the host that the channel of one machine listens on. Only that machine can reach it. |
| Channel address | The address of the channel inside the machine: `http://127.0.0.1:3180`, and the socket `/hagent/ipc/hagent.sock`. |
| Agent endpoint | An HTTP server that the agent runs in its machine and declares as a port (section 8). The app connects to it. The app never uses an agent endpoint for chat or invocations: these go through the inbox (section 7). |
| Port | A TCP port in the machine that the agent declares, with a mode. |
| Egress proxy | The HTTP proxy of the app that forwards the outbound web requests of a machine. It applies the egress allowlist of the agent. |
| Version | A snapshot of the root file system of a machine, with a time, a label and a reason. |
| Broken version | The state of a machine just before an operator revert. The app keeps it as a version. |
| Native path | A channel path that serves a subset of an existing API (OpenAI, Anthropic, HA, A2A). It uses the error shapes of that API. |
| hagent path | A channel path that serves JSON that only hagent defines. It uses the hagent error shape (section 4). |
| AG-UI | Agent-User Interaction Protocol: an event stream between an agent and a user interface. The machine harness does not use it since TASK-210.15 (ADR 2026-12-10). |
| A2A | Agent2Agent: a protocol for calls between agents. Section 12 pins the version. |
| MCP | Model Context Protocol: a protocol between a model host and servers of tools and resources. |
| MCP Apps | An MCP extension. A tool declares an HTML view, and the host shows the view in a sandboxed frame. A chat message can carry such a view (section 5.7.2). |
| A2UI | Agent-to-User Interface: a declarative JSON format for user interfaces. A client draws it with its own widgets. |
| SSE | Server-sent events: a stream of text events in one HTTP response. |
| Sandbox origin | An HTTP listener of the app on a port of its own for each machine agent. It serves only the content of that agent (section 9). |
| Message | One item in the operator chat of a machine agent. The agent writes it through the channel (section 5.7), or the operator writes it in the UI. |
| Draft | An agent message that is not final yet. The agent adds text to it, and the chat shows the text as it grows. |
| Question | An agent message with `choices`. The operator answers it with one choice. |
| Step | An agent message of the kind `step`: one line that the agent writes to tell what it did, for example "Read sensor data from Home Assistant". It links to the trace of that work. |
| Message option | A control of the chat composer that the agent declares: a choice or a toggle. Each operator message carries the values. The agent interprets them; hagent enforces nothing (section 5.7.7). |
| Attachment | A file on an operator message or an agent message. The app stores it; the message holds a reference (section 5.7.8). |
| Inbox | A queue of items for one machine agent: operator messages, answers, invocations, triggers, wakes, peer messages, decisions and events. The agent reads it from the channel (section 5.7). An agent can have many inboxes, each with a name. `default` is the inbox of each item and each read with no name (section 5.7.6). |
| Event | An inbox item that a program in the machine adds (section 5.7.6). |
| Inbox item | One entry of the inbox, with an ID, a kind, a cause and data. |
| Lease | The time for which the inbox gives an item to the agent. The agent acknowledges (acks) the item before the lease ends, or the item comes back. |
| Turn | The work of the agent for one inbox item, or work that the agent starts itself. One trace ID identifies a turn (section 5.11). |
| Harness request | A request of the agent to the outer shell to change a limit of the agent, for example more HA scope. The operator decides it (section 5.10). |
| Partial approval | An approval of a harness request that grants only a part of it: some entities, domains, services or hosts, `any` or not, or read in place of control for a target. The request state is then `partially_approved` (section 5.10). |
| OpenTelemetry (OTel) | An open standard for traces, metrics and logs. |
| Trace | A tree of spans with one trace ID. |
| Span | One timed step of a trace, with a name, attributes and a parent span. |
| OTLP | The OpenTelemetry Protocol: the transport of OTel data. OTLP/HTTP sends protobuf or JSON in an HTTP POST. |
| GenAI conventions | The OTel semantic conventions for model calls, agent runs and tool calls: span names and attributes such as `gen_ai.operation.name`. |
| Trace context | The W3C header `traceparent`: the trace ID and the parent span ID of a request. |
| Content address | The SHA-256 hash of the canonical JSON of a value, written `sha256:<64 hex>`. Two equal values have the same content address. |
| Message store | The store of model messages of one agent, one row for each content address. Spans refer to the messages by content address, so a message that many model calls send is stored once (section 5.11.2). |

## 2. Overview

```
+----------------------------- sandbox host (VM) ------------------------------+
|                                                                              |
|  hagent app (Podman)                         machine (Incus container)       |
|  +-------------------------------+           +-----------------------------+ |
|  | surface: meter, budget,       |  host     | 127.0.0.1:3180  channel     | |
|  | scope check, audit, link      |<--endpoint-| /hagent/ipc/hagent.sock    | |
|  | machine harness (outer shell) |  (1 per   | 127.0.0.1:3128  egress      | |
|  |  - channel server             |  machine) | /hagent/bin (read-only)     | |
|  |  - egress proxy (allowlist)   |<----------| /hagent/run (read-only)     | |
|  |  - metadata files             |           | default agent (systemd)     | |
|  |  - port forwarder             |---------->| agent endpoints (ports)     | |
|  +-------------------------------+           +-----------------------------+ |
|              |                                     no network interface      |
|              +--> providers, HA, integration          except lo              |
+------------------------------------------------------------------------------+
```

- The machine has no network interface except `lo`. Every byte in or
  out goes through an Incus device that the outer shell creates.
- Outbound: the agent calls the channel (model, HA, outputs, agents,
  versions, messages, inbox, harness requests, traces) and the egress
  proxy (web).
- The agent pulls its work. It reads operator messages, invocations,
  triggers and wakes from its inbox on the channel (section 5.7). The app
  does not call into the machine for chat or invocations.
- Inbound: the app calls only the ports that the agent declares: A2A
  calls and `ui`, `api` and `webhook` traffic (sections 7 and 8).
- The surface applies the scope, the budget, the meter and the audit to
  each channel call. The machine cannot change a limit.

## 3. Transport

### 3.1 Host endpoint and identity

- The outer shell makes one host directory for each machine. The
  directory holds the host endpoint of that machine: one UNIX socket.
- The host endpoint identifies the agent. The channel server knows the
  agent from the socket that accepted the connection. No header, token,
  path or body field names the agent. A field that claims an agent ID is
  ignored for identity.
- The app makes the socket. The socket has mode 0600. The owner is the
  host UID that maps to root in the machine: the pinned
  `security.idmap.base` of the machine (decision D1). Root in the machine
  sees `root` as the owner. A process of another user in the machine uses the
  TCP address. The machine sees the host directory through a read-only disk
  device at `/hagent/ipc`, so root in the machine cannot delete or replace
  the socket (TASK-259, tested).
- Only host root and the machine may reach a socket. Otherwise each local
  user of the sandbox host could connect to a socket, and the channel
  would treat that user as the agent.
  - `channels/` has mode 0711 and the host owner root. Each user may
    pass, no user may list it.
  - `channels/<machine>/` has mode 0710 and the host owner root (TASK-259). Its
    group is the host group of root in the machine. So root in the machine
    passes to the sockets, and only host root may write. No other host user
    passes.
  - `hagent.sock` and `egress.sock` have mode 0600. This is the second rule
    against the other host users. Incus makes the socket of a port as host
    root, and no other user may write to it (section 18.16).
  - The app sets the owner and the mode at each start of the app, also for a
    machine that runs. Then it removes each entry that is not a socket of the
    app or of a port. It does not follow a link.
  - The proxy device runs as host root. A test proves that the host
    user `nobody` cannot connect and the machine can.
- The outer shell pins `security.idmap.base` for each machine, so the
  socket owner stays correct after a restart (spike, section 2). It takes
  the lowest free range of 65536 from the setting `idmap_base_first`
  (default 500,000,000).
  - A range is not free when the range of an isolated instance of the
    server overlaps it, in any project. The size of that range comes
    from `security.idmap.size`, else from `volatile.idmap.next`, else
    it is 65536.
  - An instance without an isolated idmap uses the shared map of Incus.
    That map spans the whole `root` range by design, so it does not
    count.
  - Incus gives unpinned isolated containers ranges from the start of
    the `root` range of `/etc/subuid`, in steps of 65536. The default
    base is far above those ranges, and inside the `root` range
    `1000000:1000000000` of the sandbox host.
  - Incus does not check a pinned base against the ranges of other
    instances. So one lock of the install covers the choice of the base
    and the create, and the availability check refuses an isolated
    instance outside hagent in the hagent range (section 14).
- The app replaces only the socket file at a start. It never deletes and
  makes the host directory again, because the mount in the machine keeps
  the inode of the directory.

### 3.2 Paths in the machine

A machine has one folder of hagent: `/hagent` (TASK-256). The folder does
not follow the Filesystem Hierarchy Standard, on purpose: all paths of
hagent are in one place. `/hagent` is a plain folder of the image, and
root owns it. It holds three read-only mounts. They are siblings, so no
mount covers another.

| In the machine | What | Mechanism |
|---|---|---|
| `/hagent/` | A plain folder. Root owns it. | The image |
| `/hagent/ipc/hagent.sock` | The channel socket. | Disk device `hagent-ipc`, read-only (TASK-259). One host folder for each machine, `channels/<machine>/`. |
| `/hagent/bin/` | The tools of the app: `hagent-cli` (section 3.7) and a README. | Disk device `hagent-bin`, read-only. All machines share one host folder, `tools/`. The app writes it at each start as one set, with the `.data` symlink swap of section 3.6. |
| `/hagent/run/` | The runtime files: the env file of section 3.3 and the metadata of section 3.6. | Disk device `hagent-run`, read-only. One host folder for each machine, `run/<machine>/`. |
| `http://127.0.0.1:3180` | The channel over TCP, for stock libraries that need a TCP URL. | Proxy device, `bind=instance`, listen `tcp:127.0.0.1:3180`, connect to the host endpoint of this machine. |
| `http://127.0.0.1:3128` | The egress proxy. | Proxy device, `bind=instance`, listen `tcp:127.0.0.1:3128`, connect to the egress socket of this machine (section 10). |
| `/mnt/broken/` | A broken version, read-only, only after a revert with this option. | Disk device (section 11). |

Both channel forms reach the same host endpoint, so both carry the
identity of the machine. TASK-210.3 tested both forms on Incus 6.0.4
with the stock `debian/13` image
(`components/hagentd/tests/test_machine_incus.py`).

**Security.** The three mounts keep the properties of section 3.1:

- Only host root and the machine reach the socket (section 3.1).
- Root in the machine cannot write to a host folder. Two rules hold, and each
  one is sufficient (TASK-259):
  - The mount is an Incus disk device with `readonly=true`. The kernel locks
    the read-only flag.
  - Host root owns the folder and its files, and no other user may write to
    them. The machine shows `nobody` as the owner of these files.
- The allowlist permits exactly one form of each of the three devices. The app
  uses no other way to share a host folder with a machine. `/mnt/broken`
  (section 11) shows a read-only snapshot, and the app adds it only to a stopped
  machine.
- Root in the machine can unmount a folder. It then sees the folder of its own
  root disk, never the host source. It can write there.
- Root in the machine can put a file at `/hagent` or in the place of a folder.
  A start then fails. The app starts the machine again without `/hagent/bin`,
  then also without `/hagent/ipc`, then also without `/hagent/run`. After a
  start that works, the app adds each of these devices to the running machine
  again. Incus then replaces a file in the place of a folder (tested). A device
  stays away only when Incus refuses it, for example when `/hagent` is a file.
  Without `/hagent/ipc`, the
  TCP channel still works.
- Root in the machine can put a symlink at `/hagent` or in the place of a
  folder. This makes no mount outside the machine (tested).
- systemd mounts its own `/run`.
- At a start or reconnect, the app refuses the old layout if it finds
  a device named `hagent-opt` or `hagent-meta`, or a mount at
  `/run/hagent` in `raw.lxc`. For other changes to the devices or
  settings, it logs one warning per machine and start. It continues to
  open the channel and repair the devices of the tools, the metadata
  and the egress proxy. It removes a `raw.lxc` text only when the
  machine is stopped.
- An app before TASK-259 used other mounts for the three folders. The next start
  of the machine replaces these mounts in one request, and a revert does the same. When Incus refuses the
  request, the machine does not start.
- A machine that runs through the update needs a restart to finish it. The app
  never stops such a machine itself, because its programs can control a device at
  that moment. Instead:
  - The app shows the problem `restart_needed` (section 18.8).
  - The app sets the owner and the mode of the channel directory (section 3.1).
    It replaces the two other devices, and tries again after an error.
  - The app writes its files into new host folders, `tools/` and `run/`. It never
    reads, writes or runs a file in the former folders `bin/` and `meta/`. They
    stay, because Incus needs them for a revert to an older version. The app
    removes `meta/<machine>/` with the agent.
- To remove a device, the app must send the whole instance to Incus.
  It checks all remaining devices and `raw.lxc` before it sends the
  request.

A machine has no Incus profile. The outer shell creates it with exactly
six devices: the root disk on the machine pool, `/hagent/ipc`, `/hagent/bin`,
`/hagent/run`, the TCP channel proxy and the egress proxy (section 10). It has
no `raw.lxc`. So a network interface in a profile cannot reach a machine. The
allowlist of the outer shell
(`components/hagentd/src/hagent_app/machine/allowlist.py`) refuses each other
config key, device name and device value before a request goes to Incus. A
create must set each key of the allowlist, so that no machine starts
without its limits, its isolated idmap or the hagent keys. The machine
has `security.guestapi=false`: it has no `/dev/incus`, which shows the
devices (host paths) and the `user.*` keys.

### 3.3 Environment

`/hagent/run/env` holds these variables (TASK-256). The values are the
same in every machine. They hold no secret. The image loads the file for
each service and each login shell (TASK-210.8). The app writes the file
into the host folder of `/hagent/run` with an atomic rename before each
create, start and restore of the machine. The file does not depend on the
metadata refresh, so a failed refresh never starts a machine without it.

| Variable | Value |
|---|---|
| `HAGENT_URL` | `http://127.0.0.1:3180` |
| `HAGENT_SOCKET` | `/hagent/ipc/hagent.sock` |
| `OPENAI_BASE_URL` | `http://127.0.0.1:3180/llm/openai/v1` |
| `OPENAI_API_KEY` | `hagent` |
| `ANTHROPIC_BASE_URL` | `http://127.0.0.1:3180/llm/anthropic` |
| `ANTHROPIC_API_KEY` | `hagent` |
| `HASS_SERVER`, `HA_URL` | `http://127.0.0.1:3180/ha` |
| `HASS_TOKEN`, `HA_TOKEN` | `hagent` |
| `HTTP_PROXY`, `HTTPS_PROXY`, `http_proxy`, `https_proxy` | `http://127.0.0.1:3128` |
| `NO_PROXY`, `no_proxy` | `127.0.0.1,localhost,::1` |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | `http://127.0.0.1:3180/otel/v1/traces` (TASK-210.18) |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` (TASK-210.18) |
| `OTEL_METRICS_EXPORTER`, `OTEL_LOGS_EXPORTER` | `none` (TASK-210.18) |

Reasons:

- The OpenAI and Anthropic SDKs refuse to start without a key. Pydantic
  AI refuses an Anthropic model without `ANTHROPIC_API_KEY`. So each key
  variable has the dummy value `hagent`. The channel ignores the value
  of any key or token (section 3.1).
- The OpenAI SDK base URL includes `/v1`. The Anthropic SDK appends
  `/v1/messages` to its base URL. The values follow these rules.
- `NO_PROXY` keeps channel calls out of the egress proxy.
- The OTel variables (TASK-210.18) point an OTel exporter at the trace
  endpoint of section 5.11. The env file sets the signal variable
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, not `OTEL_EXPORTER_OTLP_ENDPOINT`.
  An exporter uses the signal variable as it is. It appends `v1/traces`
  only to the generic variable (OTel specification 1.63.0,
  `protocol/exporter.md`). The Python SDK falls back to `grpc` when no
  protocol is set, so the env file sets `http/protobuf`. The channel
  takes traces only. So the env file turns the metric and log exporters
  off.
### 3.4 HTTP rules of the channel

- HTTP/1.1. The channel accepts WebSocket upgrades on the HA WebSocket
  path only.
- Streams use SSE with no buffering (tested in the spike).
- A request has an optional header `traceparent` (W3C trace context): the
  trace ID and the span ID of the agent work that makes the call. The
  surface uses it only to link its records to a turn and a span (sections
  5.11 and 13). It never changes a scope, a budget or an identity.
  The header `Hagent-Run` of the first spec goes. Nothing built it.
  TASK-210.9 (AC 3) groups records by the trace context in its place.
- Each response has the header `Hagent-Request`: the ID of the record of
  the call.

### 3.5 The image contract (TASK-210.8, TASK-264.2)

A **machine image** is the root file system that a new machine starts from. It
holds the system and the agent program. The **image contract** is the set of
rules that an image must follow. The app checks the rules with the mark "yes"
before it imports an image (section 19.3).

| Rule | The app checks it |
|---|---|
| The file `/etc/hagent-image` has the line `IMAGE_VERSION=12`. The number is the version of the contract. | yes |
| `/sbin/init` is systemd, or a link to it. | yes |
| `/hagent/ipc`, `/hagent/bin` and `/hagent/run` are empty folders. The app mounts them (section 3.2). | yes |
| The system is Linux for `x86_64`. | no |
| Each service and each login shell loads `/hagent/run/env` (section 3.3). | no |
| `/etc/machine-id` is empty, so each machine gets its own ID at its first start. | no |
| A service of the image starts the agent. The agent reads its inbox (section 5.7). | no |

The app gives the machine its host name: the metadata of hagent has the
templates for `/etc/hostname` and `/etc/hosts` (section 19.4).

The app of this version takes version 12 only. A machine that exists keeps its
file system, so it can have an older version (section 3.2).

The [default template](../components/default-template/README.md) describes
the image, its build and its agent.

#### 3.5.1 The manifest of an image (TASK-297.1)

A **template** is the agent program that an image holds. The **manifest** is a small
JSON file that tells which skills and settings the template has. The operator then
picks them on the New machine agent page, and can change them later. The manifest is
optional, so the contract version stays 12. An image with no manifest works as before.

The file is in the image at `/etc/hagent-manifest.json`. The same bytes are beside the
image, at the address of the image with `.manifest.json` at its end. So the page can
read it without the download of the image.

```json
{"manifest": 1,
 "name": "Default agent",
 "description": "An agent for the home.",
 "skills": [
   {"name": "systemd-services", "title": "Services",
    "description": "Runs a program as a service.", "default": true}],
 "settings": [
   {"key": "ANSWERS", "type": "choice", "label": "Length of the answers",
    "help": "How much the agent writes.", "default": "normal",
    "choices": [{"value": "short", "label": "Short", "hint": "Costs less"},
                {"value": "normal", "label": "Normal", "hint": ""}]},
   {"key": "STEPS", "type": "number", "label": "Steps", "default": 20,
    "min": 1, "max": 100}]}
```

`manifest` is the version of the format. `name` is necessary. The other fields of the
file can be missing. A skill needs `name` and `default`. A setting needs `key`, `type` and `label`.

Three optional fields help the Status panel identify processes. Older apps
ignore them. `agent_service` names the systemd unit of the agent, for example
`worker.service`. For a supervisor, `agent_worker` lists the first arguments
after the program name of its main child. The panel treats both as the agent.
`image_services` lists the service file names in the systemd system folders under
`/etc`, `/usr/lib` and `/run` at build time. An empty list means that the image has none there.

| Type | Value | Default |
|---|---|---|
| `choice` | The `value` of one of the `choices` | necessary |
| `toggle` | `true` or `false` | necessary |
| `text` | One line of text, or null | null |
| `number` | A number from `min` to `max`, or null. Each limit is optional. With `"integer": true`, only a whole number. | null |
| `model` | A model key, or null | null |
| `effort` | `minimal`, `low`, `medium` or `high`, or null | null |

A default of null means that the template decides.

**The manifest is untrusted**, as the image is. The app (`machine/manifest.py`) has
these rules:

- It ignores a field that it does not know. A type that it does not know is an error,
  because the page has no control for it.
- Each text is one line of plain text. A control character, a line break or a hidden
  character is an error. The UI shows each text as text, never as HTML or Markdown.
- A name of a skill has the form of a skill name. A key has letters, digits and `_`, and
  starts with a letter. Each name and each key is there once.
- A model setting gives no right. The model relay checks `allowed_models` at each call.

| Limit | Value |
|---|---|
| The file | 64 KiB |
| Skills | 50 |
| Settings | 50 |
| Choices of one setting | 50 |
| The name of the template, a title or a label | 100 characters |
| A description, a help text or a hint | 1,024 characters |
| A value | 1,000 characters |

**The choices.** The definition field `machine.template` holds them:
`{"skills": {"<name>": true}, "settings": {"<key>": <value>}}`. It holds only what
differs from the defaults. So versions, exports and copies of the agent keep the
choices. The app gives them to the machine in `template.json` (section 3.6). A create
refuses a choice that the manifest does not have. A later save does not look at the
manifest, as a save does not look whether a skill exists. The app then leaves such a
choice out of `template.json`.

**Only the operator changes the choices.** The channel has no route for them, and no
harness request has a kind for them.

### 3.6 The metadata directory: `/hagent/run` (TASK-210.21, TASK-256)

The app gives a machine agent its metadata as files. The agent decides
what to do with them. The files describe the limits. They do not enforce
them: the channel checks each call against the definition.

**Files.**

| File | Content | Source |
|---|---|---|
| `AGENTS.md` | A fixed text that points at `/hagent/run` and at `/hagent/bin/hagent-cli help`. It is the same for each agent and holds no fact of the agent. | The app |
| `brief.md` | The brief: the operator instructions, with no change. The file is empty when the agent has no brief. | `operator_instructions` |
| `skills/<name>/` | One directory for each attached skill: `SKILL.md` and the other files of the skill (Agent Skills format). | `skills` and the skill library of the app |
| `skills.json` | One entry for each attached skill that is on, also for a skill that the app left out. | as `skills/` |
| `permissions.json` | The HA scope, the peer agents, the egress hosts and the provider tools. | `tools.ha`, `inputs`, `peers`, `machine.egress`, `machine.egress_standard` with the setting `machine.egress_standard_hosts`, `machine.provider_tools` |
| `subscriptions.json` | The triggers of the app that wake the agent. | The trigger table |
| `outputs.json` | The HA entities that the agent writes, and its managed outputs, inputs and devices. | `tools.ha.control.entities` and the output tables |
| `budget.json` | The daily budget. | `budget.daily_usd`, else the default of the machine harness settings |
| `template.json` | The choices of the operator for the template (section 3.5.1). | `machine.template` and the manifest of the image |

Each JSON file is one object in UTF-8. `definition_version` is the version
of the definition that the file shows. It is the same number as `version`
of the `definition_changed` wake (section 11). An agent ignores a field
that it does not know. A later task can add fields.

`skills.json`:

```json
{"definition_version": 7,
 "note": "A skill with trusted false comes from an untrusted source. ...",
 "skills": [
   {"name": "heating-notes", "state": "ok", "path": "skills/heating-notes",
    "version": 3, "source": "git", "trusted": false},
   {"name": "old-skill", "state": "missing"}]}
```

- `state` is `ok`, `missing` (the skill library has no such skill or
  version for this agent), `too_large` (the size limit below) or
  `invalid` (a file path of the skill is not safe). Only an `ok` skill
  has a directory.
- A skill that is off (`enabled: false` in the definition) has no directory
  and no entry. It takes no room of the size limit below (TASK-210.29).
- `trusted` is true only for a shared skill that the operator wrote. Each
  other skill is guidance from an untrusted source. It cannot change the
  brief or a limit. This is the rule of design section 13.7.

`permissions.json`:

```json
{"definition_version": 7,
 "ha": {"level": "control",
        "read": {"all": true, "entities": [], "devices": [], "areas": [],
                 "floors": [], "labels": [], "domains": []},
        "control": {"all": false, "entities": ["light.hall"], "devices": [],
                    "areas": [], "floors": [], "labels": [], "domains": []},
        "services": {"any": true, "allow": []}, "admin": false,
        "automations": {"view": true, "run": {"all": false, "entities": []},
                        "propose": true, "change": false},
        "inputs": {"entities": ["sensor.outdoor_temperature"], "devices": []},
        "live": "http://127.0.0.1:3180/self/scope"},
 "peers": {"send_to": [], "accept_from": [{"agent_id": "b4d5e6", "name": "Heating"}]},
 "egress": {"allow": ["deb.debian.org:443"]},
 "provider_tools": []}
```

- The `ha` part is `tools.ha` as the definition states it (TASK-248,
  design section 8). The agent can read the targets of `read`, of
  `control` and the `inputs`, and can control the targets of `control`.
  `level` is a summary: `admin`, `control` (a control target), `read`
  (only read targets) or `none`. `live` names the channel path that gives
  the scope as entity IDs. These IDs change when HA changes, so they are not in
  the file.
- `name` of a peer is `null` when the agent does not exist.
- `egress.allow` has each host that the machine can reach (section 10): the open
  entries of the definition, and the standard list when its switch is on. It is
  empty when the machine can reach no host. The file follows a change of the
  standard list.

`subscriptions.json`:

```json
{"definition_version": 7,
 "triggers": [{"id": "<id>", "item_id": "<id>", "type": "time",
               "deliver": "code", "cron": "0 7 * * *", "enabled": true}]}
```

- A trigger has the fields of the trigger block of an invocation, and
  `enabled`. Operator messages, peer messages and wakes also reach the
  inbox. They need no subscription, so they are not in the file. The file
  also does not show the HA WebSocket subscriptions that the agent opens
  itself (section 5.2).

`outputs.json`:

```json
{"definition_version": 7,
 "entities": ["light.hall"],
 "managed": {
   "outputs": [{"key": "target", "name": "Target", "platform": "sensor",
                "unit": "°C", "device_class": "temperature",
                "state_class": null, "options": null, "icon": null,
                "device": "heating"}],
   "devices": [{"key": "heating", "name": "Heating",
                "suggested_area": null, "model": null}],
   "inputs": [{"key": "too_cold", "name": "Too Cold", "platform": "button",
               "icon": null, "device_class": null, "options": null,
               "min": null, "max": null, "step": null, "unit": null,
               "mode": null, "device": "heating", "inbox": "default",
               "initial": null}]}}
```

- `entities` holds the HA entities of the definition field `outputs`.
  `managed` holds the outputs that the agent defines (section 5.3) and its
  inputs (section 5.3.1). The file holds no values.

`budget.json`:

```json
{"definition_version": 7, "daily_usd": 0.5, "live": "http://127.0.0.1:3180/self"}
```

- The file does not hold the spend, because the spend changes with each
  model call. `live` names the channel path that gives it.

`template.json` (TASK-297.1):

```json
{"definition_version": 7,
 "skills": {"systemd-services": false},
 "settings": {"ANSWERS": "short"}}
```

- The file holds only what the operator chose. For an entry that is missing, the
  default of the manifest applies. When the default agent cannot read the file, it
  keeps the last settings it read. It uses the defaults if it has no settings yet.
- The app leaves out a choice that the manifest of the image does not have or does not
  take. With no manifest, both objects are empty.
- These skills are in the image. They are not in `skills/` and not in `skills.json`.

**No secrets.** The app builds each file from a fixed list of fields. No
file holds a key, a token or the source URL of a skill. The brief, the
skills and the trigger data are text that the agent gets in any case.

**Mechanism.**

- The host directory is `<root_dir>/run/<machine>/`. The app makes it
  before it creates or starts the machine, because Incus refuses a disk
  device with no source. `run/` has mode 0711, as `channels/`. The same
  directory holds the env file of section 3.3. It is a plain file, not a
  part of the set below.
- The machine sees the directory at `/hagent/run` (disk device
  `hagent-run`).
- The device is `readonly=true` (section 3.2). Root in the machine cannot write
  to the directory. In the machine, `nobody` owns the files. The allowlist of the
  outer shell refuses each other source, path or mode.
- A machine that started without the device gets it at the next
  invocation. Incus adds a disk device to a machine that runs, so the
  design needs no restart. The same check adds `hagent-bin` and
  `hagent-ipc`, each one with its own request. A test on a
  real Incus server proves this step (`test_machine_incus.py`). A revert
  brings back the devices of the version, so the app sets the device again
  after each revert. The app checks the device once after each app start
  and once after each restore, not at each invocation.
- Root in the machine can put a file or a symlink at `/hagent/run`,
  `/hagent/bin` or `/hagent/ipc`. This does not stop the machine:
  - When Incus refuses to add the device to a machine that runs, the app
    logs the error. The machine runs on without `/hagent/run`.
  - When a start with the device fails, the app waits 1 s and starts the
    machine again. A stop that cuts a file read leaves the machine busy in
    Incus for a moment. The next start then fails, and it works after this
    wait. Until then, Incus can say that the machine runs although it is
    off. So the app reads the state before it believes this answer.
  - When the second start fails too, the app removes the devices of
    `/hagent/bin`, `/hagent/ipc` and `/hagent/run`, in this order, until a
    start works. Then it adds them to the running machine again. Incus
    replaces a file in the place of a folder at this step. The app logs a
    warning, or an error that names the folders that Incus refused. When no
    start works, the app adds the devices again and gives the first error.
    Without `/hagent/run`, the machine also has no env file: the default
    agent then uses its defaults, which are the values of the env file.
  - On a real Incus server, root in the machine can unmount `/hagent/run`
    and put a file there. LXC cannot mount a directory on a file, so the next
    start with the device fails. The Incus error gives only `forkstart` and
    the exit status. The cause is only in the LXC log of the machine.
  - After a failed start, Incus cleans up with its own `stop` operation. It
    refuses each write to the machine until this operation ends. So the app
    tries a refused write again each 0.5 s, at most 60 times.
  - After a start without the device, the app tries to add the device once
    more at the next invocation. After a refusal, it tries again at the
    next app start or after a restore. The agent must first remove its file.
  - An agent without `/hagent/run` still gets its brief from `GET /self`.
    The channel enforces the limits in any case.
- The app removes the host directory with the agent.

**Atomic update.** The app writes a full set of files into a new
directory `.gen-<random>` next to the old set. Then it replaces the symlink
`.data` with an atomic rename. Each name of the table is a symlink through
`.data`. So a reader sees a whole file, and all names change to the new
set at the same time. The old set stays for at least 30 s, so a reader
that walks through a directory can finish. The app then removes it at its
next check. The app keeps at most two old sets. So many changes in a short
time can remove an old set earlier, and they cannot fill the disk.

**Refresh.** The app checks the sources and writes a new set only when one
changed:

| Change | When the files show it |
|---|---|
| A new definition version: the brief, the skills, the scope, the peers, the outputs or the budget. This includes an approved harness request (section 5.10). | After the app saved the machine version, if the change makes one (section 11.1), and before the `definition_changed` wake goes into the inbox. At most 60 s after the change. An approved request has no wake: its item can come before the files (below). |
| A new version of a skill with no pinned version, a trigger, a managed output, the name of a peer, the default budget | At most 60 s after the change |
| The machine starts, also after a revert | Before the start |

- The 60 s come from a check that the app makes for each agent that is on.
  The check skips an agent while an Incus operation of its machine runs,
  for example a revert. The bound then starts at the end of that operation.
- The `request_decision` item of a harness request (section 5.10) can reach
  the agent before the files change. The channel applies the new scope at
  once, and the item holds the granted part. No wake follows this item
  (section 11.1). An agent that needs the files compares
  `definition_version` with `version` of the item.
- The agent does not restart. An agent that needs new values reads the
  files again at each run, or after the `definition_changed` wake.
- A failed write leaves the old set in place. The app logs the error and
  tries again at the next check. The machine runs in any case. After a
  failed write, the `definition_changed` wake can come before the new
  files. The agent compares `definition_version` with `version` of the wake.
- A cancel of an invocation does not stop a write. The app holds the lock
  of the agent until the write ends, so an older write never replaces a
  newer set. Each check also compares the current set with the set that the
  app wrote last, and writes a new set when they differ.
- A lone surrogate is one half of a Unicode pair. UTF-8 cannot hold it. The
  app replaces it with U+FFFD in each file.

**Size limits.** All attached skills together have at most 8 MiB. The app
takes the skills in the order of the definition. It leaves out a skill that
does not fit, and `skills.json` shows it as `too_large`. The skill format
limits one skill to 1 MiB and 51 files. The definition takes at most 20
skills. Each JSON file has at most 1 MiB. A larger file holds only
`definition_version` and `"error": "too_large"`.

### 3.7 The program hagent-cli (TASK-257)

`/hagent/bin/hagent-cli` is one static program with a command for each
function of the channel. `docs/hagent-cli.md` is its reference. The
command table `components/hagent-cli/src/table.rs` is the source of the help,
the reference and the coverage test. The test fails when a channel route has
no command, and when a command names a route that is gone.

- **Place.** The app image holds the program. The app writes it into the set
  of `/hagent/bin` at each start (section 3.2). An app with no build of the
  program, for example a source checkout, writes only the README and one log
  line.
- **Name.** The machine image has the link `/usr/local/bin/hagent-cli`. This
  folder is in the default `PATH` of systemd and of each shell. The env file
  (section 3.3) sets no `PATH`: systemd does not expand variables in it, so a
  line there would replace the `PATH` of each unit. Documents use the full
  path, because a machine of an older image has no link.
- **Policy.** The program sends what the user wrote. The channel checks each
  call. The program holds no secret and guesses no scope.
- **Transport.** It uses `HAGENT_SOCKET`, and `HAGENT_URL` when the socket
  does not accept the connection. It never uses the egress proxy. It sends
  the variable `TRACEPARENT` as the header `traceparent` (section 5.11).
- **No second try.** The program sends each request one time. After a cut
  connection, a call that can have an effect or a cost fails with the text
  "The result is unknown", and the next step says how to find the result. The
  one exception is `--reconnect` of the two radio streams, which only read.
- **Errors.** An error goes to stderr as `error: <code>: <reason>`, then
  `next: <what to do>`. The exit status shows the class of the error, for
  example 6 for a scope refusal and 7 for a spent budget. With `--json`, the
  error is one JSON object on one line: `code`, `message`, `retry_after` (a
  number of seconds or `null`) and `next`. Also a usage error has this form.
- **`--reconnect` (TASK-293.21).** `radio stream-records` and `radio
  stream-events` connect again after a cut connection, a `rate_limited` answer
  or a failure that can pass (`radio_unavailable`, `unavailable`,
  `upstream_error`). The pause starts at 1 s and doubles up to 30 s. A longer
  `retry_after` wins. After a connection of 30 s or more, the pause starts at
  1 s again. Each other refusal, for example `agent_off`, and a failure of the
  first connection end the program.
  The caller of the record stream sees one long stream. The program sends the ID
  of the last record as `Last-Event-ID`, or the seq of `Hagent-Radio-Seq` when no
  record came (section 5.13). `--for` and `--limit` count over all connections.
  The program applies `--min-interval` itself, and the later requests do not have
  `min_interval`, because the app knows only the records of one connection. The
  program does not print a `live` event that only the new connection caused.

## 4. Error model

### 4.1 hagent error shape

A hagent path returns an error as JSON with an HTTP status:

```json
{"error": {"code": "scope_denied", "message": "light.room_b is not in the scope", "retry_after": null}}
```

- `code` is a stable code from the table below. A client acts on the
  code, not on the message.
- `message` is text for a person. It holds no secret.
- `retry_after` is a number of seconds, or `null`.

### 4.2 Codes and their mapping

Each refusal has one code. A native path carries the code in the field
of its own error shape that best fits it.

| Code | Meaning | HTTP | OpenAI shape (`error.type`, `error.code`) | Anthropic shape (`error.type`) | HA REST | HA WebSocket (`error.code`) |
|---|---|---|---|---|---|---|
| `bad_request` | The request does not parse or breaks the subset. | 400 | `invalid_request_error`, `bad_request` | `invalid_request_error` | 400 | `invalid_format` |
| `not_found` | Unknown path, entity, output, agent or version. | 404 | `invalid_request_error`, `not_found` | `not_found_error` | 404 | `not_found` |
| `person_not_found` | A message names a person who is not in the list of the people (section 5.7.2). | 404 | n/a | n/a | n/a | n/a |
| `not_supported` | The path or command is outside the subset. | 404 | `invalid_request_error`, `not_supported` | `not_found_error` | 404 | `unknown_command` |
| `scope_denied` | The scope check refused the call. | 403 | `permission_error`, `scope_denied` | `permission_error` | 403 | `unauthorized` |
| `agent_off` | The operator turned the agent off or deleted it, and its machine still stops (section 5). | 403 | `permission_error`, `agent_off` | `permission_error` | 403 | n/a |
| `model_not_allowed` | The model is unknown or `allowed_models` does not allow it. | 403 | `permission_error`, `model_not_allowed` | `permission_error` | n/a | n/a |
| `budget_spent` | A budget refused the reservation. | 402 | `insufficient_quota`, `budget_spent` | `billing_error` | n/a | n/a |
| `rate_limited` | A runaway limit refused the call. | 429 | `rate_limit_error`, `rate_limited` | `rate_limit_error` | 429 | `home_assistant_error` |
| `too_large` | The request or a result is past a size limit. | 413 | `invalid_request_error`, `too_large` | `request_too_large` | 413 | `invalid_format` |
| `outputs_too_large` | An output change makes the outputs list too large (design section 11). | 413 | n/a | n/a | n/a | n/a |
| `device_in_use` | A managed output still names the device (section 5.3). | 409 | n/a | n/a | n/a | n/a |
| `not_editable` | HA cannot edit the automation: it comes from a package or another file (section 5.17). | 409 | n/a | n/a | n/a | n/a |
| `peer_*` | A peer check refused an A2A call. The codes of design section 7.7. The A2A error format carries the code (section 5.5). | 403 | n/a | n/a | n/a | n/a |
| `egress_denied` | The egress proxy refused a request (section 10). It is the text of the answer of the proxy, not a channel error. | 403, and 429 for a limit | n/a | n/a | n/a | n/a |
| `ha_unavailable` | The HA connection is down. | 503 | n/a | n/a | 503 | `home_assistant_error` |
| `not_ready` | HA does not have the entity of an event output yet (section 5.3.2). | 503 | n/a | n/a | n/a | n/a |
| `entity_disabled` | A person disabled the entity of an event output in HA (section 5.3.2). | 409 | n/a | n/a | n/a | n/a |
| `delivery_unknown` | HA gave no answer to an event (section 5.3.2). Do not send it again when a second event does harm. | 504 | n/a | n/a | n/a | n/a |
| `radio_unavailable` | The radio store does not run: a broken store file at the start, or the app stops (section 5.12). | 503 | n/a | n/a | n/a | n/a |
| `upstream_error` | The provider or HA failed. | 502 | `api_error` | `api_error` | 500 | `home_assistant_error` |
| `maintenance` | The maintenance mode is on (section 22). No agent runs, and no model call starts. | 503 | `api_error`, `maintenance` | `overloaded_error` | n/a | n/a |
| `machine_busy` | The agent endpoint did not answer. Inbound only: A2A and port calls (section 7). | 503 | n/a | n/a | n/a | n/a |
| `peer_not_allowed`, `peer_off` on `/apis` | No link permits the call, or the receiver is off (section 5.15). | 403, 409 | n/a | n/a | n/a | n/a |
| `port_not_found` | The receiver has no `api` port with this name (section 5.15). | 404 | n/a | n/a | n/a | n/a |
| `port_closed` | The `api` port does not permit peers (section 5.15). | 403 | n/a | n/a | n/a | n/a |
| `port_down` | The port ended the connection with no answer (section 5.15). | 502 | n/a | n/a | n/a | n/a |
| `port_timeout` | The answer of the port did not start in 300 s (section 5.15). | 504 | n/a | n/a | n/a | n/a |
| `conflict` | The target is not in a state that permits the call: a final message, an answered question, an acked item, a decided request, an output with a new unit (sections 5.3, 5.7, 5.10). | 409 | n/a | n/a | n/a | n/a |
| `stopped` | The operator stopped the turn of the inbox item that the message names (section 5.7.6). Do not try again. | 409 | n/a | n/a | n/a | n/a |
| `inbox_full` | An inbox has too many waiting items (sections 5.7.6, 6). | 409 | n/a | n/a | n/a | n/a |
| `expired` | The target expired: a question past `expires_at`, an invocation past its deadline (sections 5.7, 7.1). | 409 | n/a | n/a | n/a | n/a |
| `request_not_allowed` | The kind or the content of a harness request is not allowed, for example the level `admin` (section 5.10). Or a model call has a field, a tool or media that the channel does not pass (section 5.1). | 403 | `permission_error` | `invalid_request_error` | n/a | n/a |

Rules:

- **No retry storm.** The OpenAI and Anthropic SDKs retry 408, 409, 429
  and each status of 500 or above, unless the response has
  `x-should-retry: false`. The channel sends `x-should-retry: false` with
  each refusal of the surface: `scope_denied`, `model_not_allowed`,
  `budget_spent`, `too_large` and `not_supported`. A budget refusal uses
  status 402, which no SDK retries. `rate_limited` sends `retry-after`
  and `retry-after-ms`, and no `x-should-retry` header.
- **Upstream errors.** An error of the provider passes through in the
  shape of its API family, with its status and its `retry-after`. The
  channel changes a numeric OpenRouter `code` into a text, so that the
  OpenAI shape holds.
- **Errors in a stream.** After the first byte of a stream, the status
  is already 200. The error then goes into the stream:
  - OpenAI chat completions: a data frame `{"error": {...}}` in the OpenAI
    shape.
  - OpenAI responses: an event of type `error` with `code` and
    `message`.
  - Anthropic messages: `event: error` with `data:` in the Anthropic
    shape. The channel keeps the `event:` line of each Anthropic frame,
    because the Anthropic SDK drops frames without it.
  - HA WebSocket subscription: the channel ends the subscription with a
    result message `success: false`. This also occurs when HA refuses the
    subscription after HA starts again.
- **The HA REST error body** is `{"message": "<text>", "code": "<code>"}`.
  HA Core sends `{"message": ...}` and adds the optional field `code`
  (`HomeAssistantView.json_message`, checked in HA Core 2026.10 by
  TASK-210.4). The code also goes into the text and into the header
  `Hagent-Error`.

## 5. Channel paths

`/hagent/bin/hagent-cli help` is the entry point for an agent: it lists a
command for each function of the channel (section 3.7). An agent can also
send HTTP requests to the paths.

Each row of the summary table has its own section below. "Scope" says
which check applies. "Budget" says whether the call pays.

| Path | Kind | Scope | Budget |
|---|---|---|---|
| `/llm/openai/v1/...`, `/llm/anthropic/v1/...` | native | `allowed_models`, harness model settings | yes: reserve, meter, settle |
| `/ha/api/...`, `/ha/api/websocket` | native | HA level and scope of design section 8 | no |
| `/directory/...` | hagent | none: each agent, names and notes only (section 5.18) | no |
| `/notes/...` | hagent | the right `tools.notes` of the definition (section 5.19) | no |
| `/config-files/...` | hagent | the right `tools.config_files` of the definition (section 5.20) | no |
| `/outputs/...` | hagent | the agent's own outputs and devices | no |
| `/inputs/...` | hagent | the agent's own managed inputs | no |
| `/self` | hagent | the agent itself | no |
| `/agents/...` | hagent | the `peers.send_to` list | no |
| `/a2a/<agent>/...` | native (A2A) | peer allowlists of both agents | the receiver pays its own turns |
| `/apis/...` | native (HTTP of the port) | peer allowlists of both agents, and the declaration of the port | no |
| `/ports/...` | hagent | the agent's own ports | no |
| `/people` | hagent | the ID and the name of each signed-in person | no |
| `/messages/...`, `/pins/...` | hagent | the agent's own chat | no |
| `/header/links` | hagent | the links in the header of the agent's own page (section 5.7.9) | no |
| `/rooms/...` | hagent | the rooms of the agent | the receiver of a mention or of news pays its own turns |
| `/inbox/...` | hagent | the agent's own inboxes | no |
| `/files/...` | hagent | the files of the agent's own chat | no (size limits) |
| `/versions/...`, `/backup` | hagent | the agent's own machine | no (disk cap) |
| `/requests/...` | hagent | the agent's own harness requests | no |
| `/shutdown`, `/shutdown/ready` | hagent | the planned stop, for the agent itself (section 5.16) | no |
| `/otel/v1/traces` | native (OTLP/HTTP) | the agent's own traces | no (size and rate limits) |
| `/radio/...` | hagent | the `radio` tool group of the definition | no (result limit) |

The paths `/ui/events`, `/ui/thread` and `/ui/pins` of the first spec go
with TASK-210.16. They answer `not_supported` after it.

The channel answers any other path with `not_supported`. Until the task
of a path is done, the path answers HTTP 501 with the code
`not_supported`, a message that names the task, and
`x-should-retry: false` (TASK-210.3). The channel sends
`x-should-retry: false` with each status of 500 or above, because the
SDKs retry such a status. This also covers faults that can pass, such as
`ha_unavailable` (503). That is intended: the SDKs retry at once in a
short loop, and the agent code decides when to try again.

**An agent that is off (TASK-292.12).** The machine needs time to stop: up to 30 s, or
longer when the stop fails. The channel does not wait for this. When the operator turns
the agent off or deletes it:

- Each new request gets the code `agent_off`. HA and the provider get nothing. The app
  reads the switch in the database for each request.
- The app ends the open requests of the agent at once: the HA WebSockets, the radio
  streams, the model calls and the long polls.
- `/otel/...` still takes the traces. They only record what the agent did.

### 5.1 Model APIs: `/llm/openai/v1/...` and `/llm/anthropic/v1/...`

**Subset.** Pydantic AI 2.80.0, `openai` 3.66.0 and `anthropic` 2.18.0
use these paths on their default path. The channel serves only these:

| Path | API | Request | Response |
|---|---|---|---|
| `POST /llm/openai/v1/chat/completions` | OpenAI chat completions | the OpenAI body | JSON, or SSE when `stream` is true |
| `POST /llm/openai/v1/responses` | OpenAI responses | the OpenAI body | JSON, or SSE when `stream` is true |
| `POST /llm/openai/v1/decisions` | OpenAI decisions | the OpenAI body | JSON |
| `POST /llm/anthropic/v1/messages` | Anthropic messages | the Anthropic body; any query string is ignored | JSON, or SSE when `stream` is true |
| `GET /llm/openai/v1/models` | OpenAI model list, with the field `decisions` | none | the models that the agent may use |

Out of the subset, with `not_supported`: token count paths, response
retrieve, cancel and compaction, files, batches, embeddings, images,
audio and the responses WebSocket. Each is behind an opt-in setting of
Pydantic AI, so a stock agent does not need it. The model list is cheap,
and other tools read it to check a key.

**Request rules.**

- The channel accepts a key in `Authorization: Bearer` or in
  `x-api-key`, and ignores it. It removes both headers and adds the
  upstream key of the surface.
- It passes `anthropic-version` through. Of `anthropic-beta`, it passes only the
  values of the list `ANTHROPIC_BETAS` in `providers/relay.py`. It drops each other
  value.
- It passes only the fields, the tools and the media of closed lists. See "Closed
  lists" below.
- `model` must name a model that the meter knows and that the setting
  `allowed_models` allows (TASK-157). The harness settings of the machine
  harness can narrow the list (ADR note of 2026-12-09 on per-harness
  settings). Else: `model_not_allowed`.
- A **reasoning effort** tells the model how much to think. The operator
  can limit it for an exact model key in `machine.effort_caps`. The relay
  reads the current definition for the agent of the socket on each call.
  It checks each supplied control before it reserves money or sends data.
  A cap does not grant permission.
- Each request to a capped model must name its effort. With no effort, the
  provider applies its default, for example `medium` or `high`. Each API
  has its own field, and the relay refuses the field of another API:

  | API | Provider | Field |
  |---|---|---|
  | Chat Completions | OpenAI | `reasoning_effort` |
  | Chat Completions | OpenRouter | `reasoning_effort`, `reasoning.effort`, `reasoning.max_tokens`, or `reasoning.enabled` set to false |
  | Responses | OpenAI | `reasoning.effort` |
  | Responses | OpenRouter | `reasoning.effort`, `reasoning.max_tokens`, or `reasoning.enabled` set to false |
  | Messages | Anthropic | `output_config.effort`, also when `thinking` is off or has a token budget |

- In increasing order, the caps are `minimal`, `low`, `medium` and
  `high`. The corresponding token limits are 1,024, 2,048, 10,000 and
  16,384. They apply to `reasoning.max_tokens` and to
  `thinking.budget_tokens`. The level `none` is below each cap. The relay
  refuses a higher, unknown or unbounded effort with HTTP 403
  `model_not_allowed`.
- **The check is closed.** On a capped model, the relay refuses each
  top-level field that `json_effort.py` does not know, and the text names the
  field. Its lists are the closed lists below, without the fields that can hide an
  effort. It also refuses an effort inside the conversation
  (`configuration_update`, or `output_config` in a message), the effort of a
  hosted tool, the reasoning mode `pro`, and a conversation that the provider
  holds (`previous_response_id`, `conversation`, `thread`). For OpenRouter it
  refuses `verbosity`, because OpenRouter sends it to an Anthropic model as the
  effort. A model with no cap has none of these rules.
- **A model with no effort** needs none: the OpenAI models before `gpt-5` that
  `effort_cap.py` lists, the Claude models that do not support effort, and a
  model with no reasoning in the OpenRouter list. A token budget must still fit
  the cap. A model that the app does not know counts as one with effort.
- **The cap `minimal`** means `low` for a model that has no `minimal`. Only the
  model catalogue can tell that a model has it, for example `openai/gpt-5-mini`.
- **Limit: a cap holds for one exact model key.** Another name of the same model
  has no cap, for example the dated name `openai/gpt-5.2-2025-12-11` or the
  OpenRouter key `openrouter/openai/gpt-5.2`. With the default list `*`, a
  program can use such a name. So a cap is sure only if `allowed_models` names
  exact keys and leaves out the other names.
- A cap has no effect for a model that `allowed_models` does not allow or that
  the app does not know. It does not stop a save of the definition. So the app
  does not report a typing error in the key of a cap. Only the management API
  can set or remove a cap. The Permissions panel shows the cap of each model
  that it lists.
- The surface routes the call to the provider and pins the upstream as
  for the other harnesses (design section 16).

**Decision calls (TASK-287).** A **decision model** answers typed questions about
some values with probabilities. Its path is `POST /llm/openai/v1/decisions`. The
body and the answer have the native form of the
[Decisions API of OpenAI](https://developers.openai.com/api/docs/guides/decisions).
The rules of this section apply, with these differences:

- **Models.** Only a decision model of the provider `openai` works, for example
  `openai/gpt-6-luna`. The setting `decision_models` can add more. Each other model
  gets `model_not_allowed`, also a normal chat model. The text names the models that
  work and that the agent can call.
- **Decision models of OpenRouter** (Jev) do not work on this path. OpenRouter has
  another endpoint for them, `/api/alpha/decisions`, with another form. The channel
  does not serve it, because it is an alpha version.
- **The model list.** Each entry of `GET /llm/openai/v1/models` has the field
  `decisions`. It is true for a model that can take a decision call. This field is
  not of OpenAI. The list also has a decision model that is not in the catalogue.
- **Effort.** The Decisions API has no field for the effort. So a decision call of a
  capped model needs none. The check is closed as for the other APIs: on a capped
  model, the relay refuses each top-level field that the reference of OpenAI does not
  list, for example `reasoning`.
- **Cost.** OpenAI does not charge the output of a decision. So the reservation has
  only the input. The input and the prompt cache have the normal rates of the model.
  The record of the call has the `call_type` `decision`.
- **The answer.** For all model calls without a stream, the app sends the bytes
  of the answer as they came. One answer has at
  most 16 MiB. The app reads the usage from it: in the JSON worker (section 18.6) when
  the answer has more than 16 KiB. A larger answer, or one with no place in the held
  bytes, gets `too_large`. When the reader detects invalid JSON, it gives
  `upstream_error`. In both cases the provider did the work and the call
  costs the estimate. If the JSON exceeds the value, depth or number limits
  of the reader, or the usage and provider fields exceed 64 KiB, the channel
  sends the original bytes and the meter uses the estimate.

**Budget rules.**

- The meter reserves the expected cost before the upstream call, as
  design section 17 says: the prompt with a cold cache, and the full
  output limit. A request without an output limit gets the limit that the
  app reserves (see "Output limit" below).
- **Prompt cache (TASK-210.37).** The channel sends the cache marks of a
  request to the provider. A write into the prompt cache can
  cost more than uncached input: for Anthropic 1.25 times for 5 minutes, and 2
  times for 1 hour. So the reservation counts the whole input as a write with
  the longest lifetime of the marks. A lifetime that the app does not know
  counts as 1 hour. For OpenAI GPT-5.6 and later, the reservation counts a
  write too, because these models cache with no mark. The cost counts uncached
  input, cache reads and cache writes at their own prices. When one Anthropic
  call writes with both lifetimes, each part has its own price.
- **A small rest of the budget (TASK-210.37).** The reservation of a call with
  marks for 1 hour can be larger than the budget of a whole day, also when the
  call fits with no cache. Such a call must not stop the agent for ever. So the
  channel checks the rest of each budget before it sends. When the call does not
  fit, it gives all marks the lifetime of 5 minutes. When this does not fit, it
  removes the marks. The channel changes nothing else in the request.
  - The agent sends one request and knows nothing of the change. The record of
    the call shows the lifetime that the provider got. The next call starts with
    the marks of the agent again.
  - The check stores no refusal, so no hold and no problem `budget_spent` come
    from it. When the call does not fit with no marks, the refusal is as for each
    other call.
  - Another call can take the rest between the check and the reservation. The
    channel then refuses. The hold has the price with no marks, so it does not
    stop the agent when a cheaper call fits.
  - The input of a tool call and a JSON schema can hold a key `cache_control`.
    This is data and no mark. The channel does not count or change it.
- The reservation counts against the daily budget of the agent and the
  installation budget. A refusal returns `budget_spent` before any byte
  goes to the provider. The text of the refusal starts with "daily budget of".
  It holds the amounts only for the own budget of the agent: what is
  spent and reserved, the budget, and what the call needs. For a budget of
  all machine agents, it holds no amount, because such an amount tells the costs of other agents. The
  operator sees the amounts in the UI.
- **No day can pay the call** (TASK-313). The object `error` then also has
  `"exceeds_daily_budget": true`, in the shape of each API family. The call needs more than the
  whole daily budget of the agent, also with the smallest output that the app can give it. The
  app compares the exact amounts. A refusal by the budget of all machine agents never has the
  flag.
- The meter settles the cost from the usage of the response. OpenRouter
  sends usage with each response, and with the last chunk of a stream.
  A stream that stops with no usage costs an estimate, at most the
  reservation (design section 18). An Anthropic stream names its input at its
  start. So after a stop, only the output is an estimate.
- **No operator turn.** The operator-turn exemption of design section 17
  does not apply. The app cannot tell from inside the machine whether a
  call serves the operator. So every model call of a machine stops at a
  spent budget. The operator raises the budget to continue.

**Error rules.** Section 4. A refusal never reaches the provider.

**Implementation (TASK-210.4).**

- The `model` field holds a model key: `<provider>/<model>`, the form of
  `allowed_models`. Examples: `openai/gpt-5.2`,
  `openrouter/anthropic/claude-sonnet-5.5`. A model ID without a provider
  prefix of the path goes to the default provider of the path: `openai`
  on `/llm/openai`, `anthropic` on `/llm/anthropic`. The channel sends the
  model ID without the prefix to the provider.
- `GET /llm/openai/v1/models` lists the model keys of the model catalogue
  that the machine harness allows, for each provider with a key.
- The `anthropic` provider is the direct Anthropic API of TASK-195. When
  the app has no Anthropic key, a call on `/llm/anthropic` gets
  `model_not_allowed`.
- An OpenRouter call gets the session ID and the upstream route of the
  other harnesses (design section 16) in its body. An upstream route that
  the agent sets wins. The OpenRouter body fields `models` (a model
  fallback list) and `route` can serve a model that `allowed_models` does
  not allow. The channel refuses a body with one of them
  (`model_not_allowed`).
- The reservation estimates input and output tokens. It counts 1 token
  for each 3 ASCII JSON characters in the text, also in a call with media.
  The relay uses the same image rules for direct OpenAI, Anthropic
  and OpenRouter calls. It reads the dimensions of inline PNG, JPEG, GIF
  and WebP images. It uses the maximum image estimate for the rule when
  the image header does not give a size.
  - OpenAI patch models count 32 by 32 pixel blocks of the resized image.
    The default, also for new models, uses a multiplier of 1.2 and limits
    of 256 patches for low detail, 2,500 for high detail and 30,000 for
    original or automatic detail. OpenAI tile models count a fixed base
    plus a charge per 512 by 512 pixel tile at high or automatic detail.
  - Claude counts 28 by 28 pixel blocks, up to 1,568 tokens for standard
    resolution and 4,784 for high resolution. The default is high resolution.
  - An inline PDF keeps the request text rate of 1 token per 3 base64
    characters. The relay has no quick, reliable way to estimate how
    much text the provider extracts. A small compressed PDF can expand
    to much more text. Reported usage corrects the estimate after the call.
  - A known context window caps the total input estimate. The estimate
    works without a known context window.
- **Output limit (TASK-292.44).** The output reservation uses the request limit
  (`max_tokens`, `max_completion_tokens` or `max_output_tokens`). A value that is
  not a whole number above 0 is refused. Only for Anthropic, `max_tokens: 0` passes: the
  call fills the prompt cache and makes no output, so the app reserves the input. When a request has no limit, the relay puts
  the limit that it reserves into the request. The provider then cannot make more
  output than the reservation has. The limit also counts the thinking of the model.
  - The relay tries 32,000, 16,000 and 8,000 tokens and then the setting
    `chat_max_output_tokens` (default 4,096). It takes the first one that fits the
    budgets. A step above the last one must fit two times, so that one call leaves
    room for other calls. A larger setting is the lowest limit.
  - No limit is above the maximum of the model. The daily OpenRouter list has this
    maximum (`top_provider.max_completion_tokens`), and `output_limits.py` has it for
    the older OpenAI models. The steps above the setting also stay in the rest of
    the context window.
  - The limit is above the token budget for the thinking in the request
    (`reasoning.max_tokens` or `thinking.budget_tokens`). When this budget is not below
    the maximum of the model, the relay refuses the call (`bad_request`), and the text
    names both numbers.
  - A decision call gets no limit, because its output costs nothing.
- The output reservation counts each answer that a chat request asks for (`n`).
- A direct OpenAI chat stream sends its usage only when the request sets
  `stream_options.include_usage`. The relay always sets it (TASK-292.44). When the
  program did not ask for it, the relay removes the usage chunk from the stream: the
  chunk with `usage` and an empty list `choices`. A
  stream without usage costs an estimate (design section 18). The relay
  counts the UTF-8 bytes of the streamed output (the text, the thinking
  text and the tool call arguments of each delta, also of each choice).
  The estimate is the input of the reservation plus 1 output token for
  each 4 bytes, at most the reservation. The same rule applies to a
  stream that the machine or the provider cuts before its usage, and to
  an Anthropic stream with `message_start` but no `message_delta`.
- An OpenAI Responses stream ends with `response.completed`,
  `response.incomplete` (for example at the output limit) or
  `response.failed`. The relay reads the usage of each one (TASK-210.36).
- A provider can send an error event in an open stream. The stream goes to the
  machine as it is. The record of the call has the status `error`, the text of
  the event, and the usage or the estimate. It also has the HTTP status that the
  same error has before a stream, when the code of the error gives one: a
  number, `context_length_exceeded` (400), or a quota code (429)
  (TASK-210.36). When a stream has more than one error event, the record has
  the first one with a code. An error event with no usage costs an estimate,
  also for a spent quota: the app cannot know what the provider bills, so the
  tries of a waiting item can use a part of the daily budget. An authentication
  error in an open stream reaches the machine with the part of the key that the
  provider shows, and the record of the app never has the full key.
- A provider reply with HTTP 401 or 403 can hold a part of the key. The
  machine gets `upstream_error` (502) in its place, with the message "the
  provider refused the key or the access of the app". Only the headers
  `content-type`, `retry-after`, `retry-after-ms`, `x-request-id`,
  `request-id`, `openai-processing-ms` and `x-should-retry` of a provider
  reply reach the machine.
- Another provider error passes with its status and its headers. The
  channel does not add `x-should-retry: false` to it, so the SDK retries
  a short fault (for example 500, 503 or the Anthropic 529). The errors
  of the channel itself (a refusal, the 502 of the key case, a reply that
  is not JSON) carry `x-should-retry: false`.
- **In-flight 402 (TASK-186).** OpenRouter can refuse a request with HTTP 402
  and the reason `in_flight_budget_exhausted`. The balance then cannot cover the
  other requests that still run. The same request can work after they end. No
  SDK retries a 402. So the channel sends the request again, before the machine
  gets a byte of the answer:
  - It waits for the `Retry-After` of the reply plus a random part of up to half
    of it. With no `Retry-After`, it waits for a backoff from 5 s.
  - It sends the request at most 8 times. All waits together are at most 120 s.
    A `Retry-After` or a backoff above the rest of this time ends the call at
    once. The channel does not make a backoff shorter.
  - The budget reservation stays during the waits. The call has one record, with
    the result of the last attempt.
  - The waits end when the program closes its connection, when the operator
    switches the agent off, or when the maintenance mode starts. A call that ends
    in a wait costs nothing.
  - After the last attempt, the machine gets the 402 with its `retry-after` and
    with `x-should-retry: false`. So an SDK adds no retries of its own. The
    message of the error starts with the reason, so the error of a turn names it.
  - Each retry and the end of the retries give a warning in the log.
  - Every other HTTP 402 passes at once.
  - The channel does not retry an error inside an open stream.
- The meter records each call with the purpose `machine`.
- **A call that breaks (TASK-292.2).** The connection to the provider can fail before
  the machine has a part of the answer. The machine then gets `upstream_error` (502)
  with `x-should-retry: false`, because a retry of the SDK would pay again. When the
  request had left the app, the provider can have done the work. So the call costs
  the estimate, which is the input of the reservation. A program that closes its
  connection before the answer starts causes the same cost. A connect error costs
  nothing, because no request left the app.
- **Time limits (TASK-292.2).** The read timeout of a stream is
  `chat_read_timeout_seconds` (default 120 s). It limits each gap between two parts.
  An unstreamed call sends nothing until its end, so its read timeout is the request
  limit of 900 s.

**Closed lists (TASK-292.1).** The provider reads each field of a request, and it
adds new fields at any time. So the relay passes only what `json_fields.py` lists.
It refuses each other request with HTTP 403 `request_not_allowed`, and the provider
gets no request. The operator can permit three kinds of provider tools for one agent
(see "Provider tools of an agent" below), so the table shows the rules for an agent
with no such permission. The text names the field, for example `tools[0]`. The SDK of the
agent puts this text into its error. The default agent shows it in the span of the
model call and as the cause of the item that waits.

A **provider tool** is a tool that the provider runs, for example a web search. The
provider can then connect to a host that the request names. The egress list of the
machine does not see this connection. For the permitted kinds `mcp` and `media_url`,
the relay checks the host of the request against this list. For `web_search` it does
not: the provider selects the pages.

| Part of a request | What passes | What the relay refuses |
|---|---|---|
| Top-level fields | The list of the surface | Each other field, also with the value `null` |
| Tools | `function`, `custom`, and the tools that the program runs: `apply_patch`, `local_shell`, `shell` with the environment `local`, `computer`, and the bash, text editor, memory, computer and browser tools of Anthropic. Also `tool_search` with `execution: "client"`, and the tool search of Anthropic (see below). | Each other type, for example `web_search`, `web_fetch`, `code_interpreter`, `code_execution`, `image_generation`, `file_search`, `tool_search` that the provider runs, `mcp`, `mcp_toolset` and `openrouter:*` |
| Other ways to a provider tool | Nothing | `web_search_options`, `plugins`, `container`, `mcp_servers`, and a model that searches in each call (`:online`, `perplexity/*`, and the search and research models of OpenAI) |
| Media | Data in the request: a data URL or base64 | A URL, and a file ID |
| Content | The part types and the item types of the list | Each other type, for example `item_reference` and `compaction_trigger` |
| Data that the provider holds | Nothing: the account of the app is the same for each agent | `previous_response_id`, `conversation`, `prompt`, `thread` |
| Price | `service_tier` as `auto` or `default` (Anthropic: `auto` or `standard_only`), `speed` as `standard`, `inference_geo` as `global` | Each other value, for example `priority`, `flex`, `fast` and `us`. The price table does not have these prices. |
| Audio | Audio input on OpenRouter, which reports the cost | Audio output, and audio input on OpenAI: the price table has no audio price |
| Work that the usage does not count, or that comes later | `context_management` of Anthropic that removes old tool results or old thinking | `background`, a compaction by the provider, `fallbacks`, the reasoning mode `pro` |

- A field of the list with a value that asks for nothing passes, for example
  `background: false`, `mcp_servers: []` or `previous_response_id: null`.
- The arguments of a tool call, a JSON schema and the past work of a provider tool in
  the history are data. The relay checks only the files in such a record, for example
  the document in a `web_fetch_tool_result`: the provider reads the file again, so the
  media rules apply. The URL of the record itself only says where the answer came from.
- **The tier of OpenAI.** In a chat or a Responses call to OpenAI, the relay always
  sends `service_tier: default`, the standard price. Without the field, or with `auto`,
  OpenAI takes the tier of the project of the operator. That tier can have a higher
  price, and the price table does not have it.
- **Tool search.** This tool finds the tools that the model needs, so that a request
  can have many tools. The relay passes the one of Anthropic (`tool_search_tool_*`),
  although Anthropic runs it. The documents of Anthropic say that it searches only the
  tools of the request, in memory. They also say that it is not metered, and that a tool
  that it loads counts as input tokens. So it uses no host and its price is known. The
  documents of OpenAI do not give the cost of a search that OpenAI runs. OpenRouter runs
  more than one model turn for it. So there, only a search that the program runs passes.
- **A model that searches the web in each call** is not in the model list of the agent.
  When it is the saved model of the agent, `/self` keeps it and says why it is blocked.
- A cache breakpoint of OpenAI must have the lifetime `30m`. The reservation reads
  only the lifetime of the request.
- The lists come from the request types of the SDKs, the references of the providers,
  and the requests that real programs send: the default agent, Codex CLI, Claude Code
  and pi. `tests/fixtures/relay_requests.json` has the shapes of these requests. An
  SDK update with a new field fails a test, and the field then needs a decision.
- **Coding programs in a machine.** Codex sends the tool `web_search` by default for
  some models. Set `web_search = "disabled"` in its `config.toml`. Do not use its
  fast mode: it sends `service_tier: priority`. In Claude Code, forbid the tool
  `WebSearch`, and do not use the fast mode. The web search of both works when the
  operator permits `web_search` for the agent.

**Provider tools of an agent (TASK-293.5).** The definition field
`machine.provider_tools` lists the kinds of provider tools that the agent can use. It
is empty by default, so each agent is closed. Only a person changes it, in the
Permissions panel or in the management API. The relay reads the list and the egress
list at each call. The refusal of a kind that is not in the list names the field of the
request and the kind that the operator can permit. `GET /self` and `permissions.json`
show the list. A change of it wakes the agent.

| Kind | What the relay then passes | Condition | Cost |
|---|---|---|---|
| `web_search` | `web_search` on the Responses API of OpenAI, `web_search_*` of Anthropic, and `openrouter:web_search` | One time in the list `tools` of the request, at most 10 searches in one call | $0.01 for each search on OpenAI and Anthropic. OpenRouter reports the cost. |
| `mcp` | A remote MCP server: the tool `mcp` with `server_url` on the Responses API of OpenAI, and `mcp_servers` of Anthropic with its `anthropic-beta` value | The host is on the egress list with the port 443, and the URL starts with `https://` | OpenAI documents no fee. The price list of Anthropic has none. The tokens count. |
| `media_url` | An image or a file that the provider loads from a URL | As for `mcp` | The tokens count. |

- **The egress proxy does not see these connections.** The provider makes them, from its
  own network. The relay checks the host in the request. It cannot check a redirect of
  that host. With `web_search`, the provider can open each public page that its search
  finds, also when the page is not on the egress list.
- **The limit of the searches.** The relay sets it in the request: `max_uses` for
  Anthropic, and `max_tool_calls` for OpenAI and OpenRouter. A lower limit of the
  program stays, and the reservation uses it. `max_tool_calls` counts each tool that the
  provider runs. For OpenRouter the relay also sets `parameters.max_uses`.
- **The engine of OpenRouter.** The relay passes `exa`, `parallel` and `perplexity`: they
  stop at `max_uses`, and they have a known highest price. Without an engine, or with
  `auto`, the relay sets `exa`, because OpenRouter can select a search with no limit.
  It refuses `native`, `firecrawl`, `x_search`, `allow_uncapped_native` and each
  parameter that it does not know.
- **The reservation** has the fee of each search that the call can make. For OpenRouter
  it uses $0.03, the highest fee of the permitted engines with 25 results. An image by URL counts
  as the largest one of the model. The reservation does not have the tokens of the
  search results, of an MCP server or of a file by URL: the app knows them only after
  the call. So the cost of one call can pass its reservation by these tokens.
- **The record of a call** has the count of the searches (`web_searches`), and its cost
  has their fee. Anthropic and OpenRouter give the count. For OpenAI the relay counts the
  search items of the answer. For a large answer without a stream, the JSON worker
  counts the items and returns only their count with the usage and provider. An
  item that opens a page or looks in a page has no
  documented fee. When the usage is not known, the searches that the stream showed
  count. With no stream, each search that the call could make counts. This also
  applies when the answer exceeds 16 MiB. When OpenRouter
  gives no cost for a call with searches, the call costs its reservation.
- **What stays closed for each agent**, because the app does not know its price or
  cannot count its use: each other provider tool, `web_search_preview` (it has two
  prices), the web search with `gpt-4o-mini` and `gpt-4.1-mini` (the results have a
  fixed price that the usage may not show), a model that searches in each call, the
  engines `native` (some providers have no limit for the searches) and `firecrawl` (a
  price for each result) of OpenRouter, an MCP server by connector or tunnel, and an MCP server on OpenRouter.

### 5.2 HA APIs: `/ha/api/...` and `/ha/api/websocket`

HA client libraries append `/api/...` and `/api/websocket` to their
base URL. With the base `http://127.0.0.1:3180/ha`, the paths are
`/ha/api/...` and `/ha/api/websocket`. This changes the path
`/ha/websocket` of the ADR (section 15).

**Subset.** The research read the HA calls of `homeassistant-api` 6.2.0,
`hass-client` 1.4.1, AppDaemon 4.5.16 and the Node-RED HA nodes 0.85.2
(through `home-assistant-js-websocket` 9.10.0). The subset covers the
calls that these libraries make to read states, stream events, call
services and read history.

REST:

| Path | Response | Scope rule |
|---|---|---|
| `GET /ha/api/` | `{"message": "API running."}` | none |
| `GET /ha/api/config` | The HA config object, with a reduced field set (below). | none |
| `GET /ha/api/states` | The states of the entities in the read scope. `last_reported` moves on a report of the same value only with the setting `true_last_reported` (`docs/api.md`, "HA state times"). | filter |
| `GET /ha/api/states/<entity_id>` | One state. | read scope, else `not_found` |
| `GET /ha/api/services` | The services that the agent may call, with the `response` field of each. | filter |
| `POST /ha/api/services/<domain>/<service>[?return_response]` | The HA response. | the full service check of design section 8 |
| `GET /ha/api/history/period/<time>` | History of the entities in the read scope. A request without `filter_entity_id` gets the read scope. The app reads HA in pages; above 4 MiB of HA frames the answer is HTTP 413 (design section 6, TASK-188). | filter |
| `GET /ha/api/logbook/<time>` | Logbook entries of the entities in the read scope. Entries without an entity are left out. HA gets the entities of the read scope as a filter, unless the scope has all entities. The filter holds the entities that HA has now and the entities that the scope lists by ID. With a filter, HA reads only the events of the integrations of those entities. So an event of another integration that names an entity in the scope (for example a voice assistant command) is not in the answer. The app reads HA in pages, with the same limit as the history. | filter |

WebSocket (`/ha/api/websocket`):

| Command | Response | Scope rule |
|---|---|---|
| handshake: `auth_required`, `auth`, `auth_ok` | The channel accepts any `access_token`. | identity from the host endpoint |
| `supported_features` | Result `null`. The channel accepts `coalesce_messages` and then may send arrays of messages in one frame. | none |
| `ping` | `pong`. WebSocket ping frames also get an answer. | none |
| `get_config` | As `GET /ha/api/config`. | none |
| `get_states` | As `GET /ha/api/states`. | filter |
| `get_services` | As `GET /ha/api/services`. | filter |
| `call_service` (with `return_response`) | `{"context", "response"?}` | the full service check |
| `subscribe_events` (with or without `event_type`) | Events. `invalid_format` for an `event_type` that is not a text, and for `state_reported`: HA refuses it. | each event is filtered (below) |
| `subscribe_entities` | State changes in the compressed HA form. | filter |
| `unsubscribe_events` | Result. | own subscriptions only |
| `config/entity_registry/list`, `config/device_registry/list`, `config/area_registry/list` | The registry entries. | entities in the read scope, and the devices and areas of those entities |
| `recorder/statistics_during_period` (TASK-241.3) | The HA long-term statistics: one list of rows for each statistic ID, as `ha.get_statistics` of the code harness gives them. | each ID in the read scope, else the whole command is refused (below) |

Out of the subset, with `not_supported` (REST) or `unknown_command`
(WebSocket):

- `POST` and `DELETE` on `/api/states/<id>`, `/api/events/<type>` and
  `fire_event`: they write state or events without the service check.
- `/api/template`, `render_template` and `subscribe_trigger`: a template
  or a trigger can read any entity, so it passes the scope.
- `config/check_config`, `error_log`, `camera_proxy`, `intent`, the
  stream paths, `calendars`, registry updates and `config_entries/*`.
  They need admin rights or they show data outside the scope.
- The WebSocket history command: no common library uses it, and the
  REST history covers the need.

**Scope rules.**

- The read scope is the scope of design section 8: the `read` or
  `control` scope, plus the inputs and the outputs of the agent.
- A list or a stream holds only items in the read scope. A read of one
  item outside it returns `not_found`, so the reply does not confirm that
  the entity exists.
- `subscribe_events` passes an event only when each entity ID that it
  names (in `data.entity_id`, `data.new_state` and `data.old_state`) is
  in the read scope. An event that names no entity passes only for the
  event types `homeassistant_started`, `homeassistant_stop` and
  `core_config_updated`. The filter applies to each event, also after a
  scope change.
- `call_service` gets every rule of design section 8: resolved targets,
  service data, indirect services, declared services, other domains and
  response-only services.
- `get_config` and `/api/config` leave out the home location (latitude,
  longitude, elevation), the URLs and the allowlists of the HA config.
  They keep the version, the units, the time zone, the language and the
  currency.
- At the HA level `none`, each HA path except the handshake, `/ha/api/`,
  config and `ping` returns `scope_denied`.
- At the HA level `admin`, the filters do not apply and each service is
  allowed. The subset stays the same: the channel adds no command for
  `admin`. A later task can add the admin commands that a machine agent
  needs.
- The audit log records each call with the origin `machine`, also reads,
  as for the origin `code` (design section 8, "Audit"). A write to HA
  gets its row before it runs.

**Budget.** HA calls do not pay. The runaway limits of section 6 apply.

**Implementation (TASK-210.4).**

- Service calls go through the tool executor (`ha.call_service`) with the
  origin `machine`. So the agent can call a service on a control target,
  as design section 8 permits. Reads need a read or control target, or
  `admin`.
- `POST /ha/api/services/...` answers `[]`, or
  `{"changed_states": [], "service_response": ...}` with
  `return_response`. The channel does not collect the changed states.
  The REST body holds the target keys (`entity_id`, `device_id`,
  `area_id`, `floor_id`, `label_id`) and the service data together. The
  channel splits them before the scope check.
- `GET /ha/api/services` lists a service in one of two cases
  (TASK-248.1):
  - `services` permits it, and its domain is a domain of the control
    scope (a domain, or the domain of a control entity).
  - It can take the read path. That is, it is response-only and not
    indirect, it is in the built-in data-only list or `allow` names it
    exactly, and the agent has a read target. An agent with no control
    target needs no more. An agent with a control target also needs
    `services` to permit it.
- `subscribe_entities` sends the first states as `a` (add), then each
  change of an entity in the scope as `a` with the full new state, or as
  `r` (remove). It sends no `c` (diff) messages. An optional
  `entity_ids` list narrows it.
- The scope check of an event uses a cached scope. A definition change
  of the agent clears the cache at once. The cache also ends after 5 s
  and after a registry reload. A registry event does not end it: the app
  only takes the entries in doubt out of the cached scope.
- **Events that wait (TASK-277).** Design section 8 ("Registry data that
  changes") defines *in doubt* and *stale*. While an entity is in doubt or
  the registries are stale, the app cannot decide on some events. It keeps
  these events and checks them again each 0.5 s. Of the states of one entity
  it keeps only the newest event. So the machine gets the current state when
  the doubt ends, and no event when the entity left the scope. The first
  states of `subscribe_entities` leave out an entity in doubt. It comes later
  as `a`. When more than 10,000 events wait on one connection, the channel
  ends the subscriptions as for a slow reader. An event outside the
  `entity_ids` of its subscription does not count.
- **The check comes last.** The channel checks each event under the send
  lock, just before it writes it. An event that waited behind a slow socket
  gets no old permission. When an entity of `subscribe_entities` left the scope,
  its next event becomes one `r`.
- **A lost connection to HA.** No event from before the loss goes out after
  it. `subscribe_entities` gets all present states again as `a`, and `r` for
  each entity that is gone or out of the scope. This comes when the app has
  the states and the registries again. `subscribe_events` has no such
  list. If events of it waited, the subscription ends with the error
  `home_assistant_error`, and the text says to subscribe again. If no
  event waited, it goes on. HA does not send the events of the time without a
  connection.
- **Reads.** The app takes the scope after the audit write and before each
  command to HA. A new page of a long read is a new command. If the scope does
  not permit the request any more, the read returns 503 `ha_unavailable`. The
  audit row has the result of the read.
- **The last check of a large answer (TASK-188).** Large answers are the lists of
  states, services and registry entries, the history, the logbook and the
  statistics. A thread makes the text of such an answer. So the app waits after it
  took the data, and the access can end in this time.
  - The app resolves the scope again after its last wait, directly before it writes
    the answer. It asks one question: does the scope of now permit each entity,
    device, area and service that the answer holds? Then the answer leaves. This is
    the same for REST and WebSocket.
  - Another change does not matter: an edit of the definition that keeps the access,
    or a change of another entity in HA.
  - If the access to a part ended, the app makes the answer one time again from the
    data that it has. A list then leaves the part out. A request that names an
    entity without access returns 503 `ha_unavailable`. The second loss in one
    request also returns 503.
  - HA gets no command for the check or for the second answer. The request has one
    audit row. The row is about the read of HA. It does not say that the app left
    out a part or dropped the answer.
  - The WebSocket has no compression, because the library compresses a large
    message in a thread after the check.
- **Registry lists.** All parts of one answer come from one registry view. If
  HA changes the registries during the read, the app reads again, 5 times at
  most. Then the read returns 503 `ha_unavailable` with "try again in a few
  seconds".
- A read of one entity in doubt returns 503 `ha_unavailable` with "try again
  in a few seconds", not `not_found`. A list leaves the entity out.
- The app shares one HA subscription for each event type. Each channel
  connection has its own event queue and access checks. Each subscription
  ID must be free on that connection. The channel returns `invalid_format`
  if the ID is in use.
- A machine whose reader is too slow loses its subscriptions when more
  than 2000 events wait on one connection. The channel ends each
  subscription of the connection with a result message with `success:
  false` and the code `home_assistant_error`, and logs one warning.
- **Statistics (TASK-241.3).** HA long-term statistics are the mean, the
  minimum, the maximum and the sum of an entity for each period. The HA
  recorder keeps them longer than the history. HA has no REST path for them,
  so the channel takes only the WebSocket command. The command has the
  rules of `ha.get_statistics` of the code harness:
  - `statistic_ids`: 1 to 50 entity IDs. An external statistic ID (with a
    colon) is refused.
  - `start_time`, an optional `end_time`, and `period` (`5minute`, `hour`
    (the default), `day`, `week` or `month`).
  - The channel refuses each other key, also `types` and `units`, with
    `invalid_format`. So the answer always has the form of the code
    harness.
  - One ID outside the read scope refuses the whole command with
    `unauthorized` (`scope_denied`), and HA gets no command. This is the
    rule of the code harness (`check_read`), not the filter of the
    history. An unknown entity is outside the scope too. The audit log
    records the refusal.
  - The answer holds only the asked IDs. The app reads HA in pages, with
    the limit of the history (`too_large` above it).
  - A paged read can send up to 256 HA commands. So each statistics read
    runs in a task of its own. The other commands of the connection do not
    wait for it, and their results can come first. HA also answers by
    `id`, in any order. At most 2 statistics reads run at the same time on
    one connection. The channel refuses a third with `rate_limited`
    (`home_assistant_error`).
  - One read stops after 60 s with `upstream_error`
    (`home_assistant_error`). A client must wait longer, for example 75 s, so
    that it gets the error of the channel.
- A message whose `type` is not a text gets `invalid_format`, as in HA.
  The connection stays open.
- An HA failure in a subscribe command (for example while HA reconnects)
  is a result message with `success: false` and the code
  `home_assistant_error`. The connection stays open.
- The result of a subscribe command comes before the first event of the
  subscription, as in HA.
- `GET /ha/api/history/period` and `GET /ha/api/logbook` without a time
  start one day ago, as in HA.
- A logbook row of an entity in the scope can name its cause: another
  entity, a service or a user (the `context_*` keys). The keys stay only
  when the cause is an entity in the read scope. `context_user_id` never
  stays.
- The audit log records each REST call and each WebSocket command (not
  each event) with the origin `machine`. A permitted read gets the
  `code_read` flag, so the record retention
  (`agents/record_retention.py`) deletes it on time.
- The table stores the origin `machine` as the flag column
  `tool_audit.machine` with the column `origin` NULL. A change of the
  CHECK of `origin` rewrites the whole table and grows the WAL by about
  the table size. The flag column costs one read of the table at the
  migration and no write. The API shows `origin: "machine"`.

### 5.3 Outputs: `/outputs/...`

The output model of ADR 2026-11-26 and design section 11, with the same
rules: own outputs only, at most `guardrails.max_outputs`, the outputs
allowlist of the guardrails, at most `guardrails.max_output_changes` value
changes in 60 s, the 1 MiB bound and managed devices. A **managed output** is an HA entity that the agent
defines. A **managed device** is an HA device that groups such outputs.

The routes use the store of the `self` tools and of `output.set`
(`outputs/component.py`, TASK-241.4). So a machine agent and a code agent
get the same checks. The agent comes from the socket (section 3.1). The
path names a key only. A key of another agent is an unknown key, so no
call reaches the output of another agent. Each change publishes the
change event `outputs`, and the link sends the agent snapshot with the
new value to HA (`docs/link.md`, "Managed outputs").

| Request | Body | Response |
|---|---|---|
| `GET /outputs` | none | `{"outputs": [<output>], "devices": [<device>], "names_can_be_old": false}` |
| `PUT /outputs/<key>` | the output spec: `name`, `platform`, `icon`, `device` and the options of the platform (`docs/ha-entities.md`) | `201` or `200` with `<output>` |
| `DELETE /outputs/<key>` | none | `204` |
| `POST /outputs/<key>/value` | `{"value": <value>, "attributes": {...}, "last_reset": "<time>"}`, or `{"available": false}` (an `event` and an `image` also take `true`) | `200` with `{"changed": true or false, "value_at": "<time>", "context_id": "<id>"}` |
| `POST /outputs/values` | `{"values": {"<key>": <value>}, "attributes": {"<key>": {...}}}` | `200` with `{"changed": ["<key>"], "confirmed": ["<key>"], "value_at": "<time>", "context_id": "<id>"}` |
| `PUT /outputs/<key>/image` | the bytes of the image | `200` with `{"changed", "value", "value_at", "context_id"}` |
| `PUT /outputs/devices/<key>` | the device spec: `name`, `suggested_area`, `model`, `manufacturer`, `model_id`, `sw_version`, `hw_version`, `serial_number`, `configuration_url` | `201` or `200` with `<device>` |
| `DELETE /outputs/devices/<key>` | none | `204`, or `device_in_use` |

- `<output>` has the fields of `docs/link.md`, "Managed outputs".
  `<device>` has the fields of `docs/link.md`, "Managed devices": `key`,
  `name`, `suggested_area` and `model`, and the other fields that the agent set.
- In the list, each output also has `entity_id` and `friendly_name`: the ID and
  the name that HA uses now (TASK-289). A person can change both in HA. Both are
  `null` until HA has the entity. A disabled output has its ID. `names_can_be_old`
  is `true` when the app cannot know if they are current, for example in an HA
  outage. The list of the inputs has the same fields.
- The path holds the key. A body may leave out `key`. A body `key` that
  is not the key of the path fails.
- `PUT` makes the output or the device (`201`), or changes it (`200`).
  The same spec again changes nothing and sends nothing to HA. So an
  agent can send its specs at each start. `key` and `platform` cannot
  change.
- `attributes` is optional. A write without it clears the attributes.
- `changed` is `false` for a confirmation: the same value and the same
  attributes. A confirmation does not count against the bound of 120
  changes. `value_at` is the time of this write, also for a confirmation.
- `POST /outputs/values` writes the values of many outputs in one
  transaction, as `output.set` of the code harness does. When one key,
  one value or the rate bound fails, the write stores nothing. Each key of
  `attributes` needs a value in `values`. `changed` and `confirmed` list
  the keys.
- `{"available": false}` makes the entity unavailable until the next write. An `event`
  and an `image` keep their last value. `{"available": true}` alone makes them
  available again with no new event and no new image.
- `event` and `image` outputs have rules of their own (section 5.3.2).
- `context_id` is the HA context ID of the write. The state change of each
  changed output carries it. A confirmation sends nothing to HA. A program
  can compare the ID with later state changes and so find its own writes.

The errors are the codes of the output tools, in the shape of section 4:

| Code | When |
|---|---|
| `bad_request` | A key, a spec, a value or attributes do not pass the check. A spec names a device that the agent does not have. A `PUT` changes `key` or `platform`. The guardrails refuse a new output: `guardrails.max_outputs`, or the outputs allowlist (`guardrails.output_keys`, `guardrails.output_platforms`). The agent has 50 devices. The message names the limit. |
| `not_found` | The agent has no output or no device with this key. |
| `rate_limited` | The write passes the bound of `guardrails.max_output_changes` value changes in 60 s (default 120). It stores nothing. `retry_after` is the wait in whole seconds until the oldest change leaves the window (at least 1). It is 60 when the store gives no wait. |
| `outputs_too_large` | The change makes the outputs list of the link larger than 1 MiB. |
| `conflict` | The unit of the output changed while the app handled a write to `/outputs/<key>/value` (TASK-282). The write stores nothing. Send the value in the new unit. |
| `upstream_error` | The disk of the app did not take an image, for example because it is full. The old image stays. |
| `device_in_use` | An output or an input still names the device. Move or delete them first. |
| `too_large` | An image has more than 4 MiB, or all images of the agent have more than 32 MiB. |
| `ha_unavailable`, `not_ready`, `entity_disabled`, `delivery_unknown` | HA did not take an event (section 5.3.2). |

#### 5.3.1 Inputs: `/inputs/...`

TASK-271. A **managed input** is an HA entity that the agent defines, and that
a person, an automation or a dashboard changes in HA. An output shows a value
of the agent to people. An input takes a value from people. The change becomes
an item in an inbox of the agent (section 5.7.6).

| Request | Body | Response |
|---|---|---|
| `GET /inputs` | none | `{"inputs": [<input>], "names_can_be_old": false}` |
| `PUT /inputs/<key>` | the input spec (below) | `201` or `200` with `<input>` |
| `DELETE /inputs/<key>` | none | `204` |
| `POST /inputs/<key>/value` | `{"value": <value>, "expected_value_at": "<time or null>"}` | `200` with `{"changed": true or false, "value": <value>, "value_at": "<time>", "context_id": "<id>"}` |
| `POST /inputs/<key>/items` | a to-do item: `summary`, `status`, `due`, `description` | `201` with `{"item": <item>, "value_at": "<time>"}` |
| `PATCH /inputs/<key>/items/<uid>` | the fields that change | `200` with `{"item": <item>, "value_at": "<time>"}` |
| `DELETE /inputs/<key>/items/<uid>` | none | `204` |

The input spec (`docs/ha-entities.md` lists each option):

| Field | Platform | Rules |
|---|---|---|
| `name` | all | Required. The rules of an output name. |
| `platform` | all | Required. `button`, `select`, `number`, `text`, `switch`, `date`, `time`, `datetime`, `climate`, `fan`, `light` or `todo`. Section 5.3.2 has the rules of the last four. |
| `entity_category` | all | `config` or `diagnostic`. |
| `enabled_default`, `visible_default` | all | Whether HA enables and shows the entity when it first registers it. |
| `attribution`, `assumed_state` | all | The options of HA with these names. |
| `icon` | all | An `mdi:` icon. |
| `device` | all | The key of a managed device of the agent. Default: the agent device. |
| `inbox` | all | The inbox that gets each change. Default: `default`. |
| `device_class` | `button`, `switch`, `number` | `identify`, `restart` or `update` for a button. `outlet` or `switch` for a switch. An HA number class that permits `unit` for a number. |
| `options` | `select` | Required. The permitted texts. The rules of the options of an output. |
| `min`, `max` | `number`, `text` | Required for a number: the range. For a text: the range of its length, 0 to 255 characters, default 0 and 100. |
| `step` | `number` | Default 1. HA uses it. The app does not check a value against it. |
| `unit`, `mode` | `number` | The unit, and the HA display mode: `auto` (default), `box` or `slider`. |
| `mode`, `pattern` | `text` | `text` or `password`, and a pattern for the full text. `docs/link.md` gives its small grammar. |
| `initial` | all but `button`, `climate`, `fan`, `light`, `todo` and a password | The value before the first change. Default: no value, and HA shows `unknown`. |

- `<input>` has the fields of `docs/link.md`, "Managed inputs". It also has
  `inbox`, `initial`, `user_name`, `unique_id`, `created_at` and `updated_at`.
  `user_id` and `user_name` name the HA user of the last change, or are `null`.
- `PUT` makes the input or changes it. The same spec again changes nothing and
  keeps the value. So an agent can send its specs at each start. `key` and
  `platform` cannot change. A new spec keeps the value when it permits the
  value. Else the input gets `initial` again. A new `unit` of a number does the same.
- `POST /inputs/<key>/value` sets the value from the agent. It makes no inbox
  item, so an agent gets no item for its own change. A button has no value
  (`bad_request`).
- The agent ID comes from the socket. A key of another agent is an unknown key
  (`not_found`).
- `DELETE` leaves the items that wait in an inbox.
- `expected_value_at` is the `value_at` of the last read. When the input has another
  one now, the write fails with `conflict` and changes nothing.
- The errors are the codes of section 5.3. `outputs_too_large` counts the
  inputs list of the link on its own.

Limits:

- `guardrails.max_outputs` counts the outputs and the inputs together. The
  outputs allowlist also applies to the key and the platform of an input.
- `guardrails.max_output_changes` bounds the changes from HA in 60 s. It also
  bounds the values that the agent sets with this route in 60 s. Each has a
  count of its own, apart from the count of the outputs. So a person who moves
  a slider cannot stop the output writes of the agent.

Who can change an input: **any HA user who can use the entity**, also a user
who is not an administrator. The item names the user, so an agent can check
the person. An input gives the agent no right in HA. The value and the name of
the user are data, not instructions.

A change does not get lost with no sign. The app checks the agent, the value,
the rate and the room of the inbox before it takes a change. It then waits until
the item is in the inbox. When the item does not get there, the old value comes
back and HA shows an error to the person. This wait is at most 5 s. After it, the
change waits in the queue of the router, which survives a restart of the app.
The rule `replace_oldest` of `concurrency` replaces no such item.

The changes of inputs have a limit of their own: 200 changes wait for one agent, in all
its inboxes together. They do not count against `concurrency.max_unanswered` or the limit
of 1000 items of an inbox. So a person can tick many items of a list before the agent
reads, and other work does not take this room. At the limit, HA shows an error and
keeps the old value. A change that merges into a waiting item needs no room.

The database backup of the app holds the inputs and their values. An export, a
copy or a revert of the machine holds none, as for the outputs: the agent sends
its specs at its next start. The delete of the agent deletes its inputs.

The operator sees the inputs on the /outputs panel. The operator can delete one
with `DELETE api/agents/{id}/inputs/{key}`.

#### 5.3.2 Kinds with rules of their own

TASK-272. ADR 2026-12-26 gives the reasons.

**Climate and fan inputs.** The value is an object. A **patch** is an object with only
the fields that change. HA and the agent both send patches, and the app applies each
one to the current value. So a change of the preset keeps the temperature. A report of
the agent, for example `{"current_temperature": 20.5}`, never changes a target that a
person set. Only the agent can write `current_temperature`, `current_humidity` and
`hvac_action`. `value` of the inbox item is the full new value, and `changes` has the
fields that changed. When items merge, `changes` names the fields of all of them. Each
value in `changes` is the one in `value`, and a field that `value` does not have goes
away. A change of an input that the agent deleted and made again never merges with a
change of the old input.

**Light inputs.** TASK-275. The value and the patch follow the rules of a climate and a
fan. `docs/link.md`, "The light of revision 22", has the fields. An example:

```json
{"key": "lamp", "platform": "light",
 "value": {"on": true, "brightness": 128, "color_mode": "color_temp",
           "color_temp_kelvin": 2700, "hs_color": null, "effect": null},
 "changes": {"on": true, "color_mode": "color_temp", "color_temp_kelvin": 2700},
 "action": {"transition": 2.5}}
```

- Off keeps the brightness, the colour and the effect in the value. When the light goes
  on again, `value` has the look that the agent must show.
- `action` is there when a person asked for a transition (in seconds) or a flash (`short`
  or `long`). Do it one time. It is no state, so `GET /inputs` does not have it.
- `changes` is empty for a flash with no other change.
- When changes merge, the newest flash stays. The transition is the one of the newest
  change of the value, or there is none. The transition of a flash with no other change
  counts only when no change of the value waits.
- After the agent makes a light, it writes a brightness and a colour, for example
  `{"value": {"on": false, "brightness": 255, "color_temp_kelvin": 2700}}`. A **scene** of HA
  saves the states of entities and restores them later. It cannot restore a light that
  was on with no known colour: HA then sends no command.
- When a new spec has another range of the colour temperature, the value moves to the
  nearest limit.
- The agent writes what the lamp really does with `POST /inputs/<key>/value`, for example
  `{"value": {"on": false}}`. It gets no item for its own write.
- There is no light output, because HA has no light without a control.

**To-do list inputs.** Each change of a person is one inbox item. It has `op`
(`create`, `update`, `delete` or `move`) and the items of the change, and never the
full list. Such items do not merge. The agent changes one item with the routes
`/inputs/<key>/items`. A write of the full list replaces all items, so it needs
`expected_value_at`. When a person added an item since that read, the write fails with
`conflict`. The agent then reads the list again.

**Password texts.** An input with the `mode` `password` gives its value to the agent
only: in the inbox item and in `GET /inputs`. The management API, the chat and the
traces show `value: null` and `value_set`. The value is plain text in the database, in
its backup and on the link.

Home Assistant does not keep such a text secret. The mode hides only the characters in
the text field. The state of the entity and its history in HA hold the text. When HA
2026.10 refuses a text, for example one that is too long, its error message holds the
text too. So do not use this input for a password that must stay secret from the users
of HA.

**Event outputs.** Each write fires one event in HA, also when the type is the same as
before. The app waits for HA before it answers the agent. The answer is one of:

| Answer | Meaning |
|---|---|
| `200` | The event fired. |
| `ha_unavailable` | No integration with these kinds is connected. The event did not fire. |
| `not_ready` | HA does not have the entity yet. The event did not fire. |
| `entity_disabled` | A person disabled the entity in HA. The event did not fire. |
| `delivery_unknown` | HA gave no answer in 5 s. The event can have fired or not. |

A fire makes an unavailable event output available, also when HA then refuses the
event. With `ha_unavailable` it stays unavailable. HA then shows two state changes: first the
old event comes back, and then the new event shows. An automation that starts at each
change of the state can run two times.

The app never sends an event again. The app stores an event only after HA took it.
`POST /outputs/values` refuses an event, because it writes all values or none.

**Image outputs.** The body of `PUT /outputs/<key>/image` is the bytes. The app reads
the type from the first bytes: PNG, JPEG, WebP or GIF. It ignores the header
`Content-Type`. It refuses each other type, also SVG, because an SVG image can hold a
program. The app keeps only the newest image, in the folder `output-images` of its
data. The same bytes again are a confirmation.

**Device tracker outputs.** The value is a position, a list of zones or `null`. A
position is sensitive: no log and no write history holds it. A person in HA uses a
tracker only when the user links the tracker to the person in the HA settings.

**Fan and to-do outputs.** They show a value and have no control in HA. For a control,
use an input.

**An older integration.** It gets none of the new kinds. A light needs link revision 22,
and the other new kinds need revision 21. The `PUT` then stores the
entity and answers with the field `warning` with the code `integration_too_old`.

### 5.4 Facts: `/self` and `/agents/...`

`GET /self` returns facts about the agent. It shows no secret. The
budget shows the daily budget, the spend of today and the end of the
budget day from the meter (TASK-210.4).
`GET /self?only=budget` returns only `agent_id` and `budget` (TASK-297.4). It is fast,
so a program can ask before each model call. An older app ignores `only` and returns all
facts.
The default agent does this for its meter: a block with the cost and the size of the
context at the end of each model call of a turn. The quick check of a room is no turn, so
it has no meter.

```json
{
  "agent_id": "a1b2c3",
  "name": "Room climate",
  "kind": "machine",
  "channel_version": 2,
  "app_version": "0.6.0",
  "early_replies": true,
  "operator_instructions": "...",
  "budget": {"daily_usd": 0.5, "spent_today_usd": 0.12, "day_ends": "2026-12-10T00:00:00Z", "spent": false},
  "allowed_models": [
    {"key": "openai/gpt-5.2", "callable": true, "problem": null, "problem_code": null, "effort_cap": "low", "price": {"input": 1.75, "cache_read": 0.175, "cache_write": 1.75, "output": 14.0}, "price_tiers": [{"min_input_tokens": 0, "input": 1.75, "cache_read": 0.175, "cache_write": 1.75, "output": 14.0}], "context_window": 400000, "named": true, "released": "2025-12-11", "retired": false},
    {"key": "anthropic/claude-sonnet-5-5", "callable": true, "problem": null, "problem_code": null, "effort_cap": null, "price": null, "price_tiers": null, "context_window": null, "named": false, "released": null, "retired": false}
  ],
  "model_problem": null,
  "chat_model": {"key": "openai/gpt-5.2", "problem": null, "reasoning_effort": "low"},
  "models": ["openai/gpt-5.2", "anthropic/claude-sonnet-5-5"],
  "limits": {"memory_mib": 1024, "cpu_percent": 100, "processes": 1000, "disk_gib": 10},
  "ha": {"level": "control", "entities": 42},
  "egress": {"allow": ["deb.debian.org:443"]},
  "provider_tools": ["web_search"],
  "ports": [<port>],
  "peers": {"send_to": ["b4d5e6"], "accept_from": ["b4d5e6"]},
  "routes": [{"path": "/messages", "methods": ["GET", "POST"], "doc": "GET: The chat. POST: Post a message."}]
}
```

- `routes` (TASK-210.19) lists each channel path that the channel serves
  now, with its methods and one sentence for each method. The list comes
  from the router of the channel, so it names only paths that exist. A
  variable part of a path shows as `<id>`.

- `GET /self/limits` (TASK-301) shows the numbers of this machine. It has one row for
  each of memory, disk, CPU and processes: the limit, the use now, the peak since the
  start where the app knows it, and `most`. `most` is the highest limit that a person
  can give now: the machine setting or the size of the host, the lower one. It also has
  the number and the time of the memory kills since the start. The numbers come from
  Incus and from the disk quota, at most 30 seconds old. `null` is not known. The tools
  in the machine can show the numbers of the host.

- `early_replies` (TASK-324) is true when the app takes an ordinary message before the
  answer, and then lets the agent name a message as the answer (section 5.7.1, "Drafts").
  An older app does not send the field. It ignores `in_reply_to: null`, so an agent must
  then send one complete answer.

- `budget.spent` (TASK-238) is true while a daily budget stops the model
  calls of the agent: its own budget, the one of a parent agent, or the one of
  all machine agents. It does not name the budget, and it gives no cost of
  another agent. An agent with no model call to make can wait until it is false.
  An older app does not send it. A budget stops the agent in two cases: its rest
  is 0 or less, or it refused a call of this agent in the last 30 minutes that
  needs more than the rest. A refused call of another agent does not count. So
  no agent can stop the others with a large call that costs nothing.
- `limits` gives the limits in the Incus config of the machine (TASK-292.22). A
  value is `null` when Incus has no limit that the app can read. While Incus does
  not answer, each value is `null`: the app does not know the limits then.
- `allowed_models` gives each permitted model key once. The previous
  choice of an existing machine comes first if permitted. Next comes
  `openai/gpt-6-luna` if a pattern permits it, then literal entries in setting order,
  then catalogue matches. A literal entry can name a model outside the
  catalogue. No row contains a pattern.
- `callable` is true when the relay knows the model, the provider has a
  key, the meter can reserve a cost and the daily budget has not stopped
  calls. Otherwise `problem` gives the cause. No check contacts a provider.
  A particular request can still cost too much or fail at the provider.
- **The text of `hagent-cli self get`.** `allowed_models` can have more than 1,000
  rows, and the shell of the default agent shows only the last 16 KB of an output. So
  the text shows the count, the count of the callable ones and at most 20 rows: all of
  them, or the first one and the first callable ones. It leaves out `models` and
  `routes`. `hagent-cli self list-models` shows one line for each model.
  `GET /self` and `--json` stay complete, because programs read them.
  `problem_code` is `budget_spent` if only a spent budget stops the calls,
  else `model_not_callable`, or null for no problem. A spent budget ends with
  no action. So a program must not take it as a change of the model: the
  default agent uses `budget.spent` for it.
  `effort_cap` gives the maximum effort, or null for no cap.
  `price` gives the USD for one million tokens: `input`, `cache_read`,
  `cache_write` and `output`. Some models cost more above a size of the input.
  Then `price` gives the highest price, so a small request can cost less. It is
  null when the app knows no price. With it, a program can reserve the cost of a call
  before the call.
  `price_tiers` (TASK-297) gives the price for each size of the input. The first entry is
  the normal price, with `min_input_tokens` 0. Each later entry starts at its
  `min_input_tokens`. The last entry that fits the input of a call applies to all tokens
  of the call, also to the cached ones and to the output. The list has one entry when the
  price does not change, and it is null when `price` is null. An older app does not send
  it. An override can have a price for each cache lifetime. Then `cache_write` is the
  highest one. The default agent counts its costs with `price_tiers`. The budget of hagent
  uses the exact cost of each call.
  Three facts help a program to order the models (TASK-297.5). `named` is true
  for a literal entry of the setting. `released` is the release date from the
  OpenRouter list, also for the same model of OpenAI or Anthropic. It is null when
  the app has no date. `retired` is true when the app knows that the provider ended
  the model: it is not in the OpenRouter list any more, its end date passed, or
  the price data says it. False can also mean that the app does not know.
  `context_window` gives the most tokens that one call of the model can have, or
  null when the catalogue of the app has no number (TASK-297.4). An older app does
  not send it.
- If the previous choice is no longer permitted, `model_problem` gives
  the cause. A program with no local choice must report the problem.
  It must also report a problem on the first row. Never switch to a
  different model on a refusal.
- The default program reads `AGENTD_MODEL` and `AGENTD_EFFORT` from
  `/srv/agent/settings.env`. Without a model it uses the first row.
  From a phone, ask the agent in chat to use a model key and an effort.
  It checks the permission and cap, saves a machine version, edits and
  commits the file, replies and schedules a restart of `agentd`. If chat
  stops, restore the saved version or repair the key, permission or budget.
  If the model itself is the fault, the agent cannot answer. Then do this:
  1. Open the `/terminal` panel of the agent.
  2. Set `AGENTD_MODEL` in `/srv/agent/settings.env` to an allowed model
     key. For a model with a cap, set `AGENTD_EFFORT` too.
  3. Run `systemctl restart agentd`.
  This changes only the default program. Another service in the machine that
  reads `chat_model` needs its own setting.
- With `AGENTD_MODEL` and `AGENTD_EFFORT` empty, the default program uses the
  effort of `chat_model` if its key is the first row. So a machine from before
  TASK-247 keeps its effort with a new program.
- The default program changes the form of an effort only if the row of the model
  has an `effort_cap`. Then Claude Opus 4.5 gets `output_config.effort` next to
  its thinking budget, and an OpenRouter model that has `minimal` gets `minimal`
  in place of `low`. With no cap, its requests stay as they were.
- **Compatibility (TASK-247).** The app and image have separate releases.
  An app upgrade copies the current key and effort of each machine once.
  Later definition edits leave the copy intact. A copy of an agent gets the
  key and the effort of its source. Older programs still get
  `chat_model` with that key, the key and permission check in `problem`,
  and the original `reasoning_effort`. A new machine gets the first key
  and null effort. The old `models` list starts with that key and is empty
  if the check fails. A new image uses the old app's `chat_model` only
  when `allowed_models` is absent and it has no local choice.
- Before removing these fields and the copy, each owner must move the
  key and effort to local settings for every program and service that
  reads them. Check the choice after a restart. Wait until all owners
  confirm the change and no supported image, command line client or
  machine that an operator can restore needs the old fields.
- `GET /self/scope` returns the resolved read and control scope as lists
  of entity IDs, the allowed services and the rights on automations
  (section 5.17): `{"level", "read", "control", "services", "automations"}`. The lists hold only entities that HA knows. `services` is
  `{"any", "allow"}` of `tools.ha.services` (TASK-248). `level` is the
  summary of `permissions.json`.
- `GET /agents` lists the agents in `peers.send_to` that exist and are
  on: `agent_id`, `name`, `kind`, a short description and `a2a` (true
  when the agent accepts A2A calls, section 5.5). As built in TASK-210.6:
  `a2a` is true when `peers.accept_from` of the agent lists the sender, so
  that a call passes the checks now. `description` is `null`: the
  definition has no description field.
- `GET /agents/<id>` returns one entry. An agent that is not in the list
  returns `not_found`.

### 5.5 Agent calls: `/a2a/<agent>/...`

A2A 1.0 with the HTTP+JSON binding. The channel is a proxy to the agent
`<agent>`.

| Request | Function |
|---|---|
| `GET /a2a/<agent>/.well-known/agent-card.json` | The agent card of the receiver. |
| `POST /a2a/<agent>/message:send` | `SendMessage`. |
| `POST /a2a/<agent>/message:stream` | `SendStreamingMessage` (SSE). |
| `GET /a2a/<agent>/tasks/<id>` | `GetTask`. |
| `POST /a2a/<agent>/tasks/<id>:cancel` | `CancelTask`. |

Rules:

- **Allowlists.** Before it forwards a call, the peer service runs the
  checks of design section 7.7 with the current cores of both agents:
  `send_to` of the sender, `accept_from` of the receiver, both agents on.
  A refused call returns the `peer_*` code, reaches no agent and costs
  nothing.
- **Rate.** The hourly limit for each pair (`peers.max_per_hour`) counts
  each `SendMessage` and `SendStreamingMessage`. Reads of the card and of
  tasks do not count.
- **Depth.** The app cannot follow a chain of calls through the code of
  a machine. So the channel does not count depth for A2A calls that a
  machine sends. The hourly limit for each pair and the budget of each
  receiver bound a loop.
- **Cards.** The app can reuse a card for five seconds for the same
  sender, receiver and port. It checks the link on each read.
- **Receiver kinds.** A machine agent receives A2A on its `a2a` port
  (section 8). An agent of another kind receives a `SendMessage` as a
  peer message (design section 7.7): the text parts, at most 4000
  characters. The reply is a task in the state `TASK_STATE_SUBMITTED`
  with the invocation ID as task ID. The other A2A methods return
  `not_supported` for such a receiver.
- **Senders of other kinds.** Each sender is a machine agent since
  TASK-255. A peer message that comes through the peer service arrives as an A2A `SendMessage` on its `a2a`
  port, or as an inbox item of the kind `peer` when it has no `a2a` port
  (section 7.1). TASK-210.44 built the path on the port (section 18.16).
  When the operator stopped the machine, the message is an inbox item at
  once: the app does not start the machine and does not call the port. The
  item waits until the operator starts the machine. The messages of one
  sender to one receiver reach the port in their order, one at a time.
- **Budget.** The receiver pays for its own work from its own budget.
- **Agent card.** The channel rewrites each URL in the card
  (`supportedInterfaces[].url`) to
  `http://127.0.0.1:3180/a2a/<agent>`, so that a stock A2A client in the
  sender calls the channel and not a loopback port of its own machine.
  The app makes the card of a receiver with no `a2a` port: its name, its
  description, one skill "message" and the HTTP+JSON interface.
- **Errors.** `/a2a` errors use the error format of the A2A 1.0.1
  HTTP+JSON binding, with the hagent code (for example
  `peer_not_accepted`) in the error details. TASK-210.6 checked the shape
  against `a2a-sdk` 1.4.1 (section 18.16).
- **Data, not instructions.** The app marks the sender in the A2A
  message metadata (`hagent.sender`: agent ID and name). It does not
  change the text.
- **The sender of each call.** Each request that the app forwards to an
  `a2a` port has the header `Hagent-Sender: <agent ID>`: the card, a send,
  a stream, a get and a cancel. The app drops each `Hagent-*` header of the
  sender first, so the receiver can trust the value. A receiver uses it to
  keep the tasks of its peers apart: a peer must not read or cancel a task
  of another peer (TASK-210.6).
- **The record of the content.** The app records the request and the answer of
  each message between two agents. The operator reads them in the /peers panel
  (section 18.18). An agent has no route to this record.

### 5.6 Ports: `/ports/...`

| Request | Body | Response |
|---|---|---|
| `GET /ports` | none | `{"ports": [<port>]}` |
| `PUT /ports/<name>` | `{"port": 8080, "mode": "ui", "title": "Heating graph", "path": "/"}`, and `peers` for an `api` port | `201` or `200` with `<port>` |
| `DELETE /ports/<name>` | none | `204` |

`<port>` adds `state` (`active`, `waiting_opt_in` or `refused`) and
`url` (the address for the operator, or `null`). Section 8 gives the
modes and the rules. Errors: `bad_request` (bad name, port or mode),
`not_found`, `rate_limited` (more than 16 ports).

As built in TASK-210.6:

- A `webhook` declaration takes `methods`: a list of `GET`, `POST`, `PUT`,
  `PATCH` and `DELETE`, default `["POST"]`. `path` is then the path prefix.
  Another mode with `methods` gets `bad_request`.
- An `api` declaration takes `peers`: `true` permits the calls of linked agents
  (section 5.15). The default is `false`. A new declaration without the field
  closes the port again. Another mode with `peers` gets `bad_request`
  (TASK-268.4).
- `path` is an absolute path of clean segments: no `.` or `..` segment, no
  empty segment except a trailing `/`, no `%`, no query.
- A machine has one port of the modes `mcp` and `a2a`. It can have more ports
  of the modes `ui`, `api` and `webhook`, to 16 ports in all.
- The name `view-proxy` is reserved: the sandbox origin serves its own page
  there.
- The channel gives `url: null`. The channel does not know the host that the
  operator uses. The management API gives the address
  (`GET api/agents/{id}/machine/state`).

### 5.7 Messages and the inbox: `/messages/...`, `/pins/...`, `/inbox/...` (TASK-210.16)

ADR 2026-12-10 replaces the AG-UI chat with two flows. The agent posts
messages to its chat. The agent reads its work from its inbox. The app
never calls into the machine for chat or invocations. Section 18 gives
the management routes and what the UI shows.

#### 5.7.1 Message object

```json
{"id": "post-<32 hex>", "role": "agent", "kind": "text",
 "text": "The tank is full.", "state": "final", "interim": false, "title": null,
 "in_reply_to": "inbox-1234", "started_by": "inbox-1234", "to": null,
 "choices": null, "question": null, "pin": null,
 "notify": null, "notice": "none", "expires_at": null,
 "trace": {"trace_id": "<32 hex>", "span_id": "<16 hex>"},
 "created_at": "2026-12-10T10:00:00Z", "updated_at": "2026-12-10T10:00:02Z"}
```

| Field | Meaning |
|---|---|
| `id` | `post-<32 hex>`. An agent message is a post of the pin store (`code_chat_posts`, `pins/store.py`), so the pin functions of code agents work on it unchanged. |
| `role` | `agent` for a message of the agent. `operator` for an operator message in a chat read (`GET /messages`); such a message has the ID of its inbox item. `program` for a message of a connected program; it also has `program` (`program`, `user_id`, `user_name`). `app` for the card of a harness request (section 5.10); such a message also has `request_id`. |
| `kind` | `text` (the default) or `step` (section 5.7.3). |
| `text` | Model text. The UI shows it as text of the agent, never as text of the operator or the app. |
| `state` | `draft`, `final` or `cut` (a draft that the app closed, section 5.7.2). |
| `interim` | True for an **interim message**: a text that the agent wrote before more work of the same turn (section 5.7.2). |
| `title` | A short title for the pin, the question and the notice: one line, 1 to 120 characters. Model text. |
| `in_reply_to` | The message that this message answers: an agent message (`post-...`) or an operator message or answer (`inbox-...`), or `null`. |
| `started_by` | The inbox item that caused this message (`inbox-...`), or `agent` when the agent started the work itself. |
| `to` | `null`: the message is for everyone. Else the **named people**: `[{"id": "<HA user ID>", "name": "<name>"}]`, with the name of that time. Only they get the notice (below, "People"). |
| `choices` | `null`, or 2 to 6 choices `{"id": "<1 to 32 of [a-z0-9_-]>", "label": "<1 to 80 characters>"}` with unique IDs. A message with choices is a **question**. |
| `question` | `null` when `choices` is `null`. Else `{"state": "open" | "answered" | "expired" | "withdrawn", "answer": null | {"choice": "<id>", "text": "<optional text>", "user_id": "<HA user ID or null>", "user_name": "<name or null>", "at": "<time>"}, "inbox": "<name>"}`. `inbox` is the inbox that gets the answer or the expiry (section 5.7.4). |
| `pin` | `null`, or the pin of the message: `{"id": "<32 hex>", "open": true}`. |
| `notify` | `null`, `normal` or `critical` (section 5.7.5). |
| `notice` | What the app did with the notice: `none`, `sent` (it goes to the Web Push devices and the targets of `pin_notify`; the send runs in the background), `no_target` (nobody has a Web Push device and `pin_notify` is empty, or this is true for each named person, so nothing went out), `limited` (the runaway limit held it back), `downgraded` (`critical` went out as `normal`, because `machine.notify_critical` is off, section 5.7.5). |
| `expires_at` | The time at which an open question expires, or `null`. |
| `user_id`, `user_name` | Only for the role `operator`: the person who wrote the message, or `null` (below, "The person"). |
| `trace` | The trace context of the request that posted the message (header `traceparent`), or `null`. |
| `attachments` | 0 to 10 file references (section 5.7.8). |

#### 5.7.2 Post, extend and read messages

| Request | Body | Response |
|---|---|---|
| `GET /people` | none | `200` with `{"people": [{"id", "name"}]}` |
| `POST /messages` | the fields below | `201` with `<message>` |
| `PATCH /messages/<id>` | a change of a draft (below) | `200` with `<message>` |
| `GET /messages?after=<id>&limit=<n>` | none | `200` with `{"messages": [<message>], "next": "<id or null>"}` |
| `GET /messages/<id>` | none | `200` with `<message>` |
| `POST /messages/<id>/pin` | `{"title": "..."}` | `200` with `<message>` |
| `DELETE /messages/<id>/question` | none | `200` with `<message>`: the question is `withdrawn` |
| `GET /pins` | none | `200` with `{"pins": [<pin>]}`: the open pins, the pin object of `docs/api.md` ("Pin object") |
| `DELETE /pins/<id>` | none | `204` |

Fields of `POST /messages`:

| Field | Type | Rules |
|---|---|---|
| `text` | text | 1 to 64,000 characters. A draft can start empty. |
| `kind` | `text` or `step` | Default `text`. |
| `draft` | boolean | Default false. True makes a draft. |
| `in_reply_to` | message ID or `null` | Must be a message or an inbox item of this agent, else `not_found`. |
| `started_by` | inbox item ID, `agent` or absent | Absent: the app takes the inbox item whose trace ID is the trace ID of `traceparent`, else `agent`. An item of another agent is `not_found`. |
| `title` | text | 1 to 120 characters, one line after the app joins the lines. Needed with `pin`, `choices` or `notify`. |
| `pin` | boolean | Default false. True pins the message. |
| `choices` | list or `null` | See section 5.7.1. A question is always pinned. |
| `expires_at` | time or `null` | Only with `choices`. 1 minute to 30 days after now. The call itself takes time, so the app takes a time from 50 seconds after its own clock. |
| `inbox` | name or `null` | Only with `choices`. The inbox that gets the answer or the expiry (section 5.7.6). The default is `default`. |
| `notify` | `null`, `normal` or `critical` | Section 5.7.5. |
| `to` | list of person IDs or `null` | 1 to 50 IDs of `GET /people`, each once. Only with `notify`, `pin` or `choices`: with none of them no notice goes out. |
| `traceparent` | text | Optional. The W3C `traceparent` value, for a client that cannot set the header. The header wins. |
| `attachments` | list of file IDs | 0 to 10 files that the agent uploaded (section 5.7.8). |
| `key` | text or `null` | 1 to 200 characters. A name for this post, for a safe retry (below). Only for a message of the kind `text`. |
| `interim` | boolean | Default false. True makes an interim message (below). Only for a final message of the kind `text`, with no `in_reply_to`, `title`, `pin`, `choices`, `expires_at`, `inbox`, `notify` or `to`. |

A safe retry (TASK-295):

- A response can get lost after the app stored the message. Send the same body with the
  same `key` again. The app then stores nothing, and it answers `200` with the first
  message. A new message gives `201`.
- The key belongs to the agent. The first message with a key wins, also when the second
  body has another text.
- A draft can have a key (TASK-310). A later post with this key gives the draft, also when
  the post is final. Read `state`, and finish a draft with a `PATCH`.

Interim messages (TASK-306):

- An agent often writes a text, calls a tool and writes the next text. The text before
  the call is a **remark**, and an interim message holds it.
- The chat keeps the remarks and the steps apart from the answers (TASK-323). While the
  turn runs, it shows only the newest remark and the step that runs now. After the turn,
  one line holds all of them, for example "Worked for 50 s · 9 steps". A person can open
  it. An interim message with files, a panel or a view stays an ordinary message.
- The OpenAI Responses API labels a text with `phase`. The default agent uses the label:
  `commentary` is a remark and `final_answer` is the answer, also beside a tool call. With
  no label, a text before a tool call is a remark. The relay passes the label in both
  directions, and the agent sends it back with the history.
- Some models answer with the tool `reply(text, files, end_turn)` of the default agent
  (TASK-324). Each plain text of such a model is then a remark. `agent_cli/ways.py` selects
  the way for each model: the tool, the label or the rule. The tools and the instructions
  follow it. A model gets the tool only after a comparison.
  - The replies of a turn are one list. Each reply goes out one time, and the last one is
    the answer. Two replies are the same when the text and the content of the files are
    the same.
  - `end_turn: false` sends an ordinary message, and the work goes on. The message counts as
    unread and answers nothing. The final `PATCH` has `in_reply_to: null`.
  - `end_turn: true` sends the answer. The turn ends with no more model call. Beside another
    tool, the turn goes on, because the model must see the result of that tool.
  - The text grows in the draft while the arguments arrive, when the provider streams them.
  - A plain text that ends the turn is the last reply. A plain text beside a call is a
    remark, also beside `end_silently`.
  - When the last reply is in the chat already, the agent names it as the answer. It sends
    `PATCH /messages/<id>` with only `in_reply_to`.
  - The agent saves the list before it sends an early reply. A new attempt of the item
    reads the list and does not send the same reply again.
  - A place for one text gets all replies of the turn in one text. So does an app that has
    no `early_replies` in `GET /self`.
  - Comparison of 2027-01-01, 17 tasks, 3 to 10 runs each: Muse Ember 1.1 called the tool
    in 71 of 72 turns. It sent each message that had to come before the end (17 of 17 turns,
    and 7 of 16 with the rule). GPT-6 Luna forgot the tool in 8 of 57 turns. Its label was
    right in each turn. So Muse Ember 1.1 has the tool, and OpenAI models have the label.
- An interim message answers nothing. It never counts as unread, and the list of chats
  does not show it as the newest message. So a turn gives one unread answer.
- A draft can start with `in_reply_to`, because the agent does not know yet if a call
  follows. The final `PATCH` with `interim: true` removes `in_reply_to`.
- The app refuses an interim message when the agent has 500 texts in the last hour
  (`rate_limited`). The other 100 posts stay for the answers. The default agent does not
  wait then: it puts the text into its next message.
- The default agent uses them only in the chat with a person. A room, an invocation, an
  inbox for replies and a connected program get one complete text.
- When the channel was gone before it confirmed an interim message, the default agent
  reads the draft again, or it sends the post again with the same `key`. It does so
  before the next text. A new attempt of an item reads the interim messages of the item
  and does not post the same text again.
- An older agent does not send the field, and nothing changes for it. An older app
  ignores the field: the text is then an ordinary message that counts as unread. Its
  draft has no field `interim`. The default agent then does not split the draft.

People (TASK-267.5):

- `GET /people` lists the people that a message can name: each person who is
  signed in to hagent, once, sorted by name. It gives the ID of the HA user and
  the name, and nothing about devices, sessions or times. The list needs no
  connection to HA.
- With the login off, the list is empty, and an agent can name nobody. A message
  with no name works as before.
- **A name is an address, not a permission.** All people see the message, and all
  people can answer it. The name only chooses who gets the notice.
- A person chooses the name, so the name is data. Two people can have the same
  name. So `to` takes only IDs.
- An ID that is not in the list gives `person_not_found`. The app refuses the
  whole post before it stores a part of it, and it sends nothing. In a final
  `PATCH`, the draft does not change.
- An empty list is `bad_request`. An agent that computes an empty list must not
  send a notice to everyone.
- The message keeps the ID and the name of a person who lost access later.

Drafts:

- `PATCH /messages/<id>` takes `{"append": "<text>"}` or
  `{"text": "<whole text>"}`, and optionally `"final": true`. With
  `final`, it can also set `interim`, or `title`, `pin`, `choices`, `expires_at`,
  `inbox`, `notify` and `to`. `"in_reply_to": null` with `final` makes an ordinary message
  that answers nothing. The pin, the question and the notice start when the message
  becomes final, not before.
- The text of a draft stays within 64,000 characters. An append past the
  limit fails with `too_large` and changes nothing.
- A PATCH of a message that is not a draft fails with `conflict`. One change is possible
  after the end: a body with only `in_reply_to`, the ID of an inbox item, makes the
  message the answer to this item (TASK-324). The message must be a final text that the
  turn of the item made, and no interim message. The item must have no other answer, else
  `conflict`. After a stop of the turn, it fails with `stopped`. A second call with the
  same ID changes nothing. Nobody gets a second notice.
- The app closes a draft with no PATCH for 10 minutes, and each draft of
  a machine that stops. The draft keeps its text and gets the state
  `cut`. The chat marks it as cut.
- An agent has at most 20 drafts at the same time (`rate_limited`).
- The UI gets a change event for a draft at most once each second
  (section 18.3).
- **Live text** (TASK-310). `PATCH /messages/<id>` with
  `{"live": {"rev": 7, "from": 120, "text": "<new part>"}}` says: from the character 120
  on, the text of the draft is this. `live` goes alone, without `final`. An agent can send
  it several times each second:
  - Each change gives the text a new **revision**, a number. `live` of a draft is its
    revision, and `rev` names the revision that the call changes. The answer is
    `{"id", "state", "live", "length"}`, with the new revision.
  - A call with another revision changes nothing and fails with `conflict`. This occurs
    when a response got lost, and after a restart of the app. The agent then reads the
    draft and sends the whole text with `from` 0. `live` is 0 when the app has no text in
    memory.
  - The app holds the text in memory. It writes the database at most each 5 seconds,
    and when the draft becomes final or cut. Each read of the channel and of the chat
    gives the text of now. The app changes and ends the drafts of an agent one after
    another, so no part comes after the last write.
  - The UI gets each new part as an event `machine_text`, at most ten times each
    second for one draft. An event names the revision before it, so a page that misses
    one loads the chat.
  - No event and no read of the UI shows a secret that the app knows. An end of a draft
    that can be the start of a secret waits for the next part.
  - An older app sends no `live` in a draft, and it refuses `live`.
  - The default agent makes a draft from the first words of each text that it writes for
    the chat, and sends a new part each 0.15 seconds. With an older app, a text becomes
    a draft at 400 characters, and the agent sends the whole text once each second.
  - The draft of a text and its final post have the same `key`. The agent keeps the key
    with the result of a turn. So a lost response or a crash makes no second message.

Reads:

- `GET /messages` returns the chat of the agent in time order: agent
  messages and operator messages, oldest first, after the message
  `after` (default: from the start of the retention), at most `limit`
  (1 to 200, default 50). An agent that lost its state reads its chat
  here.
- An operator message is here from its first lease (section 5.7.6). Its
  place is the time of its creation, not the time of the lease. So an agent
  that reads with `after` can be past that place already, and then it does
  not see the message here. **Rule:** the inbox delivers the operator
  messages, and `GET /messages` is the history. An agent that keeps a copy
  of the chat adds each message that it gets from the inbox.
- `GET /pins` gives a reply of the operator only when the agent got the
  inbox item of the reply. `reply_count` counts the same replies.
- A message or a pin of another agent is `not_found`.

Pins:

- The pin rules of `design-code-first.md` section 11.7 apply: at most 20
  open pins (`rate_limited` past the limit), a title of at most 120
  characters, at most one open pin for each message.
- `DELETE /pins/<id>` unpins a pin. For the pin of an open question, the
  question becomes `withdrawn`. A pin that the app made (a harness
  request, section 5.10) fails with `conflict`.
- `DELETE /messages/<id>/question` withdraws an open question and unpins
  its pin. A question that is not open fails with `conflict`.

Errors: `bad_request` (shape, lengths, a field that the kind does not
permit), `not_found`, `person_not_found`, `conflict`, `too_large`,
`rate_limited`.

##### Chat views (TASK-317)

A **view** is an HTML page of the MCP server of the agent, inside a final agent text
(MCP Apps). Send `view` with `text`, in `POST /messages` or at the end of a stream. The text says
the same in words. Do not combine a view with a panel, a step, an interim message or a question.

```json
{"text": "The path of the last hour, in three dimensions.",
 "view": {"tool": "graph", "input": {"points": [[0, 0, 0], [1, 2, 1]]}, "height": 360}}
```

| Field | Content |
|---|---|
| `tool` | A tool with a page (`_meta.ui.resourceUri`). The app calls it one time at the post. So the tool must only read. |
| `uri` | A page with no tool (`ui://...`). Send `tool` or `uri`, not both. |
| `input` | The arguments of the tool. Default `{}`. |
| `height` | 120 to 640 pixels. Default 360. |
| `port` | The name of the `mcp` port. It is optional, because an agent has one. |

- **The post.** The app asks the server for its tools, calls the tool and reads the page. A
  fault refuses the post, so the agent can correct it.
- **The store.** The app stores the fields, the result and the names of the tools that a view can
  call. It does not store the page. An edit of the text keeps the view.
- **A retry.** With a `key`, a second post gives the stored message. It needs no server and does not
  call the tool again, also when both posts come at the same time. A second final `PATCH` gives
  `conflict` with no call.
- **The tools of a view.** A view can call the tools whose `_meta.ui.visibility` contains `app`,
  as they were at the post. The default of MCP Apps contains it.
- **Who can open it.** The routes of a view have the same rule as the chat. They take the agent and the
  message, and never a port or an address.
- **A view that does not show.** The chat shows the text, the reason and a button to try again. The
  reasons: the agent is off, the machine is off, the port is gone, the page is gone, the
  page is too large, the server gives no answer, the server is busy or the page does not start.
  For a browser that is too old, there is no button.
- **Records.** The audit log records each call of a view, with the message.

Section 9.1 gives the isolation, section 6 the limits, and `docs/api.md` the routes of the UI.

##### Chat panels (TASK-270.2)

A **panel** is an interactive part of a final agent text. Send `panel` with
`POST /messages` or in the final patch of a draft. Give a plain text summary
in `text`. Do not combine a panel with a step, interim message or question.
The normal pin and notice rules apply. The notice uses the first 120
characters of the summary on one line. An older page sees the summary.
Check for the catalog before use. An older app can ignore the panel.

```json
{"text":"Select a route.", "panel":{"format":1,"mode":"once","inbox":"default",
 "a2ui":{"version":"1.0","createSurface":{"surfaceId":"walk",
 "catalogId":"https://hagent.local/catalogs/chat/v1.json",
 "components":[
  {"id":"root","component":"Column","children":["route","send"]},
  {"id":"route","component":"ChoicePicker","label":"Route","value":{"@path":"/route"},
   "options":[{"label":"Park","value":"park"},{"label":"Lake","value":"lake"}]},
  {"id":"send","component":"Button","child":"label",
   "action":{"event":{"name":"choose","context":{"route":{"@path":"/route"}}}}},
  {"id":"label","component":"Text","text":"Send"}],
 "dataModel":{"route":[]}}}}}
```

A2UI describes a view as data. The **catalog** lists its components and
functions. Its ID names a fixed version. The app never fetches this URL.
`format` is the version of the hagent envelope. The app adds `revision`
and `data_revision` (both start at 1) and `state` (`open`, `sent` or
`closed`). The ID of the message identifies the panel.

| Channel route | Body and result |
|---|---|
| `GET /messages/panel-catalog` | Get `format`, the standard A2UI `catalog`, `limits` and `rules`. |
| `PUT /messages/<id>/panel` | Send `revision`, `text` and a complete new `panel`. The app increments the revision and opens the new form. |
| `PATCH /messages/<id>/panel` | Send `revision`, `dataModel` and optional `text`. Replace only the named top-level data fields. The app checks the whole result and increments only `data_revision`. The person keeps edits and can still send them. |
| `DELETE /messages/<id>/panel?revision=<n>` | Close the panel permanently. The chat keeps the view. |

Each edit returns the message. The app permits 60 edit attempts per agent
in a minute. Use `GET /messages/<id>` to read a panel. The message list
gives only its summary. The app refuses another agent's panel
(`not_found`), an old revision or a closed panel (`conflict`). A replacement
can start a new form after a submission. Edits send no new notice.
The app stores one complete snapshot with the post. The snapshot counts
against the chat byte limit. Database backups include it and its receipts.
Removal of the post removes both. Machine file restores do not change chat.

Use one A2UI 1.0 `createSurface` object. No stream of updates is allowed.
The limit is 128 KiB of compact UTF-8 JSON, 16 levels, 12000 values,
8 KiB per string and 2000 entries per array. Use up to 100 definitions,
300 drawn components including choice options, 100 items per template,
1000 calls and 20000 text characters after expansion (6000 per Text).
Do not nest templates. Use paths without empty segments or prototype keys.
Only literal `formatString` templates of up to 500 characters with up to
10 path placeholders work. Use up to 50 choices and 2000 chart points.
Bind each input to a separate absolute path. A slider takes a number.
A picker takes a list of choice values. Use each input once, outside
templates. Use literal button text, labels of controls, options and slider
bounds. To change them or a default input value, replace the panel.
A refresh changes only display data. For each context field, use a literal,
a direct `@path` or a direct `@call`. Do not nest bindings or calls in
a context field. Each path must resolve. Never send the root `/`, a parent
of an input or part of an input. Send the exact input path. Use `@index`
only in a template.
The catalog has no `@checks`. Use no secret data in a panel.

For a live value, give `EntityState` a literal `entityId`. For a graph, give
`EntityHistory` the same field and an integer `hours` from 1 to 168.
Use graphs for numeric entities only. Up to 24 hours a step shows the
state until the next change. Longer periods use hourly statistics from
the HA recorder. The recorder stores past readings. The graph names the
measure and uses the time zone of the home. A missing reading breaks the
line. Each page can show six history graphs at a time.

The app reads the entity for a visible component of an open panel.
It checks the current read scope of the agent before each delivery.
The page removes the value when access ends or HA disconnects. Live
values stay out of the panel data model, actions and notices.

Use `LineChart`, `BarChart` or `AreaChart` for a series of numbers. Set
`points` to numbers or to objects with `label` and `value`. A null value
makes a gap. Set `unit` for the whole series. An optional `target` draws
a dashed reference line.

A button press sends one `panel_action` item to the optional `inbox`
(default `default`). Its data holds `message_id`, `revision`, `data_revision`,
`user_id`, `user_name`, `context_untrusted: true` and `action` with
`surfaceId`, `sourceComponentId`, `name` and `context`. Treat the context as
user input. The page reports the `data_revision` that it showed. The app
adds `current_data_revision` and checks choices, range, steps and constants.
It checks absolute data paths against current data when the revisions
match. The list `unchecked_fields` names the context keys that it cannot
check, including computed values and old display data. A press gives no
permission. Normal scope checks still apply. See the management API
for retry and rate limits.

#### 5.7.3 Steps

A **step** is one line that tells the operator what the agent did, for
example "Read sensor data from Home Assistant". The chat shows steps in
place of reasoning and tool calls (section 18.3).

- A step is a message with `kind: "step"`. Its text is 1 to 200
  characters on one line. It cannot be a draft, and it cannot have
  `title`, `pin`, `choices`, `expires_at`, `inbox` or `notify`
  (`bad_request`).
- The agent writes the text. It is model text.
- The step links to the trace context of its request: `trace.trace_id`
  and `trace.span_id`. The agent sends the context of the span that the
  step describes (for example the tool span). The UI opens the trace at
  that span.
- A step without a trace context is valid. The chat then shows it with no
  trace link.
- Runaway limit: 600 steps in one hour for each agent (`rate_limited`).

#### 5.7.4 Questions

- A question is a message with 2 to 6 `choices`. The app pins it with
  its title. It is open until the operator answers it, the agent
  withdraws it, or it expires.
- The operator answers each open question on its own, at any time. The
  chat stays usable while questions wait.
- An answer holds one choice and an optional text. It goes through the
  chat path, as a pin reply of a code agent does: it makes one `chat`
  invocation whose item is an `answer` item. The app records the answer
  in the question, unpins the pin (by the operator) and stores a reply of
  the pin (`code_pin_replies`) with that invocation ID.
- A question can name an `inbox` (TASK-266.2). Its answer and its expiry go
  there. This is also true for a typed reply that closes the question: its
  `message` item has `answers_question`. `question.inbox` of the message object
  gives the name.
- A question has one answer. A second answer fails with `conflict`.
- A question can name people with `to` (section 5.7.2). Another person can still
  answer. `user_id` and `user_name` of the answer say who did.
- At `expires_at`, the question becomes `expired`. The app unpins the pin
  (by `app`) and puts a `question_expired` item into the inbox of the
  question, in one transaction. An answer
  after the expiry fails with `expired`.
- A message with a pin and no choices asks for a free answer. The
  operator replies to it in the chat. The reply is an operator message
  with `in_reply_to` (section 5.7.6), as for code agents.

#### 5.7.5 Notices

A notice goes through Web Push to the devices of the people, and through HA to
the targets of the setting `pin_notify` (`pins/notify.py`, `pins/phones.py`,
`push/`). `design.md` ("Web Push notices") gives the rule that chooses the path.

- A new pin or a new question sends one notice, as for code agents. A
  message with `notify: "normal"` sends one notice also without a pin.
- The notice holds the agent name and the title. The title is model text:
  the exception of `design-code-first.md` section 11.7. The app cuts it
  to one line of 120 characters. The notice has no actions.
- The runaway limit of the pins applies: at most 10 notices for each
  agent in one hour, for pins, questions and `notify` together. Above
  the limit the message posts, and `notice` is `limited`.
- When `pin_notify` names no user and no service, and nobody has a Web Push
  device, the message posts and `notice` is `no_target` (TASK-210.34). Such a notice does not count
  against the runaway limit.
- `notify: "critical"` asks for a notice that passes Do Not Disturb. Web Push
  has no such level. So the notice is critical only on the phone targets (`users` of
  `pin_notify`), with the critical keys of the HA Companion app in `data` (checked on
  companion.home-assistant.io, page of 2026-05-28):
  - iOS: `push: {interruption-level: critical}`.
  - Android: `ttl: 0`, `priority: high` and `channel: alarm_stream`.
  - The `tag` stays `hagent_pin_<pin ID>`, or `hagent_msg_<message ID>`
    for a message with no pin.
  - The `services` targets get the normal notice.
- A critical notice needs the new definition field
  `machine.notify_critical: true`. TASK-210.16 adds the field. Its
  default is false (decision D4 of section 17). The operator turns it on
  for each agent. Without it, the notice goes out as `normal`, and
  `notice` is `downgraded`. Critical notices have no limit of their own.
  They count against the runaway limit of 10 notices in one hour above.
- A notice never fails or delays the post. The send runs in the background. A
  send problem goes to the log.
- **Named people (TASK-267.5).** A message with `to` sends its notice only to these
  people. A later pin of the message does the same.
  - The names only make the receivers fewer. `pin_notify` stays the choice of the
    operator for the way through HA. So a named person gets Web Push on each
    device, and HA only as a user of `pin_notify`.
  - The services of `pin_notify` get no such notice, because a service is not a
    person.
  - A critical notice follows the same rule. It goes to the named people only.
  - The notice never goes to the others in the place of a named person. An agent
    with an alarm names nobody.
  - When no named person has a device or a place in `users`, `notice` is
    `no_target`. When some have one, `notice` is `sent`, and `notice_to` also has
    the others, with no path.
  - A sign-out after the post ends Web Push for this person. The way through HA
    does not need a session.
- **The receivers (TASK-267.4).** At the end of the send, the app stores who got
  the notice and who did not. The chat shows it (`notice_to` in `docs/api.md`).
  The channel does not give it to the agent, because it names people and notify
  services. After a restart during a send, the result is `unknown`.

#### 5.7.6 The inbox

The **inbox** holds the work of the agent. The app writes each item into
its database before it confirms the cause (for example before the 202 of
an operator message). The agent reads the items from the channel.

**Named inboxes (TASK-266).** An agent can have more than one inbox. A
program that must not miss an event reads an inbox of its own, and the model
gets no turn for these items. When an item needs judgement, the program adds
an item to `default`, and the model gets a turn.

- An inbox is only a name on an item. No table lists the inboxes, and no
  call makes one. An inbox exists from its first use.
- A name has 1 to 64 characters of `a-z`, `0-9`, `_` and `-`. It starts with a
  letter or a digit. Another name gives `bad_request` with this rule.
- No name means `default`. So an agent that names no inbox works as before.
- Each item goes to one reader. Two readers of one inbox share its items. An
  event that two programs need goes to two inboxes.
- The order, the limits, the long polls and the times of the last read belong
  to one inbox of one agent. An agent can reach only its own inboxes.
- The cause of an item can name its inbox (below, "The inbox of each
  source").
- An item of another inbox shows in the inbox panel only. It gives no
  "working" in the chat, and it does not change the status sensor. It
  becomes a turn of the trace panel when a record or a span has its trace.

**The inbox of each source (TASK-266.2).** A source either takes a name or
always uses `default`. With no name, the item goes to `default`.

| Source | Inbox | Where the name is, or why it is `default` |
|---|---|---|
| A time trigger or an event trigger (both deliveries) | takes a name | The field `inbox` of the trigger. The operator sets it on the /subscriptions panel. |
| The action `hagent.invoke` | takes a name | The field `inbox` of the action (`docs/link.md`, "invoke"). |
| The answer of a question: a choice, or a typed reply that closes the question | takes a name | The field `inbox` of the question (section 5.7.2). |
| The expiry of a question | takes a name | The same field. |
| The decision and the expiry of a harness request | takes a name | The field `inbox` of the request (section 5.10). |
| `POST /inbox/items` | takes a name | The field `inbox` of the body. |
| A message of the operator, also a reply that closes no question | `default` | The operator talks to the model. |
| `reverted`, `definition_changed` and the router source `system` | `default` | The app tells the model that its limits or its files changed. |
| A peer message | `default` | The inboxes are internal to the agent. A sender does not know them, and it must not choose who in the machine reads its message. |
| A message of a connected program | `default` | The same reason as for a peer message. |
| A mention in a room, and the news of a room | `default` | The same reason as for a peer message. |
| AI Task (`ai_task`, `ai_task_evaluate`) and the router source `parent` | `default` | The caller waits for an answer of the model. The AI Task actions of HA have no field for a name. |
| A change of a managed input in HA (the router source `input`) | takes a name | The field `inbox` of the input (section 5.3.1). |
| Assist, `test`, `fork` and `operator` | none | These sources make no item (section 7.1). |

- The app stores the name with the cause: in the trigger, the question, the
  request or the queued invocation. So a restart of the app does not change it.
- When the operator changes the inbox of a trigger, the next items go to the new
  inbox. An item that waits stays where it is.
- **An inbox does not block another one.** The router has one queue for each
  inbox of an agent (`agent/inbox:<name>`). The limit and the rule of
  `concurrency` apply to each queue. So items that nobody reads in one inbox
  refuse, delay or cancel nothing in another one. The chat also has one queue for
  each inbox. Ten answers that a service does not read do not stop the messages
  of the operator. But the app refuses the next answer for that inbox with
  `queue_full`, and the question stays open.
- Two triggers with different inboxes never merge. The merge keys belong to one
  inbox, in the router and in the inbox.
- The minimum interval of 60 s between trigger runs (design section 12) keeps the
  turns of the model apart. It is only for `default`. A trigger with another
  inbox does not wait, and its run does not delay a trigger of `default`. The
  debounce period and the limits of a trigger still apply.
- The app does not check the model budget before it puts an item into an inbox.
  The budget only stops model calls. So a service gets its items when the budget
  is spent.
- The decision of an approved request takes the place of the
  `definition_changed` wake (section 11.1), also when it goes to another inbox.
  `default` then gets no item about the new scope. When the model must know, the
  service adds an item to `default`.
- An answer that goes to another inbox shows in the chat, and its question shows
  as answered. The chat then shows no "Working" and no "Waiting in the inbox".

Inbox item:

```json
{"id": "inbox-1234", "inbox": "default", "kind": "message", "cause": "operator",
 "cause_text": "Operator message", "created_at": "2026-12-10T10:00:00Z",
 "state": "leased", "attempt": 1, "lease_until": "2026-12-10T10:10:00Z",
 "deadline": null, "invocation_id": "<32 hex or null>",
 "traceparent": "00-<32 hex>-<16 hex>-01",
 "data": {"text": "Is the room warm enough?", "in_reply_to": null,
          "user_id": "<HA user ID or null>",
          "user_name": "<name or null>"}}
```

- `id` is `inbox-<integer>`. The integer grows for each new item of the
  install, so the agent can order items by it.
- `inbox` is the name of the inbox of the item.
- `cause` is the reason for the item, from the table below. `cause_text`
  is a short text that the app writes for the turn (section 18.2), at most
  120 characters. It can hold names from the definition,
  for example a trigger name.
- `state` is `queued`, `leased`, `acked`, `expired` or `failed`.
- `traceparent` is a trace context that the app makes for the item: a
  new trace ID and the span ID of an app span for the item (section
  5.11.4). The agent continues this trace for the work of the item.
- `deadline` is the time after which the item expires, or `null`
  (section 7.1).

Kinds:

| Kind | Cause | `data` | Made by |
|---|---|---|---|
| `message` | `operator` | `text` (1 to 8000 characters), `options` and `options_version` (section 5.7.7), `attachments` (section 5.7.8), `in_reply_to` (`null` or `{"id", "title", "quote"}`: the message that the operator answers, with a quote of at most 2000 characters), `user_id` and `user_name` (below, "The person"), and `answers_question` (the ID of the question, only when the message closed one) | an operator message in the chat (section 18) |
| `message` | `outside` | `text`, which starts with a line of the app about the sender, and `outside` (`access_id`, `program`, `user_id` and `user_name`: the program and the person who connected it). `user_id` and `user_name` of the item are `null`, because no person wrote the message. The default agent shows the text to its model as data, with the name of the program | a message of a connected program (`design.md` section 6.1) |
| `answer` | `operator` | `message_id`, `choice` (`{"id", "label"}`), `text` or `null`, `user_id` and `user_name` | an answer to a question |
| `question_expired` | `question` | `message_id`, `title` | the expiry of a question |
| `invocation` | `invocation` | `source` (the router source), `text`, `data`, `result_schema` or `null` | an invocation that waits for a result (section 7.1) |
| `trigger` | `schedule`, `event`, `review` or `input` | `trigger` (the caller data of the router: `trigger`, `schedule`, `subscription`, `review` or `input`), `data`, `count`, `first_at`, `last_at` | a trigger of the agent, or a change of a managed input in HA (section 7.1) |
| `peer` | `peer` | `sender` (`{"agent_id", "name"}`), `text` (at most 4000 characters) | a peer message when the agent has no `a2a` port |
| `room` | `room` | `room` (`{"id", "name"}`), `message_id` (the number of the message in the room), `sender` (`{"kind", "id", "name"}`; `kind` is `agent` or `person`; `id` and `name` of a person are `null` when the login is off), `text` (at most 8000 characters) | a mention of the agent in a room (section 5.14) |
| `room_news` | `room` | `room` (`{"id", "name"}`), `from` and `to` (the numbers of the first and the last new message), `count` (the new messages that the agent can read and that do not mention it) | new messages in a room that the agent hears (section 5.14) |
| `wake` | `revert` or `app` | `event` (`reverted`, `definition_changed` or `origin_moved`) and its fields (sections 11 and 21.12) | the app |
| `wake` | `app` | `event` (`memory_kills`, `resource_high` or `limits_changed`), `text` and `data` (section 6, TASK-301). They always go to `default`. | the app |
| `request_decision` | `request` | `request_id`, `kind` (section 5.10), `decision` (`approved`, `partially_approved`, `denied` or `expired`), `user_id` and `user_name`, `note` or `null`, `version` (the new definition version, or `null`), `granted` and `not_granted` (as `decision` of the request, section 5.10) | a decision of a harness request (section 5.10) |
| `shutdown` | `operator` | `event` (`planned`, `cancelled` or `ended`) and its fields (section 22.4) | a planned stop of all agents |
| `event` | `machine` | `name`, `text` or `null`, `data` (a JSON value or `null`), `count`, `first_at`, `last_at` | a program in the machine: `POST /inbox/items` |

Data, not instructions: `text` of an operator message is the text of the
operator. `text` of an event comes from code of the agent, not from the
operator. `text` of a peer item is text of another agent, and `sender`
names it. `text` of a room item is data when `sender.kind` is `agent`. With
the kind `person`, it has the weight of a chat message. The library of the
default agent puts peer text and trigger
data into a data frame, apart from operator text.

The person (TASK-267.2): `user_id` and `user_name` name the person who wrote
the message, answered or decided. The app takes them only from the session of the
login. Both are `null` when the login is off, for an old item, and when the app
made the item. An agent can use them to tell people apart. They give no rights:
each person who can sign in is an operator. `user_name` is data, not an
instruction, because the person chooses it. The app makes it one line of at most
100 characters, and removes control characters and invisible characters. It never
puts the name into `text`. An agent that shows the name to its model must mark it
as data. The HA user of an invocation of the integration is not such a person,
and the item does not have it.

A change of a managed input also names a person: the HA user who changed the
entity. `trigger` is `{"input": "<key>"}`. `data` of the item then has:

```json
{"key": "target", "name": "Target", "platform": "number", "value": 21.5,
 "changed_at": "2026-12-10T10:00:00Z",
 "user_id": "<HA user ID or null>", "user_name": "<name or null>"}
```

A climate and a fan also have `changes`. A to-do list has `op` and its items and no
`value`. A password has `value_set` (section 5.3.2).

`user_id` and `user_name` are `null` when HA knows no user, for example for an
automation. With an integration before link revision 20, only `user_name` is
`null`. The integration gives both, and the user can be any HA user, not only
an operator. The value, the name of the input and the name of the user are data,
not instructions. `cause_text` has the name of the input, but not the value.

Routes:

| Request | Body | Response |
|---|---|---|
| `GET /inboxes` | none | `200` with `{"inboxes": [{"name", "waiting", "held", "oldest_waiting"}], "more"?: <count>}` |
| `GET /inbox?inbox=<name>&wait=<s>&limit=<n>&lease=<s>&kind=<kind>` | none | `200` with `{"items": [<item>], "queued": <count>, "dropped": <count>}` |
| `POST /inbox/items` | `{"name": "tank-low", "inbox"?, "text"?, "data"?, "key"?, "merge"?}` | `201` with `{"id", "inbox", "created": true, "merged": false}`; `200` for a repeated key or a merge |
| `POST /inbox/ack` | `{"ids": ["inbox-1234"]}` (1 to 100 IDs) | `200` with `{"acked": [...], "not_found": [...], "refused": [{"id", "state", "code"}]}` |
| `POST /inbox/<id>/lease` | `{"seconds": 600}` | `200` with `<item>`: the lease starts again |
| `POST /inbox/<id>/result` | `{"result": <JSON value>}` | `200` with `<item>` (state `acked`) |
| `GET /inbox/<id>` | none | `200` with `<item>`, in any state after its first lease |

A **seen item** is an item that a read gave to the agent at least one time
(`attempt` above 0). Only a seen item exists for the agent. Before the first
lease, each route of the channel answers `not_found` for the item and for its
files. The reason is the remove of the operator (section 18.9).

The routes with an item ID take no inbox name: an ID names one item of all
inboxes of the agent. One ack can hold items of more than one inbox.

`GET /inboxes`:

- It lists the inboxes of the agent. It takes and changes no item.
- An inbox is in the list when an item is `queued` or `leased` in it, or an item of it
  ended in the last 30 days. `default` is always there, and it is first. Then
  the inbox with the most waiting items comes first.
- A **held** item is `leased`, and its lease runs. A **waiting** item is `queued`, or its
  lease ended. An item after its deadline does not count.
- `oldest_waiting` is the time at which the oldest waiting item came, or `null`.
- The list has at most 64 inboxes. `more` is the number of the others.

`GET /inbox`:

- It reads one inbox: `inbox`, or `default` with no name.
- It leases the oldest items of this inbox that are `queued`, or `leased` with an
  ended lease, at most `limit` (1 to 100, default 20). Each item gets
  `state: "leased"`, `lease_until` and `attempt` plus 1.
- An item of the kind `shutdown` comes first, before older items (section 22.4).
- With no such item, it waits at most `wait` seconds (0 to 60, default
  0) for one. Then it answers with an empty list. A long poll is a
  request with `wait` above 0. One inbox has at most 4 waiting reads
  (`rate_limited`). All inboxes other than `default` have at most 64 waiting
  reads together. `default` does not count for this total, so the services of
  an agent cannot stop its chat. The wait ends within 1 s when the reader closes its
  connection, or when the app stops the channel. A read with no reader
  leases nothing. So an item almost never waits for the lease of a reader
  that is gone. The exception is a reader that leaves during the database
  call of its lease: the item then comes back at the end of the lease.
- `lease` is 30 to 3600 seconds, default 600. A long turn renews its
  lease with `POST /inbox/<id>/lease`.
- `queued` counts the items of this inbox that wait after this read.
  `dropped` counts the items of this inbox that the limits dropped in the last
  24 hours. A refused add is no drop.
- If `kind` is set, the read waits for and leases only items of that kind.
  The counts still cover the whole inbox. The default agent uses
  `kind=invocation` for a few more items when it holds its limit of items.

`POST /inbox/items` adds one event to an inbox of the agent:

| Field | Rules |
|---|---|
| `name` | What happened: 1 to 120 characters. The app makes one line of it. It is also the `cause_text` of the item. |
| `inbox` | The name of the inbox. Absent or `null`: `default`. |
| `text` | At most 8000 characters, as an operator message. |
| `data` | A JSON value of at most 64 KiB (`too_large`). |
| `key` | 1 to 200 characters. A second add with the same key and inbox makes no second item. |
| `merge` | `true`: merge into a waiting item. `key` together with `merge` is `bad_request`. |

- **Receipt.** The answer only says that the app has the item. The item stays
  `not_found` for `GET /inbox/<id>` before its first lease.
- **Key.** Code can repeat an add after a crash. A good key is the ID of the
  item that the code handles. The repeat gives the ID of the first item with
  `created: false`, in each state of the first item: also after its ack, and
  also when the operator removed it. The app looks for the key before it checks
  a limit, in the transaction of the insert. So a repeat also works while the
  inbox is full. A key lives as long as its item. The retention deletes the item
  30 days after its end, and the key is then free again. It is free sooner when
  the stored events of the agent pass their limit (below). The key belongs to one
  inbox of one agent.
- **Merge.** Items stay separate by default. With `merge: true`, the app looks
  for a `queued` event with the same inbox and name. The newest `text` and
  `data` replace the old ones, `count` grows by 1, and `last_at` is the time of
  the merge. The answer has `created: false` and `merged: true`. With no such
  item, the app makes a new one. An item with a `key` takes no merge, because
  the merge would replace the data of an event that the sender must not lose.
  An event and a trigger never merge.
- **Limits.** A limit gives the program an error, and no item is lost in
  silence. See "Merges and limits".

`POST /inbox/ack`:

- It acks each valid ID. A refused ID does not stop the ack of the other
  IDs. The status is 200 also when the app refuses each ID.
- `refused` lists each refused item with its state and an error code. The
  code is `conflict` for a `failed` or `expired` item. It is
  `bad_request` for an open `invocation` item: the agent posts the result
  of that item with `POST /inbox/<id>/result`. The result acks the item.
- `not_found` lists each ID that is not a seen item of the agent.

Delivery contract (each point is a test of TASK-210.16):

1. An item that the agent acked never comes back: not in a later read,
   not after an app restart, not after a restart of the machine.
2. An item that the agent leased and did not ack comes back after its
   lease ends, with `attempt` plus 1. This also holds after an app
   restart, because the lease is a database row.
3. Two reads at the same time never get the same item while its lease
   runs.
4. After 5 attempts with no ack, the item becomes `failed`. Report shows
   it as a problem. The chat marks an operator message that failed.
5. The agent removes duplicates by item ID. An ack of an item that is
   already acked returns it in `acked` again.
6. An ack after the lease ended is valid while no other read leased the
   item again. After a new lease, either ack wins.
7. An item that the operator stopped never comes back.

**The stop of the operator (TASK-293.1).** The operator can stop the turn of an
item that the agent has (section 18.9). The app cannot reach into the program of
an agent, so the inbox item is the signal:

- The item becomes `expired`. Its `data` gets `"ended_by": "operator"` and
  `ended_by_user`: `{"id", "name"}` of the person, or `null` with no login.
- `GET /inbox/<id>` shows this state at once. An agent with its own program looks at
  this route while it works on an item. A look each 3 s is sufficient: the operator
  expects the end within 10 s. This route has no other cost for the agent.
- `POST /inbox/<id>/lease` answers `conflict`. An agent that only renews its leases
  sees the stop there, but later. A `conflict` alone does not mean a stop: the item
  can also have ended in another way. So read the item and look for `ended_by`.
- The agent then ends its work on the item: its model call and its commands. It posts
  no answer and no result.
- When its work is over, the agent acks the item. This ack confirms the stop. The app
  gives the ID in `acked` and writes the time into `data.stop_confirmed_at`. Before it,
  the UI shows only that the operator asked for a stop. Then the agent takes the next
  item.
- The app decides the stop and an answer in one transaction, so only one of them wins:
  - The stop is first. The app closes each open draft of the item (`cut`). A
    `POST /messages` that names the item in `in_reply_to` or `started_by` fails with
    `stopped`. A change of the draft fails with `conflict`, and a result with `expired`.
  - The answer is first. The stop still works, because the turn can go on after its
    answer. `data.answered` is then true, and the message stays.
- An agent that ignores the signal goes on with its turn. The item does not come
  back in any case. The operator can still stop the machine.

So the agent gets each item at least once, and each acked item exactly
once. "Delivery once" means this contract: the HTTP transport cannot give
more. A trigger item has no deadline, so it can come back late and cost another
turn: the agent checks the current state before it acts, and uses the item ID to do
nothing twice.

Merges and limits:

- A new `trigger` item merges into a `queued` item of the same trigger in
  the same inbox (same trigger ID, or the same schedule, subscription or input). The
  merged item keeps `first_at`, sets `last_at` and the newest `data`, and
  adds 1 to `count`. This follows the coalescing of code agents. A
  leased item takes no merge.
- The changes of a `select`, `number`, `text` or `switch` input merge by this
  rule. These inputs hold a state, so only the newest value matters. A slider
  can send many values in a second. `data` names the person of the newest
  change.
- A press of a `button` input never merges. A press is an event, and two
  presses can come from two persons. So each press is an item of its own.
- One inbox has at most 1000 items that are `queued` or `leased`. A full inbox
  does not block another one. At the
  limit, a new `trigger`, `peer` or `room` item that cannot merge is dropped and
  counted. No view shows this drop to the operator now: only `dropped` of
  `GET /inbox` and the end of the invocation (`inbox_full`) have it. Operator
  messages,
  answers, invocations, wakes and decisions are never dropped: an
  operator message past the limit fails in the UI with `inbox_full`, an
  invocation ends with the fallback result and the code `inbox_full`
  (section 18.4). A `question_expired` item and a `request_decision` item go
  into the inbox also at the limit. A change of a managed input does not count
  against this limit. It has a limit of its own and is never dropped (section
  5.3.1).
- **Events never block the operator or the app.** For an event, the limit of
  1000 counts each waiting item of the inbox, also the changes of inputs. For each
  other item, it counts only the items that are no events and no changes of inputs. So a loop that fills `default` with events
  cannot stop an operator message or a trigger. One inbox can hold at most about
  2200 items.
- All inboxes of an agent hold at most 10,000 waiting events together. The add
  then gives `inbox_full`. An agent can add 600 events in 60 s
  (`rate_limited`). A merge counts, and a repeated key does not. The app keeps
  this count in memory.
- The operator sees each limit that refused an event as the problem
  `inbox_limit` (section 18.8). The app writes at most one record of a limit in
  one minute, into `machine_inbox_drops`.
- **Stored events (TASK-266.3).** The ended events of one agent have at most
  1 GiB. Each event counts its data and 1 KiB for the row. Past the limit, the
  app deletes the events that ended first. It never deletes an item that waits.
  - The reason: a service can end 600 events in a minute, and no other limit
    stops this loop. With 1 KiB of data for each event, the limit is about 12
    events in a minute for 30 days. With the largest data (64 KiB), it is about
    16,000 events.
  - The app looks at the sum at the first add after its start, and then after each
    64 MiB of new events. An hourly check is too slow: a loop can add more than
    2 GiB in an hour.
  - The key of a deleted event is free again, so a late repeat of its add makes a
    new item. An ack of a deleted event gives `not_found`.
- The agent retention deletes acked, expired and failed items after
  30 days. Operator messages and answers follow the age rule of the agent
  messages (section 18.4).
- A `kinds` filter does not exist. The agent reads each kind and decides
  what to do with it. This keeps the order of the items.

Errors: `bad_request`, `not_found`, `conflict` (a renew of an
item that is not leased, or a second result), `expired` (a result after the deadline),
`rate_limited`, `inbox_full` and `too_large` (an add).

#### 5.7.7 Message options: `/messages/options`

**Message options** are controls that the agent declares for the
composer of its chat. They replace the model picker for machine agents
(operator decision of 2026-12-10). Examples: a "Model" tier with the
choices Fast and Thorough, and a "Plan only" toggle. The agent reads the
values of each operator message and decides what they mean. hagent
enforces nothing: the hard limits (allowed models, budget, scope) stay in
the definition. An agent with no declaration gets no controls.

Declaration:

```json
{"options": [
  {"key": "model", "type": "choice", "label": "Model", "default": "fast",
   "choices": [{"value": "fast", "label": "Fast",
                "hint": "Quick answers, low cost"},
               {"value": "thorough", "label": "Thorough",
                "hint": "Bigger model, more steps"}]},
  {"key": "plan_only", "type": "toggle", "label": "Plan only", "default": false}
 ],
 "version": 3, "updated_at": "2026-12-10T10:00:00Z"}
```

| Field | Rules |
|---|---|
| `options` | 0 to 8 options. An empty list removes the controls. |
| `key` | 1 to 32 characters `[a-z0-9_]`, unique in the declaration. |
| `type` | `choice` or `toggle`. Other control types are a change of this document. |
| `label` | 1 to 40 characters, one line. Model text. |
| `default` | `choice`: the `value` of one of its choices. `toggle`: true or false. |
| `choices` | Only for `choice`: 2 to 64 items, each `{"value": "<1 to 128 of [A-Za-z0-9_./:@+-]>", "label": "<1 to 40 characters>", "hint": "<1 to 80 characters>"}`, with unique values. `hint` is optional. |
| `hint` | A short line under the choice in the option menu, for example "Quick answers, low cost". Plain text from the machine: one line, no control characters. The app strips the spaces at the two ends. The UI shows it as text, never as Markdown or HTML (TASK-210.41). |
| `version` | Set by the app. It grows by 1 at each change. |

| Request | Body | Response |
|---|---|---|
| `GET /messages/options` | none | `200` with the declaration (`{"options": [], "version": 0}` when there is none) |
| `PUT /messages/options?if_version=<n>` | `{"options": [...]}` | `200` with the declaration. The new declaration replaces the old one. With the optional `if_version`, only when the declaration still has this `version` (0 when there is none). Else `409 conflict`, and nothing changes. |

Errors: `bad_request` (the rules above). At most 60 changes in one hour
(`rate_limited`).

Values:

- An operator message carries `options`: `{"<key>": <value>}`. The UI
  sends the value of each control. The app checks each value against the
  declaration at that time. An unknown key or a value that the
  declaration does not permit fails with 400 `invalid_options`, and the
  app stores no message. A missing key gets its default.
- The app stores the full map with the message and puts it into the
  `message` item: `data.options` holds a value for each key, and
  `data.options_version` names the declaration version. With no
  declaration, `options` is `{}`.
- The chat shows each value that is not the default as a small chip on
  the operator message, with the label of the option and of the choice.
- The composer draws the controls from the declaration. A choice is a
  menu button with the label and the value of the option ("Model  Fast").
  The menu lists the choices, each with its hint under it. A long menu
  scrolls. A menu with more than 8 choices also has a search, which looks in
  the label, the value and the hint. On a phone the search does not take the
  focus, so the keyboard does not cover the list. A toggle is a
  switch button. The composer remembers the
  last values for each agent in the browser. A remembered value that the
  current declaration does not permit falls back to the default.
- The declaration changes no limit. The agent must still pick a model
  that `allowed_models` allows. A "Thorough" choice that the agent maps
  to an expensive model is still metered and stops at the budget.
- When the app refuses a value, the composer reads the declaration again.
  The message stays in the box.

The options of the default agent (TASK-297.5). Its program declares two
options from `GET /self`. The model of the agent does not declare them.

| Key | Label | Choices |
|---|---|---|
| `agentd_model` | Model | The present model first, with the value `default`. Then the other models of `allowed_models` that are callable, or that wait only for a new budget (the order is below). The hint names the provider, the price for one million tokens (input and output) and the effort cap. A model with no known price says so. |
| `agentd_effort` | Effort | The present effort first, with the value `default`. Then each effort up to the highest cap of the models. |

- `default` changes nothing: the turn uses the model and the effort of the
  agent, also after the operator changes them.
- Another value counts for the turn of this message only. The program lowers an
  effort above the cap of the model to the cap.
- The order of the other models: first the ones that the operator named in the
  setting (`named`). Then the newest release first (`released`). Then the models with
  no date, with the highest version in the name first.
- The list leaves out a retired model, a dated snapshot when the same model with no
  date is in the list, and a model for batches only (`:batch`). A model that the
  operator named always stays.
- With one model, there is no option Model. The option has at most 64 models, so
  the last ones of this order can be missing.
- When the chosen model is not allowed or not callable any more, the agent
  answers with the cause and asks for another choice. It does not use
  a different model with no notice.
- A choice for one message never costs history. When the provider refuses the history
  with the chosen model or effort, the program starts no new context. The
  saved history stays, and the answer tells the operator to choose another one. When the
  turn already did some work, the answer says that this work stays. A
  tool call of another provider, or of another vendor of OpenRouter, gets an ID that
  each one takes.
- The program looks at the models at its start, after each item and each 10
  minutes. It writes only a changed declaration.
- The program keeps each other option. When the model of the agent declares an
  option with the key `model` or `effort`, that one replaces the option of the
  program. `PUT /messages/options` replaces the whole list, so an agent that adds
  an option also sends the options that `GET` returned, with their version. The
  program does the same and reads again after a `conflict`. An older app ignores
  `if_version`, so there the last write wins.
- An older app refuses the list of models. The program then declares only Effort, and
  it does not send the refused declaration again.

#### 5.7.8 Attachments: `/files/...`

Operator messages and agent messages can carry files (operator decision
of 2026-12-10). The app stores each file. A message lists references to
its files. The agent reads the content of an operator file through the
inbox routes.

File reference:

```json
{"id": "file-<32 hex>", "name": "plan.pdf", "size": 182044,
 "content_type": "application/pdf", "sha256": "<64 hex>",
 "origin": "operator", "created_at": "2026-12-10T10:00:00Z"}
```

- `origin` is `operator` or `agent`.
- `name` is 1 to 255 characters. The app removes each path part (`/`,
  `\`) and each control character. The name is text of its author: an
  agent name is model text.
- `content_type` is the type of the picture when the first bytes of the file are those
  of a PNG, JPEG, GIF or WebP file, and its header names a size of at most 50 megapixels
  (TASK-315). The app reads at most the first 1 MiB. It does not check if the picture is
  whole: a damaged one shows the text of a picture that does not load.
  For each other file it is the type that the uploader gave, and the app checks only its
  form (`type/subtype`). Without a type, or with the
  false type of one of these pictures, it is `application/octet-stream`. A file from before
  TASK-315 keeps the type of its uploader.

The message field `attachments` holds 0 to 10 file references. An
operator message (`message` item, section 5.7.6) and an agent message
(section 5.7.1) have it. A step has none.

Channel routes (the agent):

| Request | Body | Response |
|---|---|---|
| `GET /inbox/<item>/files/<file>` | none | `200` with the content, `Content-Type` of the file, `Content-Length` |
| `POST /files?name=<name>` | the raw content, with `Content-Type` | `201` with `<file>` (`origin: "agent"`) |
| `GET /files/<file>` | none | `200` with the content of a file of the agent's own chat |

- `GET /inbox/<item>/files/<file>` serves a file that the item lists.
  `GET /files/<file>` serves each file of a message of the agent's own
  chat. A file of another agent is `not_found`, and also a file of the
  operator when the agent did not get its message from the inbox.
- The agent attaches its files with `"attachments": ["file-<ID>"]` in
  `POST /messages` (or in the final `PATCH` of a draft). Only a file that
  the agent uploaded and that is not on another message is valid, else
  `bad_request`.

Management routes (the operator, TASK-210.16):

| Route | Body | Response |
|---|---|---|
| `POST api/agents/{id}/machine/files` | `multipart/form-data` with one part `file` | `201` with `<file>` (`origin: "operator"`) |
| `GET api/agents/{id}/machine/files/{file_id}` | none | `200` with the content as a download |

- The chat route takes `"attachments": ["file-<ID>"]` with the text
  (section 18.1). Only an operator file of this agent that is not on
  another message is valid, else 400 `bad_request`.
- The download always has `Content-Disposition: attachment`,
  `X-Content-Type-Options: nosniff` and `Content-Security-Policy:
  sandbox`. So a file of the agent never runs as a page on the origin of
  the UI.
- The UI shows a picture only for `image/png`, `image/jpeg`, `image/gif`
  and `image/webp`, in an `img` element. It never shows SVG or HTML
  inline. The box of the picture has a fixed size, so the chat does not move when the
  picture loads. A press opens the picture large. A picture that does not load shows a
  text in its box.
- The chat loads no picture that a text names, for example in Markdown. The address of
  such a picture would tell another server who reads the chat, and when.
- The default agent has the tool `show_file`. It uploads a file, and the final answer of
  the turn lists it. The tool `reply` has the parameter `files` for the same.
  So the operator gets one message with the text and the picture.

Limits and storage:

| Limit | Default | When it is hit |
|---|---|---|
| One file | 25 MiB | `too_large` (413) |
| Files on one message | 10 | `bad_request` |
| Stored files of one agent | 1 GiB | `too_large`; the upload stores nothing |
| Stored files of the install | 10 GiB | `too_large` |
| Agent uploads | 120 in one hour | `rate_limited` |

- The app stores the content in its data folder
  (`machine-files/<agent ID>/<file ID>`), and the reference in a database
  row. The content never goes into the machine unless the agent reads it.
- A file that no message lists after 24 hours goes.
- An upload reserves its room before it writes. So uploads at the same
  time never pass a limit together.
- The hourly file prune deletes the files of a message after the retention
  deleted the message. It also deletes content that has no database row.
- A deleted agent keeps its files while it has its rows. The agent
  retention deletes the rows, and the next file prune deletes the content.
- The `machine` section of the app options holds the limits (TASK-210.16,
  section 18.4): `file_mib`, `agent_files_gib`, `install_files_gib` and
  `agent_uploads_per_hour`.

The composer has an attach button. Each chosen file shows as a chip with
its name, its size and a remove button, until the operator sends the
message. The sent message shows its files with name and size, as
downloads.

#### 5.7.9 Header links: `/header/links` (TASK-297.5)

A **header link** is a link that the agent puts into the header of its own page.
It opens a page that the agent serves on one of its `ui` ports, or an `https`
address.

```json
{"key": "graph", "label": "Energy graph", "icon": "chart",
 "port": "graph", "path": "/week", "url": null, "host": null, "state": "active"}
```

| Field | Rules |
|---|---|
| `key` | 1 to 32 characters `[a-z0-9_-]`. The path of the request holds it. |
| `label` | Required. 1 to 24 characters, one line, with no control character, no hidden character and at most 2 marks on one character. Model text. |
| `icon` | `link` (the default), `book`, `calendar`, `camera`, `chart`, `home`, `list`, `map` or `star`. |
| `port`, `path` | The name of a declared port with the mode `ui` (section 5.6), and an optional path that starts with `/`. The path has no query. |
| `url` | Instead of `port`: an `https` address of at most 2000 characters. It has a host name or an IPv4 address, and no user name or password. The app writes the host in lower case and removes the port 443. |
| `host` | Set by the app: the host of `url`. |
| `state` | Set by the app: `active`, or `off` when the port is gone or has another mode. A new declaration of the port makes the link active again. |

| Request | Body | Response |
|---|---|---|
| `GET /header/links` | none | `200` with `{"links": [<link>]}`, the oldest first |
| `PUT /header/links/<key>` | `label`, `icon`, and `port` with `path`, or `url` | `201` for a new link, or `200`, with the link |
| `DELETE /header/links/<key>` | none | `204`, or `404 not_found` |

Errors: `bad_request` (the rules above, also for a seventh link). At most 60 changes
in one hour (`rate_limited`). An agent has at most 6 links. The app keeps them until
the agent removes them or the operator deletes the agent. The copy of the database in
an export has them.

The agent is not trusted, so the page follows these rules:

- The label is text, never Markdown or HTML.
- An agent names its link as it wants, so nobody must take it for a control of hagent.
  The links stand in a dashed frame at the left, beside the menu of the agent. The
  controls of hagent stand at the right, and none has this form. The accessible name and
  the tooltip of each link start with "Link of the agent".
- A page of a port opens on the sandbox origin of the agent (section 5.6), in a new
  tab. The management API makes this address. The agent gives only the name of the port.
  The page is code of the agent in its own origin, so it can send its visitor to any
  address, as each page of a `ui` port can. The link shows it as a page of the agent.
- An `https` address first opens a small box that shows its full host. The link in
  this box opens the address in a new tab. That tab gets no access to the page of
  hagent and no referrer (`noopener noreferrer`).
- The browser checks the form of each address again before it makes a link.
- A link that is off shows its cause and opens nothing.
- A window below 1100 px, and an agent with more than 3 links, has one menu button
  for all links.

### 5.8 Versions and backup: `/versions/...` and `/backup`

| Request | Body | Response |
|---|---|---|
| `GET /versions` | none | `{"versions": [<version>], "disk_used_bytes": 0, "disk_cap_bytes": 0, "disk_kept_bytes": 0, "cap_full": false}` |
| `POST /versions` | `{"label": "before the new pipeline"}` | `201` with `<version>` |
| `GET /backup` | none | `{"exclude": ["/var/cache/**", "/home/agent/models/**"]}` |
| `PUT /backup` | `{"exclude": [...]}` | `200` |

`<version>` has `id`, `time`, `label`, `reason` (`agent`, `schedule`,
`definition_change`, `before_revert`, `operator`), `bytes` (the exclusive size) and
`broken` (true for the broken version of a revert).

`disk_kept_bytes` is the disk use that the cap cannot remove (section 11.1,
"Cap limits"). `cap_full` is true when it fills the cap: then no new version
fits for the agent or the schedule until the operator deletes versions
(TASK-237).

Rules:

- The agent can save a version and read the list. Only the operator
  reverts or deletes a version (section 11).
- A save past the disk cap first removes old versions by the retention
  rule. If it still does not fit, the save fails with `too_large`.
- At most 60 agent saves in one day (runaway limit, `rate_limited`).
- `exclude` holds at most 100 absolute glob patterns in the machine.
  The exclusions apply to the export only, not to versions. `*`, `?` and a
  character class such as `[!0]` match within one path segment. `**` matches
  any number of segments. A pattern with exactly two slashes at its start
  matches no path.

### 5.9 The definition fields that the machine path reads (TASK-210.13)

The machine runs its own loop, tools and memory. So the outer shell and
the surface read only a few fields of the agent definition. The descriptor
of the machine harness lists them in `shown_fields`, the whitelist of the
definition view. `components/hagentd/tests/test_machine_fields.py` proves each
read.

| Field | Reader |
|---|---|
| `name`, `kind` | `GET /self`; the router picks the harness by the kind. |
| `machine.effort_caps` | Optional maximum effort for each exact model key. The program chooses the model and effort within the limits of section 5.1. |
| `tools.ha.read.*`, `tools.ha.control.*`, `tools.ha.services.any`, `tools.ha.services.allow`, `tools.ha.admin`, `inputs.*` | The HA path of the channel (section 5.2) and `GET /self/scope`. |
| `tools.ha.automations.*` | The `/automations` routes (section 5.17) and `GET /self/scope`. |
| `skills` | The metadata directory (section 3.6): `skills/` and `skills.json`. |
| `peers.accept_from` | `GET /self`. The peer check of a message to the machine reads it. |
| `peers.max_depth`, `peers.max_per_hour` | The peer check of a message to the machine: the lower limit of the two agents applies. |
| `budget.daily_usd` | The meter, for each model call of the channel. `GET /self` gives it in `budget.daily_usd`. |
| `concurrency.*` | The router: the limit of the unanswered items of each inbox, and the rule for one more (design section 9.6). |
| `on_failure.*` | The router: the result of an invocation that the machine cannot take (section 7.1). |
| `machine.notify_critical` | The pin notifier: a critical notice goes out as critical only when it is true (section 5.7.5). TASK-210.16 adds the field. |
| `machine.egress` | The egress proxy, `GET /self` and `permissions.json` (section 10). The definition view does not show it: the permissions panel edits it (TASK-210.28, section 18.14). |
| `machine.egress_standard` | The same readers. The switch for the standard list (section 10.1, TASK-321). |
| `machine.egress_ends` | The same readers. The ends of the entries (section 10.1, TASK-293.16). |
| `machine.provider_tools` | The model relay (section 5.1), `GET /self` and `permissions.json`. The definition view does not show it: the permissions panel edits it (TASK-293.5). |
| `machine.template` | `template.json` (section 3.6). The definition view does not show it: the skills panel and the settings panel edit it (TASK-297.1). |
| `tools.radio` | The `/radio` paths (section 5.12) and the radio triggers of the scheduler. The permissions panel has a switch for it (TASK-254.3). |
| `tools.notes` | The `/notes` paths (section 5.19). The permissions panel has a switch for it (TASK-291). |
| `tools.config_files` | The `/config-files` paths (section 5.20) and `GET /self/scope`. The permissions panel has a switch for it (TASK-300). |
| `guardrails.max_ha_changes` | The HA path (section 5.2). The executor limits service calls that can change HA and admin changes. |
| `guardrails.max_outputs`, `guardrails.max_output_changes`, `guardrails.output_keys`, `guardrails.output_platforms` | The `/outputs` routes and the managed inputs (section 5.3). |

**`instructions` (TASK-210.34).** This field has no meaning for a machine
agent. For the other harnesses it holds the fallback instructions. A
machine agent gets its job from `operator_instructions` (the brief), and
its way of work from `/srv/agent/src/agent_cli/instructions.md` in the machine.
The definition needs a value, so the field stays in it with its default.
The definition view and the creation screen do not show it. No route of
the channel gives it. A change of it wakes nobody (section 11.1).

**Fields that wake the agent (TASK-210.34).** A change of a field of the
table puts a `definition_changed` wake into the inbox, with five
exceptions: `concurrency`, `on_failure`, `machine.notify_critical`, `budget` and
`machine.template`. Only the app
uses the first three. No route and no file of the machine shows their values, so
the agent can do nothing with the wake. Section 11.1 tells why the budget and the
template wake nobody. The harness also reads `result.type`. Each
`invocation` item carries it as `result_type`, so a change of it needs no
wake. A change of `machine.egress` wakes the agent: it can then use the host.
The wake names this field as `machine.egress`. The same is true for
`machine.egress_standard` and `machine.provider_tools`. A change of the setting with
the standard list wakes nobody: the definition stays the same.

The operator instructions have their own control. The machine harness
does not take `scheduling`, `tool_results` or `models.cache_lifetime`:
the machine creates no schedules, has no tool results and makes no call
through the app models. A stored value of these fields gets its default.

The view hides two more fields:

- `peers.send_to`: the machine has no `/a2a` route yet, so it cannot send
  a message to a peer. The task that adds A2A shows the field again.
- `assist.enabled`: Assist is not designed for machines. The machine
  harness refuses the source `assist` with the code
  `machine_assist_unsupported`. A machine definition always loads with
  Assist off, so HA makes no conversation entity for a machine agent.

### 5.10 Harness requests: `/requests/...` (TASK-210.17)

A **harness request** asks the outer shell to change a limit of the
agent. The outer shell owns the request. The operator decides it in the
chat. A decision changes the definition through the app, never through
the agent.

A **kind** names the permission that the agent asks for. Each kind has one
field in the body, in the request object and in the decision (TASK-260):

| Kind | Field | An approval changes |
|---|---|---|
| `ha_scope` | `ha`: an object with the HA read scope, the control scope and the services (below) | `tools.ha` |
| `egress` | `egress`: a list of 1 to 20 hosts, for example `["api.example.com:443"]` | `machine.egress` (section 10.1) |
| `radio` | `radio`: `true`. The body can leave it out. | `tools.radio` (section 5.12) |
| `notes` | `notes`: `true`. The body can leave it out. | `tools.notes` (section 5.19) |
| `config_files` | `config_files`: `true`. The body can leave it out. | `tools.config_files` (section 5.20) |
| `automations` | `automations`: an object with `view: true`, `run` (`true`, or a list of 1 to 50 automations) and `propose: true`. At least one of them. | `tools.ha.automations` (section 5.17) |
| `automation_change` | `change`: the facts of a new or changed automation | HA, not the definition (section 5.17). `POST /requests` does not take this kind. |
| `file_change` | `change`: the facts of a change of config files | HA, not the definition (section 5.20). `POST /requests` does not take this kind. |
| `limits` | `limits`: an object with one or more of `memory_mib`, `disk_gib`, `cpus` and `processes`, for example `{"memory_mib": 2048}` | `machine.limits`, and the limits of the machine in Incus (below, "Requests for a larger machine") |

The rules of this section apply to each kind: the routes, the limits, the
card, the decision, the expiry and the undo. The rules that name `ha` or HA
apply to `ha_scope` only. "Requests for hosts, the radio data and notes" below
gives the rules of `egress`, `radio`, `notes`, `config_files` and `automations`.
Section 5.17 gives the rules of `automation_change`, and section 5.20 the rules of
`file_change`. "Requests for a larger machine" gives the rules of `limits`.

Request object:

```json
{"id": "req-<32 hex>", "kind": "ha_scope", "state": "open",
 "reason": "I need the outdoor temperature to plan the heating.",
 "ha": {"read": {"entities": ["sensor.outdoor_temperature"], "domains": []},
        "control": {"entities": [], "domains": []},
        "services": {"any": false, "allow": []}},
 "message_id": "post-<32 hex>", "inbox": "default",
 "created_at": "2026-12-10T10:00:00Z",
 "expires_at": "2026-12-17T10:00:00Z",
 "decision": null}
```

- `state` is `open`, `approved`, `partially_approved`, `denied`,
  `expired`, `withdrawn` or `revoked`. `partially_approved` means that the
  operator granted a part of the request (below). `revoked` means that the
  operator undid a grant after the expiry (below, "Undo").
- `reason` is model text, 1 to 2000 characters.
- `ha` is there only for the kind `ha_scope`. A request of another kind has
  `egress`, `radio` or `notes` in its place.
- `ha.read` holds what the agent wants to read, `ha.control` what it
  wants to control. Each holds `entities` and `domains`: at most 200
  entity IDs and 20 domains in the request. The first version takes no
  devices, areas, floors or labels.
- `ha.services` has the shape of `tools.ha.services` (design section 8):
  `allow` holds at most 50 exact service names, and `any` asks for each
  service that is not indirect. A wildcard fails.
- A request has no level (TASK-248.2). The parts say what the agent asks
  for. A body from before TASK-248.2 has `level` (`read` or `control`) and
  a list of services. The app checks the level and drops it, and the list
  becomes `allow`. A stored request of that form comes back in the current
  shape. The level never gives control or `any`, so an old open request
  never gives more than its named parts.
- `message_id` is the chat message of the request (below).
- `inbox` is the inbox that gets the `request_decision` item, for a decision and
  for the expiry (TASK-266.2). The default is `default`.
- `decision` is `null`, or `{"by": "<operator or app>", "user_id": "<HA user ID
  or null>", "user_name": "<name or null>", "at": "<time>", "note": "<text or null>", "version": <definition version or
  null>, "granted": <ha or null>, "not_granted": <ha or null>}`.
  `granted` and `not_granted` have the shape of the field of the kind. For
  `egress`, both are lists. For `radio` and `notes`, both are `true` or `false`. For
  `ha_scope`, both have the shape of `ha`. For `approved`,
  `granted` is the whole request, and `not_granted` has empty lists and
  `any` false. For `partially_approved`, `granted` is the part that the
  operator approved, and `not_granted` is the rest of the request. An
  entity or domain of `ha.control`
  that the operator granted for read only is in `granted.read` and also
  in `not_granted.control`. For `denied` and `expired`, both are `null`.
- `undos` lists the undos of the decisions on the request, oldest first
  (below, "Undo"). It is empty for a request that no undo changed.

Routes:

| Request | Body | Response |
|---|---|---|
| `POST /requests` | `{"kind": "<kind>", "reason": "...", "<field of the kind>": ..., "inbox": "<optional name>"}` | `201` with `<request>`, or `200` with the open request that has the same content |
| `GET /requests?state=<open or all>` | none | `200` with `{"requests": [<request>]}`, newest first, at most 100 |
| `GET /requests/<id>` | none | `200` with `<request>` |
| `DELETE /requests/<id>` | none | `200` with `<request>` (state `withdrawn`) |

Rules of `POST /requests`:

- The route never calls HA. It does not check that an entity exists, and
  its answer never tells the agent whether an entity exists. It checks
  only the form of each entity ID (`<domain>.<object_id>`) and of each
  service name. The operator sees in the UI which entities HA knows.
- The app removes each part that the current scope already holds. When
  nothing is left, the request fails with `conflict` ("the scope already
  holds it", "the egress allowlist already covers each host", or "the agent
  already has the radio permission"). `GET /self` and
  `GET /self/scope` already show the access, so this tells the agent
  nothing new.
- The app keeps a service name in the request unless `allow` already has
  the exact name. An exact name permits more than `any`: a call with no
  target, and a call on an entity of another domain. It keeps `any`
  unless `any` is already on next to a control target. An admin agent
  holds each part.
- `request_not_allowed` (403): a kind that is not in the table, the old level
  `admin` or `none`, a service of an indirect domain (`docs/api.md`, "HA
  scope") without its exact name, `all: true`, or a request with only
  services from an agent with no HA access (services need a scope).
- An open request of the same kind with the same access comes back as it is, also when the
  repeat names another inbox. One request has one decision, and the decision goes
  to one inbox. Read `inbox` of the answer. To change the inbox, withdraw the
  request and ask again.
- One transaction reads the definition, looks for the open request, checks the
  limits and saves the new request. So a repeat during a full approval gives the
  open request or `conflict`, never a second card.
- The app compares the parts that are left after it removes the held parts. The
  operator can give a part of an open request in the definition. The same body
  then asks only for the rest: it makes a new request with a new card, and it
  counts against the limits. The first card stays as it is.
- `rate_limited`: more than 10 open requests, or more than 30 new
  requests in 24 hours, for one agent. The requests of each kind count
  together. These limits only stop a runaway.
- `bad_request`: the shape, the lengths or the forms above.
- `DELETE` of a request that is not open fails with `conflict`.

The chat and the decision:

- The app posts the request into the chat as an app message with the
  request card (section 18.3), and pins it. The pin title is app text,
  for example "HA access request: read 1 entity". The pin does not count
  against the 20 pins of the agent. The agent cannot unpin it
  (`conflict`).
- The app sends one notice for each new request. Its text is app text
  only: the agent name and a title. The reason is not in it. A notice cuts a
  title after 120 characters. So an HA request has a short title there, with the
  count first, for example "HA access request: 3 parts (read, control)".
- The title of the card and the pin is the same app text. It names the
  permission. The reason stands below it on the card and in the pins, in
  quotes, with the label "Reason from the agent".
- The operator approves or denies the request in the chat (section
  18.1). Only the management API decides a request. The channel has no
  route for it.
- **The grant.** The definition has a `read` and a `control` scope and
  `services` `{any, allow}` (design section 8, TASK-248). An approval adds
  exactly the approved parts to the current definition:
  - `ha.control` entities and domains go into `tools.ha.control`.
  - `ha.read` entities and domains go into `tools.ha.read`. A read domain
    next to control is fine.
  - `ha.services.allow` names go into `tools.ha.services.allow`.
  - `ha.services.any` sets `tools.ha.services.any` to true. It never
    covers an indirect service.

  An approval changes no other field. It takes no part away, with two
  effects of a first control target:
  - `any` goes off unless the operator approves `any`. With no control
    target, `any` has no effect (the read path has no services limit). An
    old read agent has `any` on after the conversion of TASK-248.1, and a
    first control must not make it count without approval.
  - With a control target, the read path needs `services` too
    (`read_service_permitted`). So without `any`, a data service on a read
    target (for example `weather.get_forecasts`) then needs its name in
    `allow`. The card says so ("Read data services: ...").

  No level rise exists: an approval never makes a read target
  controllable.
  A part that the current scope already holds adds nothing. A control
  target needs a service: the agent names each service that the job calls,
  or it asks for `any`. The grant says when the agent can call no service
  on a new control target, and when `any` is already on for it or starts
  to count only now. It also names the inputs that a first HA access
  makes readable, and each indirect service name: an exact name permits a
  call with no target.
- The app computes the grant again at each read of the request card. The
  card shows the grant, not the request text: what the agent will read,
  what it will control, the services and `any` (section 18.1, `changes`).
  The operator can change the definition while the card is open. So the card
  marks each requested part that the agent has already. The mark names the
  access that it has: read, control, call, or an entry of the allowlist.
- **Partial approval** (decision D8). The default is the whole request:
  the operator approves all of it or denies all of it. The operator can
  also expand the card and approve a subset: a part of the entities,
  domains and services, and `any` only when the request asks for it. A
  requested control target can go to read only. The approve route then takes
  `subset`, an object with the shape of `ha` (section 18.1). Rules:
  - Each entity and domain of `subset.read` is in `ha.read` or in
    `ha.control`. Read access is a part of control access, so the
    operator can grant a requested control entity for read only.
  - Each entity and domain of `subset.control` is in `ha.control`.
  - Each service of `subset.services` is in `ha.services`.
  - `subset.services.any` is true only when `ha.services.any` is true.
    The app checks an old `level` field and ignores it.
  - At least one entity, domain or service is in the subset. To grant
    nothing, the operator denies the request.
  - Only a missing `subset` means the whole request. A `null` fails with 400
    `bad_request`, for each kind.
  - A subset that breaks a rule fails with 400 `bad_request`, and the
    request stays open. The error names the first part that is not in
    the request.
  - The app maps the subset onto the current definition with the grant
    rules above, in place of the whole request.
  - The result never gives control of a requested entity or domain that
    `subset.control` does not hold, unless the agent controlled it before.
    A domain of the subset can hold such a part. The check also covers
    each entity of a requested domain. The approval then fails with 400
    `bad_request`, and the request stays open.
  - The result never gives read access to a requested entity or domain that
    the subset holds neither in `read` nor in `control`, unless the agent
    could read it before. A domain of the subset gives access to each of
    its entities. A first HA access makes the inputs readable. The check also covers each entity of a requested domain. The
    approval then fails with 400 `bad_request`, and the request stays open.
  - The result never permits a requested service that `subset.services`
    leaves out on a part that the approval adds. The check counts the
    control path and the read path of the domain of the service apart: a
    new control target of the domain with `any` or a wildcard, a new read
    target of the domain with a data-only service (`READ_ALLOWLIST`), or a
    permission that is new for the targets of the domain. The approval then
    fails with 400 `bad_request`, and the request stays open.
  - A subset that holds the whole request is a full approval: the state
    is `approved`.
- **Approve.** The app saves the grant as a new definition version
  through the normal definition save. A
  partial grant goes through the same save. A version has `note` (at most
  2000 characters) and `request_id`. The versions view shows the note,
  which names the request. A version has no author: `decision.by` of the
  request holds the operator. The note names the parts:
  - full approval: "Harness request req-<ID>, approved. Granted:
    <parts>."
  - partial approval: "Harness request req-<ID>, partly approved.
    Granted: <parts>. Not granted: <parts>."
  - A part is an entity ID, a domain (`light.*`), a service name, or
    "any service". An entity of `ha.control` that the operator granted
    for read only shows as "<entity ID> (read only)".
  - When the note is longer than 2000 characters, the app cuts each list
    and ends it with "and <n> more". The request object, which
    `request_id` names, holds the full lists.

  The normal rules apply: the validation, the
  machine version before a definition change (section 11.1) and the
  clear of the scope cache (section 5.2). When the save fails the
  validation, the request stays open and the operator gets the error.
- **The status for the agent.** `GET /requests/<id>` and the
  `request_decision` item show `approved` or `partially_approved`, with
  `granted` and `not_granted`. Only the operator can change a decided
  request, with an undo (below). The agent can make a new request for a
  part that it did not get. The normal request limits apply.
- **Deny.** The app changes nothing.
- Each decision unpins the pin and puts a `request_decision` item into the
  inbox. The operator can add a note of at most 2000 characters. The
  note goes into the item.
- **Expiry.** An open request expires after 7 days. The app unpins it and
  puts a `request_decision` item with `expired` into the inbox. For `limits`, the item
  has a `note` of the app: nobody decided in time, and the agent must not ask again at
  once.
- The item of an approval is the only item about the new scope: the app
  puts no `definition_changed` wake (section 11.1). `granted` names the
  approved parts of the request, and the approval changes nothing else.
  `GET /self/scope` gives the result at once.
- The operator can change the scope in the definition at any time.
- **Undo** (TASK-210.42). The decided card has an Undo button. Only the
  management API undoes a decision (`docs/api.md`, `.../undo`). The channel
  has no route for it. An undo applies to `approved`,
  `partially_approved` and `denied`.
  - An undo of a grant writes a new definition version. The version takes
    back each part that is still from the grant, and nothing else. The
    parts of a grant are the entries of `tools.ha.read` and
    `tools.ha.control` (entities and domains), `inputs.entities` and
    `tools.ha.services.allow` that the grant version added, and its change
    of `tools.ha.services.any`. A part is still
    from the grant when each version since the grant holds it, and no later
    grant of another request names it. A later grant is a grant that still
    holds and has a higher definition version (the version gives the order,
    not the time). A grant that saved no version is later when it saw the
    version of this grant or a later one: the app stores the version that each
    approval saw. An approval from before TASK-260 has no such value and counts
    as later. The app keeps each other part and says
    why.
  - Each entity that a later grant names keeps its current read and
    control access. A granted domain names each entity of the domain. The
    app keeps the entity part, the domain part or `any` that the entity
    needs, and says which grant needs it. A later grant from before
    TASK-248.2 at the level `control` counts as a grant that needs `any`.
  - A grant from before TASK-248 could raise the level from `read` to
    `control`. On load, such a grant moved the read scope into
    `tools.ha.control` (entities, domains, devices, areas, floors, labels
    or `all`). The undo moves each such target back to `tools.ha.read`
    (text: "<target> (control back to read only)"), with the same rules as
    each other part.
  - The app checks the result against the resolved access of the current
    definition and of the versions before and after the grant (the rules of
    `agent_scope`, as /permissions uses them). The result never gives an
    access that the agent does not have now. It keeps the access of each
    entity and service that the grant did not change. For services, the
    app compares each pair of a service and an entity by the rules of
    `check_service_call`: the control path, and the read path with its
    response-only services and `READ_ALLOWLIST`. An agent with no control
    target has the read path with no services limit. So an undo that takes
    the last control target away can open an allowlisted service on a read
    entity. When the earlier `any` value breaks this rule, the app keeps
    `any` and says why. When the loss of the last control target breaks
    it, the app keeps the control parts and says why, if another part can
    still go back. When the services list without the parts of the grant
    breaks it, the app keeps these services and says why. When the result
    still breaks the rule, or the undo would take nothing back, the undo
    fails with `conflict` and the reason.
  - When the undo removes the last read or control target, the input
    entities and devices become the read scope. With no input either,
    the agent has no HA access and no services. If HA access was already
    off, the inputs stay inputs and give no HA read access.
  - The version has a note and no `request_id`. So the agent sees the
    change as each other definition change: `/hagent/permissions.json`
    and a `definition_changed` wake. A call outside the new scope never
    reaches HA.
  - Before `expires_at`, the request is `open` again, with no decision,
    and the app pins the card again. The operator can decide it again.
    After `expires_at`, an undo of a grant still takes the scope back, and
    the state is `revoked`. An undo of a denial after `expires_at` fails
    with `conflict`.
  - The body names the decision that the operator saw, by its
    `decision.at`. Each decision writes a new `at`. When the decision
    changed since, the undo fails with `conflict`.
  - The check uses the HA registry at the time of the undo. An entity that
    joins an area, a device or a label of the scope later is not in the
    check.
  - Each undo adds an entry to `undos`. The agent sees it on
    `GET /requests/<id>`. An undo puts no `request_decision` item into the
    inbox.

**Requests for hosts, the radio data and notes** (TASK-260, TASK-291). A **part**
is one host of `machine.egress`, or one of the switches `tools.radio`,
`tools.notes` and `tools.config_files`. For `automations` (TASK-290), a part is `view`, `run` (each
automation), `run:<entity ID>` or `propose`. An agent cannot ask for `change`:
the app refuses it with `request_not_allowed`.

- A host has the form of an entry of the allowlist (section 10.1): `host:port`
  or `*.domain:port`. The app writes each host in its one form and removes a
  repeated host. A wrong host fails with `bad_request`. The error names the
  number of the host in the list, not its text.
- The app removes each host that the allowlist gives. A wildcard entry gives
  each host that it covers, on its port.
- An approval adds each approved part that the definition does not list, and
  changes no other field. It also adds a host that a wildcard entry covers,
  because the operator approved that host. A later loss of the wildcard then
  does not take the host away.
- The content of a request never changes. To ask for other hosts, the agent
  withdraws the request and makes a new one with a new ID. An approval names
  the ID and the `base_version`. So it adds exactly what the card showed.
- The card shows each host in full, and marks each host that the allowlist has
  already. `changes` names the hosts that an approval adds now. It has one line
  for each **wildcard** (`*.domain:port`) that says what it opens. It has one line for
  each **local address**: an IP address that is not on the internet. An entry
  with such an address opens a device of the local network, but never a
  protected port (section 10.2). The line says both. The
  title of the pin and the notice counts the hosts and the wildcards. It
  names no host.
- `subset` is a list of hosts of the request. A subset that leaves out a host
  which an approved wildcard covers fails with `bad_request`, unless the agent
  had that host before. A request for a switch has one part, so the card has no
  choice of parts.
- The undo removes a part only when the version of the grant added it, each
  version since the grant lists it, and no later grant of another request names
  it. The app keeps each other part and says why. When the undo would remove
  nothing and the agent still has a part of the grant, it fails with
  `conflict`. When the agent has no part of the grant any more, the undo
  makes no version, and the request opens again.
- An approval that added nothing saved no version. The undo of it takes nothing
  back and does not fail: the request opens again, and the agent keeps the
  access. This rule applies to `ha_scope` too.
- `conflict` for hosts means that the allowlist covers each of them. It does not
  say that the proxy can connect: the protected ports stay closed.
- The operator can give the hosts an end (section 10.1). A host that ended does not count
  as given: the agent can ask for it again, and an approval renews it. An approval never
  makes the time of a host shorter. The undo of a longer time gives the old end back. The
  decision and its inbox item have the end in `ends_at`. When the approval changes no
  host, they have no `ends_at`.
- These kinds use no HA data. The operator can decide them and undo them while
  HA is not connected.

`machine/request_kinds.py` holds the list of the kinds, and
`machine/part_grants.py` the rules of `egress`, `radio`, `notes` and `config_files`.
`machine/automation_grants.py` has the rules of `automations`.

**Requests for a larger machine** (TASK-301). An agent asks for more memory, disk, CPU
time or processes for its own machine. Only a person changes a limit. The channel has
no route that writes one.

- Each value is the new total, not the difference. It is above the limit that the
  machine has in Incus now. The app removes each other value. When nothing is left, the
  request fails with `conflict`.
- The answer has `needs_setting`: an object with each asked limit that is above the
  machine setting, and the value of the setting. A request never raises a setting. The
  card also says that a person must raise the setting first. An approval above the
  setting, or above the memory, disk or CPUs of the host, fails with `conflict`. The
  request stays open.
- The card shows for each limit: the value now and the wanted one with the unit and the
  factor ("1228 to 2048 MiB (1.7 times)"), the use now, the peak, and what the host has
  free. It also shows the memory kills. Each number comes from the host or from Incus,
  and none from the machine.
- The card warns when the limits of all machines together are above the size of the host.
  It is only a warning. A machine does not use all of its limit all the time.
- `subset` has some of the asked limits, each with at most the asked value. So a person
  can approve a smaller amount. `not_granted` has each limit that did not get the asked
  value, with the asked value.
- An approval never lowers a limit. When a person already gave the machine more in
  Incus, that value stays.
- `grant` has `base_limits`: the live limits that the grant starts from. An approval names
  them. When Incus has other values by then, the approval fails with `conflict`.
- **Incus first.** An approval and an undo hold the lock of the agent. The app reads the
  live limits and the machine settings, and runs all checks of the save. Then it changes
  these limits in Incus, with no restart of the machine. Only after Incus took them does
  the app save the decision and the definition, in one transaction. When Incus fails, the
  answer is the error `machine_unavailable`. The app saves nothing, and the request stays
  as it was.
- A denial, a withdrawal and the expiry of such a request take the same lock. So one of
  them comes first, and the later one fails with `conflict`. The expiry tries again in
  its next round.
- When the app stops between the two steps, the machine keeps the limits that Incus has,
  and the person still has the card. The key `user.hagent.limits` holds the wanted limits
  before and after the decision until the save (section 6). So no later start writes over
  the live limits.
- A decision changes the wanted limits only in its own fields. When Incus refused an
  earlier change of another limit, that fault stays, and the app still tries again.
- The decision holds `changes` (the text of each change), `written` (the values for
  Incus) and `before` (the old value of Incus and of the definition).
- **Undo.** The app gives back the old value of Incus and the old value of the
  definition. They can be different: a person can set a limit only in Incus. The app keeps
  a limit that is not the approved one any more. Directly before the change it reads the
  use: the disk from the kernel, the memory and the processes from the metrics of Incus,
  which are 8 seconds old at most. It keeps a limit when the machine
  uses more than 90 % of the old one, or when the use is not known. Else the kernel would
  stop programs at once, or each write would fail. A lower CPU limit only makes the
  machine slower, so this rule does not apply to it. When no limit can go back, the undo
  fails with `conflict` and gives the reasons. The agent gets a `wake` item with
  `limits_changed`.
- The app needs an answer of Incus for this kind. Without it, a request and a decision
  fail with `conflict`.

`machine/limit_grants.py` holds these rules, and `machine/limit_decisions.py` the order of
the steps.

A later kind: the daily budget. Each new kind is a change of this document.

### 5.11 Traces: `/otel/v1/traces` (TASK-210.18)

The agent sends OTel traces to the channel. The app stores the spans and
shows them in the trace view. The spans are not trusted: the app records
of section 13 stay the source of cost, budget, audit and security data.

#### 5.11.1 The endpoint

| Request | Body | Response |
|---|---|---|
| `POST /otel/v1/traces` | `ExportTraceServiceRequest`, as `application/x-protobuf` or `application/json` | `200` with `ExportTraceServiceResponse` in the encoding of the request |
| `POST /otel/v1/metrics`, `POST /otel/v1/logs` | any | `200` with an export response that rejects each item (below) |

Rules (OTLP specification 1.12.0, `docs/specification.md`):

- The JSON encoding uses lowerCamelCase keys, `traceId` and `spanId` as
  hex text (not base64), and enum values as integers.
- The request can have `Content-Encoding: gzip`. The answer is not
  compressed.
- Full success: `200` with no `partialSuccess`.
- Spans that the limits drop: `200` with `partialSuccess.rejectedSpans`
  (the count) and `errorMessage` (for example "hagent: 12 spans past the
  hourly limit"). This is not an error for the exporter: OTLP clients do
  not retry a 200. The app counts each dropped span.
- A body that does not parse, or another content type: `400`, with a
  `google.rpc.Status` body in the encoding of the request. OTLP clients
  do not retry a 400.
- A body above 8 MiB (compressed) or 32 MiB (after gzip): `413`. A JSON
  body has a limit of 8 MiB after gzip. The
  Python exporter does not retry a 413. The default batch of the OTel SDK
  (512 spans) stays far below the limit.
- A body with more than 1,000,000 fields, or with values more than 100
  levels deep: `400`. The nested fields count too. In a JSON body, each key
  and each value counts.
- One agent can have 64 open trace requests. These requests do not count
  against the other open requests of the agent. Past the limit, the app does
  not read the request: `200` with the message "hagent: dropped: too many
  open trace requests".
- The body counts with the open requests of all agents (section 6). Past that
  limit, the app drops the request in the same way: `200` with the message
  "hagent: dropped: the app holds too many request bytes".
- The channel never answers `429` or `503` on this path. OTLP clients
  retry them, and a retry adds load in a loop. The limits drop spans
  with a 200.
- Metrics and logs: Logfire (6.2.0) also exports metrics and logs when
  only the generic endpoint variable is set. The env file prevents this
  (section 3.3). When an exporter still sends them, the channel answers
  `200` with `partialSuccess.rejectedDataPoints` or
  `rejectedLogRecords` set to the count, and the message "hagent: traces
  only". A 404 would make the exporter log one error for each export.

#### 5.11.2 What the app stores

For each span: the trace ID, the span ID, the parent span ID, the name
(cut to 256 characters), the kind, the start and end times, the status
(code and message, cut to 1 KiB), the attributes, the events (at most 32)
and the links (at most 16). Many spans share one resource (for example the
attribute `service.name`) and one instrumentation scope. The app calls both
a **source**. It stores each source once in the message store, under an
address that starts with `source:`. The span holds the two addresses. A
source is at most 64 KiB.

- Each attribute value is cut to 8 KiB, except the model content
  (below). A span keeps at most 128 attributes. A span is at most 64 KiB
  in the store. The app cuts the
  largest values first and adds the attribute `hagent.truncated: true`.
- The app stores the agent from the host endpoint (section 3.1). A
  resource or span attribute that names an agent is stored as data. It
  never selects the agent.
- A span with a start time older than the retention, or more than 1 hour
  in the future, is dropped and counted.
- A span with the same trace ID and span ID as a stored span replaces it.
  So an exporter retry does not double a span.

**Model content** (decision D9). The app keeps the full model input and
output. It does not cut them. Each model call of a turn sends the history
of the turn again, so the app stores each model message once, in the
message store of the agent (section 1, "Message store").

- **Attributes.** These attributes hold model content:
  `gen_ai.input.messages`, `gen_ai.output.messages` and
  `gen_ai.system_instructions`. The GenAI conventions give each one as a
  JSON array: of messages, or of instruction parts. Each array element
  is one model message in the store. An instruction part counts as one
  model message. The last attribute is an addition of this spec to
  decision D9: the system instructions are long, and each model call
  sends them again.
- **Content address.** The address of a model message is `sha256:` and
  the lowercase hex SHA-256 of its canonical JSON: UTF-8, keys sorted, no
  whitespace, no ASCII escapes (Python `json.dumps(message, sort_keys=True,
  separators=(",", ":"), ensure_ascii=False)`).
- **Store.** One row for each agent and address: the address, the
  canonical JSON and its size. The store is per agent. Two agents never
  share a row, so one agent cannot learn what another agent sent, and a
  delete stays inside one agent.
- **References in the span.** In place of the attribute, the app stores
  an array of addresses, in the order of the elements:
  `hagent.refs.input_messages`, `hagent.refs.output_messages` and
  `hagent.refs.system_instructions`. Example:
  `"hagent.refs.input_messages": ["sha256:9f2c…", "sha256:41ab…"]`. The
  app drops each attribute with one of these names that the agent sends.
- **Write.** The app writes the model messages, the span and its
  references in one transaction. A model message that the store already
  holds adds no row.
- **Other forms.** A value of these attributes that is not a JSON array
  of objects stays a normal attribute, with the 8 KiB cut. The same applies
  to a JSON text more than 100 levels deep, and to a text that brings the
  request above 1,000,000 JSON values. When the count of a text stops at one
  of these limits, the app parses no
  later content text of the request. The cut also applies to content with a
  model message above 4 MiB.
- **Size rules.** The 8 KiB cut, the 128 attributes and the 64 KiB span
  limit apply to the span without the stored model messages. A reference
  array holds at most 10,000 addresses; the app cuts the rest and adds
  `hagent.truncated: true`. A model message has at most 4 MiB in its
  attribute. The request body limit (32 MiB) and the store limits of
  section 5.11.3 bound all of them.
- **Rebuild.** The trace route (section 18.1) returns the spans with
  their reference arrays, and one map `messages` from each address of
  the trace to its model message. The trace view rebuilds the full list
  of a model call from the addresses, in order. Each model message is in
  the answer once, also when 20 model calls refer to it. An address that the store
  no longer holds shows as "removed".

#### 5.11.3 Limits and retention

| Limit | Default | When it is hit |
|---|---|---|
| Spans of one request | 5000 | The rest of the request is dropped and counted. |
| Spans of one agent | 50,000 in one hour, 200,000 in one day | Dropped and counted. |
| Written trace data of one agent | 256 MiB in one hour | Dropped and counted. The last span before the limit can pass it. |
| Stored span data of one agent | 256 MiB: the spans and the message store of the agent together | The app deletes the oldest traces of the agent first. |
| Stored span data of the install | 2 GiB: the spans and the message stores of all agents together | The app deletes the oldest traces of the install first. |
| Retention | 7 days | The hourly task deletes older spans. |

The message store follows the spans. The app keeps one reference row for
each span and address. When the app deletes a span (for the retention,
for a limit, or for a replace), it deletes its reference rows. Then it
deletes each model message of the agent that no kept span refers to, in
the same transaction. A model message counts once in the size of the
agent, however many spans refer to it. For a size limit, the app deletes
the oldest trace, then the model messages that lost their last
reference, and then checks the size again.

The machine harness setting `trace_limits` holds the values
(`retention_days`, 1 to 90, and the limits; `docs/api.md`, "Settings").
Each limit only stops a runaway. Report shows the
dropped spans once for each hour. A span past a limit is never an error
for the agent (TASK-210.18, AC 2).

#### 5.11.4 Links between spans, messages and inbox items

- **Inbox items.** For each inbox item, the app makes a new trace ID and
  one app span: `hagent.inbox_item <ID>`, from the creation of the item
  to its ack. The app stores this span itself. The item carries its
  context as `traceparent` (section 5.7.6). The agent continues the
  trace: its first span of the work has the app span as its parent. So
  each span of the trace links to the item, and the trace ID is the ID
  of the turn (section 18.3).
- **Work that the agent starts.** The agent starts a new trace. The trace
  ID is the ID of the turn. The turn has the cause `agent`.
  Code that runs outside a turn does this too, for example for one pass of a
  loop in a service (TASK-252):
  - It makes a new trace ID, also inside the trace of an inbox item, and sends
    it as `traceparent` with each call of the channel.
  - The turn shows in the list also without a span: the records of the
    app make the row of the trace. A root span only adds the name.
- **Messages.** `POST /messages` and `PATCH /messages/<id>` store the
  trace context of their `traceparent` in `trace`. A step links to its
  span this way (section 5.7.3).
- **Channel calls.** The channel stores the trace ID and the span ID of
  `traceparent` with each record of a model call, an HA call, an output
  write and a harness request. So the trace view shows the app records
  under the span that made them.
- **Fallback.** An agent that does not continue the item context can set
  the span attribute `hagent.inbox_item` to the item ID on its root span.
  The app links the trace to the item when the item belongs to the
  agent. The trace context wins when both exist.

#### 5.11.5 GenAI conventions

The trace view shows the spans of any instrumentation as a tree. It
reads these attributes of the OTel GenAI conventions (repository
`semantic-conventions-genai` 0.1.0, status Development) to show model,
agent and tool spans:

| Attribute | Shown as |
|---|---|
| `gen_ai.operation.name` | the span type: `chat`, `invoke_agent`, `execute_tool` and the other values of the convention |
| `gen_ai.agent.name`, `gen_ai.conversation.id` | the agent run |
| `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.provider.name` | the model |
| `gen_ai.tool.name`, `gen_ai.tool.call.id` | the tool |
| `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` (Pydantic AI) | the tool input and output |
| `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions` | the model input and output, folded, in full. The app stores them as references (section 5.11.2). |
| `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.aggregated_usage.*` (Pydantic AI) | tokens "reported by the agent" |

- The conventions are still Development. They moved out of the core
  semantic conventions in core release 1.45.0. Pydantic AI 2.80.0 also
  sets the deprecated `gen_ai.system`. The view reads
  `gen_ai.provider.name` first.
- The cost in the trace view comes from the meter records that the
  channel linked to the span (section 5.11.4), never from a span
  attribute. The view labels the token counts of a span as reported by
  the agent.
- No budget, meter, audit, scope or security check reads a span (TASK-210.18,
  AC 3).

#### 5.11.6 Clients that send no trace context

A call without `traceparent` belongs to no turn. Pydantic AI 2.80.0 does not
send this header with its model requests: an agent must add it, for example
with a request hook of its HTTP client. curl sends it only when its settings
say so. The app counts the calls without the header in the hourly group
"outside a turn" (TASK-252).

### 5.12 Radio: `/radio/...` (TASK-254.3)

The radio store (design section 6, TASK-254.2) keeps what each HA
Bluetooth scanner hears. A **scanner** is an HA Bluetooth adapter or
proxy. A **device** is one address that a scanner hears. RSSI is the
received signal strength in dBm. The `/radio` paths read the store:

| Path | Tool | Answer |
|---|---|---|
| `GET /radio/scanners` | `radio.list_scanners` | `{"scanners": [...]}`: source, kind, name, device_id, area_id, connectable, first_seen, last_seen |
| `GET /radio/devices` | `radio.list_devices` | `{"devices": [...]}`. Query: `since`, `identity`, `resolved`, `manufacturer`, `scanner`, `area`, `limit` (1 to 500, default 100) |
| `GET /radio/devices/<address>` | `radio.get_device` | the device in full: times, identity, name, manufacturer_ids, payload, and each scanner with its last RSSI. An unknown address gives `{"found": false, "address": ...}`. `not_found` means that the agent of the socket does not exist. |
| `GET /radio/history` | `radio.get_history` | `{"rows": [...], "gaps": [...], "bucket_minutes": n}`, and `next_since` when it is cut. Query: `since`, `until` (default now; a later time counts as now), `device`, `scanner` (one or both), `resolution` (`minute` or `raw`), `bucket_minutes` (1 to 1440), `limit` (at most 500 minute rows or 800 raw rows; the default is the most) |
| `GET /radio/present` | `radio.list_present` | `{"devices": [...], "identities": [...]}`: the devices and identities that are present now |

Rules:

- **Scope.** The scope is the group `radio` of the definition
  (`tools.radio`, off by default). It has no narrower form: the operator
  decided on 2026-12-18 that the radio data has no privacy limit. Each path
  runs the tool of the same name through the tool executor with the origin
  `machine`. The executor refuses a call of an agent without the group with
  `tool_off`, before the tool reads the store. The channel answers
  `scope_denied` (403). The agent is the agent of the socket, with its
  current definition. Calls within the channel limit use the audit rules
  of section 8 of the design.
- **Times.** A query time is ISO 8601 text or seconds since the epoch. A
  time without a zone is UTC. A time in an answer is seconds since the
  epoch (UTC), as the store keeps it.
- **Result limit.** An answer holds at most 100,000 characters of JSON. A
  longer answer loses items from the end of its longest list and gets
  `truncated: true`. A device list or a history that `limit` cut also gets
  `truncated: true`. The history row limits come from this budget, so a
  history inside its limit is not cut by the budget.
- **Pages.** A cut history leaves out each row of its last time and gives
  `next_since`, that time. Read the rest with `since` set to `next_since`
  and the same `bucket_minutes`. A bucket starts at a multiple of its
  size, so the first bucket can start before `since`. One bucket of a
  scanner read can hold more rows than `limit`: phones and watches change
  their random address about each 15 minutes, so one scanner can hear
  more than 500 addresses in an hour. Then the cut gives no `next_since`
  and gives a `message`. Read one pair (`device` and `scanner`) instead.
- **Raw reads.** `resolution=raw` covers at most 60 minutes: the raw table
  has no device index, so a raw read scans the whole time range. A longer
  range is `bad_request`. Use the minute rows for it.
- **Minute buckets.** Without `bucket_minutes`, the tool counts the pairs
  (scanner and device) of the read: one for a pair, the scanners that ever
  heard a device, or the devices that a scanner heard from `since` up to
  `until`. The store counts the devices of a scanner with one query that
  stops after `limit` + 1. Then the tool picks the smallest bucket that
  gives all the rows of these pairs inside `limit`. When no bucket does,
  it picks the smallest bucket that covers the range in one or two
  buckets. The answer gives the bucket that it used.
- **Trail.** The store writes the minute rows and the device times once a
  minute. So the device filters `since`, `scanner` and `area`, and the
  minute rows, trail the live data by up to 60 s. `GET
  /radio/devices/<address>` adds the raw records of the last 3 minutes to
  the RSSI of each scanner.
- **Gaps.** `gaps` lists the times inside the range when the store did not
  run or lost records, each with its reason.
- **Errors.** A bad query, an unknown query key or a repeated query key is
  `bad_request`. A store that does not run is `radio_unavailable` (503).
- **Addresses.** The store writes each address and each scanner source
  in upper case, and its reads compare in upper case. The tools and the
  trigger filter change an address and a scanner to upper case.

**Triggers.** A program of the machine makes its own radio triggers from
`GET /radio/events` (section 5.13, TASK-254.4). The tools that made an app
trigger went with the other harnesses (TASK-255).

The app scheduler keeps the radio part of the trigger index
(`scheduler/specs.py`): the spec fields, the debounce and the scope check.
The rules of the app index:

- The kinds are `device_new`, `device_gone`, `identity_seen` and
  `identity_gone` (design section 12). The filters are `identity`,
  `address`, `first` (new addresses only) and `reasons` (`silent`, `cap`
  or `restart`).
- The debounce is a quiet period: each new event moves the timer to one
  debounce after it. A steady stream still gets a delivery after 10
  debounce periods from the first pending event, and after at least 60 s.
  A trigger never fires once for each advert.
- A `device_new` or `device_gone` trigger without `identity` or `address`
  has a debounce floor of 60 s.
- While the link to HA is down, the store holds its gone sweep. When the
  link comes back, each present device gets one `gone_after_seconds` from
  that time before it can go. So an HA restart gives no `device_gone` or
  `identity_gone` events. The store also holds the sweep from its start
  until the first link-up or the first records. So an app restart with a
  slow reconnect gives no gone events for the devices that the store kept
  present. A restart of the store gives gone events with the reason
  `restart` for the devices that went before the start.

### 5.13 Live radio streams: `/radio/stream` and `/radio/events` (TASK-254.4)

A machine agent reads the new radio records as they arrive, so that it can
track RSSI and estimate distance itself. Both paths are server-sent events
(SSE): one HTTP response that sends text events until the client or the
channel ends it. A **seq** is the number that the radio store gives each
raw record when it writes it. The seq order is the write order. The
source is `components/hagentd/src/hagent_app/machine/radio_stream.py`.

| Path | Events |
|---|---|
| `GET /radio/stream` | `record` (with `id: <seq>`), `dropped`, `missed`, `live`, `error` |
| `GET /radio/events` | `present` (first), `radio`, `dropped`, `error` |

**Records.** A `record` event holds one raw record in the shape of the
store read `records_after`: `seq`, `scanner` (the source), `address`,
`rssi`, `time` (the advert time), the payload fields (`tx_power`, `name`,
`manufacturer_data`, `service_data`, `service_uuids`, `raw`) and `identity`
(`{id, name}` or `null`). The stream sends the records in seq order. The
store writes once a second and gives each write to the stream at once, so
a record leaves the channel about 1 s after it reaches the app.

**Filters of `/radio/stream`.** Each list filter takes repeated keys or a
comma list, at most 100 values. A record passes when it matches one value
of each filter that the query sets.

| Key | Meaning |
|---|---|
| `address` | Device addresses. Case does not matter. |
| `identity` | Resolved identity IDs (the IRK identity of the record). |
| `scanner` | Scanner sources. Case does not matter: the store keeps them in upper case. |
| `area` | HA area IDs of the scanner. |
| `min_interval` | Seconds, 0 to 3600. The stream sends a record of a scanner and device pair only when its advert time is at least this much after the last record of the pair that it sent. |
| `after`, `since` | The resume point (below). |

**Filters of `/radio/events`.** `kind` (`device_new`, `device_gone`,
`identity_seen`, `identity_gone`), `identity`, `address`, `first` (`true`
or `false`: a `device_new` of a new or a known address) and `reason`
(`silent`, `cap`, `restart`). As in the radio triggers (section 5.12),
`first` filters only the `device_new` events, and `reason` filters only
the `device_gone` and `identity_gone` events. The other kinds pass these
two filters. A `radio` event holds one derived event of
the store: `kind`, `at`, `address`, `identity_id`, `identity_name`,
`first`, `reason` and `last_seen`.

**Buffer.** Each stream has a bounded buffer for a slow reader (section 6).
The buffers of one agent also share one bound. When a buffer is full, the
stream drops its oldest record and sends `dropped` with `count` before
the next record. Over the bound of the agent, the stream of the agent that
holds the most drops its oldest, so one slow stream cannot starve the
others (for example the feed of a trigger). App memory does not
grow with a slow reader.

**Order.** The stream follows the seq order (the write order), not the
advert time. The tap can deliver the records of one scanner late, so
`time` is not always rising.

**Resume of `/radio/stream`.** A client resumes with the header
`Last-Event-ID` (the last seq that it got), the query `after` (a seq) or
`since` (an ISO 8601 time or seconds since the epoch). Give at most one of
`after` and `since`. `Last-Event-ID` wins over both: a client that connects
again sends the same query and the last seq. The stream:

1. subscribes to the new writes first, into its buffer;
2. reads the stored records after the resume point in pages of 1000, and
   sends them;
3. reads again from the store each record that the buffer dropped in that
   time;
4. sends `live` with the last seq that it read, then the buffer without
   the seqs that it already sent.

So a resume by seq (`Last-Event-ID` or `after`) has no hole and no repeat.
A resume by `since` has no hole, but it can repeat records: the stream
maps `since` to the last write mark of the store at or before it (a mark
each 5 s), so the first records can be up to 5 s older than `since`. A
client that resumes by time drops the records that it already has by
`seq`. It must not drop them by `time`, because `time` is the advert time
and does not follow the seq order.

A stream with no resume point starts after the highest seq that the store gave
before the subscribe. Its response has this seq in the header
`Hagent-Radio-Seq`. A client that got no record yet resumes with this seq.
`since` is not exact enough for this: an idle store writes no marks, so `since`
can repeat old records.

A resume point older than the oldest stored record (the raw window, 12
hours by default) gives `missed` with `oldest_seq`, and the stream starts
at the oldest record. A resume seq above the highest seq of the store (for
example after a new store file starts the seqs at 1 again) gives `missed`
with `after`, `oldest_seq` and `last_seq` (the highest seq of the store,
0 for an empty store). The stream then starts at the live point.

A resume over a long range reads many records on the two reader threads of
the store, also with a narrow filter, because the raw table has no device
index. One resume of an agent reads the store at a time. The lock covers
the store reads only, so a slow reader does not hold the other resumes of
the agent.

**No resume of `/radio/events`.** The store keeps no derived events. So the
event stream starts with `present`: the present devices and identities of
the store (`devices`: address, identity, last_seen; `identities`: id, name,
devices, last_seen). A client that connects again compares it with what it
knew.

**Scope.** Both paths need the group `radio` of the current definition
(`tools.radio`), as the other `/radio` paths. The check runs:

- at the connect. A refusal is `scope_denied` (403) in the JSON shape of
  section 4.1, before the stream reads the store;
- again after the stream registers, before its first byte. A saved change
  of the definition during the connect then cannot let the stream open
  with the old scope;
- at each saved change of the definition (the converge of the machine);
- at most one heartbeat interval (15 s) after the last check, also while
  records flow and during a resume. A refusal during a resume read sends
  nothing more of that read.

After the first byte, a refusal goes into the stream as `event: error`
with the shape of section 4.1, and the stream ends (section 4.2, "Errors
in a stream"). A stream with no group gets no record. Each connect gets an
audit row with the origin `machine` (`channel:/radio/stream` or
`channel:/radio/events`): `denied` for a refusal, else a row that ends
with the stream.

**Other errors.** A bad query or an unknown key is `bad_request`. A store
that does not run is `radio_unavailable` (503). More than the open streams
of section 6 is `rate_limited`. At the close of the channel, its streams
end at once.

**Programs in the machine.** A reader connects again after a failure and after
45 s with no data. For the record stream, it sends `Last-Event-ID` with its
last seq, or the seq of `Hagent-Radio-Seq` before its first record. So it loses no
record that the store still has. The event stream has
no resume: the events of an outage are lost.

### 5.14 Rooms: `/rooms/...` (TASK-268.2, TASK-276)

Design section 7.8 gives the terms and the rules. The app takes the agent from
the socket. The agent of a request is never a value of the body.

| Request | Body | Response |
|---|---|---|
| `GET /rooms` | none | `200` with `{"rooms": [<room>]}`, the last changed first |
| `POST /rooms` | `name` (1 to 120 characters), `agents` (a list of agent IDs, optional) | `201` with the room. The agent is its first member. A refusal of one agent makes no room. |
| `GET /rooms/<id>` | none | `200` with the room |
| `POST /rooms/<id>/members` | `agent_id` | `200` with the room |
| `POST /rooms/<id>/leave` | none | `200` with `{"id", "left": true}` |
| `GET /rooms/<id>/messages?limit=<n>&before=<n>` or `&after=<n>` | none | `200` with `{"messages": [<message>], "before", "after"}` |
| `POST /rooms/<id>/messages` | `text` (1 to 8000 characters), `mention` (a list of agent IDs, optional) | `201` with the message |
| `PUT /rooms/<id>/messages/<n>/reactions` | `emoji` (exactly one emoji) | `200` with the message. A second call changes nothing. |
| `DELETE /rooms/<id>/messages/<n>/reactions?emoji=<emoji>` | none | `200` with the message. A second call changes nothing. |
| `PUT /rooms/hearing` | `hears` (true or false) | `200` with `{"hears"}` |

Room and message:

```json
{"id": "room-<32 hex>", "name": "Heating plan",
 "creator": {"kind": "agent", "id": "<agent ID>", "name": "Planner"},
 "created_at": "...", "changed_at": "...", "paused": false, "last_message": 12,
 "members": [{"agent_id": "<agent ID>", "name": "Planner", "enabled": true,
              "added_by": "agent", "added_at": "...",
              "hears": "all", "can_hear": true}]}
{"id": 12, "at": "...", "text": "Is the boiler on?", "withheld": false,
 "sender": {"kind": "agent", "id": "<agent ID>", "name": "Planner"},
 "mentions": [{"agent_id": "<agent ID>", "name": "Boiler",
               "state": "waiting", "code": null}],
 "reactions": [{"emoji": "👍",
                "by": [{"kind": "agent", "id": "<agent ID>", "name": "Boiler"}]}]}
```

- `state` of a mention is `waiting` (the agent did not finish), `done` (the agent
  acked the item), `refused` (the agent never got the item) or `failed`. `code`
  gives the reason of the last two. A mention stays `waiting` while its item waits
  in the inbox, also when the machine does not start.
- The answer to a post also has `reason` for each mention: the text of the
  refusal, or `null`. It also lists the mentions with `not_member` and
  `peer_self`. The history does not list these two.
- A page of the history has its oldest message first. `before` and `after` of the
  answer are the numbers for the next page in each direction, or `null`. With no
  number, the page holds the newest messages. `limit` is 1 to 200, default 50.
- Errors: `bad_request`, `not_found`, `peer_not_allowed`, `peer_not_accepted`,
  `mention_all_not_allowed` (403), `peer_not_found`,
  `peer_off`, `room_full`, `room_limit` (409), `rate_limited` and `unavailable`.
  At `room_limit`, use an existing room or ask a person to delete an unused room.
  A room stops counting after 90 days without a change.
- An invite of an agent that is not in `peers.send_to` gives `peer_not_allowed`,
  also when no agent has the ID.
- `hears` of a member is `all` or `mentions`. A person sets it for each room.
  `can_hear` is true when the program of the member said that it can hear. An agent
  with `can_hear` true and `hears` `all` gets each message, so an answer to it needs
  no mention.

**The program says that it can hear.** `PUT /rooms/hearing` with `{"hears": true}`
says that the program knows items of the kind `room_news`. The program sends it at
each start. The app keeps the value across its own restart. The app sets the value to
false before it starts the machine, because the next program can be an older one. An agent
with no such call gets only mentions. A machine that restarts from inside, or that a
program on the host starts, keeps the value.

**News.** A `room_news` item tells the agent that a room has new messages. It holds no
text. The agent reads `GET /rooms/<id>/messages?after=<from - 1>`. It reads up to the
newest message, because more messages can come after `to`. The item comes 5 s after the
last new message, and at most 30 s after the first one. A room has at most one queued item for
each agent. A new message changes `to` and `count` of this item. An item that the agent
has takes no change: the next message then makes a new item.

- The messages of the agent itself, the withheld messages and the messages that
  mention the agent are no news. A mention has its own `room` item, at once. When the
  app refused the mention, the agent gets no `room` item, so the message is news.
- Old messages are no news. The first `hears` true, a join, the end of a pause and a change
  of `hears` of the member from `mentions` to `all` start at the newest message.
- Messages that come while the machine is off or restarts are news after its next
  `PUT /rooms/hearing`. An item that no read took goes back at the start of the
  machine, and its messages are in the next item. An item that the agent had comes
  back when its lease ends, also when the program of now is an older one.

**Reactions.** A reaction is one emoji of a sender on a message. It wakes nobody and
also works in a paused room. The app refuses a text that is not exactly one emoji
(`bad_request`). A sender has at most 5 emojis on a message, and a message has at most
20 different ones (`conflict`). An agent can make 600 changes of reactions in one hour
(`rate_limited`). A withheld message and an unknown one both give
`not_found`. `reactions` has the oldest emoji first. An agent does not see the reaction of
an agent that it may not talk with. The app stores the emoji form of a character that
also has a text form.

### 5.15 Calls to the port of a peer: `/apis/...` (TASK-268.4)

A **peer** is another agent that a link connects to this agent. An agent can
call an `api` port of a peer as a normal HTTP service. A2A (section 5.5) sends a
message to the model of the peer. An API call goes to a program of the peer. It
starts no turn.

| Request | Function |
|---|---|
| `GET /apis` | `{"apis": [{"agent_id", "agent_name", "port", "title", "path", "url"}]}`: each port that the agent can call. |
| `GET`, `POST`, `PUT`, `PATCH`, `DELETE` `/apis/<agent>/<port>/<path>` | One request to the port. `<path>` is the path on the port, with the declared path at its start. |

**Two locks.** A call needs a link and an open port. The link is in both
allowlists: `send_to` of the caller and `accept_from` of the receiver. The port
is open when its declaration has `peers: true`. One lock alone gives no access.
The operator holds the first lock. The code of the receiver holds the second one.

**Who calls whom.** The caller is the agent of the channel socket. The path names
the receiver and the port. No body and no header of the caller changes them.

**The checks**, in this order, at each call:

1. The caller is a top-level machine agent that is on.
2. The link permits the call. Each fault of the link gives `peer_not_allowed`
   with the same text, also for an agent that does not exist. So a caller with no
   link does not learn that an agent or a port exists.
3. The receiver is on (`peer_off`), and the operator did not stop its machine
   (`machine_busy`).
4. The port has the mode `api` (`port_not_found`) and permits peers
   (`port_closed`).
5. The path is clean and below the declared path (`bad_request`). A `.` or `..`
   segment, an empty segment, an encoded `/` or `\` and a `\` are not clean. The
   check reads the path before and after the decode.
6. The limits permit the call (`rate_limited`).

The app reads the body after these checks. Then it runs checks 1 to 5 again,
because a read can take long.

**An open answer.** The checks 1 to 4 run again each 15 s while a call is open.
When one fails, the app ends the call. If the answer did not start, the caller
gets the code. If a part of the answer is out, the app closes the connection with
no end mark, so that the caller sees that the answer is not whole. So a link that
the operator removes stops an endless stream after at most 15 s. The same check
ends the call of a caller that is gone, so that it does not hold a place. A check
that fails by itself ends the call too.

**Headers of the request.**

- The port gets `Hagent-Sender: <agent ID>` from the app. The app drops each
  `Hagent-*` header of the caller, so the receiver can trust the value.
- The app drops the cookies. It also drops the **hop-by-hop** headers: the
  headers for one connection only, and each header that `Connection` names.
- `Authorization` passes. The caller wrote it for this port, and hagent has no
  credential there. The record keeps no header.
- The app drops `Expect`, because it read the body. When it unpacked the body, it also
  drops this `Content-Encoding`. It always asks for an answer with no compression.

**Headers of the answer.**

- `Hagent-Peer: <agent ID>` is on each answer of the port. A refusal of the app
  never has it. The port cannot set a `Hagent-*` header. So a caller can tell a
  404 of the peer from a 404 of hagent.
- The app keeps the headers of the allow list of section 18.16. A header that a
  program names itself passes when its name starts with `X-`.
- `Location` stays only when it is below the declared path of the port. The app
  changes it to the channel path. Else it drops the header. Reason: a client that
  follows a redirect would send its request to its own channel. A peer could then
  aim it at `/ha/api/...`, with the scope of the caller.

**The machine sleeps or starts again.** A call starts no machine. The receiver
sees nothing of a call that did not reach it.

| The receiver | The caller gets |
|---|---|
| The machine does not run | `machine_busy`, 503. The call did not reach the port. |
| Nothing listens, or the program ends in the call | `port_down`, 502. The port can have done the call. |
| The program does not answer in 300 s | `port_timeout`, 504. The port can have done the call. |
| The program ends in the answer | The connection closes with no end mark. |

**Limits.** They stop only a runaway (section 6). An API call does not count in
the hourly limit of the pair. The open calls have an own count, apart from the
one of the sandbox origin. So peers cannot stop the operator from opening the
port.

**A loop.** The code of A calls B, and B calls A before it answers. Each level
holds one open call, at most 8 for each caller and port. With one port on each
side, the 17th call gets `rate_limited`, and all levels end. A loop that does not wait stops at 600 calls
in 60 s for each direction. No level costs model money by itself.

**Streams.** The app passes each part of an answer as it comes, for example
server-sent events. A WebSocket upgrade gets `not_supported`.

**The record.** The operator sees each call in the /peers panel (section 18.20).

### 5.16 A planned stop: `/shutdown` (TASK-288)

Section 22 describes the planned stop. An agent does not have to use these paths: the
stop comes at its time in any case.

| Request | Body | Response |
|---|---|---|
| `GET /shutdown` | none | `200` with the state for this agent |
| `POST /shutdown/ready` | `{"shutdown_id", "note"?}` (the note has at most 500 characters) | `200` with the same state |

The answer gives `state`: `none`, `planned`, `stopping` or `maintenance`. For an open stop,
it also gives `shutdown_id`, `stops_at`, `seconds_left`, `expected_seconds`, `reason`, and
`ready_at` and `note` of this agent. A
second call replaces the note. The operator sees the note as text of the agent. With no
planned stop, `POST /shutdown/ready` answers `conflict`.

`shutdown_id` says which stop the agent prepared for. The app compares it in the
transaction of the write. An answer for a stop that is over gets `conflict`, so a late
answer never ends the time to prepare of the next stop. `hagent-cli shutdown ready` needs
the ID too (`--shutdown ID`). It never looks for the ID itself.

### 5.17 Automations: `/automations/...` (TASK-290)

An **automation** is a rule of HA: triggers, conditions and actions. HA runs each
one with full rights. The rights of `tools.ha.automations` (design section 8)
open these routes:

| Request | Right | Function |
|---|---|---|
| `GET /automations` | `view` or `run` | `{"automations": [{"entity_id", "name", "state", "last_triggered", "can_run"}]}`. With `run` only, the list holds the automations that the agent may run. |
| `GET /automations/<entity_id>` | `view` | The same facts, and `id` (the ID in HA), `editable`, `problem`, `digest`, `config` and `runs`. |
| `POST /automations/<entity_id>/run` | `run` | Body: `{"action": "trigger", "skip_condition": true}`. `action` can also be `turn_on` or `turn_off`. |
| `POST /automations` | `propose` or `change` | Body: `{"config", "reason", "inbox"}`. Add an automation. |
| `PUT /automations/<entity_id>` | `view`, and `propose` or `change` | Body: `{"config", "base", "reason", "inbox"}`. Change an automation. |

- `config` is the content as HA has it. `runs` holds the newest runs, or `null` when
  HA gives none. HA keeps the runs only of an automation with an ID.
- A **digest** is the SHA-256 of the content with no `id`. `base` is the digest of
  the content that the agent read. The app refuses another one with `conflict`.
- `editable` is false for an automation that HA cannot edit: it comes from a
  package or another file, or it has no ID. `digest` is then `null`, and `problem`
  says why. A change of it fails with `not_editable`.
- A write needs no `id`. The app makes the ID of a new automation. A content with
  another `id` than its target fails.
- The content has at most 64 KiB and 40 levels.
- The channel has no route that deletes an automation, and none that approves one.
- A call without the right gives `scope_denied` and never reaches HA
  (`test_machine_automations.py`).

**The way to HA.** The app reads and writes the content with the config API of HA
over REST: `/api/config/automation/config/<id>` (`ha/config_api.py`). It uses the
URL and the token of the app. A call has at most 15 s and 1 MiB, and follows no
redirect. The other calls use the WebSocket of the app. The integration needs no
change.

**The check.** The app checks the content with HA before a person sees it. It uses
the command `validate_config`, which changes nothing. HA first fills a blueprint. This
check does not know fields such as `mode`. HA checks them at the write. When it
refuses there, HA keeps the old content and the request stays open.

**A proposal.** With `propose`, the answer is a harness request of the kind
`automation_change` with the state `open` (section 5.10). It has the card, the
notice, the expiry and the limits of each request. Its field `change` is:

```json
{"action": "edit", "automation_id": "<ID in HA>",
 "entity_id": "automation.night_light", "name": "Night light",
 "base": "<digest>", "digest": "<digest>", "direct": false, "writing": false,
 "operation": null, "undoing": false}
```

The object holds no content, because the agent can lose the right to view. The
person sees the difference in YAML and the entities and services that the content
names (section 18.1).

- An approval names the digest of the content that the person saw. The app writes
  this content or nothing.
- A change of the automation in HA after the proposal makes the approval fail
  with `conflict`. This is also so when HA has the proposed content already: a
  person made that edit. The request stays open, so the person can deny it.
- The approval of a person is itself the permission. So it also works after the
  agent lost the right to propose. The card says when the right is off now.
- The request can expire while the app reads HA. The app checks the time again
  when it records the start of the write.
- The card names the automation by its name and its entity ID. When another
  automation has the entity ID now, the approval fails with `conflict`.
- The card also lists what a filled **blueprint** named at the check. A blueprint is
  a template of HA for automations. The app does not compare it again at the
  approval. A later change of the blueprint also changes the automation.
- The `request_decision` item has `entity_id` and `automation_id`. `version` is
  `null`, because the definition does not change.

**A change with no question.** With `change`, the app writes at once. The answer has the
state `approved` and `direct: true`. The chat shows a card with Undo, and the
app sends no notice. The app checks the right again directly before the write. An
agent can make 100 such changes in 24 hours.

**The write.** One write runs at a time, for all agents. The app reads the
automation and compares it with the content before the change. Then it writes. HA
has no write with a condition. So the app cannot see an edit that a person saves in the
milliseconds between this read and the write.

- The row of the request holds the content before the change. The app writes the
  row before it writes to HA.
- A **pending operation** is a write or an undo that the app started and whose
  result it does not know. The app stores it in the row before it calls HA, with
  its direction and an ID of its own. An index of the database permits one for each
  automation ID. The app starts it after it compared the content, directly before the write.
- When HA does not answer, the app reads the automation again. When HA does not
  have the result, the call fails with `ha_unavailable`, and `writing` is true.
  The old content is no proof, because HA can still be at work.
- While an operation is pending, no agent and no person can start another change
  or undo of this automation (`conflict`). Nobody can decide or withdraw the request, and
  it does not expire. This is also so after a restart.
- The app looks again and again. When HA shows the result, the app records it
  one time. A late result closes only its own operation.
- A person can end the wait on the card 60 s after the start of the write. The card names
  the operation, so an old card cannot end another one. The app then looks one last time.
  When HA does not show the result, a proposal is open again, an approval stays, and a change with no
  question ends as `withdrawn`. HA can still do the operation later. A deleted
  agent or a deleted card also ends the wait.

**The undo.** A person can undo an approval and a change with no question. The app puts
the content before the change back, or deletes a new automation. When HA has another
content than the change wrote, the undo fails with `conflict`. An edit in HA in the
milliseconds before the undo can still be lost, as for each write. When the
automation has a new entity ID, the card shows it, and the undo names it. The agent gets a `wake` item with the event
`automation_change_undone`. An undone change does not open again.

**The maintenance mode** (section 22). No write and no start of an agent reaches HA,
because the channel refuses each call. An approval or an undo stays possible, because it
is the act of a person. The app still looks for the result of a pending operation, and
this only reads.

**A loop.** An automation can call `hagent.invoke`, and the agent can start this
automation. Each start counts for the 600 HA calls in 60 s. Each invocation
counts for the queue, the inbox and the daily budget. So the existing limits end a
loop.

**The records.** Each call has a row in the audit log. A row has the IDs and the
digests. No row and no log line has the content or the text of an HA error about it.
The app removes its own token from the text of an HA error before the agent gets it.

**The checks of the rights.** The app checks the right again before each call to HA
and before it gives private content. So a call stops when the right ends.

`tools/automation_tools.py` holds the three reads and starts.
`machine/automations.py` is the only code that writes an automation. Scripts and
scenes have the same API in HA, so a later task can add them.

### 5.18 Directory: `/directory/...` (TASK-289)

A person speaks about a thing by the name that HA shows. The **directory** gives
an agent these names and the current IDs, so that both speak about the same thing.
It covers all of HA: the entities, the devices and the integrations. Each agent has
it, also an agent with the HA level `none`.

The directory gives names, places and notes only (section 5.19 describes the notes).
It gives no right. Each other route keeps its scope check.

| Request | Query | Response |
|---|---|---|
| `GET /directory/entities` | `q`, `domain`, `area`, `device`, `limit`, `offset` | `{"entities": [<entity>], "total", "next_offset", "warning"}` |
| `GET /directory/entities/<entity_id>` | none | `<entity>` with `warning` |
| `GET /directory/devices` | `q`, `area`, `integration`, `limit`, `offset` | `{"devices": [<device>], "total", "next_offset", "warning"}` |
| `GET /directory/devices/<device_id>` | none | `<device>` with `warning` |
| `GET /directory/integrations` | `q`, `limit`, `offset` | `{"integrations": [<integration>], "total", "next_offset", "warning"}` |

- `<entity>`: `entity_id`, `name`, `domain`, `device` (its name), `device_id`,
  `area` (its name), `hidden`, `readable`, `note` and `note_cut`.
- `<device>`: `device_id`, `name`, `manufacturer`, `model`, `area`, `integration`
  (the domain of its main config entry), `entity_count`, `entities`,
  `note` and `note_cut`. A list has at most 10 entity IDs for each device. The answer
  for one device has at most 200.
- `note` is the text of the note, or `null`. A list has the first 160 characters of a
  longer note, with `…` at the end and `note_cut: true`. The answer for one thing has
  the whole text and `note_version`, which a change needs. `note_version` is `null`
  while the app does not know which entity has this ID, for some seconds after a change
  in the registry.
- `<integration>`: `domain`, `title` (with no address, see below), `state`, and the numbers `devices` and
  `entities`. `state` is the word of HA, for example `loaded` or `setup_retry`, or
  `disabled`. The app leaves out the entries that a person ignored.

**What it never gives.** The code names each field that goes out. These things stay
out:

- a state, and each attribute other than the name;
- the serial number, the connections, the identifiers and the configuration URL of a
  device. The registry snapshot of the app does not keep them;
- the data and the options of an integration, which hold secrets. HA does not send
  them for the command that the app uses. The app also drops the texts of errors,
  because such a text can hold an address;
- an address in the title of an integration. Some integrations use the address of the
  thing as the title, for example Ping. The app puts `…` in the place of each IP or MAC
  address, URL and email address, before it keeps the title. So a search does not find
  the address (`machine/public_title.py`). It looks at the first 500 characters of a title
  and keeps at most 200 of the result. A name such as `cam.example.com` with no
  `://` stays, and each title and device name that a person chose stays too;
- diagnostics.

**The name.** `name` is the attribute `friendly_name` of the state. HA makes it from
the name that a person gave, the name of the entity and the name of the device. The
rule changes between versions of HA, so the app takes the result of HA. An entity
with no state has the name of the registry, else the name of its device, else its ID
as words.

**The entities.** The list has each entity that has a state or an entry in the
registry. A disabled entity and a disabled device stay out. A hidden entity has
`hidden: true`. The answer has no aliases: HA sends them only with a command for
named entities, so a search would need one more load of all entities.

**`readable`** is `true` when the agent can read the state of the entity now. It is
`null` when the app cannot know it, for example during a change in the registries.

**The search.** Each word of `q` must be a part of the ID, the name, the name of the
device or the name of the area. For a device, the texts are the ID, the name, the
maker, the model, the area and the domain. For an integration, they are the domain
and the title. The case of the letters does not matter. `area` is the ID or the full
name of an area. The search of entities and devices also covers the whole text of the
note. An unknown query key is a `bad_request`, so a typing error does not
look like an empty answer.

**The pages.** The order is fixed: by entity ID, by device name, or by domain.
`limit` is 1 to 200 (default 50). A page also ends before 14,000 bytes of JSON, so
that the text of hagent-cli stays below the 16 KB that the shell of an agent shows.
`next_offset` is the `offset` of the next page, or `null`. A change between two pages
can move an item to another page.

**Old data.** The names come from the state cache and the registry snapshot, which
follow the events of HA. A new name shows after the event. So the app loads nothing
for a call. The app reads the integrations again at most each 30 s. HA has a
subscription for their changes (`config_entries/subscribe`), but the app does not use it.
So a new title or state can show up to 30 s late, with no warning. `warning` is `null` or a text that says why the answer can be old:

- the app has no connection to HA, or its data is stale;
- HA changed a registry some seconds ago, and the new list is not there yet;
- the app cannot read the integrations or the notes.

**Limits and record.** Each call counts in the 600 HA calls in 60 s of the agent and
has a row in the audit log (`ha.directory_entities` and the others), which goes by
the retention rule for reads. A search with 5,000 entities stops the event loop for
about 10 ms at a time, because it works in parts of 250.

The errors are `bad_request`, `not_found`, `rate_limited` and `ha_unavailable` (the
app has no states yet).

### 5.19 Notes: `/notes/...` (TASK-291)

A **note** is a short text of a person about one entity or one device, for example
"This valve is for the garden". HA has no notes of its own. The custom integration
**Entity Notes** (domain `entity_notes`) keeps them. The app reads and changes them with
the services of the integration, so a person sees the same notes in HA.

**Read.** Each agent reads the notes in the directory (section 5.18). The notes need no
right.

**Change.** The right is `tools.notes`. It is off by default. It has no narrower form: it
covers the note of each entity and each device. The operator turns it on in the
permissions panel, or approves a request of the kind `notes` (section 5.10).

| Request | Body or query | Response |
|---|---|---|
| `PUT /notes/<target>` | `{"text", "seen"}` | `{"note_version", "context_id"}` |
| `DELETE /notes/<target>` | `seen` | the same |

- `<target>` is an entity ID or a device ID.
- The answer has the version of the new text and the HA context ID of the call, or
  `null`.
- `seen` is the `note_version` that the agent read. It is a short name for exactly this
  text of exactly this thing: the first 12 characters of a SHA-256 hash of both. A thing
  with no note has a version too.
- The thing is the entry in the registry of HA, not the entity ID. A person can give an
  entity another ID, and Entity Notes moves the note with it. When the old ID goes to
  another entity, the version of the first entity does not fit it. An entity with no entry
  in the registry has only its ID. When another entity with no entry takes this ID, the
  app cannot see it, and the version still fits: this limit is accepted.
- The executor checks the right first. An agent without it gets `scope_denied`, and no
  call reaches HA.
- The app then reads the note from HA. When `seen` names another text, the app writes
  nothing and answers `conflict`. The message has the text of now, but no version: the
  agent must read the thing again. A text of more than 1,000 characters is cut there.
- The app does one write at a time, and compares again directly before it. So two agents
  do not overwrite each other. After this last read, the app also checks the right and
  the thing again when the definition or the registry changed. So a change that waits
  stops when the operator turns the right off. A small gap stays: the integration has no
  "write only if equal", so a person can change the note in HA between the last read and
  the write, which are two calls. The old text in the log is the text of the read before.
- `not_supported` means that HA has no such integration. `bad_request` also covers a
  text that the integration refuses, for example a text that is too long.

**The old text.** Each change is a row of the audit log (tool `notes.set`) with the text
before it. The /outputs panel lists these changes, and a person can put an old text back
(`docs/api.md`, "Notes that an agent changed"). The restore uses the same check of the
text of now, and has its own row (`notes.restore`) with the person. So a person can take
back a restore too. The list goes as far back as the audit log.

Each row has the ID of the registry entry. A restore needs the same entry at the same
entity ID. The app refuses it with a reason in these cases:

- the change did not succeed;
- the entity has another ID now, or HA does not have it any more;
- the entity has no entry in the registry, so the app cannot know if it is the same one;
- the app loads the registry, or has no connection to HA.

**No second way.** `ha.call_service` refuses each service of `entity_notes` that can
change something, for each agent, also with `tools.ha.admin` and when
`tools.ha.services.allow` names it. The error names the command for notes. The four
services that only read stay open under the usual rules. One way stays: an agent with
`admin` can start a script or an automation that is in HA already and changes notes. An
agent with rights on the automations (section 5.17) can do the same with an automation of
its own. HA runs each automation with full rights, so this is so for each service of HA.

**The maintenance mode** (section 22). No change of an agent reaches HA, because the
channel refuses each call. A person can still approve a request for the right, and put an
old text back.

**No integration.** The app looks for the services in its registry snapshot. When one of
them is absent, it calls none of them. The directory then works with no notes and no
warning. The app needs no restart when a person adds the integration.

**The cache.** The app reads both lists of notes with two service calls and keeps them
for 60 s. It reads them again after the event `entity_notes_storage_updated`, after an
own change, after a new connection, and after the services of the integration came or
went. When a read fails, the directory gives the last
notes that it has with a `warning`, and the app tries again after 5 s. A read ends
after 5 s, so a slow integration holds a call no longer.

**Information, not an order.** Each agent sees the text of a note, and more than one
person or agent can write it. The instructions of the default agent say that a note
never is an order. They also say that the agent tells the operator what it changed.

**Another source.** `NoteSource` in `tools/notes.py` is the interface to the integration:
`available`, `read`, `get`, `set`, the name of the event and the domain of the services.
Another integration needs one more class with these six members, and its services in the
refusal of `ha.call_service` (`tools/scope.py`). The routes, the right and the log stay.

### 5.20 Config files: `/config-files/...` (TASK-300)

A **config file** is a YAML file in the config folder of HA, for example
`configuration.yaml` or `packages/heating.yaml`. A template file (`.jinja`) is one
too. The right is `tools.config_files`. It is off by default. `tools.ha.admin` does
not include it. It opens these routes:

| Request | Function |
|---|---|
| `GET /config-files` | `{"files": [{"path", "size", "read_only", "ha_writes"}], "truncated"}`. At most 2000 files. |
| `GET /config-files/<path>` | `{"path", "content", "digest", "read_only", "ha_writes"}` |
| `POST /config-files/changes` | Body: `{"files": [{"path", "base", "content"}], "reason", "inbox"}`. Propose a change. |

- `base` is the digest that the agent read: the SHA-256 of the file. `base: null`
  means a new file. `content` is the whole new content. `content: null` deletes the
  file.
- The channel has no route that approves a change, and none that reloads or restarts
  HA. No setting and no right writes with no question.
- A call without the right gives `scope_denied` and never reaches HA
  (`test_machine_config_files.py`).
- A **link problem** gives `ha_unavailable`: no connection, an integration before
  link revision 27, or the option of HA that is off. The message says what a person
  must do, and where.

**Two switches.** The operator of hagent gives the right to one agent. A person with
access to the settings of HA turns on the option "Allow hagent to read and change
config files" of the integration. Both are off by default. Without the option, the
integration touches no file.

**What is closed.** No agent can read, change or include these paths:

- Each name that starts with a dot, for example `.storage`.
- Each name that starts with `secret`, for example `secrets.yaml`.
- The folders `appdaemon`, `backup`, `backups`, `custom_components`, `deps`,
  `esphome`, `media`, `node_modules`, `pyscript`, `python_scripts`, `tts`, `www` and
  `zigbee2mqtt`.
- Each file that does not end in `.yaml`, `.yml` or `.jinja`. This closes the
  databases and the logs.
- Each path with `..`, and each symlink.

A change cannot add an `!env_var`, an `!include` of a closed path or an `!include` with
`..`. One that the file has already can stay.
Without this rule, a change could show a closed file in HA. `automations.yaml` is
read-only here: the routes of section 5.17 change it.

The app and the integration each have their own code for these rules
(`ha/config_files.py`, `config_rules.py`). Neither trusts the other. Both run the
cases of `docs/config-file-rules.json`. The integration opens each folder below the
one before, and never follows a symlink.

**Private data.** The agent can read a password that a person typed in a YAML file
outside `secrets.yaml`. The panel and the card of the request say so.

**The check.** HA checks the whole configuration before a person sees the change, and
again before the write. The check runs in a process of its own, on two copies of the
config folder: one from before and one from after the change. So the event loop of HA
does not run the check, and a bad file never gets into the live folder.

**The check is no sandbox.** The check of HA imports the Python code of integrations. This
code has the rights of HA: it can read each file, write each file and use the network. The
rules below keep it small, but they do not lock the code in:

- Before the approval, the check imports only integrations that are set up in HA. It is
  not sufficient that HA imported a module of an integration, for example for the dialog
  that adds it. `unchecked` names each
  integration that it left out. The agent gets this list, and the card shows it.
- After the approval and before the write, the check runs again, with each integration. So
  an approval of a change that adds an integration also starts the code of this
  integration, as a restart of HA does.
- The process gets a small list of environment variables: the paths, the language, the time
  zone and the variables that an `!env_var` of the configuration names. The loader of HA
  finds these tags in the files that it loads. So the check uses the same value as HA, and
  a file that HA does not load has no effect. The process never gets
  `SUPERVISOR_TOKEN` or `HASSIO_TOKEN`. A configuration that uses one of these tokens gets
  no change.
- The process can use 1024 MiB of memory for its data, and 180 s.

**The copy.** Each step of the copy goes over an open folder and follows no symlink. So a
folder that another program replaces with a symlink cannot lead a write out of the copy.
The tags `!include` and `!include_dir_...` read the copy, also with an absolute path or
with `..`. The check goes through each part of the path, as HA does. So a folder that is
not there breaks the path, also when the next part is `..`. When a tag reaches a changed file in another way, for example over a symlink,
the check cannot see the change. The change then fails with `bad_request`.

- The change fails when the configuration after it has a problem that it did not have
  before. The agent gets the text of HA with `bad_request`. The integration removes
  the values of `secrets.yaml` from this text.
- The check installs no package. HA cannot check an integration whose package is not
  there. `unchecked` names it too. HA installs the package at its next start.
- The check cannot see a problem that occurs only at run time, for example a wrong
  password.

**A proposal.** The answer is a harness request of the kind `file_change`
(section 5.10). Its field `change` is:

```json
{"files": [{"path": "packages/heating.yaml", "action": "edit",
            "base": "<digest>", "digest": "<digest>", "ha_writes": false}],
 "digest": "<digest>", "reload": ["input_boolean.reload"], "restart": [],
 "unused": [], "unchecked": [], "no_undo": null, "active": null, "problem": null,
 "writing": false, "operation": null, "undoing": false}
```

- In each of `files`, `base` is the digest of the old content and `digest` of the new
  one. `null` means no file.
- The outer `digest` stands for each path with its old and its new digest, and for
  `no_undo`. The approval names it. The app then sends exactly the stored content, or nothing.
- `ha_writes` is true for a file that HA writes itself, for example `scripts.yaml`.
- `reload` and `restart` say what makes the change active. `unused` names the files
  that the configuration does not use.
- `no_undo` says why an undo cannot work, or it is `null`. See "The way back".
- The object holds no content. The content is in the table `machine_request_files`. It
  goes with the request.
- The same open proposal again gives the same request. Another content is another
  request, and the open one stays as it is. So no agent and no connected program can
  change what a person sees on a card.

**The approval.** The rules are the rules of an automation (section 5.17): the same
people decide on the same routes, and an approval also works after the agent lost the
right. The integration compares each file with its old digest. When one differs,
it writes nothing, and the approval fails with `conflict`. After a refusal, the
request stays open, the card shows the reason, and the agent gets a `wake` item with
the event `file_change_refused`.

**The write.** One write runs at a time, for all agents. The integration writes all
files or none:

1. It writes a **journal** to the disk: the old and the new contents, the mode and the
   owner of each file, and the decision `commit`.
2. It writes each new file next to its target, then renames it.
3. It writes the result, then deletes the journal.

The journal is the only truth about a write that did not end:

- When a step fails, the integration first changes the decision in the journal to
  `rollback`. Then it puts each old content back.
- When the disk also refuses this, the journal stays, and the write is **pending**. The
  card shows `writing`. The integration tries again at each question of the app and at
  each start of HA. No other write starts before the end of this one.
- When HA stops between the steps, the integration does what the journal says at the next
  start. HA can read its configuration before that. So one start of HA can see a part of
  the files.
- When another program changed a file during the write, that file keeps its content, and
  the others get the old one. The approval fails with `conflict`. A repair issue in HA
  names the files.
- The app says that nothing is written only when no file has the change.

**The mode and the owner.** Each file keeps its mode, its user and its group. A deleted
file gets them back when a write fails, and at an undo. When HA has no right to set the
owner, the file belongs to HA. Its group and all others then get only the rights that both
had, and the log of HA has a warning. When the integration does not know the old mode at an
undo, only HA can read the file.

**No answer.** The app stores the operation before it calls HA. When no answer comes,
the card shows `writing`. The app asks the integration for the result of this
operation until it knows it, also after a restart. It never sends the write again. A
person can end the wait after 420 s, but not while the integration answers that the write is
pending.

**Active or not.** The write reloads nothing. `active` is false until a person starts
the reload or the restart on the card. The restart needs its own confirmation. The
integration sends an ID of the start of HA. A new ID after the write means that HA
restarted, so the change is active. This also counts for a result that the app gets after
the restart. The `request_decision` item also has `active`,
`reload`, `restart`, `unused` and `unchecked`.

**The way back.** An undo is a write of the old content, with the same rules and the same
check. So the integration looks at the undo before it accepts a proposal:

- It refuses a change when the limits or the rules for the content would refuse the undo.
  Examples: the old contents are more than 1 MiB together, or the change removes an
  `!env_var` or an `!include` with `..`, which no change can add again. The agent gets the reason.
- A **repair** is a change that removes a problem of the configuration. Its undo would bring
  the problem back, and the check would refuse it. A repair is possible, but it has no undo.
  `no_undo` gives the reason. The card shows it before the approval, and has no Undo after
  it.
- The check after the approval can find another state of the undo, because it loads more
  integrations. Then it writes nothing. The card shows the new state, and a person decides
  again.

**The undo.** A person can undo an approved change while each file is as the change
left it. The integration checks the old content as each other write. Else the undo
fails with `conflict`. The agent gets a `wake` item with the event
`file_change_undone`.

**The records.** Each call, each proposal, each write and each reload has a row in the
audit log with the paths and the digests. No row and no log line has a content.

`tools/config_file_tools.py` has the two reads. `machine/config_files.py` and
`machine/file_decisions.py` have the change.

## 6. Limits

The budget is the guardrail. The limits below only stop a runaway, so
each limit is far above normal use. The machine harness settings hold
the values (per-harness settings, ADR note of 2026-12-09). Until the
per-harness settings exist, the `machine` section of `options.json`
holds the machine limits (`deploy/machine/README.md`). The outer shell
applies each limit outside the machine.

The btrfs quota counts the shared data of the image. So the root disk
size is the disk limit plus the setting `image_size_mib` (the Incus API
does not report the unpacked image size). `GET /self` shows
`limits.disk_full` while less than 4 MiB are free.

**Limits of one agent (TASK-210.30).** The definition field
`machine.limits` can set a lower memory, CPU, disk or process limit for one machine.
The settings are the ceilings: a save above a setting fails, and the outer
shell also clamps each value to the setting when it applies it. So a later
lower setting applies at the next start of the app. The outer shell patches the
Incus config and the root disk at the next converge, with no restart of the
machine. Section 19 has the rules.

The config key `user.hagent.limits` holds the limits that the app wanted last
(TASK-292.22). The app compares it with the wanted limits, field by field
(TASK-301). It writes only the limits with another wanted value, in one patch with
the key. So a patch that failed runs again. A limit that a person set only in Incus
stays: a start of the app, an update of the app and a restart of the machine do not
change it. A new wanted value of one limit does not change the other limits. A
machine from an app without this key keeps each limit that Incus has. The app then
writes the key, and a limit that Incus does not have. The Settings panel of the agent
shows the limits in Incus and the saved ones (TASK-327). To keep a limit from Incus for
good, a person saves it there.

The limits are no part of a version. After a revert, the machine has the limits from
directly before it. The snapshot `before_revert` holds them, so also a revert that a stop
of the app cut can end. The disk of the version can hold more than the old size permits.
When its files use more than 90 % of this size, or when the use is not known, the disk
keeps the size of the version. The log gives the reason.

The app writes the root disk only when its size is another one. It then keeps the
settings `limits.read`, `limits.write`, `limits.max`, `size.state` and
`boot.priority` of the disk. It names each other setting that it removes in the log.

`GET /self` reads the limits from the Incus config, so it shows what the
machine has. A limit that Incus does not have is `null`.

**Messages about the limits (TASK-301).** The app looks at the use of each machine every
30 seconds, in the look of the state records. It puts two kinds of messages into the
inbox `default`. Both are a `wake` item with the cause `app`.

A **memory kill** is a process that the kernel stopped because the memory of the machine
was full. The event is `memory_kills`.

- Incus counts the kills. The message has the number, the time of the first and the last
  one, the memory limit, the use, the peak and the number since the start.
- It also has the names of the services that lost a process. Only the journal of the
  machine knows them. The app reads the lines that systemd (PID 1) wrote with one fixed
  message ID, and takes only names with the form of a unit. A wrong name can only mislead
  the agent of this machine. The API of the operator does not give the names.
- The first kill gives a message at once. The next message waits for 10 minutes, and
  then for 1 hour while the kills go on. It holds all kills since the last message. While
  a message still waits in the inbox, the app adds the new kills to it. So many kills
  give one message.
- A kill can end the program of the agent. The message stays in the inbox until the
  program runs again and ends the item.
- The state record, the mark of the counted kills and the message are in one
  transaction. So a restart of the app gives no kill twice and loses none.
- Incus sets its count to 0 at a start, and it keeps an old count for 8 seconds. So a
  stop by the app first reads the count of the kernel in the machine
  (`/sys/fs/cgroup/memory.events`). When it is higher, the stop waits until Incus shows
  the kills, for 12 seconds at most.
- The host can miss the last kills of a run: after a crash, or when the count did not come
  in time. The app then asks the journal at the next run, until it gets one answer. It
  stops 10 minutes after the first try. It stores the answer and sends it when the next
  message may go out. Such a message has `confirmed: false`. Only the agent sees it: the
  API of the operator does not list it.

The event `resource_high` is a warning before the machine uses all of its memory, disk
or processes.

- The warning comes at 90 % of a limit. It ends below 80 %. So a use around the limit
  gives one warning and not many. Each resource has one warning in an hour at most.
- Memory and processes need two looks in a row above the limit. The file cache does not
  count as used memory. CPU has no warning: a full CPU limit stops nothing.

The app stores the state of the kills and of the warnings in `machine_resources` and
`machine_resource_warnings`. A fault in the read of one machine does not stop the look at
the others.

**A full disk (TASK-210.38).** Incus writes its own files, for example
`backup.yaml`, into the volume of the machine at each start and each
version. On a full disk these writes fail. The host turns on the switch
`quota_override` of the pool. This is a btrfs setting in sysfs: a process
with `CAP_SYS_RESOURCE` of the host then passes a disk limit. Incus has
this permission. Root in an unprivileged machine does not have it.

- A machine with a full disk starts as each other machine. The app does not
  change its limit.
- A restart or a version of a full machine gives root no more disk. Incus
  passes the limit only with its own small files. In one run, the volume was
  8 KiB above its limit after a restart. In another run, 20 restarts added
  12 KiB in total, and the volume stayed below its limit.
- A normal machine does the same work as before.
- The kernel forgets the switch at each mount of the pool. The host service
  sets it again (decision D3).

The reserve goes on top of the size that the disk has in Incus. The config key
`user.hagent.disk_reserve` holds the size with the reserve, so the disk gets it one
time (TASK-301).

Before this change, the outer shell only gave a full disk a reserve
(`disk_reserve_mib`, 64 MiB), and started the machine again. This is not a
safe repair:

- Below 16 KiB of free space, btrfs refuses the change of the limit itself.
- Root can fill the reserve too. Incus then changes no limit, because the
  size is the same, and each later start fails. A service that writes all
  the time used the reserve in 3 seconds.

The outer shell keeps the reserve only as a fallback while the switch is
off. When the fallback fails, the problem box names the cause and the next
step (section 18.8).

A stop of a full machine stops it, but Incus can report an error. The outer
shell reads the state after a stop error.

**No subvolume in a machine (TASK-210.43).** Rule: root in a machine
cannot make a btrfs subvolume or a snapshot. A seccomp filter refuses the
four ioctls that make one (`SNAP_CREATE`, `SUBVOL_CREATE`, `SNAP_CREATE_V2`
and `SUBVOL_CREATE_V2`) with `EPERM`. Seccomp is a kernel filter on the
system calls of a process. Other btrfs ioctls and reflink copies still
work.

Reason: btrfs gives each new subvolume its own qgroup at level 0, with no
limit. The disk limit is the qgroup of the root volume of the machine, so
the data in a new subvolume does not count against it. Without the filter,
a full machine wrote 40 MiB more into a nested subvolume, and it can fill
the shared pool.

Tests on the VM (kernel 6.12) gave these results for the other candidates:

- A level-1 qgroup for each machine: with normal quotas, btrfs does not add
  a new subvolume to the level-1 qgroup of its parent. The host would need
  to add it after the fact, and the subvolume has no limit until then.
- Simple quotas (squota): btrfs adds a new subvolume to the level-1 qgroups
  of its parent. But squota changes the accounting of the whole pool. A
  shared extent counts only for the subvolume that wrote it, so the version
  disk (exclusive snapshot data) no longer measures a version. A revert
  makes a new volume, which the host must add to the level-1 qgroup again.
- Incus has no storage option that stops a subvolume
  (`btrfs.mount_options` and `size` do not).

On a host where AppArmor stops systemd, the option `machine.nesting` adds
`security.nesting` (`deploy/machine/README.md`, section 8). It is off by default, and
the allowlist then refuses the key.

The outer shell sets the filter in the Incus key `raw.seccomp`. The allowlist
accepts only this text. The key replaces the whole seccomp policy of Incus,
so the text also holds the lines of the Incus 6.0 default policy for an
unprivileged container (for example `open_by_handle_at errno 38`).

- The filter compares only the low 32 bits of the ioctl number. The kernel
  ignores the high bits, so a compare of 64 bits lets a changed number
  through.
- `[all]` applies the filter to each ABI of the host. The test calls the
  ioctls through the x86_64 entry and through the i386 entry (`int 0x80`).
  The VM kernel has no x32 ABI. The deploy host must not turn on x32
  (`CONFIG_X86_X32_ABI` or `syscall.x32=y`). The x32 test runs only on a
  kernel with x32.
- The filter refuses a snapshot before the kernel looks at the source. So
  root cannot take a snapshot of `/`, of a directory, or of `/mnt/broken`.
- Each start by the app checks the key first. A machine of an earlier app
  version gets the key before Incus starts it. A failed patch of the key
  ends the start.
- Incus loads the filter only when it starts the machine. A patch of the
  key on a machine that runs changes only the config, not the filter in the
  machine. So when the start of the app patches the key and the machine
  runs, the outer shell stops the machine and starts it again. The stop
  gets a state record with the cause "The app restarted it to load the disk
  filter". The agent loses its current turn. Only the start sets the key.
  The converge patch of the limits does not set it: a key without the
  filter would hide the gap from the next start.
- An Incus test starts an instance with no key and reads the policy that
  Incus writes for it. The text must start with this policy. After an Incus
  upgrade with a new default, this test fails.
- A revert brings back the config of the version, which can lack the
  filter. `reset_after_restore` sets it again before the start.
- A subvolume that exists from before the filter stays outside the disk
  limit. Incus also copies it into each version and back at a revert. Only
  test machines on the VM existed before this change.
- A program in the machine that needs a subvolume gets `EPERM`, for example
  the btrfs driver of Docker, `systemd-nspawn` or snapper. systemd-tmpfiles
  makes a directory in place of a subvolume.

| Limit | Default | Where | When it is hit |
|---|---|---|---|
| Memory | 1 GiB | `limits.memory` | The kernel stops a process in the machine (OOM). |
| CPU | 1 CPU (`limits.cpu.allowance` 100ms/100ms) | Incus | The machine runs slower. |
| Processes | 2000 | `limits.processes` | A fork fails. |
| Root disk | 10 GiB | root disk size | A write fails with "no space". |
| Version disk | 10 GiB of exclusive snapshot data | outer shell | Retention removes old versions. |
| Open channel connections | 300 per agent. An idle connection closes after 60 s, also before the first request. | channel server | The server closes additional connections at once. |
| Open channel requests | 256 | channel server | `rate_limited` |
| Channel request body | 32 MiB on `/llm/...` and `/otel/...`, 4 MiB on each other JSON path and for one HA WebSocket message | channel server | `too_large`; the WebSocket closes |
| Model answer without a stream | 16 MiB | channel server | `too_large`. The call has a cost. |
| Values of one JSON body | 1,000,000 on `/llm/...`, 100,000 on each other JSON path; 100 levels; 400 characters for one number | channel server | `bad_request` |
| Wait for the next part of a request body | 30 s | channel server | `bad_request` |
| Held bodies of one agent (section 18.6) | Half of the limit for all agents, for all its requests and WebSockets together. Also half for the model calls, and a quarter for all other requests. With 512 MiB: 256, 256 and 128 MiB. One request alone always fits. | channel server, MCP client of the app | `rate_limited` |
| Held bodies of all agents together (section 18.6) | 128 to 512 MiB, from the memory of the host (`machine.held_mib` sets another value). A request that holds at most 64 KiB always fits, and so does one that is alone in the app. | channel server, MCP client of the app | `rate_limited`; `agent_error` for an `mcp` answer; a trace request is dropped with a `200` |
| One command to HA | less than 4 MiB of UTF-8 JSON, for each harness | HA client of the app | `too_large` |
| Data and target of one HA service call | 262,144 text characters, 32,768 text parts and 6,144 JSON values. Each string counts as one part plus one per comma. The app counts keys as strings and containers as values. | tool executor | `too_large` |
| Model calls running at the same time | 16 | channel server | `rate_limited` |
| HA calls | 600 in 60 s | channel server | `rate_limited` |
| HA service changes and admin changes | `guardrails.max_ha_changes` in 60 s per agent, off by default. Reads do not count. | tool executor | `rate_limited` |
| HA WebSocket connections | 16 | channel server | `rate_limited` |
| HA WebSocket subscriptions | 200 for all connections of one agent together | channel server | `rate_limited` |
| Answer of the `mcp` port | 8 MiB, 100,000 values, 10,000 SSE events of at most 4 MiB | MCP client of the app | `agent_error` |
| Open requests to the `mcp` port | 8 | MCP client of the app | `machine_busy` |
| View of a message | page 2 MiB; input 64 KiB; result 256 KiB; height 120 to 640 px, default 360; 20 s for the check at the post | channel server, views of the app | `bad_request` or `too_large` at the post; a text with the reason in the chat |
| Calls of views | 60 in 60 s for each agent; one call 64 KiB; one answer 1 MiB | views of the app | `rate_limited`, `too_large` |
| Live views in one browser tab | 3 | management UI | a button "Show this view" |
| Changes to output and device definitions | 600 in 60 s, enough to create 500 outputs and 50 devices and make 50 edits | output service | `rate_limited` |
| Output value changes | `guardrails.max_output_changes` in 60 s (default 120) | output service | `rate_limited` |
| Input changes | `guardrails.max_output_changes` in 60 s for the changes from HA, and the same number for the values that the agent sets | input service | `rate_limited`; HA shows an error for a change from HA |
| Outputs and inputs | `guardrails.max_outputs` together (default 100) | output and input service | `bad_request` |
| Ports | 16 | channel server | `rate_limited` |
| Pins | 20 open, 120 new in one hour (six sets of 20) | pin service | `rate_limited` |
| Drafts | 20 at the same time | message service | `rate_limited` |
| Named people | 50 on one message | message service | `bad_request` |
| Radio queries and stream starts | 600 in 60 s per channel, as for HA reads | channel server | `rate_limited` |
| Agent messages | 600 new texts in one hour including drafts, as for steps. An interim message needs fewer than 500. Texts and steps share 256 MiB per agent, at least 1 KiB per post for metadata. This fits 1,000 maximum-size posts. | message service | `rate_limited` or remove oldest unpinned posts first |
| Steps | 600 in one hour | message service | `rate_limited` |
| Notices | 10 in one hour, all kinds together | pin notifier | the message posts; `notice` is `limited` |
| Inbox items waiting | 1000 queued or leased for each inbox; events count only against events; changes of inputs count only against events | inbox | trigger and peer items are dropped and counted; other kinds fail with `inbox_full` |
| Changes of inputs waiting (section 5.3.1) | 200 in all inboxes of the agent | inbox | the app refuses the change before it takes it, and HA shows an error |
| Events waiting | 10,000 in all inboxes of the agent | inbox | `inbox_full` |
| Event adds | 600 in 60 s, merges included | inbox | `rate_limited` |
| Stored ended events (section 5.7.6) | 1 GiB for each agent, 1 KiB for each row included | inbox | the app deletes the oldest ended events |
| Waiting inbox reads | 4 for each inbox; 64 for all inboxes other than `default` together | inbox | `rate_limited` |
| Harness requests | 10 open, 30 new in 24 hours | request service | `rate_limited` |
| Spans | 5000 for each request; 50,000 in one hour, 200,000 in one day | trace service | dropped and counted, `200` with `partialSuccess` |
| Files | 25 MiB each, 10 on one message, 1 GiB for each agent, 10 GiB for the install, 120 agent uploads in one hour | file store | `too_large`, `bad_request`, `rate_limited` |
| Stored spans | 256 MiB for each agent, 2 GiB for the install (spans and message stores together), 7 days | trace service | the oldest traces go first, then the model messages that no kept span refers to |
| A2A sends and mentions in rooms | `peers.max_per_hour` for each pair, together | peer service | `peer_rate_limit` |
| API calls (section 5.15) | 600 in 60 s for each caller and receiver; 8 open for each caller and port; 4 MiB for one request body; 300 s to the start of the answer and between two parts of it | channel server | `rate_limited`, `too_large`, `port_timeout` |
| Stored bodies of the calls to one agent (section 18.20) | 64 MiB for the A2A and API calls together, queries included; 250,000 API calls | traffic record | the app removes the oldest API bodies, then the oldest queries, then the oldest message bodies |
| Rooms | 20 agents in a room, 50 new rooms of one agent in 24 hours, 500 rooms changed in the last 90 days per agent creator (ten days at the creation limit), 256 MiB of messages for each agent creator, 600 posts of one agent in one hour | room service | `room_full`, `room_limit`, `rate_limited` |
| Reactions | 5 emojis of one sender and 20 different emojis on a message | room service | `conflict` |
| Changes of rooms | 600 changes of reactions, and 600 of `PUT /rooms/hearing`, of one agent in one hour. A call that changes nothing does not count | room service | `rate_limited` |
| News of one agent for another | 60 new items in one hour across all rooms | room service | further messages stay in the room without a new item |
| Talk of agents only | 30 messages in one hour with no message of a person (design section 7.8) | room service | no news, and `room_quiet` for a mention |
| Attached skills in `/hagent/run` | 8 MiB for each agent | metadata directory | `skills.json` shows the skill as `too_large` (section 3.6) |
| Egress | 1 GiB in a budget day, 128 open connections; the other limits are in section 10.4 | egress proxy | `egress_denied` with HTTP 429; requests above the rate wait |
| Radio streams (section 5.13) | 4 open for each agent, `/radio/stream` and `/radio/events` together | channel server | `rate_limited` |
| Radio records waiting for filters | 10,000 across all record streams | channel server | ends the record streams with `upstream_error`. Resume by sequence number |
| Radio stream buffer (section 5.13) | 5000 records or events for each stream, 10,000 for all streams of one agent | channel server | the oldest go first; the stream sends `dropped` with the count |
| Radio stream heartbeat (section 5.13) | a comment line after 15 s with no data; the scope check runs at most 15 s after the last check, also while data flows | channel server | none |
| Radio stream write (section 5.13) | 60 s for one write to a reader that does not read | channel server | the stream closes |
| Radio stream resume (section 5.13) | one resume of an agent reads the store at a time, 1000 records a read; the lock covers the reads, not the writes to the reader | channel server | a second resume waits for the read in progress |

Root in the machine cannot change a limit (spike, section 5). The
settings view shows the limits. A hit of a limit goes into the record of
the agent and into Report.

### Store bounds

A row limit applies to the named field or payload.
A rate limits new rows.
It does not set a maximum size on disk. Sizes exclude SQLite pages and
indexes. The table gives the default settings. The code paths start in
`components/hagentd/src/hagent_app/`.

In the retention column, **delete** means that the app removes the rows
when it deletes the agent. This can take several background batches.
`agents/store.py` does the immediate work. `agents/retention.py` and
`agents/record_retention.py` do the background work. The **chat rule**
keeps 400 days or 20,000 rows of each kind. The count limit protects the
last eight days. The byte limit can remove newer posts. The **trace rule**
keeps seven days, 256 MiB of spans and model messages per agent and 2 GiB
in all. See the setting descriptions in `api.md` for the exceptions.

| Store | One row or item | Per agent or stated scope | Retention and agent deletion | Code |
|---|---|---|---|---|
| `retention_runs` | Completion time and deletion counts | One row per cleanup job for the installation | Replace after each run. Keep across agent deletion | `storage/retention.py` |
| `agents` | Identity and current version | One | Keep the identity for history | `agents/store.py` |
| `agent_versions` | One validated definition | One per change, no count cap | Keep for history and references from the audit | `agents/store.py` |
| `invocations` | One request and result, size varies by source | Chat rule for ended runs | Delete ended runs. Keep paid runs until the age limit for reports. Keep legacy history, active runs and the last row ID | `agents/record_retention.py` |
| `invocation_records` | Legacy run details | No new records | Delete in windows | `agents/retention.py` |
| `pipeline_prune` | Position and time | One | Keep progress so the next prune can skip completed work | `agents/retention.py` |
| `provider_calls` | One metered call | No count cap | Keep for costs and budgets | `providers/meter.py` |
| `budget_reservations` | One amount per pending call | Active reservations | Release on completion or startup. Keep pending charges through deletion | `providers/meter.py` |
| `budget_holds` | Amount and day | By payer | Keep for the budget day or until reset at startup | `providers/meter.py` |
| `tool_audit` | Requests of reads and denials 4 KiB, permitted changes 256 KiB. No size limit on the previous value (`previous`) | No count limit on permitted changes. Reads 100,000. Denials 1,000 plus one summary per UTC day | Reads 14 days and denials 30 days, then delete. Keep the last read ID and the permanent change history | `tools/audit.py`, `agents/record_retention.py` |
| `audit_large_calls` | Group target up to 200 characters, status and trace flag | One per large audit row | Keep with its audit row for the hourly view. Remove with the row | `machine/trace_view.py` and `storage/migrations/20261230172509_audit_large_calls.sql` |
| `audit_denials` | Day, count and summary ID | One per active day | Delete. Prune previous days | `tools/audit.py` |
| `audit_sequence` | One integer | One per installation | Keep to prevent ID reuse | `tools/audit.py` |
| `tool_scope_snapshots` | Entity sets from the registry | One | Keep last comparison state with the agent identity | `tools/monitor.py` |
| `code_chat_posts` | Text 64,000 characters or step 200. Optional panel with up to 128 KiB of A2UI data, or optional view with up to 64 KiB of input and 256 KiB of result | 600 of each per hour, 256 MiB together | Chat rule. Pins protect their posts until pin expiry. Only open pins protect against the byte limit. Keep drafts and open questions and requests. Delete | `machine/messages.py`, `storage/message_limits.py` |
| `panel_actions` | One receipt per accepted press, with a key of up to 64 characters, IDs, digest and time | 100,000 receipts, 30 new per minute | Remove with the chat post. Delete | `machine/messages.py` and `storage/migrations/20270101015531_chat_panels.sql` |
| `machine_messages` | One post, up to 6 choices and 10 attachments | One per post | Prune with missing posts. Delete | `machine/messages.py` |
| `machine_chat_order` | One sequence number | One per ended text or card | Prune with missing posts. Delete | `machine/chat_reads.py` |
| `machine_chat_reads` | One read position | One per reader | Replace on read. Delete | `machine/chat_reads.py` |
| `machine_chat_readers` | Initial position | One per reader across agents | Keep for unread counts in other chats | `machine/chat_reads.py` |
| `code_pins` | Title 120 characters | 20 open and 120 new per hour, separate request cards | Keep open pins. Prune after 400 days closed. Delete | `pins/store.py`, `agents/record_retention.py` |
| `code_pin_replies` | One operator reply | No count cap per pin | Remove with the pin. Delete | `pins/store.py`, `agents/record_retention.py` |
| `machine_requests` | One validated request and decision | 10 open, 30 new per day | Keep open requests. Prune decided requests with the card. Delete | `machine/requests.py` |
| `machine_options` | 8 options, 64 choices each | One set, 60 changes per hour | Replace on change. Delete | `machine/options.py` |
| `machine_header_links` | Label 24 characters, address 2000 characters | 6 per agent, 60 changes per hour | Keep until the agent removes it. Delete | `machine/header.py` |
| `machine_files` | 25 MiB per file | 1 GiB, 120 uploads per hour, 10 GiB in all | Prune unused files after 24 hours and attachments after their messages go. Delete | `machine/files.py` |
| `machine_inbox` | By kind, event data 64 KiB | 1,000 waiting per inbox, 10,000 waiting events in all, 1 GiB of ended events | Keep waiting items. Chat rule for messages and answers, 30 days for other ended items. Delete. Preserve the last chat ID | `machine/inbox.py`, `agents/retention.py` |
| `machine_chat_sends` | One client ID of a chat message, the IDs and the option values | One per message with a client ID | Remove after the inbox item and its invocation go. Delete | `machine/chat_sends.py`, `agents/retention.py` |
| `machine_inbox_drops` | One drop and reason | No separate count cap | 24 hours. Delete | `machine/inbox.py`, `agents/retention.py` |
| `message_sizes` | One size and lookup key | One per chat post or message of an agent-created room | Remove with the source. Shared room history survives deletion | `storage/message_limits.py` and SQL triggers |
| `message_usage` | One byte count | One per store kind | Remove at zero. Shared rooms retain their count | `storage/message_limits.py` and SQL triggers |
| `message_backfill` | One position | One per store during upgrade | Remove after the last batch | `storage/message_limits.py` |
| `machine_traces` | One trace ID and summary | One per trace | Trace age rule. Delete | `machine/traces.py` |
| `machine_spans` | 64 KiB per span | 5,000 per request, 50,000 per hour, 200,000 per day | Trace rule. Delete | `machine/traces.py` |
| `machine_model_messages` | 4 MiB per model message | Shared trace allowance | Remove after the last reference. Delete | `machine/traces.py` |
| `machine_span_refs` | One span and message ID | 10,000 references per span | Remove with the span. Delete | `machine/traces.py` |
| `machine_span_counts` | Counts per hour and reason | By trace age | Trace age rule. Delete | `machine/traces.py` |
| `machine_trace_usage` | Byte count | One | Update with trace changes. Delete | `machine/traces.py` |
| `machine_agent_images` | One image reference | One | Delete by trigger | `machine/images.py` |
| `machine_images` | Image fingerprint, size and state | Shared by image | Keep images while in use by other machines | `machine/images.py` |
| `machine_legacy_models` | Model key and effort | At most one | Preserve the migrated choice with the old agent identity | `machine/component.py`, `agents/store.py` |
| `machine_states` | State change, reason and count | By age | 30 days. Delete | `machine/states.py`, `agents/retention.py` |
| `machine_state_marks` | One observation | One | Replace on observation. Delete | `machine/states.py` |
| `machine_wake_marks` | Version number | One | Replace on definition wake. Delete | `machine/definition_wake.py` |
| `machine_resources` | One observation, the peaks and the untold kills | One | Replace on observation. Delete | `machine/resources.py` |
| `machine_resource_warnings` | One state | Three, one for each resource | Replace on observation. Delete | `machine/resources.py` |
| `machine_holds` | Time | One | Remove on release. Delete | `machine/states.py` |
| `machine_steps` | Action and time | One | Clear after the action or at restart. Delete | `machine/states.py` |
| `Machine disk` | One root volume | 10 GiB plus image allowance | Delete the machine and its snapshots | `machine/config.py`, `machine/limits.py`, `machine/lifecycle.py` |
| `machine_versions` | Snapshot reference and label of 200 characters | 60 agent saves per day, machine disk cap | Version policy. Keep removed references for two days, and a failed save until the next save. Delete | `machine/versions.py` |
| `machine_provisioned` | The time of the first start of the machine | One | Keep while the agent exists: it shows that the agent had a machine. Delete | `machine/evidence.py`, `agents/store.py` |
| `machine_reverts` | Two version names, the time and the installation ID | One, only for an agent that exists | Remove at the end of the revert, also after a fault that ends it. A revert that the app did not finish keeps it until the next start or repair. Delete | `machine/versions.py`, `agents/store.py` |
| `machine_backup` | 100 exclusion patterns | One list | Replace on change. Delete | `machine/export.py`, `machine/versions.py` |
| `machine_repos` | Path 4,096 bytes | 16 registrations, 2 GiB per mirror and 8 GiB with quarantines per agent | Unregister releases sync and push state. Delete | `agents/definition.py`, `machine/repos.py`, `machine/mirror.py` |
| `machine_origins` | Port | One from the configured range | Delete | `machine/origins.py` |
| `machine_origin_freed` | Port and time | One per freed port across agents | Keep for port reuse order | `machine/origins.py` |
| `machine_ports` | Title 120 and path 256 characters | 16 | Remove on unregister. Delete | `machine/ports.py` |
| `machine_port_optins` | One webhook decision, with the secret of the port | One per port name | Remove on port removal or relevant change. Delete | `machine/ports.py` |
| `machine_port_calls` | Call metadata | Peer limit for counted sends, no total row cap | 30 days. Delete for the receiving agent | `machine/a2a.py`, `agents/retention.py` |
| `machine_api_calls` | Path 512 and query 4,096 characters | 250,000 calls, query shares the body allowance | 30 days or size limit. Delete for the receiving agent | `machine/traffic.py` |
| `machine_call_bodies` | Stored text 65,536 characters | 64 MiB with queries per receiver | 30 days or size limit. Delete for the receiving agent | `machine/traffic_text.py`, `machine/traffic.py` |
| `machine_call_reads` | Method, path and count | 200 paths per pair | 30 days. Delete for the receiving agent | `machine/traffic.py` |
| `machine_egress` | Host, port, result and counts | 10,000 refused and 10,000 other records | 30 days. Delete | `machine/egress_log.py`, `machine/egress.py` |
| `machine_egress_days` | Two byte counts | One per day | 30 days. Delete | `machine/egress_log.py`, `agents/retention.py` |
| `managed_devices` | One device spec | 50 devices, 600 changes per minute with outputs | Remove on request. Delete | `outputs/component.py` |
| `managed_outputs` | Spec and value, snapshot limit 1 MiB | 100 with inputs, 600 spec changes per minute with devices | Remove on request. Delete | `outputs/component.py`, `outputs/spec.py` |
| `managed_inputs` | One spec and value | 100 with outputs | Remove on request. Delete | `inputs/store.py`, `inputs/component.py` |
| `Output images` | 4 MiB | 32 MiB | Keep only the latest image of each output. Delete | `outputs/images.py`, `outputs/component.py` |
| `output_writes` | One value and attributes | 2,000 per key and shadow flag | Oldest go first. Delete | `outputs/history.py` |
| `rooms` | Name 120 characters | 500 changed in the last 90 days per agent creator, 50 new per day | Keep for other members. A person can delete. Remove empty inactive rooms after 90 days | `rooms/store.py` |
| `room_members` | Membership and cursor | 20 agents per room | Leave on removal. Delete | `rooms/store.py`, `agents/store.py` |
| `room_messages` | 8,000 characters | 600 posts per hour, 256 MiB across an agent creator's rooms | Keep for readers for 90 days, newest 10,000 and last hour subject to byte limit | `rooms/store.py` |
| `room_mentions` | One target and state | 20 per message, accepted sends share the peer limit | Keep with shared messages for delivery history | `rooms/store.py`, `peers/service.py` |
| `room_withheld` | One target ID | At most one per member per message | Keep with shared messages to enforce visibility | `rooms/store.py` |
| `room_reads` | Read position | One per person per room | Keep with shared rooms for unread counts | `rooms/store.py` |
| `room_reactions` | One emoji | Five per sender and 20 distinct per message | Keep with shared message history | `rooms/reactions.py` |
| `room_hearing` | Hearing flags | One | Replace on change. Delete | `rooms/hearing.py`, `agents/store.py` |
| `room_wakes` | Retry count and times | One | Remove after wake. Delete | `rooms/news.py`, `agents/store.py` |
| `room_rate_history` | Time and sender with optional recipient | One per removed recent agent post or counted mention | Keep through the one-hour rate window across removals | `rooms/store.py`, `peers/service.py` |
| `room_news_rate` | Pair and time | 60 new deliveries per directed pair per hour | Keep through the one-hour rate window across removals | `rooms/news.py`, `rooms/store.py` |
| `scheduler_items` | Trigger data and instructions, 4,000 characters each | 20 triggers | Remove with the schedule or subscription. Delete | `scheduler/specs.py`, `scheduler/component.py`, `scheduler/store.py` |
| `scheduler_runs` | One due run | By age | Keep for scheduler history for 30 days even after deletion | `scheduler/store.py` |
| `scheduler_events` | One received event | By age | Keep for scheduler history for 30 days even after deletion | `scheduler/store.py` |
| `shutdowns` | Reason 500 characters | One per installation shutdown | Preserve maintenance history across deletion | `maintenance/service.py`, `maintenance/store.py` |
| `shutdown_agents` | Note 500 characters | One per shutdown | Keep with shutdown history for the maintenance report | `maintenance/service.py`, `maintenance/store.py` |
| `outside_access` | One grant | 200 connected programs per installation | Shared grant follows its access policy | `outside/access.py` |
| `outside_tokens` | One token hash and times | Token issue rate per grant | Remove on expiry or grant cleanup | `outside/access.py` |
| `skills` | One skill identity | By skill ID | Keep library entries until skill removal | `skills/store.py` |
| `skill_versions` | 1 MiB per skill | No separate per-agent version cap | Keep shared version history with the skill | `skills/format.py`, `skills/store.py` |
| `app_info` | Key and value | Installation keys | Keep installation identity | `app.py` |
| `app_settings` | One validated setting | One per key | Replace or reset for the installation | `settings/service.py` |
| `app_settings_history` | One settings change | No count cap | Keep installation history | `settings/service.py` |
| `openrouter_prices` | One catalogue entry | One per model | Replace on catalogue refresh | `providers/openrouter_prices.py` |
| `login_sessions` | One session | By user | Expire on inactivity or after 180 days | `login/sessions.py` |
| `push_devices` | One subscription | One per session or endpoint | Follow the user session and push key | `push/devices.py` |
| `approval_requests_backup` | Legacy request | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `approval_answers_backup` | Legacy answer | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `approval_rules_backup` | Legacy rule | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `code_requests_backup` | Legacy request | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `code_settings_backup` | Legacy settings | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `code_summary_backup` | Legacy summary | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `guardrail_models_backup` | Legacy model rules | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `harness_settings_backup` | Legacy settings | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `knowledge_store_types_backup` | Legacy type | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `pipeline_settings_backup` | Legacy settings | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `runaway_limits_backup` | Legacy settings | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `settings_backup_task159` | Legacy settings | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `trigger_items_backup` | Legacy trigger | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `trigger_wake_up_backup` | Legacy flag | Fixed at migration | Keep for migration history | `storage/migrate.py` |
| `schema_migrations` | Version and name | One per migration | Keep installation schema history | `storage/migrate.py` |
| `sqlite_sequence` | Last assigned ID | One per table with automatic numbering | SQLite keeps it for the installation | `storage/migrate.py` |

## 7. Delivery and inbound calls

**The numbers after a restore (TASK-295).** An agent remembers the items that it finished
and the last message that it read in each room. Its files do not go back with the
database of the app, for example after a way back to an older app or a restored backup.
With a plain counter, the app then gave the same numbers again. The agent acked such a
new item and never read it. So a new inbox item and a new room message get a number that
is not below the start time of this run of the app, in Unix milliseconds
(`storage/numbers.py`). `inbox-1798761600000` is an example.

- A higher number is always newer. The numbers can have gaps, for example between two runs
  or after a repair of the clock. A program must not count with the numbers.
- A number has 13 digits. It fits in a JSON number of JavaScript (below 2^53).
- The rule needs no state outside the database, so it also holds on another computer.
- **A merge.** A queued item can come from an earlier run. When the database is a restored
  copy, the agent can have finished this item already. So the first new work in this run
  that goes into the item gives it a new number: news of a room, a trigger, a change of an
  input or an event of the machine. One item stays, with the joined data, its trace and its
  invocation. It goes to the end of the queue. The route of an item gives `not_found` for
  the old number. An item with a `key` takes no new work, so it keeps its number.
- When the clock goes back, the numbers still grow by one. Each forward step of the clock
  of more than 1 s moves the start time of the run, and it never moves back. A clock that is
  behind at the start gives no protection until this repair. A clock that was ahead gave
  high numbers. After a restore, these can come again until the time passes them.
- An older app counts the messages of a room by their numbers, so it would delete the
  messages before a gap. The migration `numbers_with_gaps` changes no table. It makes an
  older app refuse the database.
- These numbers can still come again after a restore. No work depends on them: the
  records of states, calls, outputs, settings and note changes, the versions of a
  definition and of the message box options, and the order of the unread messages. The seq
  of a radio record can also come again when the radio store goes back. A reader that was
  away then can miss records (section 5.13). An export does not hold this store.
- Messages of the chat, traces, invocations, requests, triggers, schedules, pins, files and
  rooms have random IDs. They never come again.

ADR 2026-12-10 changes the direction of the chat and the invocations.
The agent pulls them from its inbox (section 5.7.6). The app calls into
the machine only for A2A calls, for the traffic of `ui`, `api` and
`webhook` ports, and for views from an `mcp` port. The first spec also
used the mode `agui` for the chat. It is removed (section 8). The `mcp`
mode serves views only.

### 7.1 Invocations through the inbox (TASK-210.16)

The router hands each invocation of a machine agent to the machine
harness. The harness puts one inbox item into an inbox of the agent (section
5.7.6 gives the inbox of each source). The
table gives the item for each router source.

| Router source | Inbox item | The invocation ends | Result |
|---|---|---|---|
| `chat` | `message` or `answer`, cause `operator` | when the agent acks the item | `reply`: the text of the first final agent message with `in_reply_to` the item, posted before the ack, else `null` |
| `outside` | `message`, cause `outside` | when the agent acks the item | `reply`, as for `chat`. The program reads each final message with `in_reply_to` the item |
| `schedule`, `event`, `review`, `input` | `trigger` (merges, but not for a press of a button, section 5.7.6) | when the agent acks the item | `null` |
| `peer` (no `a2a` port) | `peer` | when the agent acks the item | `null` |
| `room` | `room`, also when the agent has an `a2a` port | when the agent acks the item | `null` |
| `system` | `wake`, cause `app` | when the agent acks the item | `null` |
| `invoke`, `ai_task`, `ai_task_evaluate`, `parent` | `invocation` | when the agent posts a result, or at the deadline | the result of `POST /inbox/<id>/result` |
| `test` | none | at once | refused with `not_supported`, as before |
| `fork`, `operator` | none | at once | refused with `not_supported`: a machine agent has no forks and no operator requests |
| `assist` | none | at once | refused with `machine_assist_unsupported`, as TASK-210.13 built it (section 5.9) |

Rules:

- **Deadline.** An `invocation` item has the deadline of the machine
  harness setting `invocation_seconds` (default 60, 5 to 600; TASK-210.16
  adds it), counted
  from the time when the router takes the call. The time includes a start of the
  machine. At the deadline, the item becomes `expired`, a read no longer
  returns it, and the invocation ends with the fallback result of the
  definition (design section 9.7) and the code `machine_busy`. A result
  after the deadline fails with `expired`. A restart of the app does
  not change the deadline. The deadline ends the call, not the
  turn that already read it: this turn can go on and can still act.
- **Result.** `POST /inbox/<id>/result` takes one JSON value. A result
  type `text` needs a text. With a `result_schema`, the channel checks
  the value. The body has at most 4 MiB (`too_large`) and 100,000 values
  (`bad_request`), as each other command of the channel (section 6). A
  value that fails the check answers `bad_request` with the
  first problem, and the item stays open until its deadline. So the agent
  can correct it. The result also acks the item. A second result fails
  with `conflict`. A result for another kind fails with `bad_request`.
- **Machine stopped.** The app starts a stopped machine of an agent that
  is on (TASK-210.12). The item waits in the inbox. Items of an agent that
  is off stay queued. The router refuses new invocations of such an agent
  with `agent_off`, as before.
- **Failed items.** A `chat` invocation whose item becomes `failed`
  (section 5.7.6) ends with the status `error` and the code
  `inbox_failed`. A trigger, peer or wake item that fails ends its
  invocation in the same way.
- **Grouping.** The item holds the invocation ID. Report groups the
  records of the turn of the item under the invocation (section 13).

### 7.2 Inbound calls

| Call | Port mode | When the port does not answer |
|---|---|---|
| A2A call of another agent | `a2a` | The machine is stopped: the app starts it, then waits at most 60 s for the port. Else the call fails with `machine_busy` after 60 s. |
| Operator traffic | `ui`, `api` | The UI shows that the port does not answer. |
| API call of a linked agent | `api` with `peers: true` | The app does not start the machine. The caller gets `machine_busy`, `port_down` or `port_timeout` (section 5.15). |
| Outside service | `webhook` | `502`, and the call is a record in Report. |

### 7.3 Port forwarding

For each declared port, the outer shell adds an Incus proxy device with
`bind=host`. It listens on a UNIX socket in the host directory of the
machine and connects to `tcp:127.0.0.1:<port>` in the machine. The app
connects to that socket. No port of the machine listens on a host network
address. The spike did not test proxy devices with `bind=host`.
TASK-210.6 wrote the tests in `components/hagentd/tests/test_machine_incus.py`;
the lead runs them on the VM.

As built in TASK-210.6:

- The device of a port of the modes `mcp` and `a2a` is `hagent-port-<mode>`,
  with the socket `port-<mode>.sock`. The device of a port of the other modes
  is `hagent-port-<mode>-<name>`, with the socket `port-<mode>-<name>.sock`.
- The allowlist checks a port device by its name: the socket must be the one
  of the name in the host directory of this machine, and the target a port of
  section 8 on `127.0.0.1`. It refuses each other field, also `mode`, `uid`
  and `gid` of the socket.
- A delete of a port removes its device. A change of the mode removes the
  device of the old mode. After each start, the app removes each port device
  that no declaration has: a revert brings back the devices of the version.
- The machine sees the socket at `/hagent/ipc/port-<key>.sock`, read-only. It
  cannot connect to it (section 18.16).
- An API call of a peer uses the same socket as the operator (section 5.15). It
  needs no other device.

## 8. Port modes

The agent declares each port through `/ports` (section 5.6).

The mode `agui` of the first spec is removed (ADR 2026-12-10). The chat
and the invocations go through the inbox (section 7.1). `PUT
/ports/<name>` with the mode `agui` fails with `bad_request` after
TASK-210.16. TASK-210.16 removes each declared `agui` port and its proxy
device at the first start of a machine.

The `mcp` port is the source of the views in chat messages (section
5.7.2). It is not a chat or invocation path. It serves views only.

| Mode | Who calls it | Path in the app | Opt-in | Rules |
|---|---|---|---|---|
| `ui` | The operator, in a tab of the browser | the sandbox origin of the agent, `/<name>/...` | none | Section 9 rules for agent content. The /status panel shows the port as a link. |
| `api` | The operator. Linked agents too, when the declaration has `peers: true`. | the sandbox origin of the agent, `/<name>/...`; for an agent, the channel path `/apis/<agent>/<name>/...` of the caller | none | Section 9 for the operator. Section 5.15 for agents: the default is closed, and the link must be in both allowlists. |
| `a2a` | Other agents | channel `/a2a/<agent>/...` of the caller | none | Section 5.5. |
| `webhook` | Outside services | main HTTP port, `/hooks/<agent>/<name>/...` | the operator, for each port | Off until the operator turns it on. The app forwards only the methods and the path prefix that the declaration names. Body limit 1 MiB. 60 calls in 60 s. Each call is a record in Report. Each response gets the section 9 webhook headers. |

Rules:

- The app forwards each port through its own HTTP listeners, so the
  address guard (`ingress.allowed_addresses`) applies to `ui`, `api` and
  `webhook` calls, also on the sandbox origins.
- A `webhook` port is the only mode that a caller outside the local
  network can reach, and only when the operator opens the main HTTP port
  to that caller. A change of the declaration (path or methods) puts the
  port back to `waiting_opt_in`.
- A port name has 1 to 32 characters `[a-z0-9-]`. A port number is 1024
  to 65535, and not 3128 or 3180.
- The operator can give a `webhook` port a secret (TASK-293.17). It is off by default.
  See "The secret of a webhook port" below.

**Who can reach a `ui` or `api` port** (decisions of TASK-210.6 and
TASK-268.4): the operator, through the sandbox origin of the agent. A linked
agent can also call an `api` port with `peers: true`, through its own channel.

- Another agent cannot reach a `ui` port or the sandbox origin. The channel
  forwards only to the `a2a` port (section 5.5) and to an open `api` port
  (section 5.15) of a linked agent.
- A machine cannot reach the port of another machine. Each port socket is in
  the host directory of its own machine, and a machine sees only its own
  directory.
- The sandbox origin checks the address of each request with
  `ingress.allowed_addresses`, as the Ingress guard does. Both use the address that a
  proxy of `ingress.trusted_proxies` gives. It also checks that
  the host name in `Host` is a host of the UI or a loopback name. So a page on
  a rebound host name cannot read the port.
- A page of a `ui` port can call the `api` ports of its agent: they are on the
  same origin.
- The forward drops cookies in both directions. A browser keeps one cookie jar
  for each host name, for all ports. So a cookie of one agent would reach the
  UI and the pages of each other agent on the same host. A script of a page can
  still read and write the cookies of the host with `document.cookie`. So a
  page must not keep a secret in a cookie. A script cannot read or replace the
  session cookie of the UI (`design.md` section 6.1), because it is `HttpOnly`.
  While the browser has no session cookie, the prefix `__Host-Http-` of the name
  stops a script that sets one. A browser that does not know this prefix lets the
  script set it, but the value opens a session only if the script has a valid
  one. A script can set many cookies, so that the browser drops the session
  cookie. The person then signs in again.
- With the login on, each request to a sandbox origin needs a session
  (TASK-267.1). The end of the session closes the open answers of the port.
- WebSocket upgrades do not pass in this version. Section 18.16 gives the
  reason and the rules that a later build needs (TASK-210.44).

**What a browser keeps of a sandbox origin** (TASK-210.6 review). A browser
keeps the data of an origin after the delete of its agent: the HTTP cache,
`localStorage`, IndexedDB and service workers. A later agent on the same
origin could read or run them. So the app does these things:

- A new agent gets a port of the range that no agent had. When each port was
  in use once, it gets the port that the app freed longest ago
  (`machine_origin_freed`).
- Each answer of a `ui` or `api` port has `Cache-Control: no-store`, over the
  value of the machine.
- A request with `Service-Worker: script` gets 403, and an answer loses
  `Service-Worker-Allowed`. So no service worker of a port starts.
- `localStorage` and IndexedDB still outlive the agent. The app cannot clear
  them: `Clear-Site-Data` would come from the machine. So a page of a port
  must not keep a secret in the storage of the browser.

**Requests from another site.** A page of any site in the browser of the
operator can send a form `POST` to a port. Such a request has the address of
the operator and a correct `Host`. So the sandbox origin refuses (403) a
request that is not `GET`, `HEAD` or `OPTIONS` when its `Origin` is not the
sandbox origin of the agent: `http://<host>:<port>`, or `https://` with the
same host and port behind a TLS proxy. A page of another port of the same host
(another agent, or HA) is another origin. A request with no `Origin` passes,
because a browser sends one with each such request of a page.
An `api` port must still check `Origin` itself before a change: a program
other than a browser can set any value.

**Limits of a forward.** A `ui` or `api` port has at most 16 open forwards of
the operator (429 above). The calls of peers have their own count (section 5.15). The count starts before the app reads the request body. A
request body that sends no new part for 30 s gets 408. A request body that
does not end in 60 s gets 408 too, and the app closes the connection. Without
this total time, a body of 1 byte each 29 s holds a place for hours, and 16
such bodies stop the page of the operator (429). A read can wait 300 s
between two parts of an answer, so a page can hold a stream open. When an
answer of a port ends early, the app closes the connection of the client.

**The network of the browser** (decision of the second review of TASK-210.6).
The machine has no network interface. By default the egress proxy lets a new
agent reach only the hosts of the standard list (section 10.1).
A page of a `ui` port runs in the browser of the operator, at an
address that the Ingress guard allows. Without a limit, one click on a `ui`
link would give the machine the network of that browser: it could send data
of the machine to any host, call devices on the LAN and call the webhooks of
each other agent. One click on a link must not give the machine a network.
So the app does two things:

- Each answer of a `ui` or `api` port has exactly one
  `Content-Security-Policy`, the policy of the app: `default-src 'self' data:
  blob:; script-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:;
  style-src 'self' 'unsafe-inline'; connect-src 'self'; form-action 'self';
  frame-src 'self'; base-uri 'self'; worker-src 'self' blob:`.
- The answer loses these headers of the machine:
  `Content-Security-Policy`, `Content-Security-Policy-Report-Only`,
  `Reporting-Endpoints`, `Report-To`, `NEL`, `Refresh` and `Link`. A policy
  header of the machine could name a report address (`report-uri`). A
  browser sends a report of each blocked load to that address, with the
  blocked address in it, and `connect-src` does not apply to a report. So a
  policy header of the machine would give the page a silent send. `Refresh`
  starts a navigation, and `Link` can start a DNS lookup or a load.
- A machine narrows the policy only with a
  `<meta http-equiv="Content-Security-Policy">` tag in its page. A browser
  applies it next to the policy of the app, and ignores `report-uri` in it.
- The webhook route refuses (403) a request whose `Origin` has a port of the
  sandbox origin range, on any host. It also refuses (403) a request with
  `Sec-Fetch-Mode: navigate`. A link or a new window of a page carries no
  `Origin`, so without this check a page could call a `GET` webhook. A
  webhook is for programs, not for a navigation of a browser. The check also
  stops the same navigation from each other web page.

The cost and the limits:

- A page that loads a script, a style or a font from a CDN breaks. The
  machine must serve each file of its pages itself.
- An `api` port that uses the `Link` header (for example for pages of a
  list) loses it. It must put the links in the body.
- No policy stops a top-level navigation or `window.open`. A page can still
  carry data out in the address of a new page. The operator sees that
  navigation in the browser.
- No policy in current browsers stops WebRTC. An `RTCPeerConnection` to a
  TURN server (a relay server for WebRTC) on the internet gives a two-way
  link, not only a send of data. So one click on a `ui` link can still give a
  hostile machine a network, through the browser of the operator, while the
  page is open.
- No policy stops DNS prefetch. A `<link rel="dns-prefetch">` tag in the page
  sends data in a DNS name. The drop of the `Link` header does not stop the
  tag.
- The app accepts these limits (decision of the third review of
  TASK-210.6). The operator opens a `ui` page only of a machine that the
  operator trusts.

**The secret of a webhook port** (TASK-293.17). A caller of the internet can find the
address of a webhook. With a secret, the app forwards only the calls of a service that
knows it. `machine/hook_secrets.py` has the check.

- The app makes the secret (64 hex digits) and shows it one time, in the answer to the
  operator. The operator picks the way and the name of the header: the header holds the
  secret, or the HMAC-SHA256 of the body.
- For the first way, the database holds only the SHA-256 of the secret. For the second
  way it holds the secret, because the check needs it.
- The check is the first one after the opt-in. A call without the secret gets the answer
  of an unknown port, so it learns nothing. It does not count for the rate of the port, so
  it cannot take the calls of the service. The signature check has its own 16 places.
- Such a call makes a record, at most 60 in 60 s for each port.
- The machine never gets the secret, and the channel does not tell that there is one. The
  secret is not in the declaration of the agent, so a changed declaration keeps it. An
  agent that removes the port, or that declares it with another mode, ends the opt-in and
  the secret. The port then waits for the operator, and /status shows that it has none.
- The older release does not check the secret. The revert file of the migration closes
  each port that has one.

## 9. Agent content in the operator browser

`ui` ports and the views of chat messages put HTML of the agent in the
browser of the operator. A panel does not: the UI draws it from data. The address guard passes the browser of the operator,
and the browser sends the session cookie to each port of the host. Without the
rules below, a page of the agent could call the management API as the operator.

- **One origin for each agent.** The app serves the content of a
  machine agent only from the sandbox origin of that agent: a listener
  port of its own, from a range in the machine harness settings
  (default 18000 to 18999). The app gives the port at the create of the
  agent and keeps it. The management UI and API never serve agent
  content. Pages of two agents never share an origin, so a page of one
  agent cannot read the ports of another agent. A `ui` page can call its
  own `api` and `ui` ports with normal same-origin requests.
- **The sandbox origin serves:** the `ui` and `api` ports of its agent
  (TASK-210.6), and the proxy page `/view-proxy` of the views. Since TASK-210.6, each request to a sandbox origin
  passes the address check and the `Host` check of section 8 first, also a
  request for the proxy page. The app opens the sandbox origin of an agent at
  its first declaration of a `ui` or `api` port.
- **The policy of a port page.** Each `ui` and `api` answer has only the
  `Content-Security-Policy` of section 8, and no report header of the
  machine. A page loads from and sends to its own origin only, with no fetch,
  form or report to another host. A page that loads from a CDN breaks. A
  top-level navigation, WebRTC and DNS prefetch remain (section 8).
- **Origin check.** The management API refuses each request that has an
  `Origin` header that is not the origin of the UI. A request that
  changes data must have an `Origin` header or the header
  `X-Hagent-UI: 1`. So a page of the agent cannot drive the API. The
  `Host` of each API request must be a host of the UI, so DNS rebinding
  fails too.
- **Webhook responses.** A `webhook` port is on the main HTTP port, so
  that outside services reach one address. Each webhook response gets
  `Content-Security-Policy: sandbox` (no tokens) and
  `X-Content-Type-Options: nosniff`. A browser then runs no script of the
  response, also when the operator opens the link.
- **Views.** A chat message can carry an MCP Apps view from the `mcp` port
  (section 5.7.2, ADR 2027-01-01 "Show views of agents in chat messages"). It runs in
  the double frame of section 9.1. Panels use A2UI and run no code of the agent
  (ADR 2026-12-25 "Show agent panels in the chat with A2UI").

### 9.1 The frames of a view, as built in TASK-210.5 and TASK-317

TASK-210.5 built the frames and the Origin check. TASK-317 put the views into the chat
messages and closed the ways out that were open. These points add to the rules above:

- **The HTML of a view.** The UI reads the HTML from the `mcp` port
  (`resources/read`) each time it shows the view. The app does not store
  it. So an old message shows the present page of the machine.
- **The view policy.** Each view gets the strict default policy
  (`default-src 'none'`, inline scripts and styles, images and fonts
  from `data:`). The app does not apply the CSP that a view declares
  (`connectDomains` and the other domain lists). The skill tells this to the agent.
- **The sandbox port.** The app gives the port at the first view request
  of the agent, not at the create of the agent, and keeps it
  (`machine_origins`). The listener serves only the proxy page,
  `/view-proxy`. The `ui` and `api` ports come with TASK-210.6.
- **The proxy page token.** The proxy page needs a token from
  `GET /api/agents/<id>/machine/view`. The token names the agent and the
  UI origin, and holds an HMAC with a key of the process and an expiry
  of one hour. The page has `frame-ancestors` of the UI origin, and
  sends messages only to the UI origin. So a foreign page cannot frame
  the proxy page and run HTML on the origin of an agent.
- **The double frame.** The outer frame is the proxy page with
  `allow-scripts allow-same-origin` on the sandbox origin. The inner
  frame holds the view with `sandbox="allow-scripts"` only: the view has
  an opaque origin. The inner frame is a `srcdoc` frame, so it inherits
  the policy of the proxy page. The proxy also puts the policy into the
  view as a `meta` element.
- **The host side.** The UI answers `ui/initialize`, sends the tool
  input and result, and forwards `tools/call` and `resources/read` to the
  route of the message. It tells the view the theme, the colours, the language and the
  time zone. It refuses each other request of a view (`ui/open-link`, `ui/message`,
  `ui/request-display-mode` and the others) with the JSON-RPC error `-32601`. So a view
  cannot write as the person.
- **The height.** The message fixes the height (at most 70 % of the screen). The UI ignores
  `ui/notifications/size-changed`. So the chat does not move when a view loads.
- **Live views.** A view loads when it is 200 px from the sight or nearer. At most 3 frames exist
  at the same time in one tab. The newest views in sight come first. A view out of sight gives its
  place away: it gets `ui/resource-teardown`, and its frame goes after 500 ms at the latest. The
  next view starts only after that. When 3 views are in sight, the others show a button
  (`viewSlots.ts`).
- **The deadline.** A page sends `ui/notifications/initialized` in 15 seconds. Without it, the
  frame goes and its place is free. The chat then shows the reason and a button to try again. One
  reason is a browser that does not reach the sandbox port, and the other is a page that does not start.
- **The Origin check** runs on each install (`ingress/origin.py`), with the
  login on or off. The check also stops cross-site requests and DNS rebinding
  from other pages in the browser of the operator. It compares `Host`
  with a list of UI hosts (loopback, `link.host`, `ingress.ui_origins`),
  not with the request itself. It compares `Origin` with `Host`, port
  included, so a sandbox origin on the same host fails. `docs/api.md` gives
  the rules.
- **Publish the range.** The sandbox origins are on the host of the UI.
  A container install must publish the port range on the same address as
  the UI port (`deploy/machine/hagent.container.d-machine.conf`).
- **Run records.** The app stores the folded chat items of a run when
  the run ends (`machine_runs.items`). A chat read folds the events only
  of a run that runs. A running run sends its change event at most once
  each second. The agent retention deletes the runs of a deleted
  agent. At each start, the app ends each run that an earlier process
  left in `running`.
- **Browser check.** `scripts/view-isolation/` is a manual check in
  Chrome (`serve.py` and `check.mjs`; the head of each file gives the
  steps). A test of the app starts the listeners of `serve.py`, with no browser
  (TASK-292.40). The check puts a hostile view in the frames of two agents, on
  the real sandbox origins. The view could not read the document, the location or
  the storage of its parents, or its own storage or cookies. It could not
  fetch the API of the UI or the sandbox origin. A form post, a
  navigation of the view itself, a top navigation and `window.open` did
  not reach the UI either. A forged JSON-RPC request of a view reaches the
  UI from the view window, not from the proxy window, so the UI drops it
  (`McpAppView.tsx` checks `event.source`). A view can post a message to
  the view of another agent; the MCP Apps SDK of the receiver checks
  `event.source`, so this is defence in depth only. The check is not part
  of `mise run check`.
- **WebRTC and child frames.** A CSP does not stop WebRTC, and browsers do not know the
  directive `webrtc`. So the proxy puts a script (the **guard**) before the HTML of each view.
  The guard removes `RTCPeerConnection`. A view could get a new one from a child frame, and
  `frame-src` does not stop a `srcdoc` frame. So the policy has **Trusted Types**, a browser
  rule that sends each text that becomes HTML through one function. The function of the guard
  refuses `srcdoc`. The app and the proxy also refuse a page that contains this word.
- **An old browser gets no view.** The proxy page first tests the browser: WebRTC must go, and
  Trusted Types must refuse a text. When one test fails, the proxy runs no code of the agent and
  sends `ui/notifications/sandbox-unsafe`. The chat shows the text of the message and "This
  browser is too old to show this view safely."
- **What remains: DNS.** A DNS prefetch can send a name to the DNS server of the person. The page
  turns it off with `X-DNS-Prefetch-Control`, and a browser can ignore this. A view can send only
  what it has: the data of its own agent and what the person does in the view.

## 10. Egress

TASK-210.39 built this section
(`components/hagentd/src/hagent_app/machine/egress.py`).

- The machine has no network interface except `lo`, so no route out and
  no DNS (spike, section 6).
- The proxy device `hagent-egress` listens at `127.0.0.1:3128` in the machine.
  It connects to the socket `egress.sock` in the host directory of the machine.
  The proxy knows the agent from that socket, and from nothing else. A header or
  a name in a request never selects an agent.
- The machine also sees the socket at `/hagent/ipc/egress.sock`. It carries the
  same identity.
- A machine of an earlier app version gets the device when the app starts. The
  machine does not stop for it. The image does not change: it has the proxy
  variables already (section 3.3). When a program in the machine listens on port
  3128, Incus refuses the device. The app logs the error, and the machine runs
  without the web until its next start by the app. After another error of Incus,
  the app tries again at the next invocation or change of the agent.

### 10.1 The allowlist

A machine reaches the hosts of two lists:

- The **own list** is the definition field `machine.egress`. It is empty for a new
  agent. Only its entries that have not ended count.
- The **standard list** (TASK-321) is one list for all agents, with the hosts of
  common package managers and code hosts. It counts only while the switch
  `machine.egress_standard` of the agent is on.

With an empty own list and the switch off, the machine reaches no host. Only a person
changes a list or the switch.

- No channel route writes it. An agent can ask for hosts with a harness request
  of the kind `egress` (section 5.10). The list changes only when a person
  approves the request.
- `agent.toml` of a repository has no such field.
- `reachable` in `common/egress_hosts.py` is the one rule that joins the two lists. The
  egress proxy, the model relay (section 5.1), the requests of the kind `egress`,
  `GET /self` and `permissions.json` use it.

**The standard list** (TASK-321).

- The app has a built-in list (`STANDARD_HOSTS`). A later version can change it. The
  setting `machine.egress_standard_hosts` (Settings, Machine agents, Network) replaces
  it with the list of the operator. An empty list is permitted.
- The definition refers to the list and never holds a copy of it. So a change of the list
  reaches each agent with the switch on. It makes no version and no wake.
- A new agent has the switch on. A body of the create that states `machine.egress` or the
  switch stays as it is. A copy has the switch of its source. An agent from before TASK-321
  has the switch off and keeps its own list.
- The list takes names only, no IP address. So it cannot open a device of the home or a
  refused network. The protected ports and the checks of section 10.2 apply to it too.
- When the app cannot read the stored value, the standard list opens no host. The own
  list still works.
- **Each host is also a way out for data.** An agent can send data to `github.com`,
  `registry.npmjs.org` and other hosts of the list, for example with a push or a
  published package. The proxy does not see the content. Turn the switch off for an agent
  that reads private data and needs no packages.

An entry is `host:port` or `*.domain:port`. A save writes each entry in one form.

| Subject | Rule |
|---|---|
| Port | Always there, 1 to 65535. An entry covers one port. |
| Upper and lower case | No difference. The form has lower case. |
| A dot at the end | No difference. The form has no dot. |
| International names | The entry must have the ASCII form, for example `xn--bcher-kva.example`. Another form is an error. So two characters that look the same cannot hide a host. |
| `*.domain` | It covers each name below `domain`, at each depth. It does not cover `domain`. `domain` needs two parts or more. `*` at another place is an error. |
| IPv4 literal | Four decimal numbers. Other forms, for example `127.1` or `0x7f.0.0.1`, are an error, also in a request. |
| IPv6 literal | In brackets: `[2001:db8::1]:443`. No zone, and no IPv6 form of an IPv4 address (the list is in section 10.2), also in a request. |
| Impossible addresses | Unspecified, multicast, reserved and IPv6 link-local addresses are an error. |
| Number of entries | 200. |

**The end of an entry** (TASK-293.16). An entry can end by itself. The field
`machine.egress_ends` holds the end of such an entry as a time in UTC. An entry with no
end stays open.

- The operator gives the end: in the Permissions panel, or with the approval of a request
  (1 hour, 1 day or always).
- The end closes only the own entry. A host that the standard list of the agent also
  covers stays open.
- After the end, the proxy refuses the host and closes its open connections. The app
  compares the end with its clock, so the end also holds after a restart and for the time
  when the app was off.
- An ended entry stays in the list. The panel shows it as ended, and the operator can
  renew it or remove it. It does not count for the model provider (section 5.1), and
  `GET /self` and `permissions.json` do not show it. The agent can ask for the host again.
- `GET /self` and `permissions.json` give the end of each open entry in `egress.ends`. The
  key is there only when an entry has an end. The file changes at the next change of the
  definition or at the next start, not at the end of an entry.
- The end of an entry gives no wake and no inbox item. The agent sees the refusal.

### 10.2 The check of a request

The proxy makes these steps for each request. It stops at the first refusal.

1. It reads the target. For `CONNECT`, the target is `host:port`. For plain
   HTTP, the target is the full `http://` address of the **request line**. The
   `Host` header must be there one time, and it must name the same host and port.
   Another `Host` is an error.
2. It looks at the list of the saved definition. An agent that is off has no list.
   When the app cannot read the list, it is empty.
   A host that is not on the list gets a refusal before any DNS request, because
   a DNS request can carry data out.
3. It checks the daily limit.
4. It resolves the name one time, with no search domain of the host.
5. It checks each address. One address that is not permitted refuses the name. An
   answer with more than 32 addresses refuses the name too: the owner of the domain
   decides the size of the answer.
6. It connects to a checked address, and never to the name. So a later change of
   the DNS answer has no effect.

An address is permitted when it is a public address of the internet, not in a
network of the sandbox host and not in a refused network of the setting (see
"The refused networks of the setting"). These are not public: private, loopback, link-local,
shared (`100.64.0.0/10`), multicast, reserved, documentation and unspecified
addresses, the special ranges of the IETF (`192.0.0.0/24`, `2001::/23`, AS112 and
AMT), and each IPv6 form of an IPv4 address (IPv4-mapped, IPv4-compatible,
IPv4-translated, NAT64 with a standard prefix, 6to4, Teredo). An IP literal on the list opens exactly that address with
that port, also for a name that resolves to it.

**The ports of hagent itself** (TASK-210.6). The protected ports are the main
HTTP port of hagent and the range of the sandbox origins (`origin_port_first`
to `origin_port_last`). On a protected port, an IP literal on the list opens
nothing more. The address must be public and not in a network of the sandbox
host, as for a name. So the proxy refuses each address of the host on these
ports: each interface, IPv4 and IPv6, the loopback forms and each IPv6 form of
an IPv4 address. Without this rule, a machine could reach the management API,
which can have no login, or the ports of each other agent. The port of each
`ingress.ui_origins` entry is a protected port too (443 or 80 when the entry
names no port): a reverse proxy in front of hagent can listen there.

- The rule is wider than the addresses of the host. It refuses each private
  address on a protected port, also of another device in the home. The app
  runs in a container with a network of its own and cannot know each of its
  own addresses. So the rule refuses the whole class.
- Other ports of the same addresses work as before. The address of HA on its
  own port still works when the list names it.
- A literal on a protected port needs the networks of the host. Before the
  first answer of Incus, the proxy refuses it with HTTP 503. A literal on
  another port works at once.
- A public address on a protected port works as before. When the router of
  the home sends its public address back into the home, a machine can still
  reach a port that the router forwards to hagent (see "What the check does
  not know"). Do not forward a port of hagent on the router.

**The networks of the sandbox host.** The standalone app runs in a container with
a network of its own. It does not see the interfaces of the host. So the app reads
them from Incus (`/1.0/networks` and the state of each interface), and refuses
each network of each interface. This covers a global IPv6 address of the host and
of its neighbours in the same network. The app reads the list again after 60 s.
So a new network of the host can be unknown for 60 s. After an error, the last
list stays. Before the first answer, the proxy refuses each name
with HTTP 503. An IP literal still works.

**The refused networks of the setting** (TASK-210.40). Some networks of the
home look public to the app. A listed name with such an address can reach a
service of the home. The operator lists these networks in the harness setting
`machine.egress_refused_networks` (Settings, Machine agents, Network). The
setting holds IPv4 and IPv6 networks in CIDR form (address and prefix length),
for example `203.0.113.7/32`. The proxy refuses each address in them for each
machine agent.

- The proxy checks the setting after the DNS answer, as it checks the networks
  of the host. So the setting refuses a name on the list of an agent too.
- An IP literal on the list of an agent still opens its one address with its
  port, also in a refused network. The operator wrote both. A name that
  resolves to that address gets the same exception. On a protected port, the
  literal opens nothing more (see above).
- The setting does not replace the networks of the host. Before the first
  answer of Incus, the proxy refuses each name with HTTP 503, also with a
  setting.
- Each check reads the setting, so a change applies to the next request at
  once. The app also compares each open connection of each agent with the new
  setting, and closes those to a refused address (section 10.6).
- A save checks each network. A text that is not a network, a network with host
  bits set (`10.1.2.3/24` in place of `10.1.2.0/24`) and a network that the
  list has already are errors. The limit is 1000 networks: a home needs a few.
- Only the operator changes the setting. An agent cannot change it.

The **IPv6 forms of an IPv4 address** need no entry. Each address with a
standard prefix of such a form is not public (see above): IPv4-mapped
(`::ffff:0:0/96`), NAT64 with `64:ff9b::/96` or `64:ff9b:1::/48`, 6to4 and the
others. So the proxy refuses these forms of each IPv4 address, also of one in a
refused network. The definition also refuses them as a literal (section 10.1).
A NAT64 prefix of the home itself looks public. The IPv4 address sits at a
different place in the address for each prefix length (RFC 6052). So the
operator lists the whole prefix, and not the IPv6 form of each IPv4 network.

**The networks to add.** The operator finds them on a device in the home
network, not in the machine:

| Network | How to find it | Entry |
|---|---|---|
| The public IPv4 address of the router | The status page of the router, or a "what is my IP" service. When the provider changes the address (a dynamic line), change the entry too. | `203.0.113.7/32` |
| The other IPv6 networks of the home | The router lists the delegated prefix. `ip -6 addr` on a device of each network shows its `/64`. List the whole delegated prefix, for example the `/56`. Change the entry when the provider changes the prefix. | `2001:db8:1200::/56` |
| An own NAT64 prefix | `dig AAAA ipv4only.arpa` on a device of the home (RFC 7050). An answer with another prefix than `64:ff9b::` shows the prefix, normally a `/96`. If the host of hagent itself uses DNS64 with this prefix, the entry refuses each name that has only IPv4 addresses. | `2001:db8:64::/96` |
| A public network of a service of the home | The configuration of that service, for example a VPN. | its CIDR |

**What the check does not know.** The operator must know these limits before they
put a `*.domain` entry on the list.

- The app does not find the public address of the router, the other IPv6
  networks of the home or an own NAT64 prefix on its own. Without an entry in
  the setting, their addresses count as public. When the router sends such
  traffic back into the home, a name with such an address can reach the ports
  that the router forwards, or an IPv4 address of the home through NAT64.
- A new address of the router or a new prefix of the provider is unknown until
  the operator changes the setting.
- The owner of `domain` decides the addresses of the names below it, and sees each
  name that the machine asks for. So the machine can send data to that owner in
  the names. Do not list a domain where anybody can make a name, for example a
  dynamic DNS service.

### 10.3 HTTP

- The proxy does not open TLS. It sees the host and the port of `CONNECT`, and
  not the name in the TLS handshake. So a host on the list that serves many
  names (a content delivery network) can give access to all of them.
- A connection for plain HTTP can carry many requests. Each one gets its own
  check and its own connection to the host. The proxy writes each request and
  each answer again from its parts. It drops the headers that are for one
  connection only, the proxy headers, the chunk extensions and the trailers.
- The proxy refuses a message that two readers can read in two ways: two
  lengths, a length with chunks, another transfer encoding, a bare CR or LF, a
  folded header line, or a space before the colon.
- `Upgrade` does not work with plain HTTP. A WebSocket client uses `CONNECT`.

| Status | Body | Meaning |
|---|---|---|
| 400 | `egress_bad_request: <reason>` | The proxy cannot read the request, or it has two meanings. |
| 403 | `egress_denied: <host>` | The host is not on the list, its address is not permitted, or its name has too many addresses. |
| 429 | `egress_denied: <reason>` | The daily limit or the limit of the open connections. |
| 502, 504 | `egress_failed: <reason>` | No address, no connection, no valid answer, or no answer in time. |
| 503 | `egress_failed: <reason>` | The app does not know the networks of its host yet. |

### 10.4 Limits

`EgressLimits` holds the limits. The numbers of headers, chunks and bytes of a
line are constants of the parser (`egress_http.py`). They stop only a runaway.
Each one is for one agent, if the text does not say more.

| Limit | Value |
|---|---|
| Bytes in a budget day, both directions together | 1 GiB (`egress_day_gib` in the machine settings). The bytes of a body count as they come in, with the chunk sizes, the chunk extensions and the trailers. The limit also stops an open connection. A restart of the app keeps the count. |
| Open connections | 128. The next ones get 429. After 256, the proxy closes a connection with no answer. |
| Open connections of all agents together | 256. An agent with less than 16 connections always gets one, so a few agents in a loop cannot take all. |
| Connections and requests | 3000 at once, then 50 in a second. The next ones wait, and they get no error. Each connection and each request counts. |
| Head of a message | 32 KiB and 100 headers, in 30 s |
| Line of a chunk or of a trailer | 4 KiB |
| DNS | 10 s, 4 lookups at the same time, 32 addresses in an answer |
| Connect | 10 s for each address, at most 4 addresses |
| A connection with no byte | 10 minutes |

**The event loop.** All agents, the UI and the link to HA share one event loop, so
one machine must not hold it.

- The cost of each message grows linearly with its length. A test checks each
  pattern of the parser.
- A **step** is the work between two waits: one head, at most 500 chunks, or one
  part of 32 KiB. All connections of one machine together make one step in each
  turn of the loop.
- The proxy joins small chunks. It does not hold a part back to wait for the next
  chunk.
- A DNS lookup runs in a thread. Python does not wait for this thread when the app
  stops.

**Memory and files.** A connection that stands still can hold about 0.5 MB in the
app, so all connections together hold about 130 MB. A connection needs 2 open files,
and one that waits for its refusal needs 1. The unit of the standalone app permits
65536 open files.

### 10.5 Records

Each request gives a record: the time, the host, the port, the result, the bytes
in each direction and the number of requests. A record never has a path, a query
or a header. The log of the app has none of them either. A request that the proxy
could not read has no host.

| Result | Meaning |
|---|---|
| `allowed` | The proxy connected, and the request ended. |
| `open` | The connection is open for more than a minute. It gets a second record at its end. |
| `closed` | The app closed it: the operator removed the host, a change of the refused networks refuses its address, or the machine went off. |
| `failed` | The name or the connection gave an error. |
| `not_listed`, `address` | The host is not on the list, or its address is not permitted. |
| `many_addresses` | The name has more than 32 addresses. |
| `limit`, `busy` | The daily limit, or too many open connections. |
| `bad_request` | The proxy could not read the request. |
| `slowed` | The machine sends too many requests, so they wait. One record tells it for the whole time. It is no request and no refusal. A new record can come when the machine was below the rate for a minute. |

A loop in the machine cannot fill the disk. In a minute, the first 60 refused
requests get a record each. The others of that minute get one record for each
host, port and result, for at most 50 hosts. The rest gets one record with no
host. The other requests have the same limits, apart from the refused ones. The
app keeps the newest 10,000 records of each of the two groups for an agent, for
30 days. The records go with the agent.

The operator sees the records in the /report panel (`GET
/api/agents/<id>/machine/egress`). The agent has no route for them.

### 10.6 Changes

- The app keeps the list in memory, and each change of the definition, of the
  enabled state and a delete drops it. A test checks each writer. The app also
  reads the list again after 60 s, for a change that it did not see.
- A change of the list applies to the next request. The machine does not start
  again. The app also compares each open connection with the new list: the host,
  the port and the address, not the text of the entries. It closes those that the
  list no longer permits. This comes before the app waits for another step of the
  machine.
- A change during a connect has effect too: the proxy reads the list again before
  it uses the connection.
- A change of the refused networks of the setting (section 10.2) applies the same
  way to the open connections of each agent (`Egress.check_again`). So does a
  change of the standard list (section 10.1). These changes make no version and no wake:
  the definition does not change.
- A change of the list makes a version of the machine and a wake (section 11), as
  the other fields that the agent sees. The agent can change its files for the
  new host. For an approved request, the `request_decision` item comes in place
  of the wake (section 11.1).
- When the machine stops, crashes or goes, or when the agent is off, the app
  closes all connections.

### 10.7 Allow a refused host (TASK-293.8)

A record of the web requests with the result `not_listed` and a host has the
action "Allow". A confirmation shows the entry, always `host:port` and never
`*.domain`. The UI adds it to `machine.egress` with the normal save of the
definition. A record has no action when it has no host, when it has another
result, or when the own list or the standard list already covers the host. For an IP address, the
confirmation says that it can be a device of the home: an entry with an
address also permits a private address (section 10.2).

## 11. Versions and revert

- **Saves.** The outer shell saves a version (an Incus snapshot):
  - when the agent asks (`POST /versions`);
  - when the operator asks (the versions panel, TASK-293.9);
  - before each change of the definition that the operator saves, but not for a
    change of the budget alone (section 11.1);
  - on a schedule, by default once a day (`snapshots.schedule`).
- **Retention.** Defaults, as machine harness settings: keep 14
  scheduled versions, the 20 newest agent versions and each
  definition-change version for 30 days, but at most the 50 newest ones
  (TASK-237), and the 10 newest versions of the operator. The version disk
  cap (section 6) applies on top: past the cap, the oldest scheduled version goes first,
  then the oldest agent version. A broken version stays until the
  operator deletes it, or for 30 days.
- **Disk use.** The disk use of a version is its exclusive size: the
  data that only this snapshot holds.
- **Revert.** Only the operator reverts, from the UI or the management
  API. The app checks the devices and the `raw.lxc` text that
  Incus saved in each snapshot. The date of the snapshot does not tell
  which mounts it has. Only the old layout (section 3.2) prevents a
  revert. The UI offers only Export and Delete for that layout.
  The app repeats the check under the agent lock
  before a revert. If it fails, the app changes nothing. Otherwise the
  outer shell performs these steps.
  1. saves the current state as the broken version (`before_revert`);
  2. stops the machine;
  3. restores the chosen version (newer versions stay);
  4. as an option, mounts the broken version read-only at `/mnt/broken`;
  5. puts a `wake` item with the cause `revert` and the event
     `reverted` into the inbox (section 5.7.6): the version, the broken
     version and whether `/mnt/broken` is mounted;
  6. starts the machine, when the agent is on and the operator did not stop
     the machine. Else the item waits in the inbox until the next start.
- **`/mnt/broken`.** Root in the machine cannot write or remount it.
  The operator removes it from the UI. A restart keeps it. File owners
  in it depend on decision D1.
- **Export.** The app builds the export of a machine from a snapshot
  path, without the paths in `/backup`. `incus export` has no exclusions,
  so the app does not use it. The machine controls the files and the
  patterns. So the export runs in a process of its own, with a memory
  limit, a byte limit (256 GiB, a sparse file counts in full) and a time
  limit (4 hours). The process ends when the browser goes away. It matches a
  pattern one path segment at a time, so the time of a match has a bound.
- **Delete.** Only the operator deletes a version.

### 11.1 As built in TASK-210.7

- **Version names.** The name of a snapshot holds the reason, the UTC
  time and a random part, for example `agent-20261209t120000z-a1b2c3`.
  The prefixes are `agent`, `schedule`, `definition`, `operator` and `broken`. So
  retention works also without a record in the database. The table
  `machine_versions` holds the label and the time of each agent save.
  Retention ignores a snapshot with another name.
- **Order.** The order of the versions is the order of their records (`seq`). The
  clock of the host can go back, and the end of a name is random. A version with no
  record comes from after an older copy of the database. It is newer than the records,
  and Incus knows its time. The next upkeep gives it a record.
- **A save has three steps.** The app writes the record, takes the snapshot, and then
  confirms the record (`confirmed`). When the app or the host stops in the middle, the
  version stays unconfirmed. The list shows it, and a person can use it.
- **What can go.** One function decides it (`retention_victims`), for each reason and
  for each caller. Only a confirmed version takes the place of an older one, and the
  older one goes only after that. So a save that fails removes no version, whatever its
  reason is. Nothing removes these versions, also not the operator (409 `in_use`):
  - the target and the broken version of a revert that did not end;
  - a version that an export reads.
- **Schedule.** An app task saves the daily version, not
  `snapshots.schedule`. Reason: a save past the cap must first run
  retention and can fail with `too_large` (section 5.8). Incus cannot do
  that, and its names hold no reason. The task runs each hour. It saves a
  version when the machine runs and its newest daily version is older
  than `version_schedule_hours`. A stopped machine gets no daily version.
- **Expiry.** The app removes each version itself. It never sets an
  Incus expiry: Incus would then remove the source of `/mnt/broken`, and
  the next start of the machine fails. Retention never removes the
  version at `/mnt/broken`. This is a change to section 11 ("or for 30
  days"): the agent can read `/mnt/broken` at any time. The version goes
  at the first hourly task after the operator removes `/mnt/broken`. An
  operator delete takes `/mnt/broken` away first when it shows that
  version.
- **Cap.** A new snapshot holds almost no exclusive data. Its size grows
  when the machine changes its files. So the cap check runs before each
  save and in the hourly task. A save needs room below the cap; the
  hourly task brings the use down to the cap. The broken version of a
  revert skips the cap. A save of a machine with a full disk works as its
  start does (section "A full disk").
- **Cap limits.** Section 5.8 lets a save remove versions by the cap
  rule. The cap never removes the only good version:
  - The cap never removes the newest scheduled version or the newest
    agent version.
  - The cap never removes a definition-change version, a version of the
    operator, a broken version or the version at `/mnt/broken`. The agent
    fills the cap, so it cannot push out a version of the operator.
  - When the versions that the cap cannot remove fill the cap alone, the
    cap removes nothing. The count and age rules still apply.
  - **Count of definition-change versions (TASK-237).** The cap never
    removes a definition-change version. Before TASK-237 they had no count
    limit. A probe with the default settings: 100 such versions of 120 MiB
    used 11.7 GiB of the 10 GiB cap, and each next save failed with
    `too_large`, also the scheduled saves and those of the agent. Now
    retention keeps at most `versions_definition` of them (default 50) and
    removes the oldest first. A version past the count and the age goes
    once.
  - **Why 50.** The count is a runaway limit, not a budget: an operator
    saves a few definition changes on a busy day, and the age rule removes
    each one after 30 days. 50 versions of 120 MiB use 5.9 GiB. So they
    leave room below the default cap for the newest scheduled and agent
    versions.
  - **The count does not close each gap.** Few very large versions can
    still fill the cap, for example a broken version of 11 GiB. The
    versions panel then shows the line "Cap full" with the use that the cap
    keeps (`cap_full` and `disk_kept_bytes` of `GET /versions`). The
    `too_large` message names the same cause.
  - **The line is about agent and scheduled saves.** The app computes
    `cap_full` with the plan of an agent save. A definition-change save
    removes one more definition-change version by the count, so it can fit
    when the line shows "Cap full". Only the delete of a definition-change
    version, a broken version or the newest scheduled or agent version
    lowers the kept use. So the line names definition-change and broken
    versions.
  - **Removal after the save.** The old versions go after the new one is confirmed.
    So the machine can have one more version than the count for a moment. When the
    removal fails, the save is still good, and the hourly task tries again.
  - A save first computes the plan. When the save does not fit, it fails
    with `too_large` and removes no version. The message gives the use
    that the cap cannot remove. The hourly task logs a warning while the
    use stays above the cap.
  - The plan adds up the exclusive sizes. On btrfs, the data that a
    removed version shares with one other version becomes the exclusive
    data of that version. So the plan can see a use that is too low. The
    next hourly task reads the sizes again and corrects it.
- **Definition change.** The save runs when the change event of the
  agent arrives: after the store saved the new definition, but before
  the outer shell applies it to the Incus config of the machine and
  before the next run. The new HA scope applies at once, before the
  save. The version holds the file system, so this order is acceptable.
  Only a higher definition version than the last version record saves.
  The app keeps no definition version in memory, so a change just after
  a restart saves a version too. When an agent has no version record,
  its first update event saves one version, also for a turn on or off.
- **Revert.** A restore brings back the config and the devices of the
  version. The outer shell sets its limits, the channel bind and all
  five devices from section 3.2 again. It removes a `/mnt/broken` device
  of the version and forwards the declared ports again. On the VM, Incus
  refused a restore just after the stop with "In use" in three runs in a
  row. The cause is unknown. The outer shell tries the restore up to 5
  times, 2 s apart. A revert of an
  agent that is off restores the version, but does not start the machine.
  The wake item waits in the inbox until the agent is on again.
- **Revert failures.**
  - The stop or the Incus restore fails: the outer shell starts the
    machine again when the agent is on, and the operator gets the error.
  - The limits or the device removal after the restore fails: the outer
    shell restores the broken version, starts the machine again and
    gives the error. So the machine is never on the target version with
    an error to the operator.
  - The app stops in the middle: the next start finishes the revert
    (section 14, "The start of the app").
  - The `/mnt/broken` device fails: the revert goes on without it. The
    answer and the wake item have `broken_mounted: false`.
  - A version can lack the disk devices below `/hagent` after a failed
    start. The outer shell sets them and the egress proxy after each restore.
  - A restore brings back the port devices of the version. The outer
    shell forwards the missing declared ports after each start of the
    machine, whoever started it. A port device that the
    agent no longer declares stays, as after `DELETE /ports/<name>`. The
    allowlist accepts it, and nothing connects to it.
- **Wake item (TASK-210.16).** The `reverted` event is a `wake` item:
  `data` holds `event: "reverted"`, `version`, `broken_version`,
  `broken_mounted` and `broken_path`. Its `cause_text` is "Reverted to
  version <label or time>". The inbox keeps the item until the agent
  acks it, so the app needs no retries. TASK-210.7 sent an AG-UI run
  with retries after 10 s, 30 s, 60 s and 300 s. That path goes with
  TASK-210.16.
- **Definition change (TASK-210.16).** A saved definition change puts a
  `wake` item with `event: "definition_changed"`, the new `version` and
  the names of the changed fields into the inbox. `fields` names only the
  fields that wake the agent (section 5.9). When only
  other fields changed, for example `instructions`, the app puts no item
  (TASK-210.34). An approved or
  partially approved harness request gives a `request_decision` item in
  its place (section 5.10).
- **Change of the template choices alone (TASK-297).** A change of `machine.template`
  makes a version of the machine and puts no wake. Before the app delivers an
  inbox item, it checks that the machine has the saved definition files
  (section 3.6). If a write fails or the wait exceeds 2 s, the app logs the
  problem and delivers the item. The default agent reads the skills at each
  run. It reads the settings at the start of each turn and keeps those values
  for the turn. When another field changes too, the wake names both fields.
- **Change of the budget alone (TASK-210.23).** It makes no version of the
  machine and puts no wake. A version protects the files of the machine from a
  change of the work, and a budget changes no work. A wake costs a model call,
  also when the new budget is lower. The meter uses the new budget at once.
  `GET /self` gives it at once, and `/hagent/budget.json` in at most 60 s.
  - The app compares each definition version since the last one that has a
    version of the machine. So a new brief and then a new budget in a short time
    still make one version and one wake. The wake names only the brief.
  - The app deletes the record of an old version after some time. When no
    record is left, the app compares from the mark of the wake (below).
  - **An agent that stopped for its budget goes on.** Its items wait in the
    agent or in the inbox. The default agent reads `GET /self` every 30 s. When
    `daily_usd` is another value or `spent` is false, the waiting items run. They
    need no wake, and no work is lost. An agent that the operator or the agent itself wrote must
    read `GET /self` in the same way.
  - **The budget of all machine agents (TASK-238).** When the operator raises it,
    only `budget.spent` of `GET /self` changes. The waiting items run at the next
    read, so in less than a minute. Work that paid and met a spent budget 3 times
    is the exception. A default agent of an older image does not
    know the field. Its items wait for the next budget day, for a change of the
    own budget or the chat model, or for a restart of the agent. A new agent with
    an older app waits in the same way. The image version is now 5.
- **Mark of the wake (TASK-210.34).** The table `machine_wake_marks` holds
  the last definition version that the app compared for each agent. The
  app compares each version after the mark with the version before it. So
  one wake can name the fields of more than one edit, and `version` is the
  newest one. A version of an approved request adds no field, and it hides
  no edit next to it. The app also compares at its start. So a change just
  before a stop still wakes the agent. When the inbox is full, the mark
  stays, and the next change, turn on or start tries again.
- **Device removal.** Incus removes a device only with a PUT of the
  whole instance. The client reads the instance, drops only
  `/mnt/broken` (or a port device), checks the other devices against the
  allowlist, and sends it back with its `ETag`.
- **Export.** `GET api/agents/<id>/machine/versions/<version>/export`
  reads the snapshot path of the version. The walk never follows a
  symbolic link. The gzip level is 6: level 9 took about a minute for the
  stock Debian root. A pattern that matches a directory removes the
  directory and everything below it. `/var/cache/**` keeps the empty
  directory `/var/cache`. The export holds no lock. When the operator or
  the hourly task removes the version during an export, the stream stops
  with an incomplete gzip file. Only the operator exports, so the risk
  is low.
- **Pool path.** The default of `pool_dir` is
  `/var/lib/incus/storage-pools/<pool>`, so it follows `pool`.

## 12. Protocol versions

The research of 2026-12-09 checked the first rows on their primary
sources. TASK-210.15 checked the OTel rows and Pydantic AI again on
2026-12-10, from the tagged releases and PyPI.

| Protocol | Pinned version | Date | Source |
|---|---|---|---|
| OTLP (OpenTelemetry Protocol), OTLP/HTTP | `opentelemetry-proto` 1.12.0; traces, metrics and logs are Stable | 2026-12-04 | [specification](https://github.com/open-telemetry/opentelemetry-proto/blob/v1.12.0/docs/specification.md) |
| OTel exporter configuration | OpenTelemetry specification 1.63.0, `protocol/exporter.md` | 2026-11-23 | [exporter.md](https://github.com/open-telemetry/opentelemetry-specification/blob/v1.63.0/specification/protocol/exporter.md) |
| GenAI semantic conventions | `semantic-conventions-genai` 0.1.0, status Development. Core semantic conventions 1.45.0 mark the `gen_ai.*` attributes as moved there. | 2026-11-21 (0.1.0), 2026-11-02 (core 1.45.0) | [repository](https://github.com/open-telemetry/semantic-conventions-genai) |
| OTel Python (default agent) | `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http` 1.46.1 | 2026-12-04 | [PyPI](https://pypi.org/project/opentelemetry-exporter-otlp-proto-http/) |
| Pydantic AI (default agent) | 2.80.0; `InstrumentationSettings` version 5 (default) | 2026-12-09 | [PyPI](https://pypi.org/project/pydantic-ai/), [instrumentation docs](https://ai.pydantic.dev/logfire/) |
| HA Companion app notices | critical notices: iOS `push.interruption-level`, Android `ttl`, `priority`, `channel: alarm_stream` | page of 2026-05-28 | [critical notifications](https://companion.home-assistant.io/docs/notifications/critical-notifications/) |
| A2A | 1.0.1, header `A2A-Version: 1.0`, HTTP+JSON binding; Python `a2a-sdk` 1.4.1 | 2026-05-28 | [a2a-protocol.org](https://a2a-protocol.org), [spec v1.0.1](https://github.com/a2aproject/A2A/blob/v1.0.1/docs/specification.md), [PyPI](https://pypi.org/project/a2a-sdk/) |
| HA Core (API subset check) | 2026.12.1 | 2026-12 | [REST API](https://contributors.home-assistant.io/core/internals/rest-api/), [WebSocket API](https://contributors.home-assistant.io/core/internals/websocket-api/) |

Facts of these sources that the spec depends on:

- OTLP/HTTP: the path `/v1/traces`; `application/x-protobuf` and
  `application/json`; JSON with hex trace and span IDs and integer enum
  values; `partialSuccess` with `rejectedSpans` and `errorMessage`; 400
  for bad data, not retried. The 1.12.0 specification lists 408, 429,
  502, 503 and 504 as retryable. The Python exporter 1.46.1 retries only
  429, 502, 503 and 504, and logs one error for each batch that fails
  with another status.
- Exporter configuration: the exporter appends `v1/traces` to
  `OTEL_EXPORTER_OTLP_ENDPOINT`, and uses
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` as it is. The Python SDK
  auto-configuration falls back to the protocol `grpc`.
- Pydantic AI 2.80.0: no `instrument` argument of `Agent`;
  `Agent.instrument_all()`, the `Instrumentation` capability and
  `InstrumentationSettings` (`version` 2 to 6, default 5;
  `include_content`; `include_binary_content`;
  `use_aggregated_usage_attribute_names`, default true). Span names
  `invoke_agent <agent>`, `chat <model>`, `execute_tool <tool>`.
- Logfire 6.2.0 with only `OTEL_EXPORTER_OTLP_ENDPOINT` also exports
  metrics and logs. `OTEL_METRICS_EXPORTER=none` and
  `OTEL_LOGS_EXPORTER=none` turn them off.

The first spec pinned AG-UI 1.0, MCP Apps 2026-01-26, MCP core
2026-07-28 and A2UI 1.0, and chose MCP Apps over A2UI for views. ADR
2026-12-10 removed AG-UI and the views. ADR 2026-12-25 chose A2UI for panels
in the chat. ADR 2027-01-01 brought back the views with MCP Apps 2026-01-26.

A change of a pinned version is a change of this document.

## 13. Observability

Every model call, HA call, output write, message, inbox item, harness
request, agent call and egress request crosses the channel or the egress
proxy. The surface records them. It does not trust the records of the
agent. The spans of section 5.11 are records of the agent: the trace view
shows them, but no cost, budget, audit or security value comes from them.

| Record | Content | View |
|---|---|---|
| Model call | time, model, request shape (as design section 17), usage, cost, status, trace ID and span ID | Report: cost, turns; meter; trace view |
| HA call | time, path or command, target entity IDs, scope decision, result status, trace ID and span ID | Report: turn trace; audit log (origin `machine`); trace view |
| Output write | time, key, value, changed or not, trace ID and span ID | `/outputs` view |
| Message | the message object (section 5.7.1) | Chat |
| Inbox item | the item (section 5.7.6), each lease and the ack | Chat and report (turns) |
| Harness request | the request object and its decision (section 5.10) | Chat; Report; audit log |
| Span | the span data of section 5.11.2, with the model content in the message store of the agent | Trace view, labelled "reported by the agent" |
| A2A call | time, sender, receiver, method, peer check result, task ID | Report; timelines of both agents |
| Egress request | time, host, port, result, bytes in each direction, number of requests (section 10.5) | Report: web requests |
| Port call | time, port, mode, method, path, status, bytes | Report |
| Version, revert | time, version, reason, operator | Report; versions view |
| Limit hit | time, limit, value, including dropped inbox items and spans | Report: problems |
| Machine state | start, stop, crash, OOM kill, with times and the cause (section 18.11) | Report: machine; status panel; status sensor |

**Grouping (TASK-210.18, TASK-210.9).** Report and the chat group the
records by turn. A turn is one trace ID (section 5.11.4):

- the trace of an inbox item, for work that the item started; the turn
  also belongs to the invocation of the item;
- a trace that the agent starts, for work that the agent starts itself;
- calls without `traceparent` go into an "outside a turn" group for each
  hour. The trace panel shows each such hour as a row between the turns
  (TASK-252, section 18.9).

The trace context only groups. The meter, the budget and the scope check
never read it. A span that claims a trace of another agent links to
nothing: the app looks up trace IDs only among the records of the agent
of the host endpoint.

**Status sensor.** The status sensor of the agent device shows `idle`,
`running` (an item of the inbox `default` is leased), `stopped`, `budget spent`, `turned
off`, `error` (the machine crashed or does not start) and `unavailable`
(section 14). TASK-210.9 built it: the sensor has the new option `stopped`, and
it is unavailable when the machine harness does not run (`docs/link.md`,
revision 16). The order is: turned off, unavailable, `stopped` or `error` (the
machine is off, section 18.11), budget spent, running, idle.

**Open pins sensor (TASK-210.16).** The snapshot of a machine agent has the
field `pins` (`docs/link.md`, revision 11). The integration does not show it
yet: it adds the sensor "Open pins" only for a snapshot with the field
`blocked`, which no agent has since TASK-255.4. A change of the integration
can add the sensor for machine agents.

## 14. Availability check

The machine harness checks its prerequisites at each app start and when
the operator asks for a check in Settings. Without them, the harness
reports itself unavailable with a reason, binds no runtime, and the UI
shows it as unavailable (TASK-208.3).

| Check | Reason code when it fails |
|---|---|
| The Incus API answers on the configured socket or address, with API extensions that the harness needs. | `incus_unreachable` |
| The app has the access of decision D1 (the project exists, or the app can make it). | `incus_access` |
| The storage pool exists and has a supported driver (decision D3). | `pool_missing`, `pool_driver` |
| The pool is not on the root disk of the sandbox host. | `pool_on_root_disk` (warning only) |
| The machine directory exists and the app can write to it (the source of `/hagent/bin`, `/hagent/ipc` and `/hagent/run`). | `client_missing` |

A machine agent of an unavailable harness keeps its definition and its
machine. Its status is `unavailable` with the reason. The app does not
delete a machine because of a failed check.

Implementation (TASK-210.3):

- The check is synchronous and runs before the components start. It
  makes GET requests on the Incus
  socket with a time limit of 3 s each.
- The reason is the code, a colon and one sentence, for example
  `pool_missing: The storage pool 'machines' does not exist.`
- `client_missing` checks that the machine directory exists and that the
  app can write to it. The app writes `/hagent/bin` itself at each start
  (TASK-256).
- `pool_on_root_disk` is a log warning for a pool with a file source.
- The check reads no image. The app imports the image of a new machine at the
  create of its agent (section 19).
- The egress proxy has no check and no reason code `egress_down`. Each machine
  has its own egress socket, and the app opens it before the machine starts, as
  the channel socket. So no part of the proxy starts before the machines.
- The check reads the instances of the server. An isolated instance
  outside hagent with a range in the hagent idmap range fails the check
  with `incus_access`. When the setting `subuid_file` names a read-only
  copy of the host `/etc/subuid`, the hagent range must lie inside its
  `root` range, else `incus_access`. The app container cannot read the
  host file otherwise.
- An Incus fault after the check (for example in the instance list at
  start) makes the harness unavailable with `incus_unreachable`. The
  other harnesses and the app go on.
- After the check passes, the app converges each machine in a
  background task: each machine agent and each machine of the install.
  The machine of an agent that a person deleted goes. A machine that no agent
  ever had stops and stays (see "Unknown machines"). A machine of an agent that is off
  stops. A machine of an agent whose definition does not load stops and stays
  (TASK-292.20). A machine of an agent that is on starts (machines have
  `boot.autostart=false`), and an agent made while the harness was
  unavailable gets its machine.
- Each change of one agent runs under one lock of that agent. The step
  reads the agent again under the lock, so the end state follows the
  last change. A delete during a slow create leaves no machine.
- A step that fails runs again with no restart of the app (see "The repair").
- The check runs at each app start, on the event loop. The Settings
  action "Check again" (`POST api/harnesses/machine/check`, TASK-210.10)
  runs it again in a thread. Only a start binds the runtime: a check that
  passes after a start without the runtime gives `restart_needed`.

### The repair (TASK-292.22)

Each 60 s the app compares the agents with the instances in Incus. This check is
the **repair**. It does these steps:

| What it finds | What it does |
|---|---|
| The agent is off, and its machine runs | Stop the machine. |
| A person deleted the agent, and its machine exists | Delete the machine. |
| The last converge of the agent failed | Converge again. |
| A stop failed | Stop the machine again. |
| Incus did not take the limits | Set the limits again. |

- The repair starts a machine only after a start of the app that failed. It starts
  no machine in the maintenance mode, and it plans no start for the end of the mode.
- A machine that crashed stays off. So does a machine that the operator stopped.
- After each failure of one step of an agent, the next try of this step waits
  longer: 1, 2, 4, 8 and then 15 minutes. Another step has its own time: a new stop
  does not wait because an old start or a change of the limits failed.
- At most 4 repair tasks run. The next look does not wait for them, so one slow
  machine does not hold the others. The stops and the deletes go first, and the
  other steps take at most 2 of the tasks.
- The repair skips an agent while another step of its machine runs.
- The status of the agent names the failed step and its error until the step
  works. A deleted agent has no status, so System health shows its machine.

### The start of the app (TASK-292.34)

- **The channels come first.** The app opens the channel of each machine that runs,
  for all agents at the same time. So one slow machine does not hold the channels of
  the others. A machine that does not run gets its channel at its start.
- **The converge** then runs for at most 4 agents at the same time.
- **A revert that the app did not finish.** The table `machine_reverts` has a row
  while a revert runs: from the save of the broken version to the wake item. When the
  app finds a row, it stops the machine, restores the version again, sets the values
  of the outer shell and puts the wake item into the inbox. It deletes the row in the
  same transaction, so the agent gets one item. The item goes in also when the inbox
  is full. Only after this can the machine start. When the transaction fails, the
  row stays and the machine stays off until the repair tries again.
- The second restore loses no work, because the app first looks at the time of the
  last start in Incus. When the machine started since the revert began, the app
  keeps the disk as it is, deletes the row and writes an error to the log. This is
  also the case when a restored database has the row of an old revert.
- The app finishes such a revert also for an agent that is off and in the maintenance
  mode. It does not start the machine then.
- When a version of the revert is gone, the app does the same.
- A fault of Incus leaves the row. The repair tries again.
- The row holds the installation ID of the app that began the revert. Another
  install, for example one with a restored database and a new ID, does not go on
  with it and does not change the machine. After a person adopted the machine, the
  app deletes the row and keeps the disk.

### Unknown machines (TASK-292.8)

Incus keeps the machines, and the database keeps the agents. After the restore
of an older export, or with an empty database, Incus can have machines that no
agent of the database has. Such a machine is an **unknown machine**. Its files
and versions can be the only copy of the work of an agent.

- Each machine has the config key `user.hagent.installation_id`: the
  **installation ID** of the hagent that made it or that adopted it. An
  installation ID is the random ID of one install, and an export keeps it.
- A machine from an older hagent has no such key. When the database has its
  agent, the app writes the key at the next start, and the machine goes on.
- The app never deletes an unknown machine by itself. Only a delete of the
  agent, which the database records, deletes a machine.
- At its start, the app stops each unknown machine that has no ID or its own ID.
  Its disk and its versions stay. The retention of the versions leaves it alone.
- The app never changes a machine with the ID of another install: it does not
  start, stop or delete it, also not when the database has an agent with the same
  ID. It also leaves the files below `/hagent/run` of this machine as they are, and
  it writes none before Incus tells the ID. The maintenance mode of this install
  does not count it.
- An empty database has a new installation ID. The machines of the old database
  then count as machines of another install, so the app names them and leaves
  them as they are.
- The log names each unknown machine at the start. The System health page shows
  them. There a person deletes a machine or adopts it.
- **Adopt** makes an agent with the ID of the machine. The agent is off and has no
  HA access, no web access and no skill. When the database has the agent already,
  adopt only writes the key.

## 15. Changes to the ADR

This spec changes these points of ADR 2026-12-08 "Add a sandbox harness
with a minimal outer shell". ADR 2026-12-10 records the change of the
chat and the views. The ADR stays as it is. A note on the ADR
records them when the operator accepts this spec.

| ADR | This spec | Reason |
|---|---|---|
| The channel is a UNIX socket at `/run/hagent/hagent.sock`. | The socket at `/hagent/ipc/hagent.sock` and the TCP address `127.0.0.1:3180` to the same host endpoint. | Stock SDKs and HA libraries take a TCP URL, not a socket path. |
| `/ha/websocket` | `/ha/api/websocket` | HA libraries append `/api/websocket` to the base URL. |
| `/ui/...`: AG-UI events in both directions. | Removed. `/messages/...`, `/inbox/...`, `/requests/...` and `/otel/v1/traces` (sections 5.7, 5.10, 5.11). | ADR 2026-12-10. The first spec had the `agui` port and `/ui/events`. |
| Port modes `ui`, `api`, `a2a`, `webhook`. | The same four modes, plus `mcp` for views. The first spec added `agui` and `mcp`; ADR 2026-12-10 removed `agui`. | The agent pulls its chat and invocations from the inbox. |
| A2A calls through the channel. | A2A 1.0, HTTP+JSON binding. Peer messages to and from other kinds map to A2A. | A2A 1.0 renamed the methods. Peers must work across kinds. |
| `/bin/hagent` | `/hagent/bin/`, the tools of the app (TASK-256), with hagent-cli (TASK-257). The first spec had `/opt/hagent/hagent` with the symlink `/usr/bin/hagent`. | One folder of hagent in the machine (section 3.2). |
| The runtime is a microVM if possible, else a container. | An unprivileged Incus system container. A VM is decision D2. | Spike recommendation. |

## 16. Out of the channel in the first version

- Knowledge stores. A machine agent keeps its knowledge in its machine.
  TASK-255.5 removed the stores and the search index from the app.
- Decision models. The agent can call a decision model
  through the OpenAI path when the provider offers one there.
- The `manage`, `memory`, `skill`, `workspace` and `sandbox` tool
  groups. The machine replaces them.
- Embeddings.

A later task can add a path when two agents need it.

## 17. Open decisions

The operator decided each of these. The list records each decision. For
D1, D2, D3, D6, D7 and D10, the options stay, with the rules that
depend on each option.

Decided on 2026-12-09:

- D1: option (a), the admin socket with an allowlist.
- D2: option (a), containers only. A VM option can come later.
- D3: option (a), btrfs on the second virtual disk (50 GB). On that disk
  the quota held in 10 of 10 fill runs. ZFS refuses a revert while a newer
  snapshot exists, starts machines more slowly, and needs a DKMS build for
  each kernel update (spike document, section "Pool on the second disk").
  A service on the host keeps the qgroups consistent and lets Incus write to
  a full disk. The outer shell adds the image size to the limit.

**D1. Incus access of the app.**

- (a) The Incus admin socket in the app container, with an allowlist of
  config keys and device types in the outer shell. The outer shell never
  copies agent input into an instance config.
  - Channel path: `raw.lxc` pre-mount of `/run` and the channel
    directory at `/run/hagent`, or the `/.hagent` method of (b).
  - Socket owner: the mapped root, with `shift=true`.
  - `/mnt/broken`: correct file owners (`shift=true`).
  - Since TASK-256, the channel path is not below `/run`. So it needs no
    `raw.lxc`: since TASK-259, it is a read-only disk device. The app gives the
    socket the mapped root as its owner (section 3.1).
- (b) A restricted Incus project with `restricted.devices.proxy=allow`.
  - Channel path: a disk device at `/.hagent` and the tmpfiles entry
    `L+ /run/hagent - - - - /.hagent` in the image. If the agent deletes
    the entry, only its own machine loses the socket path. The TCP
    address still works.
  - Socket owner: `nobody` in the machine; mode 0666 lets root connect.
  - `/mnt/broken`: every file shows as `nobody`. Root cannot read files
    with mode 0600 or 0640. The revert event says so.

**D2. Containers only, or a VM option for each agent.**

- (a) Containers only. All of this spec applies as written.
- (b) An Incus VM option for agents that read untrusted input (about 4
  times the memory, 5 to 25 times the start time).
  - The host endpoint is a vsock port. The host knows the agent from the
    context ID of the peer, not from a socket path. A forwarder in the
    guest serves `/run/hagent/hagent.sock`, `127.0.0.1:3180` and
    `127.0.0.1:3128`.
  - `/opt/hagent` is a virtiofs share.
  - `/mnt/broken` is a read-only disk. The outer shell detaches it
    before each reboot, because it has the same file system UUID as the
    root disk.
  - Ports and agent endpoints go over vsock too.

**D3. Storage pool.**

- (a) btrfs on a second virtual disk. The outer shell checks the qgroup
  state of the pool on a schedule and runs a rescan when it is
  inconsistent, because the quota does not hold while it is
  inconsistent. Version disk use comes from the exclusive size of the
  qgroup. The Incus API has no qgroup state, and the app container has
  no btrfs tools and no permission for a repair. So a service on the host
  does it (`deploy/machine/hagent-qgroup-check.sh --watch`).
  - The service reads the qgroup flag in sysfs each 2 seconds. When the
    qgroups are inconsistent, it waits for the open drops of btrfs and runs
    a rescan. It also keeps `quota_override` on (section 6). Each hour it
    runs `btrfs qgroup show` and writes its state into the machine
    directory.
  - **Cause (TASK-210.32).** The first revert of a machine makes the
    qgroups inconsistent (9 of 9 runs). btrfs drops the old volume some
    seconds after the revert, and its qgroup still has a number that is not
    zero. A later revert (0 of 7), a version removal (0 of 20) and a
    machine removal (0 of 4) did not do it. A restore did it in 1 of 4
    runs. The measured host had kernel 6.12 and Incus 6.0.
  - **Window.** The repair ends 6 to 7 seconds after the kernel sets the
    flag. So a disk limit does not hold at once after such a revert. The
    rescan takes 4 to 8 seconds of this for 2.5 GiB of data. No
    disk limit holds in this time. A full machine that wrote all the time
    got 1.1 to 1.4 GiB more. After the repair it is above its limit and
    cannot write. It keeps this data until root removes it.
  - **Load.** The rescan does not stop the pool. The median time of a sync
    write stayed between 2 and 7 ms. The longest one was 2.1 seconds,
    against 0.4 seconds without a rescan.
  - The app reads the live flag and the switch in sysfs with no permission
    (`machine/pool.py`). The System health page shows each fault and its
    next step: inconsistent qgroups, the switch off, quotas off, and a
    service that does not run or could not repair the pool.
  - A host can hold the disk limits with other means than btrfs quotas, for
    example with the size of a file system. Such a host writes the state
    `other_limit` into the status file. The app then shows no fault for quotas
    that it cannot see. The file must be fresh, as for each other state. Quotas
    that the app can see still count. `hagent-qgroup-check.sh` never writes this
    state.
- (b) LVM-thin on a second virtual disk. Hard size limit for each
  machine. `/mnt/broken` needs a host-side activation and mount outside
  the Incus API. Version disk use comes from the thin volume data. The
  app watches the fill of the thin pool, because a full pool stops all
  machines.

Decided on 2026-12-10 (TASK-210.15). The operator decided D4, D5, D8
and D9, and accepted the recommendation of this spec for D6, D7 and D10.

- D4: a per-agent opt-in, with no rate limits of its own.
- D5: the MCP Apps view code stays (operator, 2026-12-25). Chat messages use it since ADR 2027-01-01.
- D6: option (a), lease and ack. Accepted by the operator, 2026-12-10.
- D7: option (a), long poll only. Accepted by the operator, 2026-12-10.
- D8: approve all or deny all by default, with a partial approval.
- D9: the full model content, de-duplicated in a message store.
- D10: option (a), the invocation ends at the ack. Accepted by the
  operator, 2026-12-10.

**D4. Critical notices.** Decided.

A critical notice needs the definition field `machine.notify_critical`.
Its default is false. The operator turns it on for each agent. Without
it, a critical notice goes out as a normal notice, and `notice` is
`downgraded`. Critical notices have no rate limit of their own. They
count against the runaway limit of all notices (10 in one hour). Reason
for the opt-in: a critical notice passes Do Not Disturb, and model text
decides when to send it (section 5.7.5).

**D5. The MCP Apps view code.** Decided, and changed by the operator on
2026-12-25. ADR 2027-01-01 then gave the code its use: a chat message can carry a
view (section 5.7.2). TASK-317 replaced the route `.../machine/mcp` by the routes of a message.
The text below is the record of the decision of 2026-12-25.

The view code is `GET api/agents/{id}/machine/view`,
`POST api/agents/{id}/machine/mcp`, the `/view-proxy` page and the view
frame of the UI. The first decision said that a later task removes this code
or replaces it (TASK-210.20). The operator decided on 2026-12-25 that panels
in the chat use A2UI, and that the view code of MCP Apps and the port mode
`mcp` stay as they are. So no task removes them now. The sandbox origin
listener stays for the `ui` and `api` ports (TASK-210.6). TASK-210.16 removed
the AG-UI parts and the `agui` port mode only (section 8).

**D6. Delivery of inbox items.** Option (a), accepted by the operator,
2026-12-10.

- (a) Lease and ack (section 5.7.6): an item that the agent does not ack
  comes back. No item is lost when the agent stops during a turn.
- (b) Not chosen. Ack at read: each read acks its items. An item is lost
  when the agent stops before it handles the item.

**D7. How the agent reads the inbox.** Option (a), accepted by the
operator, 2026-12-10.

- (a) Long poll only (`wait` up to 60 s). It works with any HTTP client,
  and one request gives the lease.
- (b) Not chosen. Long poll and an SSE stream. A stream needs a lease and
  an ack for each streamed item, and a client that reads SSE.

**D8. Approval of a harness request.** Decided.

The default is approve all or deny all, with an optional note. The
operator can also expand the request card and approve a subset: a part
of the entities, domains and services, read in place of control for a
target, and `any` or not (section 5.10, "Partial approval").

- The approve route takes an optional `subset` (section 18.1). A subset
  that is not a subset of the request fails with 400 `bad_request`.
- A partial grant goes through the normal definition save.
- The saved definition version and the card show what the operator
  granted and what not.
- The status of the request for the agent is `approved` or
  `partially_approved`, with `granted` and `not_granted`.

**D9. Model content in spans.** Decided.

The app keeps the full input and output messages, with no 8 KiB cut, up to
4 MiB for each message (section 5.11.2, "Other forms"). It
stores each message once, by its content address, in the message store
of the agent. A span refers to its messages by address. The message
store counts in the 256 MiB limit of the agent. A message goes when no
kept span refers to it. The retention stays 7 days. Section 5.11.2 gives
the store, the reference shape and the rebuild in the trace view.

**D10. The end of a chat invocation.** Option (a), accepted by the
operator, 2026-12-10.

- (a) The chat invocation ends when the agent acks the item, with the
  first answering message as its reply (section 7.1).
- (b) Not chosen. The invocation ends at the first answering message. An
  agent that answers with no `in_reply_to` then leaves the invocation
  open until the item fails.

## 18. Management routes and the chat view (TASK-210.16, TASK-210.17, TASK-210.18)

This section gives the management routes that the new interfaces need,
and what the UI shows. Each builder adds its routes to `docs/api.md` when
it builds them. The routes under `api/agents/{id}/...` answer 404
`agent_not_found` for an unknown agent and 404 `not_found` for an agent
of another harness.

### 18.1 Routes

**Chat (TASK-210.16).**

| Route | Body | Response |
|---|---|---|
| `POST api/agents/{id}/chat/messages` | `{"text": "...", "in_reply_to": "<message ID or null>", "options": {"<key>": <value>}, "attachments": ["file-<ID>"]}` | `202` with `{"invocation_id", "item_id", "options"}`. The existing chat route; for a machine agent it puts a `message` item into the inbox (section 7.1). `options` follows section 5.7.7; `model` and `reasoning_effort` of the route are refused for a machine agent (400 `bad_request`). 400 `invalid_options`; 409 `agent_off`; 409 `inbox_full`. |
| `GET api/agents/{id}/machine/options` | none | `200` with the declaration of section 5.7.7 |
| `GET api/agents/{id}/machine/header-links` | none | `200` with `{"links": [<link>]}` of section 5.7.9. `url` of a port link is its address on the sandbox origin |
| `POST api/agents/{id}/machine/files`, `GET api/agents/{id}/machine/files/{file_id}` | section 5.7.8 | section 5.7.8 |
| `GET api/agents/{id}/machine/chat?before=<cursor>&limit=<n>` | none | `200` with `{"entries": [<entry>], "next_cursor"}`, newest first (section 18.2) |
| `POST api/agents/{id}/machine/messages/{message_id}/answer` | `{"choice": "<id>", "text": "<optional, at most 2000 characters>"}` | `200` with `<message>`. 404 `not_found`; 409 `conflict` (answered or withdrawn); 409 `expired`. |
| `GET api/agents/{id}/pins`, `POST api/agents/{id}/pins/{pin_id}/reply`, `POST api/agents/{id}/pins/{pin_id}/unpin`, `GET api/pins` | as in `docs/api.md` ("Pins") | The pin routes also serve machine agents. A reply is an operator message with `in_reply_to`. |
| `GET api/agents/{id}/machine/inbox?state=<state>&limit=<n>` | none | `200` with `{"items": [<item>]}`: for Inspect. |
| `GET api/agents/{id}/machine/problems` | none | `200` with `{"problems": [<problem>], "waiting": <count>, "hold"}`: what stops the model calls now, and what the agent does with its items (section 18.8). |

**Harness requests (TASK-210.17).**

| Route | Body | Response |
|---|---|---|
| `GET api/agents/{id}/machine/requests?state=<open or all>` | none | `200` with `{"requests": [<request with "entities" and "grant">]}` |
| `POST api/agents/{id}/machine/requests/{request_id}/approve` | `{"note": "<optional>", "subset": <optional, shape of the field of the kind>, "dry_run": <optional, default false>, "base_version": <integer>}` | `200` with `<request>` and the new definition version. Without `subset`, the app grants the whole request. With `subset`, it grants that part (section 5.10, "Partial approval"); the state is `partially_approved`, or `approved` when the subset holds the whole request. With `dry_run: true`, the app saves nothing and returns `{"grant", "grant_problem"}` for the subset, so the card can show the grant of a selection. `base_version` is the definition version of the grant that the operator saw. It is required, except with `dry_run: true`. 400 `bad_request` (no `base_version`; the subset is empty, not a subset of the request, or opens a part that it leaves out); 409 `conflict` (not open); 409 `version_conflict` (the definition changed after `base_version`); 503 `ha_unavailable` (the app cannot resolve the current scope); 422 `definition_invalid` (the merge fails the validation; the request stays open). |
| `POST api/agents/{id}/machine/requests/{request_id}/deny` | `{"note": "<optional>"}` | `200` with `<request>`. 409 `conflict`. |
| `GET api/agents/{id}/machine/requests/{request_id}/content` | none | For `automation_change`: `200` with `{"digest", "name", "diff", "names"}` (section 5.17, `docs/api.md`). For `file_change`: `200` with `{"digest", "files"}` (section 5.20). 404 `not_found` for another kind. |
| `POST api/agents/{id}/machine/requests/{request_id}/activate` | `{"action": "reload"}` or `{"action": "restart", "confirm": true}` | Only for `file_change`. `200` with `<request>`. 400 `bad_request` (a restart with no `confirm: true`); 409 `conflict` (nothing to do). |

For `automation_change` and `file_change`, the body of `approve` is `{"digest": "<digest>", "note":
"<optional>"}` with no other field.

The UI form of a request adds `title`: the app text that names the permission,
as in the pin. It adds `entities`: for each requested entity, the
entity ID, the friendly name and `known` (HA knows it). It also adds
`grant`: `{"base_version", "read_add", "control_add", "services_add",
"services_any", "changes"}`, the changes that an approval of the whole
request makes now (section 5.10, TASK-248.2). For the kinds `egress`,
`radio`, `notes` and `config_files`, `entities` is empty and `grant` is
`{"base_version", "add", "changes"}`: `add` lists the hosts, or the name of the kind.

- `read_add` and `control_add` hold the entities and domains that go into
  `tools.ha.read` and `tools.ha.control`. `services_add` holds the names
  that go into `tools.ha.services.allow`. `services_any` is `{"from",
  "to"}`: `tools.ha.services.any` before and after.
- `changes` is app text, one line for each change, for example "Control:
  4 entities" and "Services: input_number.set_value". A last line says
  when `any` is already on for new control targets, or when the agent can
  call no service on them. The card shows the lines. No level-rise
  warning exists.
- `grant` is `null` for a decided request, and when the app cannot
  approve the whole request now. `grant_problem` then gives `{"code",
  "message"}` and, for `definition_invalid`, `details` with the issues, for
  an open request, else `null`.

A decided request keeps `decision.granted` and `decision.not_granted`. The
channel never returns `entities`, `grant` and `grant_problem`.

**Traces (TASK-210.18).**

| Route | Body | Response |
|---|---|---|
| `GET api/agents/{id}/machine/turns?type=&q=&since=&until=&before=&limit=` | none | `200` with the turns, newest first, the dropped spans for each hour, and the app records without a trace for each hour (`docs/api.md`, "Turns and traces"). The trace panel (TASK-210.27) reads it. |
| `GET api/agents/{id}/machine/turns/{trace_id}` | none | `200` with `<turn>` (section 18.2) |
| `GET api/agents/{id}/machine/outside/{hour}/model_calls?after=&limit=` | none | `200` with one page of the model calls without a trace in the UTC hour, oldest first, as app records of the trace route (TASK-252). |
| `GET api/agents/{id}/machine/outside/{hour}/ha_calls?offset=&limit=` | none | `200` with one page of the HA calls without a trace in the UTC hour, in groups of tool and target (TASK-252). |
| `GET api/inspect/traces/{trace_id}?agent_id=<id>` | none | `200` with `{"trace_id", "agent_id", "spans": [<span>], "messages": {"sha256:<hex>": <model message>}, "records": [<app record>], "dropped": <count>}`: the spans as a tree (each span has `children`), the model content of the trace once for each address (section 5.11.2), and the app records linked by span ID. 404 `trace_not_found`. |

A `<span>` has `span_id`, `parent_span_id`, `name`, `kind`, `start`,
`end`, `status`, `attributes` (with the `hagent.refs.*` arrays of section
5.11.2 in place of the model content), `events`, `type` (from
`gen_ai.operation.name`, else `span`), `reported: true` and
`children`. An app span (an inbox item) has `reported: false`.

### 18.2 Chat entries and turns

`GET api/agents/{id}/machine/chat` returns entries of these types:

| `type` | Fields |
|---|---|
| `message` | the message object; `role` is `agent` or `operator`. An operator message has `options` (the full map) and `chips`: the options with a value that is not the default, each `{"key", "label", "value_label"}`. The app stores the chips with the item at the send, so a later declaration does not change them (TASK-292.13). The agent does not get them. It also has `inbox`, the inbox of its item (section 5.7.6). |
| `step` | the step message: `text`, `at`, `trace` |
| `request` | the request object in the UI form (section 18.1), with the message ID of its card, and `turn`. The card has no `message` entry of its own. |

Each agent message and step of a turn has `turn`:

```json
{"trace_id": "<32 hex>", "item_id": "inbox-1234", "inbox": "default",
 "cause": "schedule", "cause_text": "Schedule 'Morning check'",
 "started_at": "2026-12-10T07:00:00Z", "ended_at": "2026-12-10T07:00:41Z",
 "cost_usd": 0.0123, "model_calls": 3}
```

- `cause` and `cause_text` come from the inbox item, or `agent` and
  "Started by the agent" for a trace that the agent started.
- `started_at` is the creation of the item, or the first record of the
  trace. `ended_at` is the ack of the item, or the last record of the
  trace. The app records give both. A span never gives them.
- `cost_usd` and `model_calls` are the sum of the meter records of the
  trace (section 13). The cost is final when the turn ended; before that
  it grows.

### 18.3 What the chat shows

These are operator decisions of 2026-12-10 (TASK-210.15 notes), except
where a point says otherwise:

- **No reasoning and no tool-call groups.** Between the messages of the
  agent, the chat shows one line for each step: the text that the agent
  wrote. On hover, the line shows an icon. The icon opens the trace view
  at the span of the step.
- **No turn header.** The time and the cost of a turn show on hover over
  its messages. A click opens the trace of the turn.
- **Drafts** show their text as it grows, several times each second (TASK-310). A
  draft of an older agent grows at most once each second. The view goes with the text
  only when the reader is at the end of the chat. Markdown that is not complete shows
  as its finished form. A small mark without motion shows the end of the text, and it
  takes no room. So nothing moves when the text becomes final. A cut draft shows the
  mark "cut".
- **Agent text** (messages, steps, pin titles, the reason of a request)
  shows as text of the agent, never as text of the operator or the app.
- **Questions** show their choices as buttons, in the chat and in the
  pinned bar. Each open question takes its own answer. An expired or
  withdrawn question shows its state and no buttons.
- **Named people** (TASK-267.5). A line above the message says for whom it is,
  for example "For Ann". When the reader is one of them, the line starts with
  "For you" and has another colour. Each person can answer a question for
  another person.
- **Harness requests** show as an app card: an app title that names the
  permission, the reason of the agent (in quotes, below "Reason from the
  agent"), the requested entities with their
  friendly names (an entity that HA does not know is marked), the
  services, and Approve and Deny with an optional note. Approve grants
  the whole request. The operator can expand the card: each entity,
  domain and service then has a checkbox, and so has `any` when the
  request asks for it (TASK-248.2).
  A request for hosts shows each host in full, and each host is a part
  (TASK-260). A request for the radio data or for notes has no parts to choose.
  The card marks each part that the agent has already.
  The card shows the grant of the selection, and the button reads
  "Approve selected" (decision D8). A decided card shows the decision,
  what the operator granted and what not.
- **Pins.** The pinned bar shows the open pins, questions and requests of
  the agent, as for code agents.
- **Failed items.** An operator message whose item failed shows "The
  agent did not take this message", with the button "Send again" (section 18.9).
- **Attachments.** The composer has an attach button; each chosen file
  is a chip with name, size and remove. A message shows its pictures, and lists its
  other files as downloads (section 5.7.8).
- **Composer options** replace the model picker (section 5.7.7). The
  composer draws the declared controls, and none when the agent declared
  none. The browser keeps the last values for each agent, so a reload does
  not lose them (TASK-292.41). The composer sends only a value that the
  agent still declares. Each value that is not the default shows as a chip
  on the operator message.
- **Send** (TASK-292.41). The box empties when the send starts. The message
  shows with "Sending…". Text that the operator types during the send stays.
  After a failure, the message goes back into the box, above that text. Each
  message has a `client_id`. A send again of the same message keeps the ID,
  so it makes no second inbox item. The server decides: the table
  `machine_chat_sends` has one key for each agent and ID. The app writes it
  in the transaction that writes the invocation. The browser keeps the
  message and its ID until it has the answer, also across a reload. A
  message with no answer comes back into the box with its files. Send waits
  while a message of the agent is on its way. When the browser holds a
  value of a message option, Send also waits until the agent has declared its
  options. After a failed read the chat offers "Try again".
- **A reload of the chat** (TASK-292.41). A customised request card keeps its
  changes and its Approve button while the app reads the grant again. A new
  grant restarts the 500 ms of the button.
  A card also keeps what the operator typed or chose when a full page drops
  older entries, or when the card leaves the loaded page. A turn keeps the
  key of its row, the input is kept by the ID of the card, and the hold
  follows the ID of the request.
- **Step trace link.** Each step line has the link "Open the trace of
  this step". It shows on hover and on keyboard focus, and always on a
  touch screen. It opens the trace view at the turn of the step
  (TASK-210.41).
- **No press on a button that moved** (TASK-292.16). Approve, Undo, and Revert
  and Delete of a version do nothing for 500 ms after the button appeared or
  moved on the screen. While the mouse pointer or a finger is on an open request
  card, the chat does not scroll to a new entry. The jump button shows.

The trace view (TASK-210.18) shows the span tree of one trace. Each span
shows its name, its type and its time. Model spans show the model, the
folded input and output in full (rebuilt from the message store,
section 5.11.2), and the token counts reported by the agent. App
records under a span show their own values: the cost of a model call,
the scope decision of an HA call. A banner says that the spans come from
the agent and are not checked.

### 18.4 Build notes of TASK-210.16

The spec was silent on these points. The build chose the simplest safe
option for each one. TASK-248.2 replaced the request model (section 5.10):
a request has no level, and the notes below on levels, outputs, an empty
services list and `services_unlimited` describe the model before it. The
notes on the decision, the transaction, the limits, the refused parts and
`base_version` still hold.

- **Merged trigger.** A trigger that merges into a waiting item ends its
  own invocation at once with the status `ok` and the result null. The
  invocation of the waiting item carries the work.
- **Ack without a result.** The app refuses an ack of an open
  `invocation` item with the code `bad_request` (section 5.7.6). The item
  stays open, so the agent can still post the result before the deadline.
- **Stop of the app.** A stop of the app keeps each waiting invocation.
  Its item stays in the inbox. The next start resumes the wait, and the
  reply or the result of the agent reaches the invocation. The same applies
  after a crash. The deadline of an `invocation` item goes on while the app is
  stopped. Two exceptions (TASK-292.24):
  - A call whose caller waits for the result ends at the stop with its fallback
    result, or at the next start after a crash. Its item expires before the machine
    can read again, also when the agent has it. A call with `wait: false`, or one
    that went on after a timeout, does not end.
  - A peer message or an input change with no item yet ends with its fallback
    result. The message can have gone to a port of the machine.
- **Cancel by the operator or a newer invocation.** A cancel of an invocation ends its `queued`
  item as `expired`, with `"ended_by": "cancel"` in `data`. The agent
  never gets the item. A `leased` item stays, because the agent has it
  already.
- **Full inbox.** An `invocation` item past the limit ends its invocation
  with the fallback reason `runtime_unavailable`. The error text starts
  with `inbox_full:`. The code `machine_busy` uses the same form. The chat
  route answers 409 `inbox_full`. A dropped trigger or peer item ends its
  invocation with the status `error` and the code `inbox_full`.
- **A machine that does not start.** The invocation falls back with
  `runtime_unavailable`. The item stays in the inbox, and the agent reads
  it when its machine runs again.
- **Unpin of a question.** An operator unpin of the pin of an open
  question withdraws the question. A pin reply with `unpin` does the
  same.
- **Reply to another agent.** A message with `in_reply_to` that names a
  message or item of another agent gets 404 `not_found`, as each other
  call on a record of another agent.
- **Removed paths.** `/ui/*` answers `not_supported` with the status of
  section 4.2 (404). The port mode `agui` answers 400 `bad_request`. The
  outer shell removes an old `hagent-port-agui` device at the next start
  of the machine, and the migration deletes the `agui` port rows.
- **Run tables.** The migration drops `machine_runs` and
  `machine_run_events`. The AG-UI runs had no other reader.
- **Limits.** The deadline of an invocation item and the limits of
  section 5.7.8 are options of the `machine` section of the app
  options: `invocation_seconds` (60), `file_mib` (25),
  `agent_files_gib` (1), `install_files_gib` (10) and
  `agent_uploads_per_hour` (120). Section 5.7.8 first named the harness
  settings. The build put them with the other machine limits in the
  install options: they protect the disk of the host, and the settings
  screen of the harness does not exist yet (TASK-231). A later task can
  move them.
- **Retention.** An ended inbox item goes 30 days after its end. An event can go
  sooner (section 5.7.6, "Stored events"). A drop
  count goes after 24 hours. The rows of a deleted agent go with the
  agent.
- **Retention of the chat.** The two sides of the chat follow the same age
  rule. The pin store keeps the text of an agent message as a post with no
  turn. The code retention deletes such a post when it is older than
  `turn_days` (default 400). It also deletes a post past the newest
  `turns_per_agent` posts of the agent (default 20,000), but no post of
  the last 8 days. The code retention applies the same limits to the
  ended operator `message` and `answer` items. It counts the posts and the
  items separately. The machine fields and the files of a message go after
  it. A pinned post stays. The build fixed the code retention for this: it
  compared the post ID with the `post-<ID>` of the pin, so before the fix
  no pinned post stayed.
- **Turn cost.** TASK-210.18 fills `turn.cost_usd` and
  `turn.model_calls` from the meter (section 18.6).
- **Not in this task.** `request` entries come with TASK-210.17, and the
  `/self` routes and the new default agent with TASK-210.19.

### 18.5 Build notes of TASK-210.17

The spec was silent on these points. The build chose the simplest safe
option for each one:

- **Who can decide.** Only the management API holds the object that
  approves and denies (`machine/decisions.py`). The channel, the machine
  component and the tools have no path to it. Two tests prove it.
- **One transaction.** The new version, the state of the request, the
  unpin and the inbox item commit together. A failure changes nothing.
- **Held parts.** At the level `none`, the agent cannot read its inputs
  over HA. So an input is not held then. While the registry is not
  current or has an entry in doubt, only the listed entities and domains count as held. An output
  counts as held for control, unless its domain is indirect.
- **Level of the request.** When the app removes the held parts and no
  control part and no service stays, the level of the request becomes
  `read`. So a request never raises the level for nothing. An entity that
  the agent asks to control is not in `ha.read` again.
- **Services at `control`.** With an empty list at `control`, each service
  that is not indirect is held. When the request also names an indirect
  service, the request keeps each named service, because the list then
  gets entries.
- **Same content.** The same content is the same `ha` after the removal of
  the held parts. The order and the reason do not count. The app checks
  this before the limits, so a retry works also at a limit.
- **Limit of new requests.** A withdrawn, denied or expired request counts
  in the 30 of 24 hours.
- **Withdrawn request.** `decision` stays `null`, and the inbox gets no
  item: the agent ended the request itself.
- **Expired request.** `decision.by` is `app`. The operator cannot decide
  a request after `expires_at`, also before the app marks it `expired`.
- **Refused parts.** An approval never gives control of a requested part
  that the operator refused or granted for read only. When a level rise or
  a domain of the subset would give it, the approval fails with 400
  `bad_request`. A part that the agent controlled before is no problem: an
  approval takes nothing away. An output counts as controlled before,
  unless its domain is indirect (for example `script`). The outputs never
  permit an indirect service, so control of such an output is new.
- **Refused read access.** An approval never gives read access to a
  requested part that the operator refused for read and for control. Two
  cases would give it: a domain of the subset that holds a refused entity,
  and a rise from `none` that makes an input or an output readable. The
  approval then fails with 400 `bad_request`. A part that the agent could
  read before is no problem.
- **Refused services.** A subset that leaves out a requested service fails
  with 400 `bad_request` when the agent could call the service after the
  approval. This also applies when the agent could call the service
  before, because the subset can add an entity for it. The operator can
  then allow the service, or allow less access. A refused indirect service
  stays closed with an empty list, but the empty list permits each direct
  service. So the app also refuses the subset when the approval has
  `services_unlimited`, or when it adds control of a new part and the list
  stays empty. A refusal never gives more than the full approval gives for
  the new part.
- **Services on outputs.** The services list does not limit the direct
  services on an output. The agent can call them before and after each
  approval, also when the operator refused the service.
- **A services list from `read`.** The app keeps the list after a rise to
  `control`. An empty list would permit each direct service, and nobody
  approved that. The card says that the list limits the agent, except for
  its outputs.
- **Check of the whole definition.** An approval that fails because of
  another field of the definition fails, and the request stays open. An
  approval skips no check and repairs no other field. The card and the dry
  run make the same check (`AgentService.check`) and show the problem in
  `grant_problem` before the click.
- **`base_version`.** It is required for an approval, so the operator
  approves only the grant that the card showed. It does not cover a change
  of the HA registry, for example a new entity in an area. The card names
  such targets (`newly_controllable_targets`).
- **Only services at `none`.** The app refuses such a request at once with
  403 `request_not_allowed`. No approval of it can work.
- **Nothing to change.** The operator can add the access to the definition
  by hand before the approval. The approval then adds no version:
  `decision.version` is `null`.
- **HA not loaded.** When a level rise needs the entities and the app has
  no current registry or states, `grant` is `null` and the approval fails
  with 503 `ha_unavailable`. The operator can still deny. This also applies
  while a registry entry is in doubt. The message then says "try again in a
  few seconds" (TASK-277).
- **The card.** The card is a message with the role `app` and the field
  `request_id`. The agent can read it on `GET /messages/<id>`. It cannot
  pin or unpin it. Its pin does not count against the 20 pins.
- **Operator unpin.** An unpin is not a decision. It removes only the pin.
  The request stays open, and the chat still shows it above the messages.
- **Older cards.** The chat view reads the open requests on their own
  route. So it shows a request that is older than the loaded entries. Such a
  card is in the section "Older requests", above the messages (TASK-292.41).
- **Retention.** A decided request goes with the chat post of its card.
  The requests of a deleted agent go with its other rows.

### 18.6 Build notes of TASK-210.18

The spec was silent on these points. The build chose the simplest safe
option for each one:

- **Item span.** The app does not store the span
  `hagent.inbox_item <ID>`. The trace route makes it from the inbox row, so
  its state is always current. The app drops a span of the agent with the
  trace ID and the span ID of an item, and counts it as `invalid`.
- **Dropped spans.** Each dropped span has one reason: `request_limit`,
  `hourly_limit`, `daily_limit`, `hourly_bytes`, `time` or `invalid` (an ID
  with a wrong length or only zeros). The app keeps the counts for each hour. The turn
  list returns them.
- **Order of the limits.** A resent span counts against the hourly and the
  daily limit, because it costs the same work. It does not add a row.
- **Size limits.** An eviction deletes the spans of the oldest trace in
  batches. A trace that has app records keeps its place in the turn list,
  with no spans.
- **Memory and time.** One request of the install decodes at a time, in a
  worker thread. The app counts the nested fields of each resource, scope and
  span before it parses them. For JSON, it counts the keys and the values
  before the parse. It converts each source once, and it stops the conversion
  of a value at 8 KiB. A content attribute with a model message above 4 MiB
  stays a normal attribute, cut at 8 KiB. For JSON text, the app finds the
  longest message before the parse. It converts one message at a time and
  keeps the canonical JSON as UTF-8 bytes. Measured on the development host,
  in one process:

  | Request | Time | More memory | Longest stop of the other threads |
  |---|---|---|---|
  | Protobuf, 1.9 MiB with 990,000 empty values | 0.8 s | 43 MiB | 0.06 s |
  | Protobuf, 8 and 16 MiB of empty values (`400`) | 0.7 and 1.0 s | 0 MiB | 0.01 s |
  | JSON, 8 MiB of empty lists (`400`) | 0.7 s | 8 MiB | 0.01 s |
  | JSON, 2.8 MiB with 980,000 empty values | 3.8 s | 104 MiB | 0.10 s |
  | Resource of 1.8 MiB with 5,000 spans | 0.8 s | 44 MiB | 0.04 s |
  | One message of 31 MiB: control characters and one emoji | 0.2 s | 124 MiB | 0.16 s |
  | The same in 8 messages of 3.9 MiB (stores 185 MiB) | 1.8 s | 348 MiB | 0.21 s |
  | JSON text with one message of 31 MiB: control characters and one emoji | 1.1 s | 217 MiB | 0.42 s |
  | JSON text of 30 MiB in 16 spans, 660,000 empty lists in each | 0.5 s | 40 MiB | not measured |

  These rows are the decode only. With the store, the request with 8 messages
  needs 3.0 s and 404 MiB, and stops the event loop for 0.22 s. A request of
  3.3 MiB with 140,000 small model messages needs 5.9 s with the store.

  The count of a content text can stop at a limit: 1,000,000 values, 100
  levels, a number of more than 400 characters, or a bracket that closes
  nothing. Then the app parses no later content text of the request. Each one
  stays a normal attribute.

  The memory is beside the body (at most 32 MiB). So one request can keep the
  trace store busy for about 6 s. The other agents wait for this time with their traces
  only. The HA host is slower than the development host.
- **Open requests.** A call on `/otel/` does not count against the open
  requests of the agent, and the open requests do not count against it. A
  429 makes an exporter send again, so the trace paths have their own limit
  with a 200. The app cannot know the spans of a request that it does not
  read. It counts the request, with the reason `open_requests`. An app fault
  gives 500: OTLP clients do not retry it.
- **Sources.** The message store holds the resources and the scopes too, so
  the same references, size rules and deletes apply to them.
- **Trace answer.** The app stores the JSON of a span in the form of the
  trace route. The route joins the stored texts and does not parse them. A
  trace of 21.8 MiB raised the memory by 32 MiB (measured). The parse needed
  589 MiB for it. One answer is made at a time.
- **Model paths.** A body of `/llm/` has the same limits for its values and
  its depth: `bad_request` in the error shape of the family. The JSON worker
  parses a body above 16 KiB ("JSON worker" below). "Memory of the JSON bodies"
  below gives the limits of all channel paths.
- **Memory of the JSON bodies (TASK-210.31).** `machine/bodies.py` reads the
  JSON body of each channel path, except `/otel/`. It counts the values and
  the depth before the parse. Each agent has two counts of held bytes: one
  for its model calls and one for all other requests. The rules of a count:
  - One more count, the **Total**, covers all agents together (the option
    `machine.held_mib`). It also has the trace bodies, the answers of the
    `mcp` port and the open HA WebSocket connections.
  - The **share** is the sum of all these counts for one agent. Its limit is
    half of the Total. So one agent cannot take the memory of the others.
  - The limit of the model calls is half of the Total, and the limit of the
    other requests is a quarter. With a Total of 512 MiB, these are 256 MiB and
    128 MiB.
  - A request that holds at most 64 KiB always fits the share and the Total. A
    parsed text counts 4 times, so this is a text of at most 16 KiB. So the
    small requests of an agent pass while its model calls or other agents fill
    the count.
  - The largest model call has 32 MiB of text and 1,000,000 values. It counts
    with at most 48 MiB (see the dump below). It fits the share of the smallest
    default (64 MiB). Before TASK-210.35, it counted with 208 MiB.
  - With a smaller `machine.held_mib`, the largest call is larger than the
    share. It still passes when the agent has no other large request open. The
    open WebSockets of the agent do not count as other requests for this rule.
    Another agent with a large request or an open WebSocket can stop it.
  - An upload ends with `bad_request` after 30 s with no new part. Before, its
    bytes counted until the agent closed the connection. An agent that sends
    one byte in each 30 s can still hold its share.
  - A body counts with the bytes that arrived. A parsed command then counts
    with 130 bytes for each value and 4 bytes for each byte of its text,
    until its request ends.
  - Past the limit, a request gets `rate_limited`. A request that is alone
    always fits.
  - One body of the app is in the parse at a time. Each count has one place
    in the line, so an agent with many bodies cannot fill the line. A body of
    at most 16 KiB parses at once and does not wait. The trace decode has its
    own line.
  - A model call takes its slot before the app reads the body. The app checks
    the call and writes the bytes for the provider. Then it drops the parsed
    body. An open call counts with the bytes for the provider.
  - The app writes UTF-8 JSON for the provider. In this form, a character never
    needs more bytes than in the body. Only a number and the space after a comma
    or a colon can grow, by at most 16 bytes for each value. So the app counts
    the size of the body plus 16 bytes for each value before the dump. A lone
    surrogate is not valid in UTF-8. It becomes its JSON escape.
  - The text part of the budget reservation uses the size in ASCII JSON,
    where DEL has 6 bytes and an emoji has 12. The worker reports recognized
    inline media separately (section 5.1).
  - `/otel/` has its own limit: the app reads one body of an agent at a time.

  A refusal has the error shape of its path. The HA WebSocket sends a result
  message with `success: false` and the ID `null`, because the app does not
  know the ID before the parse. HA Core gives the same answer to a command
  with no ID. The app also answers text that is not JSON in this way; HA Core
  closes the connection. A message above 4 MiB closes the connection.

  The paths other than `/llm/` and `/otel/` have a limit of 4 MiB. HA Core
  closes a WebSocket connection that gets a larger message. So the app could
  never send a larger service call to HA.

  A body just below 4 MiB can have more than 4 MiB for HA, because the app adds
  fields. Before, such a call closed the HA connection of all agents.
  `HAClient.command` now makes the text first, as UTF-8 JSON. At 4 MiB or more,
  it sends nothing and raises `HATooLargeError`. The channel and the tool executor answer `too_large`, so
  a code agent and a pipeline get the same code.

  All agents share one HA connection, and the client subscribes again after
  each connect. Before, one subscription that HA refused closed the connection
  each time, and no agent got HA back. The rules now:

  - HA can refuse a subscription during the call or after a connect. The client
    then drops only this one. After a connect, it tells the owner.
  - A call that raises leaves nothing in the client. This includes a late
    answer and a cancel.
  - A connection error or a timeout in the setup closes the connection, as
    before. No subscription gets lost. The wait before the next connect starts
    at 1 s and doubles up to 30 s.
  - The channel sends a result with `success: false` for the ID. It refuses
    `state_reported` and an `event_type` that is not a text before HA sees them.
  - The scheduler logs the refusal and continues with the other triggers. The
    trigger stays in the database. Its last event has the outcome `denied` and
    the detail `ha_refused: ...`, and the Triggers view shows the reason in
    plain words. The scheduler tries once more at each connect.
  - The state cache and the registry stay not current until HA accepts their
    subscription. They try again with the retry of a failed load. The scope
    checks refuse each call that needs this data.

  After a refusal, aiohttp reads the rest of the body. It also unpacks the
  rest of a gzip body: 4 MiB on the wire can be 4 GiB. So the app closes the
  connection when the rest of a body has a content encoding. With two
  `Content-Encoding` headers, aiohttp uses the last one. So the app reads each
  one.

  Measured on the development host, in one process, over the UNIX socket. "Stop"
  is the longest stop of the event loop. The provider and HA wait 6 s before
  they answer. "More" is the peak memory minus the memory before:

  | Requests of one agent | More before | Stop before | More after | Stop after |
  |---|---|---|---|---|
  | HA call, 4 MiB of empty lists | 111 MiB | 0.22 s | 7 MiB (`400`) | 0.01 s |
  | HA call, 24 MiB of empty lists | 655 MiB | 1.3 s | 1 MiB (`413`) | 0.00 s |
  | `/messages`, `/requests`, `/versions`, `/backup` or `/ports`, 8 MiB of empty lists | 221 to 223 MiB | 0.37 to 0.45 s | 1 MiB (`413`) | 0.00 s |
  | 4 open HA calls of 990,000 values | 294 MiB | 0.24 s | `400` each | 0.01 s |
  | 16 open HA calls of 99,000 values | 115 MiB | 0.10 s | 75 MiB (9 pass, 7 get `429`) | 0.09 s |
  | 16 unfinished model bodies of 31 MiB | 500 MiB | 0.02 s | 264 MiB (8 get `429`) | 0.02 s |
  | 1 open model call of 990,000 values | 84 MiB | 0.28 s | 81 MiB | 0.15 s |
  | 8 open model calls of 990,000 values | more than 607 MiB, 1 fails at the cap | 1.1 s | 123 MiB | 0.23 s |
  | 16 open model calls of 990,000 values | more than 780 MiB, 3 fail at the cap | 2.3 s | 164 MiB, all pass | 0.17 s |
  | 4 open model calls with an image of 20 MiB | 281 MiB | 0.24 s | 142 MiB | 0.07 s |
  | 16 open model calls with an image of 20 MiB | not measured | not measured | 308 MiB (12 pass, 4 get `429`) | 0.15 s |
  | Model call, one string of 31 MiB, control characters | 129 MiB | 0.70 s | 72 MiB | 0.11 s |
  | The same with one emoji | 189 MiB | 0.48 s | 189 MiB | 0.18 s |
  | Model call, 31 MiB of emoji | 251 MiB | 0.56 s | 220 MiB | 0.35 s |
  | Model call, 31 MiB of DEL | not measured | not measured | 406 MiB | 0.68 s |
  | 2 model calls, 31 MiB of DEL in each | not measured | not measured | 437 MiB (1 gets `429`) | 0.59 s |
  | 4 model calls, 31 MiB of DEL in each | not measured | not measured | 499 MiB (3 get `429`) | 0.65 s |
  | 32 WebSocket messages of 4 MiB, empty lists | 493 MiB | 1.2 s | not possible: 16 connections | |
  | 16 WebSocket messages of 4 MiB, empty lists | not measured | not measured | 99 MiB | 0.13 s |
  | 1 WebSocket message with 170,000 `ping` commands | 47 MiB | 1.7 s | 12 MiB (refused) | 0.01 s |
  | 32 unfinished WebSocket messages of 4 MiB | 197 MiB | 0.07 s | not possible: 16 connections | |
  | 16 unfinished WebSocket messages of 4 MiB | not measured | not measured | 124 MiB | 0.02 s |
  | `mcp` port, 8 SSE answers of 4 MiB, empty lists | 850 MiB | 1.4 s | 88 MiB (refused) | 0.09 s |
  | `mcp` port, 8 SSE answers with lines of 2 bytes, 8 MiB in each | not measured | not measured | 55 MiB (refused) | 0.37 s |
  | Gzip body, 4 MiB on the wire and 4 GiB unpacked | 320 MiB | 1.2 s | 9 MiB (`413`) | 0.04 s |
  | Gzip body, 2 GiB unpacked, two `Content-Encoding` headers | not measured | not measured | 9 MiB (closed) | 0.02 s |
  | A mix of 64 requests: 16 WebSocket, 4 uploads, 14 model calls, 30 HA calls | not measured | not measured | 639 MiB | 0.24 s |
  | The same mix, DEL in 7 model calls | not measured | not measured | 693 MiB | 0.42 s |

  Measured with more agents. Each agent sends the requests of the row:

  | Agents | Requests of each agent | More | Stop |
  |---|---|---|---|
  | 2 | 8 unfinished model bodies of 31 MiB | 501 MiB | 0.02 s |
  | 4 | 8 unfinished model bodies of 31 MiB | 527 MiB (16 get `429`) | 0.09 s |
  | 2 | 8 open model calls with an image of 20 MiB | 388 MiB, all pass | 0.14 s |
  | 4 | 8 open model calls with an image of 20 MiB | 576 MiB (25 pass, 7 get `429`) | 0.20 s |
  | 4 | 2 model calls, 31 MiB of DEL in each | 748 MiB (6 get `429`) | 0.49 s |
  | 2 | 16 open model calls of 990,000 values | 209 MiB, all pass | 0.33 s |
  | 4 | 16 unfinished WebSocket messages of 4 MiB | 419 MiB | 0.08 s |
  | 10 | 16 unfinished WebSocket messages of 4 MiB | 766 MiB (32 get `429`) | 0.12 s |
  | 2 | The mix of 64 requests | 722 MiB | 0.44 s |
  | 2 | The mix of 64 requests, DEL in 7 model calls | 891 MiB | 0.43 s |
  | 3 | The mix of 64 requests | 891 MiB | 0.44 s |

  The cap of the probe was 1.5 GB of address space. Before the change, 256
  open requests could hold 8 GB of unparsed bodies (calculated, not
  measured).

  The tables above show the state of TASK-210.31. TASK-210.35 changed the model
  calls: "JSON worker" below has the new values.

  aiohttp gives no count of the bytes of an unfinished WebSocket message. So
  each open HA WebSocket holds 4 MiB, the size of one message, in the share of
  the agent and in the Total. An agent can have 16 connections. An upgrade past
  a limit gets `rate_limited`.

  These parts are not in the count:

  - The parsed body of a model call and its copies in the JSON worker. One exists
    at a time. The peak for one call is 406 MiB, with its buffers (measured:
    31 MiB of ASCII text and one emoji, because Python then needs 4 bytes for
    each character).
  - The spare memory of the buffers. 128 unfinished WebSocket messages count as
    512 MiB and need 766 MiB (measured).
  - The part of an SSE event that did not arrive in full: at most 8 MiB for each
    of the 8 requests to the `mcp` port of an agent.

  The app calculates the default of the Total from the memory of the host: a
  sixth of the memory above 1 GiB, at least 128 MiB and at most 512 MiB. This is
  512 MiB for 4 GiB and 170 MiB for 2 GiB. When the container has a lower memory
  limit (cgroup), the app uses that limit. An explicit `machine.held_mib` wins.

  The measurements above used a Total of 512 MiB and no share limit. The largest
  measured use is 891 MiB, for 3 agents with the mix. No measurement exists for
  a host with 2 GiB.
- **JSON worker (TASK-210.35).** Python holds the interpreter lock for the parse
  or the dump of one string. So a body of 31 MiB stopped the event loop for up to
  0.5 s, and the events of all agents waited. The JSON worker
  (`machine/json_worker.py`) now does this work for each model body above
  16 KiB. The worker is a **sub-interpreter**: a second Python interpreter in the
  same process, with its own interpreter lock. The rules:
  - **Steps.** The step `read` counts and parses the body. It returns only small
    values: the model, the output limit, `n`, the thinking budget, `stream`, whether
    the program asks for the usage, the count of the values, the names of the
    OpenRouter fallback fields and the refused parts. The app then checks the key,
    the model and these parts. The step `write` applies the
    changes of the app and writes the bytes. The step `answer` reads the usage from
    a model answer without a stream (section 5.1). `json_body.py` has the code of the
    steps, and a small body uses the same code in the app.
  - **Buffers.** The app owns the body and the output. The worker gets a
    `memoryview` of each one. A `memoryview` gives access to the memory of
    another object with no copy. The worker releases both views before it
    answers, also after an error. The app never has a view of memory of the
    worker, so the app can close the worker at any time. Nobody writes to a
    buffer after the hand-over.
  - **Maps.** The output is an anonymous memory map with the largest possible
    size. The kernel gives a page only when the worker writes to it. A body above
    4 MiB arrives in a map too. Before, the buffer copied itself when it grew
    above about 28 MiB, and that stopped the event loop for up to 52 ms. The move
    of 4 MiB into the map needs 3 ms. A command has at most 4 MiB, so it never
    uses a map: the receive of 4 MiB needs 0.1 ms without it and 2.5 ms with it.
  - **HTTP client.** It gets the output in parts of 256 KiB, so the TLS code
    encrypts one part at a time. The event loop runs between two parts. Each part
    is one small copy.
  - **Line.** The worker does one body at a time, in the line of the Total.
  - **Cancel and timeout.** The running step cannot stop. The request waits for
    its end, and keeps its held bytes and its place in the line until then. So
    an agent that closes its connections cannot get more memory.
  - **Failure.** A Python error in the worker, also a lack of memory
    (`MemoryError`), fails only its own request with `upstream_error`. The app
    closes the interpreter and starts a new one for the next request. The
    interpreter can also give no answer when it has no memory. This counts as an
    error. An error of the cleanup goes only to the log, so the agent gets the
    first error.
  - **Failed start.** When the interpreter does not start, or cannot import
    `json_body`, the app writes one warning to the log. The same steps then run on
    the thread of the worker, but in the interpreter of the app. So the large
    model calls still work, and a large string stops the event loop as before
    TASK-210.35. The app tries the start again only after its own next start.
  - **No time limit.** A step has no time limit. A step that never ends keeps the
    line, and then no agent can send a body above 16 KiB until the app process
    ends. No known body does this.
  - **Crash risk.** The worker shares the process with the app. A crash in C code
    stops the app, for all agents. The lead accepts this risk. The app already ran
    the C code of `json` and `re` in its process. The new part is the
    sub-interpreter code of CPython 3.14, which is young. The probes of the review
    ran more than 6,000 bodies in it with no crash. The kernel also stops the full
    app when the host has no memory. A worker process would avoid both. In the
    first comparison it delayed the timer by 28 to 50 ms for base64, and the
    sub-interpreter by 3 to 4 ms.
  - **Imports.** The worker imports only the standard library, `json_text` and
    `json_body`. Some compiled modules do not load in a sub-interpreter, for
    example `pydantic_core` and the protobuf module.
  - **Image.** The
    worker ran with CPython 3.14.8 in a Debian trixie container, with the default
    seccomp profile of Docker, a read-only root and no capabilities. No test ran
    in the full image.

  The limit of 16 KiB comes from a measurement. The worst body of 16 KiB (empty
  lists) stops the event loop for 3.3 ms in the app. The worker adds 0.3 to
  0.6 ms to each request, so a small body stays in the app.

  Measured on the development host over the UNIX socket. One agent sends the body
  of the row again and again, for 5 to 40 s. The provider is a local HTTP server.
  "Delay" is the delay of a timer of 1 ms in the event loop. "Call" is the time
  of `GET /self` of another agent, which starts every 5 ms. Both show the median
  and the maximum. "More" is the peak memory minus the memory before:

  | Body | Delay before | Delay after | Call before | Call after | More after |
  |---|---|---|---|---|---|
  | No hostile agent | 0.1 / 1.4 ms | 0.1 / 1.0 ms | 0.6 / 3.6 ms | 0.6 / 1.4 ms | 1 MiB |
  | 31 MiB of base64 | 5.2 / 75 ms | 0.1 / 7.9 ms | 6.2 / 70 ms | 0.8 / 6.9 ms | 126 MiB |
  | 31 MiB of DEL | 0.5 / 520 ms | 0.1 / 9.1 ms | 1.0 / 408 ms | 0.8 / 9.5 ms | 126 MiB |
  | 31 MiB of control characters | 5.0 / 70 ms | 0.1 / 8.3 ms | 11 / 72 ms | 0.7 / 8.5 ms | 129 MiB |
  | The same with one emoji | 4.9 / 183 ms | 0.1 / 8.5 ms | 5.9 / 184 ms | 0.8 / 6.5 ms | 281 MiB |
  | 31 MiB of ASCII text with one emoji | 4.6 / 215 ms | 0.1 / 7.8 ms | 6.1 / 224 ms | 0.7 / 8.0 ms | 406 MiB |
  | 31 MiB of emoji | 0.6 / 255 ms | 0.1 / 7.5 ms | 1.4 / 252 ms | 0.6 / 6.7 ms | 95 MiB |
  | 31 MiB of lone surrogates | 4.8 / 136 ms | 0.1 / 7.4 ms | 5.9 / 138 ms | 0.6 / 7.7 ms | 76 MiB |
  | 990,000 empty lists | 5.2 / 143 ms | 0.1 / 2.1 ms | 5.9 / 150 ms | 0.5 / 2.1 ms | 78 MiB |
  | 990,000 numbers `1e15` | 5.1 / 145 ms | 0.1 / 5.4 ms | 5.9 / 84 ms | 0.5 / 5.4 ms | 68 MiB |
  | 990,000 strings of 28 bytes | 4.9 / 113 ms | 0.1 / 25 ms | 5.9 / 208 ms | 0.6 / 26 ms | 170 MiB |
  | 490,000 keys | 5.2 / 258 ms | 0.1 / 2.4 ms | 5.9 / 259 ms | 0.6 / 2.5 ms | 84 MiB |
  | 990,000 numbers `1.2345678901234567e-300` | 5.3 / 1,527 ms | 0.1 / 5.3 ms | not measured | 0.6 / 5.3 ms | 91 MiB |
  | The same with one `1e999` | 5.3 / 1,662 ms | 0.1 / 5.7 ms | not measured | 0.7 / 5.4 ms | 93 MiB |
  | 4 calls at a time, 4 MiB of base64 | 14 / 38 ms | 0.2 / 2.2 ms | 26 / 45 ms | 0.7 / 2.3 ms | 30 MiB |
  | 4 calls at a time, 31 MiB of DEL, TLS | not measured | 0.1 / 7.1 ms | not measured | 0.6 / 7.9 ms | 219 MiB |
  | 4 calls at a time, ASCII text with one emoji, TLS | not measured | 0.1 / 7.8 ms | not measured | 0.7 / 7.9 ms | 497 MiB |

  The memory after 81 calls with DEL is the same as after 12 calls. The probe
  sends one small call before it measures: the first call of the app imports
  modules, and the garbage collector then stops the app one time for 65 ms.

  One body with the last two kinds of numbers needs 2.5 to 4 s in the worker. The
  large bodies of the other agents wait for this time, as before TASK-210.35.

  **Targets.** They are for the longest delay on the development host:

  - Model bodies and traces: at most 50 ms.
  - HA commands and messages of up to 4 MiB: at most 100 ms. The app needs the
    values of these bodies, so the worker cannot keep them.

  **Traces.** The protobuf library looks for lone surrogates with one search of
  each full text. The search of 8 MiB held the lock for 210 ms. The library does
  not load in a sub-interpreter. So `machine/otlp.py` takes each text of more than
  65,536 characters out of the JSON before the protobuf parse. A token stays in
  its place. After the parse, the app sets the text in the place of the token. The
  app checks for lone surrogates with the UTF-8 encoder, which needs 5 ms for
  8 MiB. The result is the same as before. The probe decoded 26 forms of a
  request, one request at a time. The longest delay fell from 239 to 21 ms for the
  long texts. It is 45 ms for 490,000 empty events.

  The other paths do not use the worker. "After" is the state after the review
  fixes. It has the median of the first run and the maximum of all runs:

  | Requests | Runs | Delay before | Delay after | Call after | Cause |
  |---|---|---|---|---|---|
  | `/otel/`, JSON text with 8 MiB of DEL | 5 | 5.6 / 243 ms | 5.6 / 57 ms | 13 / 80 ms | See below. The maximum of one run was 47 to 57 ms. |
  | `/otel/`, JSON text with 8 MiB of ASCII | 2 | not measured | 3.0 / 51 ms | 6.8 / 52 ms | The same. |
  | `/otel/`, JSON with 489,000 empty events | 2 | not measured | 5.3 / 61 ms | 11 / 59 ms | A garbage collection of the full app. |
  | 16 HA calls at a time, 99,000 empty lists | 4 | 5.6 / 72 ms | 7.1 / 129 ms | 11 / 136 ms | The values must be in the app. They start a garbage collection of the full app (70 to 123 ms). |
  | 4 HA calls at a time, 4 MiB of DEL | 3 | 30 / 73 ms | 19 / 60 ms | 24 / 91 ms | The parse and the dump of a text of 4 MiB, some calls in a row. |
  | 4 HA calls at a time, 4 MiB of base64 | 3 | 16 / 47 ms | 20 / 55 ms | 23 / 69 ms | The same. |
  | 4 calls of `/messages` at a time, 4 MiB of DEL | 3 | 6.9 / 40 ms | 9.6 / 59 ms | 8.0 / 70 ms | The parse. |
  | 8 HA WebSockets, 4 MiB of DEL | 4 | not measured | 29 / 63 ms | 46 / 119 ms | The parse and the dump. |

  The delay meets the target for the model bodies, for the messages and for the HA
  commands with a long text. Two kinds of requests do not meet it in each run:

  - **HA calls with 99,000 values.** The maximum of one run was 78, 87, 93 and
    129 ms. The cause is one garbage collection of the full app. This change does
    not touch the parse of these calls.
  - **JSON traces**, when one agent sends them again and again. Text passes the
    target by up to 7 ms, and empty events pass it by up to 11 ms. The cause for
    the text is the switch interval of Python. A thread that computes gives the
    lock to the event loop after 5 ms, and one turn of the event loop can ask for
    the lock several times. With an interval of 1 ms, the same probe gave 19 to
    32 ms (4 runs). This setting changes the full app, so TASK-210.35 does not
    change it. The env file of each machine sets protobuf, so only an agent that
    selects JSON can cause this delay.

  The probe of the HA calls has no audit row and no scope check, so a real call
  needs more time.
- **WebSocket.** The HA WebSocket has the trace context of its upgrade
  request. Each command on the connection has this context. An agent that
  wants the trace of one turn opens a connection for the turn, or uses the
  REST paths.
- **Trace IDs of two agents.** Each row and each query has the agent of
  the host endpoint. Two agents can use the same trace ID: each has its own
  trace.
- **Turn list.** The route `.../machine/turns` is new. The trace panel
  (TASK-210.27) needs a list with a search, a type filter and a time range.
- **A trace that ended.** The turn routes still answer for a turn whose
  spans are gone, from its app records.
- **Not in this task.** The channel does not serve `/outputs`, so no output
  write has a trace context yet. The trace panel comes with TASK-210.27.

### 18.7 Removed: the build notes of the default agent (TASK-210.19)

The default agent is in `components/default-template` (section 19).
The git history before TASK-264.2 has its build notes. Two notes are about the
app:

- **Full app (TASK-210.31).** A message, a result or an ack can get
  `rate_limited`, because the requests of other agents can fill the memory of
  the app. The agent sends it again after a wait.
- **Stop of the app.** An agent always has a long poll open. Section 5.7.6 gives
  the rule for the stop of a channel.

### 18.8 Problems that stop the agent (TASK-210.33, TASK-210.36, TASK-210.38, TASK-266.3)

A **problem** is a cause that stops the work of the agent until the operator,
the agent or a new budget day ends it. The items of the inbox then wait. The UI
has one place for all problems: a box in the chat, in the `/status` panel and on
the machine screen. It shows each cause and the number of the items that wait.

`<problem>` is `{"code", "message", "since", "until", "inbox", "log"}`. `inbox` is the
name of the inbox for `agent_not_started`, `inbox_not_read` and `inbox_behind`, else
null. `log` is a list of lines, empty for each code but `agent_not_started`:

| `code` | Cause | Source |
|---|---|---|
| `disk_start_failed` | The last start failed, because the disk is full and Incus cannot write there. The host switch is then off (section "A full disk"). The message names the host service to start. | the error of Incus |
| `disk_full` | The machine runs or is stopped, and less than 4 MiB of its disk are free. The message says to remove files or to revert. | the qgroup of the machine in sysfs |
| `agent_not_started` | The machine runs, and the program of the agent ended 3 times or more after the last read of the inbox `default` (TASK-293.19). No item needs to wait. `log` has the last 8 lines of the agent, the causes that systemd names for the end of the service (4 at most), and the line of its last end. It takes the place of `inbox_not_read` and `inbox_behind` for `default`. | the journal of the machine and the reads of the channel |
| `inbox_not_read` | The machine runs, an item waits in an inbox, and no program read this inbox for 5 minutes (below). One problem for each inbox. `since` is the time of the last read, or null when no read came since the app started. The message names the time with no read and the possible causes. The UI adds the next step. | the reads of the channel and the state records |
| `inbox_behind` | A program reads an inbox, but 20 items or more each wait for 30 minutes and no read took them (below). One problem for each inbox. `since` is the time since which 20 items wait. | `machine_inbox` and the state records |
| `restart_needed` | The machine runs since before an update that changed its mounts (section 3.2, TASK-259). It needs a restart. The agent works until then. The next start ends this problem. | the config of the machine in Incus |
| `inbox_limit` | A limit refused an event of a program in the machine in the last 24 hours (section 5.7.6). One problem for each limit, and for each full inbox. The message names the limit. `since` is the time of the last record, which can be up to one minute before the last refusal. The program got an error, and the chat still works. | `machine_inbox_drops` |
| `memory_kills` | The kernel stopped a process of the machine in the last 24 hours, because its memory was full (section 6, TASK-301). The message has the number and the memory limit. `since` is the time of the last one. The agent works, and the chat still works. | the count of Incus in the state records |
| `model_not_callable` | The app blocks the model that a program with no model setting must use: the saved choice of an older machine, else the first row of `allowed_models`. Another model can be callable, because a program must not skip a blocked choice. The app does not know the setting of a program, so the message says that a program with its own model can still work. The UI adds the steps to another model (section 5.4). | The relay and price checks of `allowed_models` in `GET /self`. |
| `budget_spent` | The budget of the agent or of the machine agents is spent. `until` is the start of the next budget day. | the meter |
| `model_call_refused` | The provider refused the last model call: HTTP 400, 401, 403, 404, 413 or 422, or an account with no credit or quota (402, or 429 with a quota code). Or the app refused it for an effort cap (section 5.1). `since` is the time of that call. | the model calls of the meter, and the last check of each capped model in the memory of the app |
| `remote_public` | The GitHub repository of a remote is public (section 21.7). This is a warning: it stops no work, and no item waits for it. One for each repository. | the last public check of the push |

- **An agent that does not start.** The app looks at the journal of the machine only when
  no program read the inbox `default` for 10 s, and at most once each 15 s. So an agent
  that works costs nothing. Two lines count as an end: the one that `agentd` of the
  default agent writes, and the one that systemd writes about a new start of the service.
  The second one also works for an agent with its own program in `agentd.service`. When
  the service itself does not start, only systemd knows the cause, for example a missing
  file or a full memory. So the notice shows its lines about a failure too. They have
  paths and codes, and no text of a program. The
  lines come from the machine. So the app takes them as text, cuts them and removes its
  known secrets, as in the logs panel. A wrong line only shows a notice in the chat of
  this one agent. The next read of the inbox ends the notice.
- **The app finds each other problem.** No value comes from the agent. So the box also
  shows for an agent that the operator or the agent itself wrote, and for an
  agent that stopped. The agent posts no message about a problem, so the chat
  has no repeat of a cause. An answer to an operator message still names it. One
  message is different: paid work that waits for budget after 2 new starts
  of the default agent. The budget can be free then, so the box does not show it.
- **Refused call with waiting items.** The default agent tries again every 10
  minutes. So only a refusal of the last 30 minutes counts. The app reads the
  last call of each model. A successful call of another model does not
  hide a refusal. Calls before the last definition change do not count.
- **Refused call with no waiting item.** No new call comes, so the app cannot
  know if the cause is still there. The title of the box is then "The last model
  call failed", with the time of the call. Only the last call of the agent
  counts. The app reads the last 7 days.
- **Switched-off agent.** It makes no call, so the box shows no refused call.
- **Account of the provider.** The text of a 402 or a spent quota names the
  account of the app at the provider, and says that it is not a budget of
  hagent. The app refuses a call for its own budget with no record, so each 402
  in the records comes from the provider.
- **Text of the provider.** The reply of a provider with HTTP 401 or 403 can
  hold a part of the key. The message then names only the model and the status.
  OpenRouter gives the cause of the real provider in `error.metadata.raw`, and
  the box shows this cause. The app removes control and format characters. The
  UI shows at most three lines of a cause.
- **No problem.** HTTP 408, 429 for a rate limit, and 5xx can pass, so the agent
  can try again. An OpenRouter 402 for the cost of the
  other open calls (`in_flight_budget_exhausted`) passes too.
- **What the box cannot know.**
  - The app does not know if the agent or a program in the machine made a call.
    With waiting items, a bad call of a program shows as a problem until the
    next call, at most 30 minutes.
  - The app does not know a model that the agent chose itself. With no waiting
    item, a refusal of this model does not show.
  - The app does not see a repair, for example a new key. The box stays until
    the next call.
  - An agent that stopped makes no call. With waiting items, its refused call
    shows for 30 minutes only.
  - The channel refuses some requests before the provider gets them, for example
    a body that is too large. The meter has no record of such a call, so the box
    does not show it. The effort cap is different: the app keeps its last answer
    for each capped model. A restart of the app clears them, and the next call
    gives them again.
  - An error inside an open stream shows only when its code gives a status of
    the table (section 5.1).
- **Inbox that nobody reads (TASK-210.33).** An old default agent, or an agent
  that broke its own loop, reads nothing. Its items then wait with no limit,
  because the limit of 5 attempts counts only reads.
  - **Each inbox (TASK-266.3).** The app checks each inbox with waiting items on
    its own: its items, its leases and its reads. A service that reads one inbox
    does not hide that nobody reads another one. An inbox exists from its first
    use, so a wrong name makes an inbox that nobody reads. The message of an
    inbox other than `default` says this. The number of the items that wait in the
    box is the number of `default`.
  - **A program that reads by a timer** must read at least each 5 minutes, or use
    a long poll. Else the box shows the problem between two reads.
  - **What counts as a read.** Each `GET /inbox` of the inbox counts. An open
    long poll is a read that goes on. The app keeps the time in memory, and a
    read writes nothing to the database.
  - **The 5 minutes** count from the latest of these times: the last read, the
    last ack, result or renewal by the agent, the end of its last lease, the
    creation of the oldest item that waits, the open of the channel after a start
    of the app, the start of the machine, and the end of a spent budget.
  - **End of a spent budget.** An agent can stop its reads after a refused model
    call. The app notes each refusal of the relay, and each look at a spent
    budget. When the next budget day makes the budget free, the 5 minutes count
    from the start of this day. Else they count from the first look at the free
    budget. Only the first look counts, so the warning comes 5 minutes later.
  - **A lease that runs** gives no warning, also when other items wait. An agent
    can finish one item before it reads the next one. An agent whose work takes
    longer must renew its lease (section 5.7.6). An agent that stops with a long
    lease shows the warning 5 minutes after the end of this lease.
  - **No warning:** the machine is off, starts or stops, the operator holds it,
    or the agent is off. The state comes from the last look at Incus (section
    18.11). So the check reads only the database.
  - **Spent budget.** For `default`, the box shows `budget_spent` and not this
    problem, because an agent can stop its reads until the budget is free. A
    service gets its items with no budget. So another inbox that nobody reads
    shows also while the budget is spent. The default agent does
    not: it keeps the waiting items with their leases, and it reads on.
  - **No timer.** The app checks when the UI asks, each 30 seconds. A read that
    gets an item sends an event, so the box goes at once.
  - **Next step.** A healthy agent can work for a long time before its next read,
    and a restart stops this work. So the first step is the log.
  - An item after its deadline does not count: a read does not give it.
  - The status sensor does not show this problem.
- **Items that build up (TASK-266.3).** A program reads the inbox, but it is
  slower than the items come.
  - **Rule.** At least 20 items are `queued`, and 20 of them each wait for 30
    minutes or longer. One default read takes 20 items, so more than one read is
    behind. In 30 minutes, a program that needs 1 s for an item clears a full
    inbox of 1000 items. So a short burst gives no problem. One old item with a
    new burst gives none either.
  - **Leased items do not count,** also after the end of their lease: a read took
    them. The default agent keeps items in a lease while its budget is spent.
  - **The 30 minutes** count from the latest of these times: the creation of the
    item, the open of the channel, the start of the machine, the end of its setup
    and the end of a spent budget. So items that came while the machine was off
    give the program 30 minutes to catch up. The last read does not count: a
    program that reads all the time can still be too slow.
  - **Spent budget.** No inbox shows this problem while a budget is spent. A
    service can call the model too, and its items then wait for the budget.
  - **One problem for each inbox.** When nobody reads the inbox, only
    `inbox_not_read` shows. A program that starts again after a long time can show
    `inbox_behind` until it took the old items.
  - The other rules for no warning are the same as for `inbox_not_read`.
- **At most 3 inbox problems** show: `default` first, then the inbox with the
  oldest item. The last message gives the number of the other inboxes. A name
  costs nothing, so a loop can fill many inboxes, and a long box hides the chat on
  a phone.

**What the agent does now (TASK-307).** An item stays `leased` after a crash of the
agent, and while the agent waits. So the chat cannot say "Working" from the state of the
item. The app finds the truth in its own records (`machine/hold.py`): the ends of the
leases, the budgets, the open model calls and the result of the last one. The channel has
no field for it, so an older agent and a program of the operator show the same states.

- The chat asks each 10 seconds, and only while the agent has or gets a message of the
  chat. It shows "Not responding" only from an answer of the app. So a renewal changes
  nothing on the page.
- A crash shows at the end of the last lease: 2 minutes for a turn of the default agent,
  and 10 minutes for an item that waits for the budget or a model.
- **What the app cannot know.** A long command of a turn while the budget is spent shows
  as "Waiting for budget": the next model call of the turn cannot work. A failed call of
  a helper model shows as "Waiting for a model" while the turn runs a long command after
  it. The next good call ends both.

### 18.9 Inbox, pins and trace panels (TASK-210.26, TASK-210.27)

#### Inboxes (TASK-266.3)

The /inbox panel lists the items of all inboxes. With only `default`, it names no
inbox. When an item is in another inbox, each row names its inbox, and a line
above the list has the number of the waiting items of each inbox. The app counts
at most 50 inboxes, `default` first and then those with the most items. The line
also gives the number of the other inboxes. The line does not change while the
question of a remove is open, so no row moves.

#### Remove an inbox item

The operator can remove an item that waits in the inbox (the bin button). The
agent never gets a removed item.

One fact decides both sides: did a read give the item to the agent
(`Item.seen`, section 5.7.6)? Before it, the item does not exist for the agent,
and the operator can remove it. After it, the agent can read the item for ever,
and nobody can remove it.

| Kind | Removable | What happens |
|---|---|---|
| `room_news` | yes | No invocation waits. The agent can still read the messages in the history. |
| `message`, `trigger`, `peer`, `room` | yes | The invocation ends as `cancelled` with the code `inbox_removed`. Nobody waits for a result. |
| `event` | yes | No invocation waits. A second add with the key of the item makes no new item. |
| `invocation` | yes | The caller waits. It gets the fallback result of the definition at once, with the reason `runtime_unavailable`, also while the machine starts. The start goes on to its end. |
| `message` that closed a question | no | The operator answered with their own text, and the reply closed the question. The agent waits for it as for an `answer`. `data.answers_question` has the ID of the question. |
| `answer` | no | The question is answered. The app cannot send the answer again, so the agent would wait for ever. |
| `request_decision` | no | The agent waits for the decision of its request. |
| `question_expired` | no | The agent waits for the end of its question. |
| `wake` | no | It tells the agent about a change of its definition. |

- **State.** The item ends as `expired` with `data.ended_by` `operator`. No new
  state is necessary. `data.ended_by_user` and `ended_at` are the record.
- **One winner.** All SQL of the app runs on one thread. The lease of a read
  and the remove are one transaction each. So one of them is first. An open long
  poll reads the inbox again when it wakes, so it does not see the item.
- **Leased item.** The agent has it already, so the app refuses the remove
  (`conflict`). This is also true after the end of the lease. The UI shows "the
  agent has it" and no button.
- **All ways of the agent.** An item that is not seen does not exist on: the
  item route, the lease, the result, the acknowledge call, the files of the item
  (also by their file ID), `in_reply_to`, `started_by`, `GET /messages` (the list
  and `after`), the replies in `GET /pins`, and the attribute
  `hagent.inbox_item` of a span. This also holds for an item that the operator
  cancelled or that expired before a read. The read of the inbox gives only the
  number of the waiting items.
- **Two taps.** A remove has no undo. The bin opens a question in its row, with
  "Bin message" and "Keep" at the left. The bin is at the right, so a double tap
  removes nothing. The question belongs to the ID of the item. A new item waits
  below the list until the operator chose, so no row moves.
- **Chat.** The message stays in the chat of the operator, with the note
  "Removed before the agent read it".
- **Restart.** The app can stop while the item waits. The next start reads the
  item again and finds the end.
- **Merge.** A trigger that comes after the remove makes a new item.
- **Trace.** A removed item is no error of the turn.

#### Stop a running turn

The operator can stop the turn of an item that the agent has (TASK-293.1). The
machine goes on, and the agent takes the next item.

- **Control.** The chat shows "Stop" next to "Working…". It goes to the turn that
  runs, not to the newest message: an agent can hold more items than it works on.
  The turn that runs is the one of the newest step or draft with no end. Before the
  first step, it is the oldest message that the agent has. The inbox panel shows
  "Stop" on each item that the agent has.
- **State.** The item ends as `expired` with `data.ended_by` `operator`, as a removed
  item. The difference is `Item.seen`: the agent got a stopped item. So the agent can
  still read it, and this is how it sees the stop (section 5.7.6).
- **Kinds.** Each kind can stop, also one that nobody can remove. The agent got the
  item, so it knows the answer or the change that the item tells.
- **Item with no lease.** The app refuses the stop of an item that waits or that ended
  (`conflict`). The operator removes an item that waits.
- **Caller.** An `invocation` gives its caller the fallback result of the definition
  with the reason `runtime_unavailable`. Each other invocation ends as `cancelled` with
  the code `inbox_stopped`.
- **Default agent.** It looks at the item each 3 s, before the turn and before the
  answer. It ends the model call and the command that the turn waits for. Its history
  keeps the finished steps and the line "The operator stopped this turn." The next
  turn can go on from there.
- **Chat.** The message shows "Stop asked" until the agent confirms the stop, and then
  "Stopped before the end". An older agent program does not know the stop, so the text
  beside "Stop asked" names the way out: stop the machine. When the answer was first, it
  shows "Stop came after the answer". A draft of the turn shows as cut.
- **Trace.** A stopped turn is no error.

#### Send a failed item again (TASK-293.7)

An item is `failed` after 5 leases with no ack (section 5.7.6). The operator can send
it again, for example after a repair of the agent. The button "Send again" is below
the message in the chat, and at the item in the /inbox panel.

- **New item.** The app adds a new item with the same kind, cause, data and inbox. The
  agent gets a new item ID, so it does not take the item for a repeat. The agent can
  have done a part of the work in an earlier attempt.
- **Record.** The old item stays `failed`. The columns `resent_from` and `resent_as`
  link the two items. The app sends each item again one time. When the new item fails
  too, the operator can send that one again.
- **No invocation.** The invocation of the old item ended. The history shows its error,
  and the new item has no invocation. The app asks for a start of the machine. While
  a stop of the operator or the maintenance mode prevents it, the item waits. The
  reply of the agent comes into the chat as usual.
- **Limits.** The new item passes the limits of a new item of its kind: the waiting
  items of the inbox, the events of the agent, or the changes of its inputs. At a
  limit, the app adds nothing and says which limit it is. The operator can try again
  later.
- **No merge.** A later fire of the trigger makes an item of its own.
- **Files.** The files stay with the old message, so the agent can still read them.
  The new item lists them too. The app keeps a file while one of the two is there.
- **Not possible.** An `invocation`: its caller has the fallback result. A `shutdown`:
  its plan is old. A `room_news`: the next news of the room brings the same messages.
  An item of an agent that is off. A mention in a room must pass the
  checks of the room again.

#### Pins

- A pin has `kind`, `state` and `question`. So the panel can show the card of a
  question whose message is older than the loaded chat.
- "Answer" and "Review" open the card of the chat in the panel. "Show in chat"
  scrolls the chat to the message. It loads at most 20 pages to find it.
- The unpin of an approval request removes only the pin (section 5.10). The
  request stays open, so its card stays in the panel with no "Unpin".

#### Search of the turns

The filters run in the app, over all turns in the time window. A search for a
part of a text cannot use an index. So one database call reads at most 500
turns, newest first, with the index `machine_traces_agent`. The first call reads
100. A call of more than 40 ms makes the next one smaller, so turns with large
records do not hold the database. Each record of a
turn comes from an index on its trace. One request repeats the call until the
page is full, until no turn is left, or for 2 seconds. Other work of the app
can use the database between two calls.

Measured with one agent with 10,000 turns, 120,000 spans, 30,000 model calls,
20,000 HA calls and 20,000 messages:

| Query | Request | Longest database call |
|---|---|---|
| No filter, 50 turns | 4 ms | 3 ms |
| Type `message` or `trigger` | 3 ms | 2 ms |
| Type `schedule`, no match | 16 ms | 1 ms |
| Type `error`, no match | 62 ms | 3 ms |
| Text with one match, old | 122 ms | 8 ms |
| Text with no match | 133 ms | 9 ms |
| Text with no match, one day | 18 ms | 5 ms |
| Text, 500 of the turns with 4 HA requests of 62 kB each | 248 ms | 28 ms |

The names of the spans come from the index `machine_spans_search`. A span row is
large, so the search reads only the rows of the spans with an error, for their
status text. With 1,000 turns of 300 spans each, a text search with no match
takes 49 ms, and the longest database call is 24 ms. The first version read each
span row, and its longest call was 243 ms.

#### Timeline

- **App records.** An app record is a row below the span that made it. The
  record of a model call is on the span of the call, so its cost and tokens are
  the values of the app. A record with no span has its own row.
- **Text of the agent.** The names and the values of the spans show as text
  only: no Markdown, no link and no command. A control character or a direction
  character shows as its code, for example `⟨U+202E⟩`.
- **Sizes.** A value shows 400 characters, then at most 50,000 after "Show
  more". The timeline shows 200 rows, then 200 more for each click.
- **Wrong times.** The clock of the agent can be wrong. A span more than 1 hour
  from the records of the app does not stretch the timeline. Its bar is at the
  edge.
- **Reload.** The trace of a turn can hold many MiB. So a change event reloads
  the list of the turns, and the trace only when the row of its turn changed.
  The UI joins the events of one second for each list, and starts no reload
  while one runs. It stops the request of an old filter, and the app then stops
  that search before its next database call.
- **Open turn.** The turn that the operator picked stays open until they pick
  another one or close it, also when new turns push it out of the list.
- **Case of letters.** The search ignores the case of ASCII letters only: `über`
  does not find `ÜBER`. SQLite has no other rule, and a function for each row
  costs too much.

#### Calls outside a turn (TASK-252)

Code of the agent that runs outside a turn, for example a loop in a service,
can make many calls without `traceparent`. One agent made about 40,000 HA
calls of this kind in one hour. The trace panel shows them so:

- **Rows.** The first page of the turn list has `outside`: one entry for each
  UTC hour of the last 24 hours with such calls, in the window of the day
  filter. The panel shows each hour as the row "Outside a turn" between the
  turns, newest first. An hour sorts by its end. While older turns can come,
  an hour older than the last loaded turn waits for the next page. A search or
  a type filter hides the hours: they have no text and no type. The first
  turn opens by itself, never an hour.
- **Model calls.** An open hour shows its model calls as the records of a
  turn: model, tokens, cost, status and error, 50 for each page. The app has
  no prompt and no reply of such a call: the model messages come from the
  spans (section 5.11.2), and a call without a trace has no span.
- **HA calls.** The app groups the HA calls of the hour by tool and target, and
  sends 50 groups for each page, the largest group first. Each group has the
  count, the errors and denials, and the first and last time. The target comes
  from the request: the entity or entities, the statistic IDs, the path, or the
  service and its target. It is not the whole request: a history request also
  holds its times, so each call would be a group of its own. The target has at
  most 200 characters. No answer holds the rows themselves.
- **Cost.** The count of the hours runs only on the first page of the turn list.
  The group query of one hour with 40,000 HA calls takes about 60 ms.
- **Scope.** Each query has the agent of the route in its `WHERE` clause. A
  test proves that the untraced records of another agent never show.
- **The fix in the agent.** The panel says that such code can start its own
  turn: it sends a `traceparent` header with a new trace ID (section 5.11.4).

### 18.10 Brief, budget and files panels (TASK-210.23, TASK-210.14)

#### Files

The machine is hostile, and the app has the administrator socket of Incus. So
one rule holds: no path of the running machine ever becomes a path of the host.
The files of a version have a rule of their own (see "Files of a version").

- **Transport.** The app uses the SFTP call of the Incus API
  (`GET /1.0/instances/<name>/sftp`). SFTP is the file protocol of SSH. The
  server of this call runs inside the mount namespace of the machine: it has
  the file tree of the machine and no other. A link to `/` is the root of the
  machine. The name check of each other Incus call also applies here.
- **Why not the file call of Incus.** The call `/files` gives no type for a
  device or a named pipe, and it opens them. It also has no limit for a
  directory.
- **Why not the pool directory.** A link in that tree could lead to the host,
  and the running machine can change the tree between a check and a read.
- **Links.** The app follows each link itself, one part at a time, with at
  most 40 links. So the screen shows the real place, and the app knows the
  type of the target before it opens it.
- **Kernel files.** The app refuses `/proc` and `/sys`. Their files have no
  size, and a read of some of them waits or has an effect. SFTP gives no type of
  a file system. So the app does not know a kernel file system that root in the
  machine mounted at another place. Its files are those of the machine, and the
  limits end each read. A file that has content and gives the size 0 has no
  download: the app cannot know its end.
- **Names.** The file system of Linux has names of at most 255 bytes. A longer
  name is a fault of the protocol. The answer has the path of a directory one
  time, not in each entry.
- **Check, open, check.** The app reads the type, opens the file and reads the
  type of the open file again. The machine can exchange the file between the
  two. The second check then refuses a device. A named pipe blocks the open, and
  the time limit ends the request.
- **Limits.** 10 seconds for a view, 512 KiB of text, 2,000 entries, 256 KiB
  of names, and 256 MiB for a download. A directory listing resolves at most
  100 symbolic links within 2 seconds total, using only the time left before
  the view limit ends. Each agent has 3 places for views and 3 for downloads.
  All agents together have 8 and 8. So a long download stops no view. A request
  above the number fails at once. It does not wait for a hostile one.
- **Browser that goes away.** The HTTP server does not stop a request then. The
  app looks at the connection each 0.25 seconds and ends the read. A download
  also ends when the browser takes no byte for 30 seconds.
- **No lock.** A read takes no lock of the agent or of the machine. A step of
  the outer shell can stop the machine during a read. The read then fails.
- **Stop and restart (TASK-239).** An open SFTP session keeps the machine busy.
  A stop during a download took 31 s in place of 2 s on the VM: Incus killed
  the machine after 30 s. So each stop of the outer shell ends the open reads
  of that machine first, and refuses new reads until the stop is done
  (`Machines.stopping`). This covers the stop and the restart of the operator,
  the restart that loads the seccomp filter at a start (section 6), a revert
  and a removal. A read that the stop ended fails with `machine_not_running`
  and the state `stopping`.
  - **Stop count.** The app counts the stops of each agent that began. A read
    notes the count before its state check and compares it after the SFTP
    open. A stop can begin and end while the open waits: the stop does not
    know this read, so the read refuses itself. Without this, the read could
    hold the disk of the stopped machine during a restore or a start. On the VM, a stop during a download now takes
  1.4 s.
- **No start.** The app reads the state first. Incus mounts the disk of a
  machine that is off, so the app sends no file call for it.
- **Errors.** An error text of the SFTP server can have a file name. The app
  gives its own texts and logs none of them.

One risk stays. Incus 6.0 starts one process for the files of a machine. Old
versions of it open a named pipe with no time limit. When the machine
exchanges a file for a named pipe in the short time before the open, one thread
of that process stays until somebody writes to the pipe or the machine stops.
The thread belongs to the files of this one machine.

In the panel, nothing changes by itself. A change event reloads no file. The
operator picks a file or uses "Read again".

**Files of a version (TASK-293.18).** The operator can choose a version in the
panel. The app then reads the snapshot from its read-only mount of the pool
(`machine/snapshot_files.py`). So it works for a machine that is off. A stop of
the machine does not end the read. The limits, the places and the rules for links,
kernel files and special files are those of the running machine.

- The app resolves each link itself, as text, inside the version. It never gives a
  link to the kernel of the host.
- The app opens a path one part at a time, from the folder of the snapshot, with
  `O_NOFOLLOW`. A part that is a link ends the read. So no path leads out of the
  snapshot.
- The app gets the type of a file through an `O_PATH` handle. This handle does not
  open the file. The app then opens only a regular file or a directory, through the
  same handle. So a device or a named pipe never opens.
- Each read opens and closes its own handles, so a stopped request leaves none.

#### Brief

The brief is `operator_instructions` of the definition. A save makes a new
version of the definition.

- **Text that is not saved.** It stays in the memory of the page, outside the
  panel. A live update and a closed panel keep it. A reload of the page loses
  it.
- **Two tabs.** The draft holds the saved brief that the operator started from.
  A save sends the version check of the API. When the version is old, the
  panel reads the definition again and compares the brief. The same brief: it
  saves again over the new version, and the other change stays. Another brief:
  it asks. The operator sees the saved brief, then replaces it or discards the
  own text.

#### Budget

- **The number at the top** is the number at the composer: the spend and the
  reservations of the calls that run now. A line tells the reserved part.
- **The days and the sources** are the spend only, by the budget day of the
  meter. One read of the cost records gives all of them.
- **Sources.** One row for each model of the agent itself. The other cost
  records are the embeddings, and they have a row. So no row
  "other" is necessary, and the rows add up to the spend. The HA calls have a
  row with their number and no cost.
- **A budget below the spend** is permitted. A call that runs now ends, and the
  app records its cost. The app refuses each new model call until the next
  budget day or a higher budget. The panel says so before and after the save.
  This is also true for a turn that the operator started: the relay knows only
  the machine, so each call counts (`providers/relay.py`).
- **What stops the agent.** The meter refuses a call when the spend, the
  reservations and the estimate of the call are above the budget. The panel does
  not know the estimate. So its note shows when nothing is left after the spend
  and the reservations, also for the default budget. The budget of all machine
  agents together can stop the agent too. A higher budget of this one agent does
  not help then, so the note names that budget.
- **A save makes no version of the machine and no wake** (section 11.1).
- **An empty field** removes the own budget. The default of the settings then
  applies.
- **Two tabs.** The check is the one of the brief. The panel tells the new
  value, and the next Save replaces it.

### 18.11 State records, status panel and logs panel (TASK-210.9, TASK-210.25, TASK-210.24)

#### State records

A **state record** is one row for a start, a stop, a crash or an OOM kill of a
machine. (An **OOM kill** is a stop of a process by the kernel, because the
machine used all of its memory.)

- **One record for each change.** The app keeps a **mark** for each machine: the
  last state that it saw, with the start time of Incus. A look compares Incus
  with the mark and writes the difference. So an event that comes two times
  gives one record, and a change while the app was off gives its record at the
  next start. Two changes between two looks show as one stop and one start.
- **When the app looks:** after each lifecycle event of Incus, after each step
  of the app, and each 30 seconds.
- **The time.** The record has the time of the event. With no event, it has the
  range between the last look that saw the old state and this look. A look that
  waits for an event does not count.
- **The cause** is the operator, the app, a program on the host, the machine or
  unknown. The app knows its own steps. For another change, the event of Incus
  tells if somebody asked for it. A change while the app was off has the cause
  unknown. The app writes a step of the operator to the database before it runs.
  So a stop of the app during the step does not lose the cause.
- **The first look.** A machine that ran before the app had state records gets a
  mark and no record.
- **Crash.** A stop that nobody asked for is a crash. Incus gives the same event
  for a power-off inside the machine and for a fault of its first process. The
  app cannot tell them apart, so the text of the record names both.
- **OOM kills** come from the metrics of Incus, each 30 seconds. The count
  starts again with the machine. So an OOM kill in the last 30 seconds before a
  stop can have no record.
- **Retention.** The records go after 30 days, as the inbox items, and with a
  deleted agent.

#### The status of a machine

One function gives the status, and the status sensor and the panel both use it.
It reads three facts, in this order:

1. The mark says that the machine runs: the sensor shows `running` or `idle`.
   This is so also with a hold.
2. The machine is off and has a hold: `stopped`.
3. The machine is off after a crash, or its last start failed: `error`. The mark
   keeps the crash, so the status does not need the record of it.

A **failure** is the last step that failed. It ends when the machine reaches the
state of that step, whoever caused it. A failed stop ends when the machine is
off. A failed start or restart ends at the next start.

The link sends the status to Home Assistant only when its value changed. The
chat of a machine gives an event for each draft and each trace, and the link
sends nothing for them.

#### Stop, start and restart

- **The hold.** A stop by the operator writes a hold to the database before the
  step. The app does not start a machine with a hold: not for an inbox item, not
  at the start of the app, not after an update. A start or a restart by the
  operator ends the hold. When the operator turns the agent off, the hold ends
  too, so the switch of the agent starts the machine again.
- **A machine that runs with a hold.** A stop can fail, and a program on the host
  can start the machine. The hold stays. The panel says that the machine runs,
  and that it stays off after it stops.
- **Two requests.** While one request of the operator runs or waits for the lock,
  a second one gets `busy`. So two requests never give two restarts.
- **The inbox** keeps its items, and they wait. An item that the agent works on
  comes back after its lease ends. An invocation that waits for an answer ends
  at its own time limit.
- **A turn that runs** ends with the machine. The app closes its open messages.
- **The lock.** A step takes the lock of the agent, as a version, a revert and
  an update do. It waits 5 seconds for the lock, then the operator gets `busy`.
  So a stop never cuts a snapshot in two.
- **A machine that does not stop.** The request of the operator ends when the
  step starts. Incus gets 30 seconds for a clean stop, then it kills the
  machine. Other agents do not wait.

#### Status panel

- **One reader.** The panel and the visible idle chat share the state read. The
  panel asks each two seconds. The chat asks each ten seconds. It links to
  Status when commands still run. Neither starts the machine.
- **The state, the CPU, the memory and the disk** come from Incus and the kernel
  of the host. The machine cannot change them. CPU is a rate from two reads. A
  gauge shows its limit, or "no limit".
- **The disk use** comes from the btrfs quota. When the app cannot see the quota,
  it takes the use and the total of the root disk from the state in Incus. Without
  both, the use is not known.
- **Invalid PID.** Incus gives this error for a moment while a machine stops.
  The panel then shows the state "Stopping".
- **Processes and ports** come from one fixed Python command in the machine.
  It reads `/proc` and gives socket and description lookups half a second.
  The app checks the answer as untrusted data. It limits the read to four
  seconds, 8 MiB and 5000 processes. It limits only the system group to
  400 processes. If the command fails, the app tries a flat list through
  SFTP (section 18.10), with its own four seconds and 400 processes.
- **Health of a port** is only: a program listens there. The app sends no
  request to it.

A **control group** is a set of processes that the kernel tracks together.
The reader takes the last service name in `/proc/PID/cgroup` at any depth.
It treats the oldest child of PID 1 in the agent unit as its leader. A new session or a double fork
keeps the group. Each child of the agent program starts a row. Its descendants
in the same group contribute their CPU and memory. The supervisor can adopt
a detached child. It then has a row of its own. A tmux server has one row for
all its sessions. A shell comment can supply the title only while the shell
still has it in its arguments. The panel falls back to the current command.

The page folds a service only when the image list has its name or its
template name. For example, `worker@1.service` can use `worker@.service`.
Other services include temporary units and packages installed later.
The list cannot tell who installed them. The app matches the socket number in the TCP
table to links in `/proc/PID/fd`. A declared port stays visible even when
the owner is unknown or nothing listens. The state of a service means that
its group has live processes. It does not prove that the service works.
The closed Machine details section holds system processes, image data and
state changes. History holds the current definition after the versions.

Without the image list, the page groups all other
services by name and marks their origin unknown. Without the agent service
name, it does not guess which service runs the agent. Stop is unavailable
in that case. A service can restart after a signal. The page offers Stop
only for individual command trees. A detached child of PID 1 stays
visible without Stop. If the main worker no longer matches its arguments,
the page explains why Stop is unavailable.

After confirmation the app records the command ID and start time and reads
the tree again. It runs a fixed Python 3 command inside the machine. A
**pidfd** is a file descriptor that identifies one process even if its
number gets used again. The stop command checks the root, its parent,
group and start time. It finds the current children and opens descriptors.
A child that already ended needs no signal. The command sends TERM, waits
one second and looks again before KILL. It keeps the descriptors for
children that lost their parent. A child that escapes both reads can survive. The machine can replace Python or change its own data.
The app limits time and output and never treats the result as host data.

#### Logs panel

The **journal** is the log of systemd: the output of each service of the
machine, also of the agent.

- **Decision: the app reads the journal when a panel asks, and stores
  nothing.** A store in the app needs a reader for each machine all the time, a
  limit for each machine, and its own retention. A machine that writes without
  end would fill it. The journal is in the machine, below the limits of the
  machine, and systemd removes the old lines.
- **Place of the journal.** The image sets no place, so the default of Debian
  applies. With the directory `/var/log/journal`, the journal is on the disk of
  the machine and stays after a restart. Without it, the journal is in the memory
  of the machine and a restart loses it. `test_the_operator_reads_the_journal`
  checks on a real machine that the directory exists.
- **The cost:** a machine that is off has no log in the panel. The state records
  and the versions stay readable. A revert also brings back the old journal, when
  it is on the disk.
- **Retention.** The app shows no line older than the retention of the traces.
  The limits of the machine limit the rest. The journal goes with the machine.
- **The command** is `journalctl`, with fixed arguments. Only the level, the
  number of days, the place and the name of a service change, and the allowlist
  checks each. For the notice of an agent that does not start (section 18.8), it also
  asks for the lines of systemd about the service. No shell runs for the log. (The terminal panel of section 18.17
  is a separate check.) The app never uses `record-output` of Incus: it
  would write the output to the disk of the host with no limit.
- **Root in the machine can replace `journalctl`.** So the answer is text that
  nobody checked. The limits are 500 lines, 1 MiB, 4,000 characters for a line,
  10 seconds, and 3 reads for each agent (8 for all). At a limit, the app closes
  the connection, and Incus ends the program. The app takes only the fields that
  it knows. Each field has one type and one range, and the app drops a line with
  another value. So a bad line never hides the others.
- **Levels.** The agent writes the level before each line (`<4>` is a warning),
  and the journal keeps it.
- **An older agent.** The agent is a part of the machine. An agent from before
  TASK-210.24 writes no level, so each of its lines has the level info.
- **A quiet agent.** A healthy agent with no work writes no line. So the source
  `agent` can be empty.
- **Follow.** The panel asks each 2.5 seconds for the lines after the last one.
  When the operator scrolls up, it stops asking, so no line moves. When the
  machine writes faster than the panel reads, the panel shows the newest lines
  and says so.

No process command and no log line goes to a log, to the database or to an
error of the app. Only the operator reads them.

### 18.12 Skills panel (TASK-210.29)

The panel shows two groups (TASK-297.1):

- **Skills of the template**: the skills in the image of the agent, from its manifest
  (section 3.5.1). Each has a switch. A switch saves `machine.template` at once. The
  group is not there for an image with no manifest.
- **Installed**: the skills of the definition, in their order. The operator adds a
  skill, switches it on or off, and removes it. The rules below are for this group.

The **Settings panel** (`/settings`) shows a control for each setting of the manifest. A
switch and a list save at once and show the new value while the save runs. The panel
shows when the save finishes. A text and a number have a Save button. An empty field
takes the choice away, so the default applies. A save makes its change on the newest
definition, so it keeps the changes of another person.

- **Only the operator changes the skills.** Each change is a save of the
  definition through `PUT api/agents/{id}`. The channel has no route for it,
  and no harness request has a kind for it.
- **Add** is one step or two. A skill of the shared library needs only a new
  definition. A skill from GitHub first goes into the shared library, with the
  preview of the finder (design section 13.7). Then the panel adds it to the
  agent. When one step fails, the panel names it. When only the second step
  failed, "Try again" repeats only that step.
- **Off** keeps the skill in the definition with `enabled: false`. The skill
  is in no file of `/hagent` (section 3.6).
- **The bin** removes the skill from the definition of this agent. The shared
  library keeps it.
- **Two changes at the same time.** The panel never saves the list that it
  shows. It makes the change on the newest definition and names its version.
  After `version_conflict`, it reads the definition again and makes the same
  change on it, at most 3 times. The changes of one agent run one after the
  other.
- **No effect, no version.** When the newest definition already has the state
  that the operator wants, the panel saves nothing.
- **Undo** puts the skill back with its version and its switch. Its place is
  after the nearest skill that stood before it. Undo is a new change, not a
  restore of an old version, so each later change stays. The page keeps the
  removals in its memory. A closed panel keeps them, and a reload of the page
  loses them.
- **A skill that the library does not have** shows as "Missing". The app
  refuses to delete a shared skill that a live agent names, also when the skill
  is off. A restore of an old definition version can still bring back the name
  of a deleted skill.
- **Version and wake.** Each change saves a version of the machine and wakes the
  agent (section 11.1), also the removal of a skill that was off.
- **The app ships no skills** since TASK-255.4. The finder searches the
  installed skills and GitHub.

The panel does not show a skill that the app left out of `/hagent` because of the
size limit or an unsafe path. Only `skills.json` shows that (section 3.6).

### 18.13 No tab strip: versions and report panels (TASK-231.10)

The machine agent screen has no "Chat · Code · Report" tab strip, as on the
design board of the machine chat. Two panels take the place of the tabs:

- `/versions`: the disk use of the versions and
  one row for each version, with Revert, Export and Delete. A row wraps its
  actions below its text on a narrow panel.
- `/report`: the totals of the last 24 hours, the cost of each day, the
  machine records, the web requests and the runs. A run opens its full trace
  page, because the report is in a panel of the chat.

The old addresses stay valid. `/agents/<id>/code` opens the chat with
`?view=versions`, and `/agents/<id>/report` opens it with `?view=report`. A
`?trace=<id>` of an old report address opens the trace page of that
invocation.

### 18.14 Permissions, subscriptions and outputs panels (TASK-210.28)

#### Permissions

The /permissions panel shows the HA scope, the services, the rights on the
automations, the models, the peer agents and the egress allowlist. The operator
edits them in the panel (operator decision of
2026-12-11). This decision overrides the general rule of no edit forms for
definitions, for this panel only.

- Each edit saves the full definition with `PUT api/agents/{id}` and the
  version that the panel read (`changeDefinition.ts`). So each saved edit is
  one version. The operator can revert it in /versions. The app checks each
  save as any other save. A save that the app refuses makes no version.
- The agent never takes part. The channel has no route that writes the
  definition (`test_machine_requests.py`, `test_machine_egress_shell.py`).
- A scope change reaches the machine as any definition change: the channel
  applies it at once, `/hagent/permissions.json` shows it, and a
  `definition_changed` wake follows (section 3.6). A call outside the new
  scope never reaches HA (`test_machine_permissions.py`).
- The network part has one switch for the standard list (section 10.1), a fold with its
  hosts and a link to the setting. Each own host has its own row.
- A host change reaches the egress proxy at once. The proxy closes the open
  connections to a removed host (section 10.6, `test_machine_egress.py`).

**HA rows.** `tools.ha` of the definition has a `read` scope, a `control`
scope, `services` (`any` and `allow`) and `admin`. The panel shows one row for
each target of the two scopes, and one for each input. `haAccess.ts` gives each
entity row its real access with the rules of `agent_scope` (`tools/scope.py`):

| Access | Source |
|---|---|
| Control | a target of `control` holds the entity: the entity, its domain, a device, area, floor or label, or `all` |
| Read | a target of `read` or `control` holds the entity, or an input does, while the agent has a read or a control target |
| none | each other entity. With no target, the inputs give no Read |

`admin` gives each entity. The panel then shows one row and changes nothing.

A row with Control from another target shows it, for example "Control (via
lock)". It has no switch, because Read would change nothing. A Control row
shows the listed services when "Any service" is off. The panel reads the
members of a device, an area, a floor and a label from the HA catalogue. A
label holds the entities, the devices and the areas with the label, as in the
app. The catalogue has no hidden flag and no entity category, so a group can
hold more entities in the panel than in the app. That gives a refusal or a
Control row too many, never a row with too little access. The app check stays
the final check.

A definition with a device, an area, a floor or a label in a scope, or a
device in the inputs, needs the catalogue for its rows. While the catalogue
loads, after it fails, or while it is stale, the panel says so and keeps the
HA edits off. A definition with no such target does not wait.

A change gives or takes access only for the row that the operator changed.
The panel refuses each change that cannot keep to that rule, with a reason,
and saves nothing:

- A switch moves the name between `read` and `control`.
- Read of a name that keeps Control through another target is refused. A bin
  that would leave Read or Control of an entity through another target is
  refused too.
- Add of an entity or a domain that the agent already has (for example
  through `all`) is refused with the source.
- At "no target", the first new row clears `inputs.entities` and
  `inputs.devices`. Kept inputs would get Read with the new target.
- When the last target goes, the inputs go into the `read` scope, so that they
  keep Read. With no input either, the services go too: the app refuses
  services with no target. A dialog names the effect before the save.

A test checks each change of each sample definition against a table that
follows `agent_scope`, not against `haRows` (`haAccess.test.ts`).

**Services** (TASK-248.3). The section "Services" shows which services the
agent can call. It has these parts:

- The check box "Any service" (`services.any`). It never covers the indirect
  services: scripts, automations, scenes and other services that run other
  actions. A dialog asks before the operator turns it off. The dialog names
  the services that stay.
- The list of allowed services (`services.allow`). Each row has a bin. An
  indirect service says that "Any service" does not cover it.
- "Add a service": `domain.service`, or `domain.*` for a domain with direct
  services. The box suggests the services of the HA catalogue.
- A line when the agent can call no service, or when "Any service" has no
  effect because no Control row exists.

The section needs a Read or a Control target: with none, its controls are off.
The first Control target changes what the services mean. So the panel asks
first. The dialog says that "Any service" now counts, and offers to turn it
off. It also says that a read data service on a Read row then needs a listed
name. With `admin`, the section says "Admin: each service."

**Automations** (TASK-290). The section has one switch for each right: View, Run each
automation, Propose, and Change with no question. A list holds the named
automations that the agent may run. The text says that HA runs an automation with
full rights, and that the content can hold private data. Change with no question asks
for a confirmation that names the effect. While it is on, the section shows a warning.

**Models.** A machine agent has no list of allowed models of its own. The
panel shows `machine.allowed_models` of the type settings with no edit, and
links to Settings > Machine agents > Models. The read-only list
shows each model key, its availability or the cause of a refusal, and
any effort cap. The program can supply its own composer options (the default agent
does, section 5.7.7).

**Peer agents.** The panel edits `peers.send_to` and `peers.accept_from`.
A save applies only the added and the removed IDs to the newest list, so an
edit in another tab stays. The checklist also shows each ID of the list that
no live agent has, with "(deleted)", so the operator can remove it. The
peer check of a message to the machine reads `accept_from` now. Since
TASK-210.6, `send_to` limits the A2A calls of the agent (section 5.5).

#### Subscriptions

The /subscriptions panel shows one row for each trigger of the agent: an
icon, the kind, the text, the last wake, the wakes of the last 24 hours and a
switch. The routes are in `docs/api.md`, "Subscriptions of a machine agent".

- The switch sets the trigger off in the scheduler. A time trigger then has
  no job. An event trigger has no HA subscription, so the app gets no HA event
  for it. The agent gets no wake until the operator turns it on again
  (`test_machine_subscriptions.py`).
- The switch makes no definition version. The scheduler holds the state of a
  trigger. `subscriptions.json` shows the change at most 60 s later.
- The line "Inbox" names the inbox that gets the next items of the trigger
  (TASK-266.2, section 5.7.6). It shows `default` for a trigger with no name, and
  "Change" opens a field; an empty field means `default`. It makes no
  definition version. A one-run
  trigger keeps its time.
- A row says why the agent got no wake from an event trigger, as the Triggers
  view does (TASK-233): HA refused the event type, the scope does not permit
  the event, or the app did not know the HA registries. A paused row shows no
  old reason.
- Operator messages and the wakes of the app need no trigger, so they have no
  row. The HA WebSocket subscriptions that the agent opens on
  the channel (section 5.2) have no row either. They live only as long as
  their connection, so the app has no record to pause.
- In this version, nothing in the machine can create a trigger (section 5.9).
  So the panel shows only the triggers that the app has from other paths.
- Peer messages and webhook ports wake the agent with no trigger. Since
  TASK-210.44, the panel shows them in two more lists, as status rows with no
  switch. "Peer messages" has one row for each agent in `peers.accept_from`:
  its name, how a message arrives (A2A on the `a2a` port, or an inbox item),
  the last message and the messages of the last 24 hours. Both cover only the
  last 24 hours: a row with no message in that time shows "none in 24 h".
  Two grouped queries, bound to the window, read the counts of all peers, and
  one reads the calls of all webhook ports. A row of an agent
  that cannot send now says why: the sender does not list this agent in
  `peers.send_to`, an agent is off, or the sender no longer exists. The count is the count of the
  hourly limit of the pair. "Webhooks" has one row for each `webhook` port:
  its methods, its path prefix, its opt-in state and its forwarded calls.
  The peer lists stay on /permissions, and the opt-in switch stays on
  /status. So these lists have no switch.

#### Outputs

The /outputs panel shows one card for each managed device of the agent, with
its entities. The card "Entities without a device" follows: the managed
outputs with no device, then the HA entities of the definition field
`outputs`. The cards "Entities the agent changed" (TASK-245) and "Notes the agent
changed" (TASK-291) come last. Each
card is collapsed at first. Its header shows the name and the count of
entities. Each row has the name, the entity ID, the state and its time. The
state of an entity that the agent does not own comes from the HA catalogue.

The managed inputs of a device are below its outputs, with the title "Inputs"
(TASK-271). Each row has the name, the entity ID, the value, and the time and
the person of the last change. A button shows "pressed" or "not pressed". A row
has no control and no history: a person changes an input in HA.

A press on a row opens its history directly below the row. A second press
or Close closes it. One row is open at a time.

- A managed output with a numeric value shows a chart. Each point links to
  the invocation that wrote it. Another managed output shows a timeline of
  its last 10 changes. The panel does not show the full list of writes.
- The values of each unit have their own chart, the newest unit first
  (TASK-282). The title of the chart names the unit. The line has a gap where the
  output had another unit. The app did not record the unit of the writes from
  before TASK-282, so their chart has the title "Values with no recorded unit".
- An entity of `outputs` and a row of "Entities the agent changed" show
  the calls of the agent to it, 10 for each page: the service, a short
  text of the data, the time, the result and the HA context ID.

"Entities the agent changed" lists the targets of the HA service calls and
admin changes of the agent in the last 7 days
(`GET api/agents/{id}/outputs/changed`). A call of a program in testing
mode (section 20.6) reaches no HA entity. The app reads it from the testing
output and marks it "would change". The code-agent Outputs tab shows the
same card.

"Notes the agent changed" lists each change of a note with the text before and after
(TASK-291, section 5.19). When the note has a third text now, the row shows it too. A
button puts the old text back. The row has no button when the change failed, when HA has
the old text already, or when the app cannot read the notes now.

Below the cards, the section "Limits" edits `guardrails.max_output_changes`
through `changeDefinition.ts` (TASK-241.5). It also shows
`guardrails.max_outputs` with the current count of managed outputs and inputs,
`guardrails.output_keys` and `guardrails.output_platforms` read-only.

### 18.15 Build notes of TASK-210.42 (undo of a decision)

The spec was silent on these points. The build chose the simplest safe
option for each one:

- **The parts of a grant.** The app compares the grant version V with the
  version V-1 before it. An approval changes only the level, the scope
  entities and domains, `inputs.entities` and the services list
  (section 5.10). So these are the parts. `decision.granted` names the
  request parts, not the definition entries, so the app does not use it.
- **A part that came back.** The operator can remove a part and add it
  again later. The part is then not from the grant any more, and the undo
  keeps it.
- **A later grant.** A later grant of another request that names the same
  entity, domain or service keeps the part. A later grant at the same or a
  higher level keeps the level. A later grant that `without_held` reduced
  can name a part that its version did not add. The undo keeps such a part
  too, because the operator approved it twice.
- **The level.** A rise of the level opens the whole scope. The operator
  can add a target after the rise. A lower level would then take control
  of that target away. The check finds this, and the undo keeps the level.
  The kept entry names the first such entity. The parts that the rise
  opened stay open until the operator changes the level in /permissions.
- **An empty services list.** At `control`, an empty list permits each
  direct service. An undo that removes the last entry would give more
  access than now. So the app keeps the services of the grant, says why,
  and still takes back the other parts. This also applies to a grant that
  narrowed an empty list. The operator can change the list in the
  definition. Each entry changes the meaning of the other entries, so the
  app keeps all services of the grant or none.
- **Order of the fallbacks.** The app first tries the full undo. Then it
  keeps the level. Then it also keeps the services. When the result still
  breaks a rule, the undo fails.
- **No version.** When nothing of the grant is left, or the approval made
  no version, the undo saves no version. `undos[].version` is then `null`.
  The request still opens again or becomes `revoked`.
- **After the expiry.** A grant undo is a safety action, so it works
  after the expiry. The request cannot open again, and `expired` has a
  `null` grant. So the new state `revoked` marks it. The undone decision
  stays in `decision`.
- **The same request again.** After a denial, the agent can ask again. An
  open request with the same `ha` then exists, and two open requests with
  the same content are not allowed. So the request does not open again: an
  undo of a grant gives `revoked`, and an undo of a denial fails.
- **The limits.** A request that opens again does not count against the
  10 open requests. The limits only stop a runaway of the agent.
- **The inbox.** An undo puts no `request_decision` item. A grant undo
  gives the `definition_changed` wake. A request that opens again gets a
  new `request_decision` item when the operator decides it again.
- **The UI.** The result line of a decided card shows Undo, as on the
  board. A denial after its expiry has no Undo. A card with an undo shows
  what the last undo took back and kept. The app decides what to take
  back. The card only shows the result.
- **Services by pairs (review B1).** At `read`, `READ_ALLOWLIST` permits a
  data-only service on each read entity, and a services list does not limit
  it. At `control`, the list limits the read path too. So a level that goes
  back to `read` can open such a service on an input that a later grant
  added. The check compares each pair of a service and an entity by the
  rules of `check_service_call`. It needs the registry snapshot for the
  response-only flag of each service, so without it the undo fails with
  `ha_unavailable`.
- **Later grants by entity (review I1).** A later grant can rest on a part
  of this grant: a domain of this grant covers the entity of the later
  grant. So the undo keeps each part that an entity of a later grant
  needs, and the check refuses a result that takes such an entity away.
- **The order of grants (review m3).** The definition version orders the
  grants, not the time of the decision. A grant without a version counts by the
  version that it saw (`seen_version`, TASK-260). An old row does not have this
  value and counts as later; to keep its parts is safe.
- **The decision token (review m1, second review m1).** The body names
  the `decision.at` of the decision that the operator saw. Each decision
  writes a new `at` with microseconds, a denial too. So an undo from an old
  tab cannot undo a newer decision, also not a second denial. The app reads
  the path (grant or denial) from the row, and each transaction checks the
  token again.

### 18.16 Build notes of TASK-210.6: ports and A2A

**Modules.** `ports.py` (declarations and opt-in rows), `ui.py` (the
`/ports` service), `port_proxy.py` (the HTTP forward to a port socket),
`a2a.py` (`/agents` and `/a2a/...`), `hooks.py` (`/hooks/...`) and
`origins.py` (the sandbox origins). The migration `machine_ports` adds
`machine_ports.methods`, `machine_port_optins` and `machine_port_calls`.

**The port socket.** The real Incus test on the VM showed the socket of a
port device with owner `uid=0`, `gid=0` and mode `644`. Incus makes it as root
of the host. Root in the machine is an unprivileged user of the host. So the
machine cannot connect to the socket, also through its read-only view at
`/hagent/ipc`. The machine cannot use the host side of its own port. Another
user of the host cannot connect either: a connection needs the write permission
of the socket. Only root of the host can connect.

The app runs as root in its container, so it connects. If a later version runs
the app as another user, the allowlist must permit the `uid`, `gid` and
`mode` fields of the device, set to that user.

**The forward.** The app reads the body of a request in full: 1 MiB for a
webhook, 4 MiB for A2A, 8 MiB for a `ui` or `api` port. The port gets the
request without `Cookie`, the hop-by-hop headers, the `Forwarded` headers and
each `Hagent-*` or `X-Hagent-*` header, with `Host: 127.0.0.1:<port>` and
`Accept-Encoding: identity`. The answer streams back with the headers of an allow
list (below). A read can wait
300 s between two parts, so a `ui` page can hold an SSE stream open.

**The headers of each forward (TASK-292.14).** One function builds the headers of
the webhook, A2A, `/apis` and page forwards (`port_proxy.forward`). A caller names
one of four rules and cannot give headers of its own choice.

- *The request.* A service names its own headers, for example the one of its
  signature. So the app cannot list them. Each header passes, except the ones that
  the paragraph above names, `Expect`, and each one that only a proxy may set: who the
  client is, how it came and who signed in. A port never gets them, also not from a
  trusted proxy. A rule for the names finds them (`_FROM_PROXY`), for example
  `X-Forwarded-*` and each name that ends with `-IP`.
- *The encoding of the body.* The app unpacks an encoding that aiohttp knows, and then
  this encoding does not pass. A body with another one goes on as it came, with its
  `Content-Encoding`. An A2A message has none, because the app writes its body again.
- *The answer.* Only the headers of an allow list pass. The list holds the headers
  that describe an answer, for example `Content-Type`, `ETag`, `Vary` and
  `Retry-After`. It also holds each name that starts with `X-`, `HX-`, `A2A-`,
  `MCP-`, `RateLimit` or `Access-Control-`. A webhook answer has the short list
  below. An `/apis` answer also keeps `Link`. A page can also send the headers that
  isolate it (`Cross-Origin-Opener-Policy` and its like).
- *Never.* `Strict-Transport-Security`, `Set-Cookie`, `Clear-Site-Data`, `Alt-Svc`
  and `Refresh` do not pass. A browser keeps the first two for the host name, for
  all ports, so they would act on the UI. Some `X-` names do not pass either: the
  ones that a web server in front of the app obeys (`X-Accel-Redirect`,
  `X-Sendfile`), and `X-DNS-Prefetch-Control`.
- *`Location`.* An A2A answer has none, because no A2A operation has a redirect.
  `/apis` changes it to the channel path. A webhook answer keeps a path of the same
  origin. A page keeps it: a script of the page can open each address too.
- *Compression.* Each forward asks for an answer with no compression. So a limit
  and a record count the bytes that the caller reads.

**A2A checks.** The peer rules of design section 7.7 apply with two changes for
a machine sender. A machine agent has no tool groups, so the check of the
`peer` group does not apply to it (`peers/rules.py`). The router runs the same
rule again when a queued peer message of a machine starts. The channel counts
no depth: the peer block of the message has depth 1. The hourly limit of the
pair counts the peer invocations of the receiver from the sender and the A2A
sends that the channel forwarded to an `a2a` port (`machine_port_calls`,
`counted`). One lock covers the count and the send.

**A2A receivers.**

- A machine receiver with an `a2a` port gets the card, `SendMessage`,
  `SendStreamingMessage`, `GetTask` and `CancelTask` on the port. Other
  methods (for example `tasks/<id>:subscribe` and the push configs) answer
  `not_supported`. Before the forward of a send or a stream, after the rate
  check, the app asks the port for its card. When the port does not answer,
  the app starts the machine and asks again each second, for at most 60 s.
  Then the call fails with `machine_busy`. The card, a get and a cancel never
  start a machine: when the port does not answer, they fail at once with
  `machine_busy`. These reads have no hourly limit, so they must cost nothing.
- The body of a send or a stream follows the body rules of the channel
  (`bodies.read_json`, section 4.2). The `Hold` of the request counts its
  bytes. A body has at most 4 MiB and 100,000 values. A body above 16 KiB
  parses off the event loop, and a body that stops for 30 s ends. A refusal
  has the A2A error shape. The body that goes to the port is written again
  off the event loop.
- The task ID of a get or a cancel cannot be `.` or `..` (`not_supported`).
  The path goes to the port as the sender wrote it, encoded: no URL library
  makes another path of it.
- The card keeps the fields of the agent. The app puts one interface in
  `supportedInterfaces` (HTTP+JSON, version 1.0, the channel address) and
  removes `additionalInterfaces` and `signatures`: a signature no longer holds
  after the change.
- A machine agent with no
  `a2a` port gets `SendMessage` as a peer invocation. The answer is
  `{"task": {"id": <invocation>, "contextId": <invocation>, "status":
  {"state": "TASK_STATE_SUBMITTED"}}}`. The receiver gets an inbox item
  of the kind `peer`.
- A peer message that comes through the peer service to a machine agent with an
  `a2a` port arrives as A2A `SendMessage` on the port (TASK-210.44, below).

**A2A errors.** `a2a-sdk` 1.4.1 builds an error of the HTTP+JSON binding as
`{"error": {"code": <HTTP status>, "status": <gRPC status>, "message": ...,
"details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason":
<A2A reason>, "domain": "a2a-protocol.org", "metadata": {...}}]}}`. Its REST
client reads the first `ErrorInfo`. It maps a known `reason` to an A2A error
and keeps `metadata` as the data of the error. An unknown reason gives a
generic client error. So the channel always sends a known reason, and puts
the hagent code in `metadata.hagent_code`. The media type is
`application/a2a+json`.

| hagent code | HTTP | gRPC status | A2A reason |
|---|---|---|---|
| `peer_not_allowed`, `peer_not_accepted` | 403 | `PERMISSION_DENIED` | `INVALID_REQUEST` |
| `peer_not_found` | 404 | `NOT_FOUND` | `INVALID_REQUEST` |
| `peer_off` | 409 | `FAILED_PRECONDITION` | `INVALID_REQUEST` |
| `peer_rate_limit` | 429 | `RESOURCE_EXHAUSTED` | `INVALID_REQUEST` |
| `bad_request`, `too_large` | 400, 413 | `INVALID_ARGUMENT` | `INVALID_PARAMS` |
| `not_supported` | 400 | `FAILED_PRECONDITION` | `UNSUPPORTED_OPERATION` |
| `machine_busy`, `unavailable` | 503 | `UNAVAILABLE` | `INTERNAL_ERROR` |
| other | 502 | `INTERNAL` | `INTERNAL_ERROR` |

**Webhooks.** The opt-in row keeps the port, the methods and the path prefix.
The management route takes them in its body and refuses a decision for a
declaration that changed (`conflict`). So the agent cannot change the port
between the read of the operator and the switch. The rate of 60 calls in 60 s
is in memory: a restart of the app starts it again. A call that the opt-in,
the method, the path or the rate refuses has no record, so that a caller on
the network cannot fill the table. A call without the secret of the port has a record,
with a limit (section 8). The agent retention deletes old records.

After the review of TASK-210.6:

- A port that leaves the mode `webhook` loses its opt-in. A later `webhook`
  declaration needs a new decision, also when it is the same as before.
- A webhook answer is on the origin of the UI. So it keeps only
  `Content-Type`, `Content-Encoding`, `Cache-Control`, `ETag`,
  `Last-Modified`, `Retry-After`, `Allow` and `Location`, and `Location` only
  as a path of the same origin (`/x`, not `//host` or a full address).
- A port has at most 16 open calls (429), and a call ends after 60 s (502
  with `port_down` when no answer came). The 60 s cover the read of the body
  too: a body that does not end in time gets 408 (`timeout`). After the body, the
  app reads the port, the decision and the agent again. When the port is off or its
  secret changed, the call gets 404 and does not reach the machine.
- The webhook route refuses (403) a request whose `Origin` has a port of the
  sandbox origin range: a page of a `ui` port must not call a webhook from the
  browser of the operator (section 8).
- The webhook route refuses (403) a request with `Sec-Fetch-Mode: navigate`
  (third review, M1). A navigation carries no `Origin`, so the check above
  does not see it. A webhook is for programs, so a navigation of a browser
  never needs it.

After the second review of TASK-210.6, for each forward:

- A `ui` or `api` answer has only the policy of the app. It loses each
  policy, report, `Refresh` and `Link` header of the machine (third review,
  I1).
- A request body of a `ui` or `api` port has 60 s in total (third review,
  I2).
- A request header whose name has a `_` does not pass. A WSGI server reads
  `Hagent_Sender` as `Hagent-Sender`. nginx drops such names too.
- When an answer of a port ends early, the app closes the connection of the
  client. So the client does not wait for the rest, and does not read the
  next answer as a part of this one.

**Tests.** `test_machine_ports.py` (declarations, devices, the allowlist,
webhooks and the sandbox origin), `test_machine_a2a.py` (the checks, the
forward, the peer messages and the errors) and the Incus tests of TASK-210.6
in `test_machine_incus.py`. A refused A2A call reaches no port, starts no
invocation, puts no inbox item and makes no record.

**Peer messages of the peer tools on the `a2a` port (TASK-210.44).** The peer
service sends such a message (`peers/service.py`). Each agent is a machine
agent since TASK-255 and sends with A2A, so no sender uses this path now. The
path:

1. The peer service runs the checks of design section 7.7: the peer group of
   the sender, both peer lists, the depth and the hourly limit of the pair. A
   refused message submits nothing. It reaches no port and no inbox, starts no
   machine and makes no record.
2. The router puts the peer invocation in the lane of the receiver. When the
   invocation starts, the router checks the link again.
3. The machine harness asks for the `a2a` port of the receiver. With no port,
   the message is an inbox item of the kind `peer`, as before. When the
   operator stopped the machine (`held`), the message is an inbox item too,
   at once: no start and no call to the port.
4. With a port, the harness calls `A2a.deliver`. The message takes its place
   behind the earlier messages of the same sender to the same receiver. Then
   `deliver` frees the lane, so a wait never holds the lane, and waits for
   its turn. So the messages of one sender reach the port in their order, one
   at a time. The messages of other senders do not wait.
5. `deliver` reads both agents again and checks the sender and both peer
   lists. Then it starts the machine only as a send does (`_ready`: wait at
   most 60 s for the port). After the start it checks both lists again: the
   start can take 60 s, and the link must still hold at the send.
6. The port gets `POST /message:send` with `Hagent-Sender: <sender ID>`. The
   body is a `SendMessageRequest`: `messageId` is the invocation ID, `role`
   is `ROLE_USER`, one text part, `metadata["hagent.sender"]` with the ID and
   the name of the sender, and `configuration.returnImmediately: true`. So
   the app does not wait for the turn of the receiver.
7. A 2xx answer ends the invocation with `ok` and the path `machine`. The
   result keeps only the ID and the state of the task of the receiver:
   `{"a2a": {"id": ..., "state": ...}}`. The machine is not trusted, so the
   app keeps no other part of the answer.
8. A port that does not answer ends the invocation with `machine_busy`.
   Another status ends it with `upstream_error`. The message then does not go
   to the inbox, so that it never arrives two times.

Rules:

- The sender comes from the peer block of the invocation. Only the app writes
  that block: the peer service and the A2A route. A link command, a follow-up
  and the management API cannot submit the source `peer`.
- The record of the call (`machine_port_calls`, kind `a2a`) has `counted = 0`.
  The invocation row already counts for the hourly limit of the pair, so the
  record does not count again.
- An answer over 1 MiB, or a status that is not 2xx, gives
  `upstream_error`. The task ID is cut to 200 characters and the state to 64.
- Tests: `test_machine_peer_port.py`. The send reaches the port with the
  header and the metadata, and makes no inbox item. A receiver with no port
  gets an inbox item, and so does a machine that the operator stopped, with
  no start. A message that the peer lists or the hourly limit refuse reaches
  no port and no inbox, starts no machine and makes no record. A link cut
  while the message waits, before the start of the machine or during it,
  reaches no port, and a cut before the start starts no machine. A port that
  does not answer gives `machine_busy` and no inbox item, after one start. A
  500 answer and an answer over 1 MiB give `upstream_error`. Long fields are
  cut. A slow port does not hold the lane for another sender, and the
  messages of one sender keep their order. Each of these rules fails a test
  when a mutation removes it (fix round of the TASK-210.44 review).

**Items closed with no build (TASK-210.44).**

- **WebSocket upgrades on `ui` and `api` ports.** Not built. A page can hold
  a stream open with SSE (server-sent events): a read waits 300 s between two
  parts. A WebSocket upgrade is a `GET`, so the Origin check of section 8 does
  not apply to it now. A page of another site in the browser of the operator
  could then open a socket to the port (cross-site WebSocket hijacking). A
  build needs these rules first: an `Origin` equal to the sandbox origin of
  the agent (no `Origin` is a refusal), the admission and the `Host` check, a
  place of the gate for the life of the socket, a limit on frame size and
  idle time, no cookies and no policy headers of the machine. That is a new
  surface for a review, and no agent needs it now.
- **`description` in `GET /agents`.** Closed. The definition has no
  description field. The channel must not fill it from `instructions` or
  `operator_instructions`: that would send the prompt text of an agent to a
  peer machine, which is not trusted. The value stays `null`.
- **The webhook rate in memory.** Closed. A restart of the app starts the
  count of 60 calls in 60 s again, so one restart lets at most 60 more calls
  pass in that minute. A caller on the network cannot make the app restart.
  The budget of the receiver and the 1 MiB body limit still apply, and the
  record of each call stays. So the reset is not a real risk. A count in the
  database would add a write for each call, also for refused calls.

### 18.17 Terminal panel (TASK-258)

The `/terminal` panel (aliases `/shell` and `/console`) gives the operator a
shell in the running machine of the agent. A **PTY** is a pseudo-terminal: a
device that makes a program act as if a person types at a real terminal.

- **Decision: the operator gets a root login shell.** The shell is
  `/usr/bin/bash --login`, as root, in `/root`. A login shell loads
  `/hagent/run/env` (section 3.3). The operator owns the machine and can already
  revert it, stop it and read its files. A shell adds no new access to the
  host: root in the machine is the unprivileged root of the container.
- **The allowlist.** The new check `check_terminal` takes this one command
  only. `check_exec` permits journal reads and fixed process commands. The
  app sends no command of its own to the shell. Only the operator types.
- **Incus.** The app starts an interactive exec with a PTY of the size of the
  panel. Incus gives an interactive command one data stream and one control
  stream. A resize of the panel goes to the control stream as
  `window-resize`.
- **The route.** `GET /api/agents/<id>/machine/terminal` is a WebSocket of
  the management API. The channel of the agent has no such route, and a test
  checks that no other module of the harness opens a terminal.
- **Origin.** A browser always sends an `Origin` header with a WebSocket. The
  route refuses a request without it, and an origin that is not the host of
  the request. The route makes this check itself, because the Origin guard
  skips some requests. So a page of another site cannot open
  a shell (cross-site WebSocket hijacking).
- **The end of a shell.** When the panel closes, the app sends `SIGHUP` to
  the shell. After 2 seconds it sends `SIGKILL`. So no shell stays after its
  panel. When the shell ends, the panel tells so and offers a new shell.
- **An input that waits (TASK-292.34).** A program that reads no input fills the
  buffers. When one input waits 10 s for the machine, the app ends the terminal with
  the error `timeout`, and its place is free.
- **Limits.** 2 open terminals for each agent and 8 for all agents. An input
  message has at most 64 KiB, so the panel sends a long paste in parts of
  32 KiB. The machine must run: the route does not start
  a machine that is off.
- **Records.** The audit log records each terminal (tool `terminal`) with its
  start, its end and its status. No log of the app keeps a byte of the
  terminal.
- **Phone.** A phone keyboard has no Esc, Tab, Ctrl or arrow keys. On a touch
  screen, a row of keys under the terminal gives them.
- **The emulator.** The panel uses xterm.js (`@xterm/xterm`) with its fit
  add-on (`@xterm/addon-fit`).

### 18.18 The content of the messages between agents (TASK-268.1)

The /peers panel shows the messages of two agents as one thread. The operator
only reads. The list shows the other agents. A click opens the thread, with the
newest message at the end.

**Modules.** `traffic_text.py` (from a raw body to what the app keeps),
`traffic.py` (the writer and the queries) and `traffic_api.py` (the routes,
`docs/api.md`, "Messages between agents").

**Tables.** `machine_call_bodies` has one row for each side of an **exchange**.
An exchange is one message with its answer. `ref` names it:

| `ref` | Exchange |
|---|---|
| `call:<id>` | A row of `machine_port_calls` with `counted = 1`: a send that the channel forwarded to a port. |
| `inv:<id>` | A peer invocation: a message through the inbox, or a peer message on a port. |
| `read:<id>` | A row of `machine_call_reads`. |
| `api:<id>` | A row of `machine_api_calls`: a call to an `api` port (section 18.20). |

The content is not in `machine_port_calls`, because the hourly limit reads that
table on each send. The columns of `machine_call_bodies` have nothing special to
A2A except `summary`, so other calls can use the table later.

**Each message once.** The thread has the peer invocations of the pair and the
A2A rows with `counted = 1`. The hourly limit counts the same two sets. A row
with `counted = 0` always has an invocation, so the thread does not list it.

**The record and the call.**

- `port_proxy.forward` gives each chunk to a **tap** after it wrote the chunk to
  the sender. A tap is a copy in memory. It keeps at most 1 MiB and counts the
  rest.
- A task in the background makes the text and writes it. The call never waits
  for it. At most 32 MiB can wait. Above that the app drops the content and
  writes a log line.
- A fault of the record does not fail the call. The message then shows with no
  content.
- The row with `counted = 1` is not part of this record. It holds the hourly
  limit, so the send still fails when the app cannot write it.
- An answer that breaks off has `ended = 'early'`. A call that was open when
  the app stopped gets the status 502 and the code `app_restart` at the next
  start.

**What the app keeps.** The task unpacks `gzip`, `deflate` and `zstd`. It
replaces the known secrets, reads the parts, and cuts the raw text to 64 KiB. It
keeps the text of the parts apart (`summary`), so a large file part does not
hide the text behind it. The text has a limit of 64 KiB too. Another
encoding, or a body that is not UTF-8, gives only its type and size.

**Secrets.** The app replaces a secret before the cut. A body that is cut or
broke off can end in the first part of a secret. The app removes that part. A
secret can also be behind JSON escapes or in two events of a stream. The app
then keeps the text of the parts with the secret replaced, and no raw text. When
the redaction fails, the app keeps no text. Each answer of the routes goes
through the redaction again.

**Reads.** The card, `GetTask` and `CancelTask` have no hourly limit. So one row
of `machine_call_reads` counts the reads of one path, with the last answer. A
pair keeps at most 200 paths. The real answer of a task often comes with
`GetTask`. So the last read shows with the message whose answer named the task.
The panel shows the other reads in one closed line, "Status checks".

**Old messages.** A forwarded call from before TASK-268.1 shows its time,
direction and status only. A message through the inbox shows its text, because
its invocation has it.

**Retention.** The content and the reads go after 30 days, and with the agent
that received them. The name of a deleted agent stays in the thread.

**Agent text.** The panel shows the text as the chat does. A `/word` in it is
no link to a panel, because another agent wrote it. A text of more than 3000
characters starts folded.

**Tests.** `test_machine_traffic.py`, `test_agent_retention.py` and
`machineTraffic.test.tsx`. Each rule for a secret fails a test when a mutation
removes it. So does the rule that a raw body belongs to its two agents.

### 18.19 Unread messages (TASK-267.3)

The app counts the unread messages of each chat. `docs/api.md` ("Unread
messages") gives the routes.

| Table | Content |
|---|---|
| `machine_chat_order` | One row for each message that ended: a number that only grows, the agent and the message. |
| `machine_chat_reads` | The number up to which a reader read the chat of an agent. |
| `machine_chat_readers` | The number at which a reader started. Older messages count as read. |

- **A number, not a time.** The creation time of a draft is before its end. A
  person can read a later message first, and the draft would then never count.
  The update time does not work: an answer changes it, and the question would
  count again.
- **The end of a message gives the number.** A message ends as `final`, or as
  `cut` with a text. The card of a harness request counts, because it waits for a
  person. An interim message (section 5.7.2) gets no number.
- **The session names the reader.** The body of a request holds only the
  position. So a person cannot change the count of another person. With the login
  off, the reader is the empty string.
- **The position only goes forward**, and never past the newest message. So a
  slow device or a wrong number hides no later message.
- **An own event topic.** `chats` tells the other devices. `machine_chat` would
  load the whole chat again.
- The migration gives a number to each old message, and marks them as read.
- The retention removes the number with its message. A deleted agent takes its
  numbers and its reads with it. The reads of a person who left HA stay: a row
  holds the ID of the person and a number.

The UI also shows the number of unread chats in the tab title and on the icon
of the installed app (TASK-293.22). It counts the chats and the rooms that
the list of chats marks as unread, from the same two routes. An app that is
closed keeps the last number on its icon.

### 18.20 Build notes of TASK-268.4: API calls between agents

Section 5.15 has the rules of a call. This section has the record.

**Modules.** `apis.py` holds the checks, the limits and the routes.
`port_proxy.py` forwards. `traffic.py` keeps the record.

**An own table.** `machine_api_calls` has one row for each call: caller,
receiver, port, method, path, query, status, code and duration. It is not in
`machine_port_calls` for three reasons:

- The hourly limit reads `machine_port_calls` on each send, and API calls can be
  many.
- An API call has fields that the other rows do not have.
- The `CHECK` of `kind` in the old table can stay, so no migration rebuilds it.

The two bodies are rows of `machine_call_bodies`, with the same rules as an A2A
body: at most 64 KiB of text, no known secret, 30 days, and gone with the
receiver.

**The query and the path.** Both can hold a secret. The query has its own field,
and the panel shows it only after a click, as a body. The app decodes both and
then replaces the known secrets. So another percent encoding does not hide one. A
form body gets the same check.

**The record and the call.** The writer in the background makes one row at the
start and completes it at the end. The call does not wait. A fault of the record
changes nothing for the call. When too much waits, a call keeps its status and
loses its bodies. A call with no end at the next start of the app gets 502 and
`app_restart`. A refused call has no row: the caller could fill the record of an
agent that did not permit it.

**The total size.** The field `stored` of the two tables holds the bytes that a
row keeps: a body, or the query of a call. The bodies and the queries of the calls
to one agent have at most 64 MiB together. Above that, the app removes the oldest
bodies of API calls first, then the oldest queries, and then the oldest bodies of
messages. Reason: a program that polls would push out the messages of a
month. The rows of the calls stay, up to 250,000 for each receiver. The writer
counts in memory, and counts in the database again before it removes.

**The panel.** A call is one closed line in the thread of the two agents. The
/status panel shows "open to agents" at a port with `peers: true`.

**Known gaps.**

- `PUT /ports/<name>` changes the device before the row. For this short time, an
  open port can lead to the new port number of the same agent.
- A call that waits for its answer uses a place of the 256 open channel requests
  of the caller.
- When the app cannot write the end of a call, the call shows "open" until the
  next start of the app.
- A caller that polls makes many lines in the thread. The panel does not group
  them.

**Tests.** `test_machine_apis.py`, `test_hagent_cli.py`, `tests/cli.rs` and
`machineTraffic.test.tsx`. A raw TCP server stands in for the machine. It proves
for each check of the link, the field, the path and the limits that no connection
reaches the machine.

### 18.21 History of the definition and of the settings (TASK-293.6)

A **restore** saves an earlier state again as a new state. It removes
nothing from the history.

The panel `/history` of the chat lists the versions of the definition with
the time, the cause and the person. A version opens its comparison with
another version: each field that differs, with a mark on each
**permission**. A permission is a field that says what the agent can do or
spend. Each field is a permission, except `name`, `kind`, `instructions`,
`operator_instructions`, `skills`, `result`, `concurrency` and
`on_failure` (`components/web/src/history/definitionChanges.ts`). So a new
field counts as a permission until a person decides that it is none.

A host of `machine.egress` can have an end time (`machine.egress_ends`).
The comparison judges each host by how long it stays open from now. So a
restore that keeps a host open for longer, or that opens an ended host
again, names it under the permissions that come back.

General > History of the settings lists each settings change. "Go back to
before this change" restores the state before it. That state also takes
back each later change. API keys never change.

Both restores ask first. The dialog compares the earlier state with the
state of now, and names each permission that comes back and each one that
goes away. The restore names the state that the dialog showed
(`base_version` of the agent, `base_id` of the settings history). When that
state is old, the app changes nothing, and the dialog shows the new
comparison and asks again. No history entry holds an API key, and a
definition holds no secret.

## 19. New machine agent: image, skills and limits (TASK-210.30, TASK-264.2)

A new machine agent starts from a published **machine image** (section 3.5). A
**release** is one published version of an image. It has the image file
`machine.tar.xz` and a **hash file** with its SHA-256. The app finds the release,
downloads the file, checks it and imports it into Incus. ADR 2026-12-25 "Start
machine agents from published images" gives the reasons.

### 19.1 The address

- The setting `machine.default_image` holds the address of the image of each new
  agent. The app uses a tagged image release of this repository by default.
  Only a person can change the setting, because the code of the image runs as
  root in the new machine. An agent gets no route and no tool for it.
- To select a newer built-in default, change the tag in `DEFAULT_IMAGE_URL` for
  an app release.
  [Image address](https://github.com/corruptmem/hagent/releases/download/default-template-v1.2.1/machine.tar.xz)
- A person can give another address on the New machine agent page.
- The address must use `https`. The app reads the hash from the address with
  `.sha256` at its end. It follows redirects to `https` addresses only.
- The option `machine.image_origins` of `options.json` can name exceptions
  (TASK-281.2). An **origin** is a scheme, a host and a port, for example
  `http://192.0.2.5:8080`. An address of a listed origin can use `http` and a
  private address. This serves a person who builds an image in the home network.
  The default is the empty list. The option is in no setting of the UI, because
  the code of the image runs as root in the new machine. A redirect must go to a
  listed origin, or it follows the normal rule.
- The app keeps the tagged file address when the hash request or a redirect on
  the same host has a release name (`/releases/download/<name>/`). A redirect to
  the server that stores the file can have a temporary address. The app uses
  the tagged address to download the image later.

### 19.2 The pinned hash

The page shows the address, the release and the hash before Create. The create
request names the address, the hash, and the SHA-256 of the manifest that the page
showed. When the address has another hash or another manifest by
then, the create fails with `image_changed`, and the page checks the address
again. The agent record keeps the address, the file address, the release
and the hash (table `machine_agent_images`).

The hash comes from the same server as the file. So it protects against a
damaged or cut download only. It does not protect against a publisher or a
server with bad intent. After the create, the hash in the record protects
against a later change of the file: a copy of the agent, and a new download for
the same agent, must have the same hash.

### 19.3 The download and the check

The file is untrusted. The app does these steps, and each failure makes no
agent and removes the file:

1. The download goes to the disk as it comes (`machine-images/` in the data
   folder). The app calculates the hash at the same time. The app refuses
   private addresses and the networks of its own interfaces, as for each other
   download. Only an origin of `machine.image_origins` can have such an address.
   The other steps stay the same for it.
2. The app compares the hash.
3. A separate process reads the tar file (`machine/image_tar.py`). It unpacks
   nothing. It has a memory limit of 512 MiB and a CPU limit of 300 s.
4. The process refuses an absolute path, a path with `..`, a link that leaves
   the file system of the image, a path through a link, two entries for one
   path, a special file outside `/dev`, and a file at the place of the Incus
   metadata (`metadata.yaml`, `templates/`).
5. The process checks the rules of the image contract. An image with another
   contract version fails with `contract_mismatch`.
6. The process reads the manifest of the image (section 3.5.1). It must be a regular
   file of 1 byte to 64 KiB. The app compares its bytes with the file beside the image.
   Any difference fails with `manifest_mismatch`. An image with a manifest that its
   release does not show fails too: the operator did not see it.

**The manifest beside the image.** The image check reads it with the network rules of the
hash file. The statuses 403, 404 and 410 mean that the image has none, because a file
store can answer 403 for a missing file. Each other fault fails the check, so that a
fault cannot hide a manifest.

| Limit | Value |
|---|---|
| Image file | 1 GiB |
| Download | 900 s |
| Unpacked files | 4 GiB |
| Entries of the tar file | 300,000 |
| Free disk space that the download keeps | 2 GiB |

### 19.4 The import

- The app writes the metadata of the image itself and sends it to Incus as a
  separate file. So no template and no property of the download has an effect.
- The app calculates the **fingerprint** before the import. A fingerprint is the
  ID of an image in Incus: the SHA-256 of the metadata and the file. Incus
  refuses other content.
- The table `machine_images` gets a row with the state `importing` before the
  import, and `ready` after it. After a stop of the app in between, the next
  start of the app finds the row.
- A second agent of the same release uses the imported image. The app then
  downloads only the hash file and the manifest.
- The tables `machine_images` and `machine_agent_images` keep the bytes of the
  manifest. An app from before TASK-297.1 did not look for it. When the release of such
  an image shows a manifest, the app downloads the image again and compares the bytes.
- A copy of an agent takes the image with the same hash, and so the same manifest. The
  app does not compare it with the release again.
- One lock covers the import and the write of the agent. So two creates of the
  same release make one download.
- The root disk of a machine is its disk limit plus the size of its image, with a
  margin of 5 percent for btrfs. The setting `image_size_mib` is the lower bound.

### 19.5 The clean-up

At the delete of an agent and at each start, the app removes an image when each of these
points is true:

- This install imported it: it has a row, and the image has the mark of hagent.
- No agent record names its hash, and no instance in Incus uses it.
- It has no alias. A person can give it an alias to keep it.
- It is not the newest image of this install.

The app never changes or removes an image that a person imported.

### 19.6 Agents from before TASK-264.2

A machine keeps the root file system of its create, so the app needs no image for
a machine that exists. Such an agent has no image record. When its machine is
gone, the app does not choose an image for it: the start fails with
`image_unknown`. A copy of such an agent starts from the default image.

### 19.7 Limits

Each save of a definition (the create and an update)
checks the daily budget against the budget of the machine type, and
`machine.limits` against the machine settings (`limit_above_setting`). The outer shell clamps again
when it applies the limits. Only a person sets `machine.limits`: in the definition, or
with the approval of a request (section 5.10).

### 19.8 Skills

A machine loads only installed skills (shared skills of the library). The
setting `library_skills_default` of the machine type names the default
skills. Its default is empty. The page shows the default skills
as chips; "Customise installed skills" shows the finder and a switch for each
installed skill. The metadata writer puts each skill into
`/hagent/run/skills/<name>/` (section 3.6).

The image can have skills and settings of its own (section 3.5.1). The page shows them in
two other groups, with the defaults of the manifest. Both groups are folded, so a person
can make an agent with a name only. The page sends only the choices that differ from the
defaults. Another image starts with its own defaults.

### 19.9 Known gaps

- An agent that an app from before TASK-297.1 made has no manifest in its record. Its page
  shows no skills and no settings of the template, also when its image has them.
- The create request stays open during the download and the import. A proxy
  between the browser and the app can end it first. The app can then still make
  the agent, and the agent list shows it.
- The app does not start the image for a test before it makes the agent. An
  image that passes the check can still fail at its first boot.
- The networks of the host come from the network namespace of the app.
  When the app runs in a container with its own network, the app sees only the networks of the container.
  A global IPv6 network of the home is then not refused.

### 19.10 A machine from an export (TASK-293.20)

`python -m hagent_app.backup export --machines` adds the root file system of one new
snapshot of each machine to the export (`backup/machines.py`). On a new host, the app
makes the machine from it. `deploy/standalone/README.md` gives the steps for the
operator.

**The export.** It is a process of its own beside the app. Only the app has the lock of
an agent and writes to Incus. So the export sends the command `machine-export` through
the control socket (`machine/export_control.py`): `check`, `save` and `delete`. The
export reads the files from the read-only mount of the pool.

**One app, one database.** Two installs on one host can have the same agents. So the
export names its database in each request: the device and the inode of the file, and
the installation ID (`backup/identity.py`). The app refuses the name of another
database. The export asks this before it copies anything, also without `--machines`.
After the copy, it compares the file and the ID of the copy.

The machine agents of the copied database are the work list. So the list of the machines
and the database are from the same moment. For each agent, `save` looks at the agent and
its machine again, under the lock of the agent. It refuses these agents:

- An agent that a person deleted since the copy.
- A machine that Incus lost, or that belongs to another installation.
- A machine with a revert that did not end.
- A machine that waits for its first start after a restore.

The snapshot has the name `export-<time>-<6 characters>`. It is no version: no list shows
it, and retention does not count it. The export removes it after the copy. The hourly
task removes one that the app saw first more than 6 hours ago, because its export
ended. The clock of the host has no part in this time, and it begins again at a start
of the app. An archive counts only when its snapshot is still there at its end.

**An agent with no machine yet.** The table `machine_provisioned` has a row for each
agent that has or had a machine. The app writes it before the first start of the
machine. The saved versions, the reverts and the records of the state show the same for
an older database (`machine/evidence.py`). When an agent has one of these traces and
Incus has no machine for it, its files are lost or are somewhere else. The export then
names the machine as failed. The restore looks for the traces in the database again.

**The archive** (`export.write_whole`) is a gzip tar in the PAX format for GNU tar. It
differs from the export of a version in section 11:

- It has no exclusions.
- It keeps the extended attributes `user.*`, `security.capability` and the POSIX access
  lists. Without them, a program with a file capability does not work. An attribute with
  a name that is not UTF-8 has no place in an archive: the machine fails, and the reason
  names the file.
- It keeps the holes of a sparse file. A file with more than 4,096 parts gets its last
  holes as data. Only the data counts for the limit of 256 GiB.
- It has no socket and no device. One exception is the character device 0/0: an overlay
  file system uses it as the mark of a deleted file.

The export process follows no link and opens only regular files. It has a memory limit.

`machines.json` is the last member of the export file. It has the SHA-256 and the sizes
of each archive, each machine that failed with its reason, and each agent with no
machine yet. Each machine agent of the database is in exactly one of these three lists.
The export file gets only an archive that is complete.

**The restore** compares the lists with the database and with the archives. It refuses
the export when an agent is in no list or in two, or when an archive is missing or has no
entry. It checks each SHA-256 and writes the archives to `machine-restore/` in the
data folder. For a machine that failed, it writes `<agent ID>.json` with the reason.
Before the app makes a machine (section 19.4), it looks for the archive of
the agent there (`machine/restores.py`):

1. It checks the free space of the pool and the SHA-256.
2. It imports the archive as an image. The app writes the metadata. It has no template,
   so the machine keeps its own `/etc/hosts` and `/etc/hostname`.
3. It makes the machine from this image, with a new range of user IDs.
4. It starts the machine.
5. It removes the archive and the image, because they hold private data. Before the first
   good start, the machine can still go away: Incus can take back a create that fails
   late. The next try then uses the archive again.

A fault in steps 1 to 4 stops the start, and the archive stays for the next try. The app
never takes the published image in its place, because the agent would lose its files with
no word. The same applies in these cases:

- The export names the machine and does not hold it.
- One of the files of the agent is missing, is too large, or is not a regular file. The
  app follows no link and does not wait for a pipe.
- The app cannot look into the folder.

A person then repairs the files, restores another export, or moves the files of the agent
away to start with a new machine. When the agent has a machine already, the app keeps it and logs a warning.

**Known gaps.**

- The versions of a machine and their labels do not move.
- The app refuses a machine whose files have the user IDs of the host on the disk. Incus
  writes such IDs only when the kernel has no ID-mapped mounts for the pool.
- A shared copy of data (a reflink) becomes a full copy. So a restored machine can need
  more space than the old one.

## 20. Removed: the code-agent runner (TASK-241.1)

The **code-agent runner** ran a **code-agent repository** in a machine: a git
repository with `agent.toml` and the entry function `handle()`. It let two
agents move to machines with no change of their code. TASK-261.5 removed it,
with its client library `hagent` (ADR 2026-12-23 "Keep agent programs out of
this repository"). Each of these agents has a copy in its own repository. The
app knows no such program: the copies use the channel (sections 4 and 5), as
each other program of a machine does. The git history before TASK-261.5 has
the sections 20.1 to 20.10.

### 20.6 The testing output

An agent can have a testing mode: its program sends no service call to HA and
writes each call as one value of an own output. The app shows these calls as
"would change" (section 18.14). It finds such an output by the attributes of
its newest value, not by its name:

- The state is `<domain>.<service>`, then the entity IDs of the target, at
  most 255 characters.
- The attributes are `domain`, `service`, `target` (JSON text), `data` (JSON
  text), `invocation_id`, `seq` and `at`. `seq` counts the calls of the
  program, so two equal calls are two changes.
- The attributes have at most 14336 bytes (TASK-253). A program that cuts
  `data` or `target` for this limit sets `truncated: true`.

## 21. Git repositories of a machine (TASK-241.7)

The operator can push a git repository that is in a machine to GitHub.
The app pushes, not the machine. The machine never gets a GitHub token.

The commits get to the app in one of two ways. The operator chooses the way of each
repository. With the **automatic copy**, the app reads `main` from the machine (sections
21.3 to 21.5). With the **origin**, the agent uses git, and the app is the `origin` of the
repository (section 21.11). The automatic copy is the default.

### 21.1 Terms

- **Machine repository**: a git repository in the machine that the machine
  registered through its channel. It has a name and a path.
- **Quarantine**: a bare repository of the app for each machine
  repository. The app copies the git files of the machine into it. A bare
  repository is a git repository with no working tree.
- **Mirror**: a second bare repository of the app for each machine
  repository. It gets the commits of the quarantine through `git fetch`.
  The push sends `main` of the mirror.
- **Sync**: one copy into the quarantine and one fetch into the mirror.
- **Top level**: the folder that holds the `.git` folder of a repository.

### 21.2 Registration

The machine registers each repository through the channel:

| Route | Effect |
| --- | --- |
| `GET /self/repos` | The registered repositories. |
| `GET /self/repos/{name}` | One repository. |
| `PUT /self/repos/{name}` | Registers or moves the repository. The body is `{"path": "/srv/climate-agent"}`, or `{}` for the origin only. 201 for a new one, 200 for a known one. |
| `DELETE /self/repos/{name}` | Removes the registration, the quarantine and the mirror. 204. |
| `POST /self/repos/{name}/sync` | Asks for a sync soon. 202. |

A name has 1 to 64 characters: `a-z`, `0-9`, `_` and `-`. It starts with a
letter or a digit. A path is absolute and has no `..` part. A machine has
at most 16 repositories (a runaway bound). The 17th gives 413 `too_large`.

The body of `PUT` takes only `path`. With no `path`, the app never reads the files of
the machine. A known repository then keeps its path: only the operator ends an automatic
copy. A body with `remote` or another key
gives 400 `bad_request`. Before the app stores the registration, it reads
the repository through SFTP (15 s at most). A path that has no repository,
a `.git` file, a shallow repository or a HEAD that does not name
`refs/heads/main` gives 400 `bad_request` with the mirror code
(section 21.3). An SFTP fault gives 502 `upstream_error`.

The view of the channel holds `name`, `path` (or `null`), `way` (`copy` or `origin`),
`origin` (the address for git, or `null` with the way `copy`), `mirrored` (the commit of
the mirror), `mirrored_at`, `diverged` and `error`. It has no remote. The
`error` of the channel view is the error code and a fixed text for that
code, for example `git_failed: git refused the copied objects`. An unknown
code gives `failed: the sync failed`. The output of git can name paths of
the app, so it goes only to the management view and the log.

The table `machine_repos` keeps the registrations. The delete of an agent
removes its rows. Then the app cancels the syncs and pushes of the agent,
takes the sync lock and the ref lock of each of its repositories, and
deletes its quarantines and mirrors. A file step that already runs in a
thread can still end after the delete and write a file; the sweep at the
next start removes it. At start, the app deletes each folder of `machine-repos/` that has
no registration. The export of the app data (TASK-209.3) leaves out the
folder `machine-repos/`: the machine holds the source.

### 21.3 Mirror

The machine is hostile. So the app reads only the git files that it needs,
and no git process of the app reads a file of the machine.

1. **Read.** The app reads through SFTP as the browse of the machine does
   (section 18). It follows links to the folder of the repository. Then it
   reads `.git` with `lstat`: a `.git` file or link gives `git_file`.
2. **Checks.** A `shallow` file or a reftable repository gives
   `unsupported_repository`. `HEAD` must be the text
   `ref: refs/heads/main`, else `unsupported_head`. The app reads the
   commit of `main` from `refs/heads/main` or from `packed-refs`, in
   Python. A SHA-256 object name gives `unsupported_repository`.
3. **Copy.** The app copies only regular files with the names of git
   objects: loose objects (`objects/xx/<38 hex>`) and packs
   (`objects/pack/pack-<40 hex>.pack`). It never copies `config`, `hooks/`,
   `info/`, `objects/info/alternates` or an index file. A link in
   `objects/` is not copied. The app copies only names that the quarantine
   does not have yet. It writes each file to a temporary name and renames
   it at the end. A short read gives `changed`.
4. **Index.** For each new pack, the app runs
   `git index-pack --fsck-objects --threads=1`. The app writes the `.idx`
   itself: it never takes the `.idx` of the machine. This step checks each
   object of the pack, but not the links between objects. A repository can
   have more than one pack, and an object of one pack can name an object of
   another pack. A cruft pack (a pack of unreachable objects, from `git gc`)
   can name an object that no longer exists.
5. **Ref.** The app writes `refs/heads/main` and `HEAD` of the quarantine
   itself.
6. **Fetch.** `git fetch` copies the commits of `main` of the quarantine
   into the mirror, with `transfer.fsckObjects`. It changes no ref. The app
   then moves the staging ref `refs/hagent/incoming` of the mirror to `main`
   of the quarantine. A corrupt object, or an object of `main` that is
   missing, stops the fetch (`git_failed`). Unreachable objects do not go
   into the mirror.
7. **Fast-forward only.** When `main` of the mirror is an ancestor of the
   new commit, `git update-ref` moves `main` with a compare-and-swap. Else
   the app sets `diverged` and keeps `main`. It never forces. The state
   ends when `main` of the machine is a descendant of the mirror again.

Each git process of the app has its own config: `core.hooksPath=/dev/null`,
`core.fsmonitor=false`, `protocol.allow=never` (only `file` for the fetch
of the quarantine), `gc.auto=0`, fsck on, and the memory limits and the
process-group kill of the skill fetch (`GitFetcher`). The global and
system configs are off.

A mirror error in steps 3 to 7 (the listing, the copy, the index, the ref
and the fetch, for example `too_large`, `changed` or `git_failed`) deletes
the quarantine. So the next sync starts clean. A refusal of the checks in
steps 1 and 2 changes nothing in the quarantine. A fault of the read keeps
the copied files, so the next sync goes on from them: `read_failed`,
`no_access`, `timeout` (the sync limit or a read limit) and `busy` (too
many reads of the machine run, section 18). The state of each mirror is in `mirror.json`:
the commit, the machine commit, `diverged`, the error and the retry time.
A failure waits 60 s, then doubles the wait up to 1 hour.

### 21.4 Trigger

Every 60 s the poll asks for a sync of each registered repository. Each
sync is a task of its own. The poll does not wait for the syncs. The sync
reads the commit of `main` through SFTP. When the mirror has the commit,
no copy runs. When `diverged` is set and the machine commit did not
change, no copy runs. `POST /self/repos/{name}/sync` and the "Copy now"
button of the panel ask for a sync at once. A stopped machine is no error:
the sync skips it.

One sync of a repository runs at a time. A request for a sync while one
runs gives one more sync after it, not a sync for each request. A request
waits for the lock of the repository; it never spins. At most 1 sync of
one agent and 2 syncs of all agents run at a time. So a slow machine holds
1 place at most, and the other agents still get their syncs. Both numbers
are below the read places of section 18 (3 for one agent, 8 for all), so a
sync does not get `busy` from the other syncs.

The maintenance pass of the push (the public check of each remote) has its
own timer: once at start, then each hour. It never waits for a sync.

### 21.5 Limits

| Limit | Value |
| --- | --- |
| Repositories of a machine | 16 |
| Entries of `objects/` that a listing reads (each name counts, also a name that is no object) | 200 000 |
| One loose object | 64 MiB |
| One pack | 1 GiB |
| All copied files of one repository | 2 GiB |
| All quarantines and mirrors of one agent | 8 GiB |
| A ref file (`HEAD`, a ref, `packed-refs`) | 1 MiB |
| One sync | 900 s |
| One SFTP read | 30 s |
| One git process | 600 s |
| Syncs of one repository at a time | 1 |
| Syncs of one agent at a time | 1 |
| Syncs of all agents at a time | 2 |

A file over a limit gives `too_large`. A sync over the time gives
`timeout`. The limits are runaway bounds, far above the use of a normal
repository. Without the bound for each agent, 16 repositories could keep
16 × (2 + 2) GiB = 64 GiB on `/data`. The listing reads the entries as
they come and stops at the limit, so a folder with millions of other names
costs no memory. The app closes each file and directory handle of the
machine after its use, so a sync of many objects keeps at most 2 handles
open in the SFTP server.

### 21.6 Removed: registration by the runner

The runner of section 20 registered its repositories itself. A program of the
machine now registers each repository (section 21.2).

### 21.7 Remote and push

The operator sets one remote for each repository in the definition:
`machine.repos.<name>.remote` with `url`, `push` and `allow_public`. The
rules are in design-code-first section 21: a GitHub repository over HTTPS
only, only a person changes
it, and a copy of the agent has none. The definition change wakes no turn
of the agent.

`RemotePusher` pushes `main` of the mirror. It reads the mirrors through a
`PushSource`. The backoff, the check of a public repository and the
fail-closed rules apply.

**A public remote (TASK-66.11).** The app pushes to a public repository only
with `allow_public`. This is the second confirmation of the operator. The UI
removes it when the operator changes the address of the remote. The app shows a
warning with the problems of the agent (`remote_public`, section 18.8), and
`/repos` marks the repository:

- With no `allow_public`, the warning shows while the repository is public.
- With `allow_public`, the warning shows for 7 days after the daily check sees
  the repository change from private to public. A repository that was public at
  the first check shows no warning.
- The 7 days need `allow_public` at the time of that check. An operator who sets
  `allow_public` after the warning knows that the repository is public, so the
  warning ends. The push state keeps this time as `warn_at`.
- A remote with `push` off has no check and no warning, and `/repos` shows no
  visibility for it.

"Copy now" does not wait for the retry time of a failed push. It checks a public
remote again at once. So a warning ends as soon as the operator makes the
repository private.

The token comes from `GitHubComponent.push_secret_for(url)`. It is an
installation token with `contents: write`, narrowed to the one repository
of the remote. A URL with no repository name gives `bad_remote`. It never
falls back to a token for all repositories.

The /repos panel of the machine agent lists each repository: the copied
commit, the pushed commit, `diverged`, the errors, the remote control and
"Copy now". The management routes are in `docs/api.md` ("Repositories of a
machine").

### 21.8 Decisions

- **Copy objects, not a clone.** A `git clone` or `git fetch` from the
  folder of the machine runs git on files that the machine controls
  (`config`, hooks, alternates). The app copies only object files and then
  fetches from its own quarantine. So no file of the machine reaches the
  config of a git process.
- **The app writes the `.idx`.** An index of the machine could point at
  other data. `index-pack --fsck-objects` builds it from the pack and
  checks each object.
- **Refs in Python.** HEAD and the refs are short text. Python reads them
  with a size limit, so the app runs no git command on them.
- **Staging ref and compare-and-swap.** The fetch never moves `main`. Only
  the ancestry check moves it, under the lock of the repository.
- **Delete the quarantine on a failure.** A bad copy then cannot stay for
  the next sync.
- **The fetch and the ref update stay inside `GIT_WRITES`.** The export
  of the app data pauses the git writes with this gate. The export leaves
  out `machine-repos/`, so no copy holds the mirrors now: TASK-255.6 removed
  the hot backup of HA, which copied them. The gate stays, because it is the
  one rule for each git write of the app. A fetch can hold the gate for
  up to 600 s (the git limit); the pause waits up to 630 s.
- **`hagent_app.repos` imports nothing in `__init__`.** The machine
  harness imports `repos.push` only.

### 21.9 Known gaps

- The automatic copy sends only `main` to the remote. Other branches and tags stay in
  the machine.
- A `.git` file (a worktree or a submodule) is refused.
- SHA-256 repositories and reftable repositories are refused.
- A repository of more than 200 000 object files is refused. A
  `git gc` in the machine packs loose objects.
- Nothing repacks the mirror (`gc.auto=0`). Each fetch adds objects, so
  the mirror only grows with the automatic copy. The quarantine has no such growth: each
  sync deletes the files that the machine no longer has.
- After a rewrite of `main`, the operator must restore the old history in
  the machine. A delete and a new registration give a new mirror, but the
  push of the new history then fails: the app never forces, and the GitHub
  branch keeps the old history. The operator must then reset the GitHub
  branch by hand.
- A save of a remote is a definition change. So, as for each definition
  change, the app saves a machine version first (section 11).

### 21.10 Branches of connected programs (TASK-274.4, TASK-299.2)

A **connected program** is a program outside hagent that a person gave access to
agents (`design.md` section 6.1). It can clone a repository of an agent and push a branch
with git. The agent sees this branch in its origin. It merges the branch, or it does not.
The app never writes into the machine.

**Terms.**

- **Branch of a program**: a program pushes `fix`, and the agent sees
  `program/<program>/fix`. `<program>` is the name of the program and the first 8
  characters of the ID of its access, so two programs never share it.
- **Store**: the repository of the app behind the origin of the agent (section 21.11).
- **View**: a bare repository with what one program sees: `main`, and its own branches
  with their short names. It is in `machine-repos/<agent>/<repository>/programs/`.

The app makes a view from the store, and can delete it at each time. The store decides.
The export leaves both out, so a program pushes its branches again after a restore.

**The address.** `https://<host>/git/<agent ID>/<repository>.git` takes the smart HTTP
protocol of git. The routes need no session. Each request brings the secret of the
access, as the password of `Basic` or as `Bearer`.

| Answer | Reason |
| --- | --- |
| 401 | No secret, or one that is not valid |
| 404 | An agent or a repository outside the access, or one that does not exist |
| 403 | A missing permission, another host, or a page of another origin |
| 400 | A fetch without version 2 of the git protocol |
| 413, 429, 503 | A too large body, too many requests, no copy of the repository yet |

**Fetch** (permission `read`). It gives `main` and the branches of the program. With version
2 of the protocol, a client can ask for each object by its ID, also for one that no ref
reaches. The store keeps such objects, and it has the branches of other writers. So no
program reads the store. Before each request, the app copies the refs of the program from
the store to the view. When `main` moves without fast-forward, or the program loses `read`,
the app makes the view again from nothing. Then an old commit, for example one with a key,
is gone for each program.

**Push** (permission `propose`). The app does these steps:

1. It reads the command list itself, before the rest of the body. It takes one branch
   with a safe name. It refuses `main`, a tag, another ref, a second branch, a shallow push
   and SHA-256. It counts the push here, also one that fails later.
2. It writes the body to a file, with a limit for its size and its time. The end of the
   access stops the upload.
3. It waits for the lock of the view, and then for a place. It checks the access again,
   because the waits can take minutes.
4. It gives the file to `git receive-pack` on the view. The options are those of the
   mirror: `fsck`, no hooks, no inherited settings, a memory limit and a time limit. git has
   a low priority. It stops when the client goes away or when the access ends.
5. It reads the ref of the view. Only this decides if git took the push.
6. It checks the access a last time, copies the branch to the store and moves the ref of
   the store. The ref moves only when it is at the commit that the program replaces.
7. It writes the answer itself. No text of git goes out. A stop of the app before this
   step gives no `ok`, and the next request makes the view equal to the store again.

**Rules.**

- A program can replace and delete its own branches. git asks for `--force`, as always.
- A program cannot name a branch of the agent, of the remote or of another program: the
  app adds `program/<program>/` to each name.
- The branch stays in hagent. The app never sends it to a remote, and it hides a branch
  `program/...` of a remote.
- The agent deletes a branch with `git push origin --delete program/<program>/<branch>`. It
  cannot change one.
- A branch outlives its access. The app then deletes only the view.
- With the automatic copy, the address of section 21.11 gives the agent `main` and the
  branches of the programs. Each other push stays closed.

**The message.** Section 21.12 describes it.

**Limits.** They are runaway bounds.

| Limit | Value |
| --- | --- |
| The body of one push | 256 MiB |
| All bodies in upload together (503 above it) | 1 GiB |
| The bodies of one access in upload together (429 above it) | 256 MiB |
| Objects of one push | 200 000 |
| Each git process of a push that depends on the pack or the store | 60 s |
| The git processes for the pushes of one access | 300 s in an hour |
| One fetch | 900 s |
| The average speed of a fetch | 32 KiB/s, with 20 s of delay. The send buffer of the connection is 128 KiB, so that a steady slow client passes |
| The space for the pushes and the views | Half of the limits of section 21.11, so a program never stops the agent |
| Branches of one access in one repository | 20 |
| Open git requests of one access | 3 |
| Pushes and fetches of all programs at a time | 4 |
| Messages and pushes of one access | 120 in an hour |

A small pack can make git compute until its time ends. So the time of git counts for each
access, also when the push fails or its client goes away. The end of an access stops its
uploads, fetches and pushes, and frees their places.

**The older version.** Before TASK-299.2, a pushed branch was a **proposal** with a state, and
the agent read it as a file. At its start, the app makes a branch of each open proposal in
`machine-proposals/`, and the agent gets the message once. When the name is taken, or a
program cannot push it today (for example `main/sub` or a very long name), the branch gets a
safe name with the start of its commit: `main-sub-0123456789ab`. The app deletes the folder of
a repository only when each commit is in the store. So a repository with no copy in hagent,
and one that is not registered any more, keeps its proposals. The way back is a backup of the data
folder from before the update.

**Known gaps.**

- git shows the reason of a refused push only when hagent refuses it before the upload.
  A limit that a push reaches during the upload gives a plain HTTP error. A push that
  hagent refuses at its command list shows its reason when the rest of the upload ends in
  about 10 s.
- Two accesses that read a large repository just above the smallest speed can hold all
  places for 900 s.
- A program sees that the agent took its branch only in `main`, or when the branch is gone.

### 21.11 The app as the git origin (TASK-299.1)

With the way `origin`, the repository in the machine has a normal origin:

```sh
hagent-cli repo set climate
git remote add origin http://127.0.0.1:3180/git/climate.git
git fetch origin
git merge origin/main
git push origin main
```

The app stands between the machine and GitHub. git in the machine asks for no credential,
because the socket of the channel names the agent. The app never writes into the machine.

**Terms.**

- **Store**: the bare repository of the app that the agent sees as `origin`. It is the
  mirror of section 21.1, so the readers of `main` do not change.
- **Stage**: a hidden ref (`refs/hagent/push/<branch>`) with the commit of a push that the
  app did not accept yet.
- **Mark**: a hidden ref (`refs/hagent/agent/<branch>`) with the commit that the agent
  pushed last to a branch.
- **First contact**: the first fetch from a remote after a change of the remote or of the
  way.

**The way.** `machine.repos.<name>.way` is `copy` or `origin`. With no value, it is `copy`.
There is one exception: a repository with no path and no remote uses the origin, because
the app has nothing to copy. With `copy`, the agent can fetch `main` and the branches of the
programs from the address, and delete a branch of a program. Each other push is refused with
a sentence for the agent. With `origin`, the app reads no file of the machine, and `RemotePusher` pushes
nothing. A definition with the value `copy` does not have the field, because an older
release refuses a field that it does not know. Before a downgrade, set each repository to
the automatic copy.

**Who decides about a branch.** With a remote, the remote decides. A branch of the store
moves only after a fetch, or after the remote took the push. With no remote, the store
decides. `main` has one writer at a time: one lock serves the copy, the fetch and the push.

**Fetch.**

1. Each git command of the agent starts with a request for the refs. The app then fetches
   all branches of the remote. One fetch serves the requests of 5 s. A second timer fetches
   when the last fetch is 5 minutes old.
2. `git fetch` copies the commits and lists the changes, but it changes no ref
   (`--dry-run --porcelain`). The app then moves `refs/hagent/remote/*`, and after that
   `refs/heads/*`. git deletes all old refs or none, and then moves all other refs or none.
3. A branch that the remote deleted goes. `main` stays, because other parts read it. The
   page then shows a warning. git cannot keep a branch `main/topic` beside `main`. So for a
   remote that has no `main`, the app hides each branch `main/...`, sends no `main`, and
   the page shows the number of these branches.
4. The app hides the branches below `program/`: this name is for the connected programs.
5. A remote that needs no credential works with no GitHub connection. A redirect ends the
   fetch, so the token never goes to another address.

When the fetch fails, the git command of the agent fails too: `hagent cannot reach the
remote; nothing changed`. The app never shows old branches as new ones. The timer waits
60 s after a failure, and at most one hour. A git command of the agent waits only 5 s.

**Push.** A push changes one branch.

1. The app fetches. When the remote moved, git refuses the push with its usual text:
   `! [rejected] main -> main (fetch first)`.
2. The app reads the command list and checks the rules. Then it gives git a command list of
   its own that writes only the stage. git checks each object.
3. The app pushes the commit to the remote.
4. Only when the remote took it, the app moves the branch and the mark, and answers `ok`.

When the connection to the remote ends in step 3, the app fetches again, and the branch of
the remote gives the answer. When this fetch fails too, the agent reads that the result is
not known. A stop of the app between step 3 and step 4 loses nothing: the next fetch sees
the commit. Directly before step 3, the app writes the commit and the address of the
remote in its state (`sent` and `sent_to`), so it knows that the agent made this commit. A
stage alone proves nothing: the remote perhaps never got it.

**Rules for a branch.**

| Change | Rule |
| --- | --- |
| A push that adds commits | The app takes it |
| A push with another history of `main`, also with `--force` | Refused: `non-fast-forward` |
| A delete of `main` | Refused |
| A push with another history of another branch, or its delete | Only while the branch is at its mark. The app tells the remote which commit it replaces (`--force-with-lease`), so a new commit of a person is safe |
| A delete of a branch below `program/` | The app takes it, and asks no remote |
| Another change below `program/`, a tag, more than one branch | Refused |

The switches of the remote apply to each branch: `push` off and a public remote with no
`allow_public` refuse each push (section 21.7). Directly before each push, the app asks
the remote with no credential if it is public. The push of the automatic copy does this
too. When the app gets no answer, it refuses the push. The stored result is only for the
page. An export can start after this question, and the push then waits for its end. The app
compares the count of the starts and ends of all exports before git starts, and asks the
remote again after a change.

**A change of the remote during a command.** The app counts the changes of the remote and
of the way. A **revision** is the remote and this number. Each request of git, each fetch
of the timer and each copy takes the revision at its start, before it reads the request or
waits for a lock. It uses this revision to its end.

All changes of the refs of the store and all pushes to a remote go through one function,
`RemotePusher.holding`. It takes the write gate (`GIT_WRITES`) and the ref lock, and then
compares the revision with the one of now. A change of the remote takes the same ref lock.
So a ref never moves, and a push never starts, for an old remote:

- After a change, the command ends with a text, and the agent runs it again.
- When git sent the commits before the change, the old remote can have them. The agent
  reads this. The store keeps its last commit, so the new remote does not get the push.
- No lock is held on the network: `git push` starts under the lock and runs outside of it.
  So a slow remote does not stop a change. A change ends a push that git still checks.
- The order is always the gate, then the lock. A change takes only the lock, so it does not
  wait for an export.

A `git push` makes two requests. When the change comes between them, the second request is
for the new remote, as a push that starts after the change.

**Another history.** At the first contact, the app compares `main` of the store and of the
remote:

- The remote has each commit of the store: the store takes the branches of the remote.
- The store has more commits, or the remote has no `main`: the app sends its commits.
- The histories differ: the remote wins, but only after the operator confirms it on the
  page. Before that, the origin gives an error, no ref moves, and the remote gets no
  branch. The answer counts only for the address, `main` of the remote and `main` of the
  store that the operator saw. After a change of one of them, the app asks again.

The old commit stays in `refs/hagent/replaced/main`, and the page shows it. After the first
contact, a new history on GitHub replaces the one of the store with no question. The page
and the log show the old commit.

At the first contact, the branches of the remote replace the branches of the store. The app
sends the branches of the agent that the remote does not have. When the remote refuses a
branch, the branch stays in the store and the first contact is not complete. The origin
gives an error until the remote takes the branch or the operator turns the push off. With
the push off, these branches go from the store, and the machine still has them.

A mark is only for the remote that got the commit from the app. So the agent does not own a
branch of a new remote that another writer made, also not at the same commit. The marks
stay when the operator changes back before the store moved, for example during the
question about another history.

**Who can offer code to the agent.** Each person who can push to `main` of the remote can
offer code to the agent. The agent gets it with `git fetch`, and can merge and run it. The
app does not check the content. So give the write access of the GitHub repository only to
people who may change the agent.

**Limits.** A fetch takes at most 120 s, and the first one 600 s. The push to the remote
takes at most 120 s. A push of the agent has at most 1 GiB and 2,000,000 objects. A store has at
most 2 GiB, all repositories of one agent 8 GiB, and a remote 2,000 branches. An agent has
3 open git requests at most. Above 50 packs, the app makes one pack of them, at most once
an hour.

**Export, maintenance mode and stop.** Each git command that writes in the store runs
inside `GIT_WRITES`, and a push to the remote starts inside it. An export that starts
during a push waits for the running command.
When GitHub has the commit already, the store moves after the export. In the maintenance
mode, the channel answers 503, the app waits for an open push, and the timer does not
fetch. A stop of the app ends git, but it waits for a move of the refs.

**What the agent and the operator see.** The agent gets fixed texts. The text of git and
the address of the remote go only to the operator, with no secret in them.
`machine/origin.py` decides, `machine/origin_routes.py` has the routes, and
`repos/serve.py`, `repos/store.py` and `repos/wire.py` move the bytes. The programs of
section 21.10 use the same three modules.

**Known gaps.**

- Tags and Git LFS do not go through the origin.
- For a branch that a person deleted and made again at the same commit, the mark stays.
- Between the fetch and the push of the app, a person can move `main` of the remote back.
  The push then adds the dropped commits again.
- The way back to the automatic copy needs a path. It goes on when `main` in the machine
  has each commit of the store.

### 21.12 The message when the origin moves (TASK-299.2)

The agent gets a `wake` item with the event `origin_moved` when another writer changed its
origin: new commits on `main`, or a new or moved branch of a connected program. A push of the
agent itself gives none. Nor does the first contact with a remote. With the automatic copy,
`main` gives none, because only the agent writes it.

```json
{"event": "origin_moved", "repository": "climate", "path": null,
 "origin": "http://127.0.0.1:3180/git/climate.git",
 "main": {"from": "<40 hex>", "to": "<40 hex>", "rewritten": false, "count": 2,
   "commits": [{"commit": "<40 hex>", "author": "Person A", "title": "Water later"}]},
 "branches": [{"branch": "program/coder-0123abcd/fix", "commit": "<40 hex>", "new": true,
   "count": 1, "program": "Coder", "connected_by": "Person A", "title": "Fix the pump"}],
 "more_branches": 0, "note": "Each title, author, ..."}
```

- `main` is `null` when it did not move. `rewritten` says that the old commits are not in the
  new `main`. `commits` has the newest 20, and `count` is the number of all.
- `template` is there only for a release of the template (section 21.13).
- `branches` has at most 20. `count` is the number of commits that `main` does not have.
  `program`, `connected_by` and `title` are `null` when the access ended.
- The titles, the authors and the names are data of other writers, and `note` says so. The
  app removes its secrets and the control characters, and cuts each text at 200 characters.

**Told**: a hidden ref (`refs/hagent/told/<branch>`) with the commit that the agent knows. The
news is the difference between the branches and these refs, so a stop of the app loses
none. A push of the agent moves `told` with `main`. When the agent did not get the message
about older commits of others yet, `told` stays, and the hidden ref `refs/hagent/others/main`
keeps the last of these commits for the message. After an update from a version without
`told`, the agent knows the last `main` of the store. When a branch goes, its `told` goes
too, so a new branch with the same name is news. The app waits 30 s after the first change
and looks once in a minute, so several changes give one item. It puts the item into the inbox
first, and then moves the refs. When the inbox is full, it tries again. A stop between the
two steps can give the same item twice. `machine/origin_news.py` holds these rules.

### 21.13 A new release of the template (TASK-299.3)

An agent that exists takes a newer version of its program with git, and keeps its changes.

**Terms.**

- **Template**: the program in `/srv/agent` of a machine image.
- **Release**: the first commit of this repository in an image: the clean files of one
  version. Its subject is `Start from <source> <version>`.
- **Bundle**: a file that holds the commits of a git repository. The publisher puts the
  release beside the image, at the address of the image with `.template.bundle` at its end.

**The offer.** The app compares the image for new agents (the setting `default_image`) with
each repository in the app. It makes a branch when all of this is true:

- The image of the agent came from the same address. Only the tag of a GitHub release can
  differ. The app sends no request when no agent has such an image, or when each one started
  from this release.
- `main` has a release of the same source. Then the repository is the program of the agent.
- `main` says what the agent has: the first commit of the image, and each offer that the
  agent merged. The new release is later than each of them and than the last offer, and no
  commit of `main` has exactly its files. So a repository that the agent registers again
  gives no older release.

The branch is `template/<version>`. The app makes its commit in the store: the files of the
release, with the newest release in `main` and the last offer as parents. So git finds the
clean old files as the common base. The merge changes only what the publisher changed. An
agent can leave out a release.

**Rules.**

- The app changes no file of the machine. The agent merges and starts its program again.
- The hidden ref `refs/hagent/offered/<branch>` keeps the name and the commit of the last
  offer. Only a branch with this name and this commit is an offer. A branch `template/...` of
  the agent is a branch as each other one: when it has the name, the offer gets another one,
  for example `template/v1.3.0-2`.
- Nobody pushes to an offer, the agent deletes it, and it never goes to a remote. The
  automatic copy shows it too. A deleted offer does not come back.
- One offer at a time: a new one takes the place of the last one.
- The request is a plain GET of a public file with the `User-Agent` of the app. It says
  nothing about the installation. The app asks once a day, and one hour after a fault.
- The bundle has at most 32 MiB. git checks each object. It is data of the publisher whom the
  operator chose, and no signature proves it.
- The item `origin_moved` (section 21.12) has a field `template` with the command for the
  guide. It is a fixed text, because an older agent does not know the event.
- The page Repositories shows the version, and if the agent took it or deleted it.

**The update in the machine.** The release has the guide `image/UPDATE.md`, the script
`image/update.sh` and, in `image/rootfs`, the parts outside `/srv/agent`: the service of the
agent, its variables, `tmux.conf` and the login shell.

- The agent merges in a second folder, `/srv/agent-next`. The program goes on with its files.
- `apply` gets and checks the packages in a new temporary folder and saves each file that it will replace. Then
  it swaps. A fault before the swap changes nothing, and a fault in it brings the older
  program back. It never starts the agent again.
- It replaces a file only when the file is as in a release. A file with own changes stays,
  and the new one is beside it as `FILE.new`.
- `/var/lib/agent-update` has the saved files, the packages of the older program and a copy of
  the script. So `update.sh back` works from a shell when the agent does not answer, and
  after a stop in the middle.

## 22. Planned stop and maintenance mode (TASK-288)

An update of the app stops each agent. A planned stop tells the agents first, so that
each one can bring the things that it controls to a safe state.

### 22.1 Terms and states

- **Shutdown**: one planned stop of all agents, from its start to its end.
- **Maintenance mode**: the state in which no agent runs.
- **Gate**: the one object in memory that says if an agent can run
  (`maintenance/gate.py`).

`planned` → `stopping` → `maintenance` → `ended`, or `planned` → `cancelled`.

| State | Gate | Machines | Way out |
|---|---|---|---|
| `planned` | open | run, with all functions | a cancel, each agent is ready, or the time `stops_at` |
| `stopping` | closed | the app stops them | Incus shows no running machine after the last call ended, or the end |
| `maintenance` | closed | off | the end |

- An agent that does not run counts as ready. An agent that never says "ready" gets the
  whole time.
- An agent can say "ready" in the middle of a turn. The app then waits until the agent
  acked the notice, at most 30 s and never past `stops_at`.
- Before an early stop, the app asks Incus which machines run. An agent whose machine it
  finds then gets the notice and its time. A machine between two states, or a start in this
  moment, holds the early stop back.
- **The app never says "maintenance" without a check.** The check is a list of the machines
  from Incus itself, not from the records of the app. The app reads the list after the last
  machine stopped and the last call ended. Each instance of hagent in it must be off, also
  one between two states, and also the machine of a deleted agent. The check needs no
  machine harness.
- When Incus gives no list, or when a machine does not stop, the state stays `stopping`, and
  the app tries again. The field `fault` then says why, in the UI and for the host. The gate
  stays closed.
- An installation with no Incus has nothing to check: the app has no socket that it can open,
  and no agent exists now or existed before. With an agent, a missing socket is a fault.
- **After a restart, the app checks again.** An older version of the app, or a program on the
  host, can have started a machine. The state is `stopping` until the check. The stored row,
  its times and the list of the agents that start again do not change.
- Machines stop in the normal way: Incus gets 30 s for a clean stop, then it kills the
  machine (section 18.11).
- Only an operator or a program on the host ends the mode. The app never does.

### 22.2 Storage

The table `shutdowns` has one row for each shutdown. A unique index permits one open row.
The table `shutdown_agents` has one row for each agent: its notice, its "ready" and its
note, `ran` (the machine ran when the gate closed), `was_on` and `version` (could the agent
run at that moment, and its definition version), and `wants` (something asked for a start
while the gate was closed).

The app reads the open row before it starts a machine. So the mode stays through a
restart and an update, and also through an export and a restore. When `stops_at` passed
while the app was off, the app closes the gate at this moment too. The last known states
then say which machines ran.

An app from before TASK-288 ignores both tables, so a rollback needs no revert file. That
app does not know the mode: **it starts the agents**. After the next update, the open row
counts again, and the app is in the mode. End the mode before a rollback when the agents
must not see two stops.

### 22.3 The gate

Each way that starts an agent or a model call goes through one of three places. No other
code asks for the mode.

| Way | Place |
|---|---|
| Machine start: an inbox item, a change, a start of the app, a revert, the operator | `Machines.start` |
| Model call: the relay of a machine, a chat model or a decision model, for each payer | `Meter.call` |
| A call on the channel: HA, outputs, A2A, rooms and each other path | the channel server |

- The gate has two steps. **Closed**: no machine start and no model call. **Sealed**: the
  channel refuses each call too, with the code `maintenance`. The gate seals after the
  first round of stops, so that a program in the machine can end in a clean way.
- The gate counts what is inside: each machine start, each model call until its last byte,
  each request on the channel and each command of an open HA WebSocket. A call can wait
  between its check and its effect. So the state `maintenance` comes only when the count is
  zero. The app gives the open calls 10 s, and then it cancels them. When a call does not
  end, the state stays `stopping` with a `fault`.
- A model call asks the gate again after its budget reservation. A refused call returns the
  reservation and costs nothing. A cancel in the middle of the reservation waits for the
  database and returns the reservation too.
- The router, the scheduler, the rooms, the peers, a connected program and
  `hagent.invoke` have no check of their own. Their work becomes an inbox item, and the
  machine does not start for it.
- A start or a restart by the operator gives 409 `maintenance`.
- When a program on the host starts a machine in the mode, the app stops it again. The state
  is `stopping` from the moment that the app sees the machine until a new list shows that all
  is off. A list that fails also sends the state back to `stopping`. The app reads the list
  every 5 s. The gate stays sealed, and the stored times do not change.

### 22.4 The items

The app puts an item of the kind `shutdown` into the inbox `default` of each agent. `data`
has `event`, `shutdown_id`, `reason`, `text` and more fields:

| `event` | When | More fields |
|---|---|---|
| `planned` | at the start, to each agent with a machine that runs, and to a machine that starts later in this time | `stops_at`, `prepare_seconds`, `expected_seconds` |
| `cancelled` | at the cancel, to each agent that got the notice | none |
| `ended` | at the end, to each agent that ran before | `stopped_at`, `ended_at`, `seconds` (the real length), `expected_seconds` |

- `text` is one sentence of the app, for a program that does not know the kind.
- The item goes straight into the inbox. No minimum interval, no queue and no limit holds
  it back, and it never merges with another item. A read gives it before older items.
- Each `planned` item expires at the cancel and when the gate closes, also when the agent
  has its lease. So the item never comes back after its lease, and no agent prepares for a
  stop that is over. A late ack of such an item works and changes nothing.
- The default agent reads the inbox before each turn when it is full, so an item of this
  kind goes before the work that it holds. It gives a `planned` item no turn after it read
  the end of this stop.

### 22.5 What happens to other work

The mode treats each agent as the hold treats a machine that the operator stopped (section
18.11):

- Outputs keep their last value, and HA shows them.
- Items wait in the inbox, with the limits of section 6.
- A trigger that fires makes one item. The next fire of the same trigger merges into this
  item and raises its `count`. A trigger with the time in the past does not run again: the
  agent gets the one item after the end.
- An invocation that waits for a result ends at its deadline (60 s by default) with the
  fallback.
- A direct call to a port of an agent gets `machine_busy`.
- The app writes nothing to an entity of another integration.

### 22.6 The host

A deployment runs as root on the host and has no session of a person. It uses the control
socket of the app (`design.md` section 13.5): a Unix socket in the container with the mode
0600. So only root in the container reaches it. No HTTP route changes, and the login stays
as it is.

`python -m hagent_app.maintenance` is the command: `start`, `cancel`, `status`, `wait` and
`end`. `deploy/standalone/README.md` section 7 shows its use. `wait` also works through a
restart of the app. While it waits, it asks only for the state and the fault, which is a
small answer for each number of agents. It prints a fault on the standard error. At the end
it asks for the whole state. The output and the exit status come from this one answer: when
the state changed meanwhile, the new state counts. When this answer is too large, `wait`
prints the state alone.

`status` and `wait` make the app read a new list of Incus before it answers `maintenance`. So
a deployment never relies on an old check. When the list fails or shows a running machine,
the answer is `stopping`, and `wait` goes on.

### 22.7 The end

The app stores the end, opens the gate and starts the agents. It works out the list from
stored facts, in the transaction of the end. So a crash of the app loses no start. An agent
that is on, and that the operator did not stop, starts when one of these is true:

- Its machine ran before the mode (`ran`). Only this agent gets the item `ended`.
- It is new, somebody turned it on or let it run again, or its definition changed
  (`was_on` and `version`).
- An item came into its inbox in the mode.
- Something else asked for a start (`wants`).

Each other agent that was idle before stays off. A request that comes at the moment of the
end waits for it. Then the machine starts as on each day.

The list changes while the mode is on, for example when a person makes an agent. The app
sends the event `maintenance` for each change of the list, and the UI loads the state again
before it asks to end the mode.

### 22.8 Limits

| Value | Default | Limit |
|---|---|---|
| Time to prepare | 300 s | 0 to 86,400 s |
| Expected length | 300 s | 0 to 604,800 s |
| Reason, and note of an agent | none | 500 characters |
| Machines that stop or start at the same time | | 6 |
| Time of the open calls after the last machine stopped | 10 s | |
