# hagent design: the machine harness

Status: accepted on 2026-12-09 (TASK-210.2). TASK-210.3 settled details of
sections 3, 5, 6, 14 and decision D3. Date: 2026-12-09.

This document specifies the interface and the rules of the machine
harness. It does not plan the implementation. The backlog tasks
TASK-210.3 to TASK-210.8 implement it.

Sources:

- ADR 2026-12-08 "Add a sandbox harness with a minimal outer shell"
  (`decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md`).
- ADR 2026-12-08 "Host several agent harnesses behind one surface"
  (`decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md`).
- ADR 2026-12-08 "Run hagent on a dedicated VM next to HA"
  (`decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md`).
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
| Outer shell | The app side of the machine harness. It starts and stops machines, serves the channel and applies the limits. |
| Channel | The HTTP server of the app that one machine reaches. It serves the paths of section 5. |
| Host endpoint | The socket on the host that the channel of one machine listens on. Only that machine can reach it. |
| Channel address | The address of the channel inside the machine: `http://127.0.0.1:3180`, and the socket `/run/hagent/hagent.sock`. |
| Agent endpoint | An HTTP server that the agent runs in its machine and declares as a port (section 8). The app connects to it. |
| Port | A TCP port in the machine that the agent declares, with a mode. |
| Egress proxy | The HTTP proxy of the app that forwards the outbound web requests of a machine. It applies the egress allowlist of the agent. |
| Version | A snapshot of the root file system of a machine, with a time, a label and a reason. |
| Broken version | The state of a machine just before an operator revert. The app keeps it as a version. |
| Native path | A channel path that serves a subset of an existing API (OpenAI, Anthropic, HA, A2A). It uses the error shapes of that API. |
| hagent path | A channel path that serves JSON that only hagent defines. It uses the hagent error shape (section 4). |
| AG-UI | Agent-User Interaction Protocol: an event stream between an agent and a user interface. Section 12 pins the version. |
| A2A | Agent2Agent: a protocol for calls between agents. Section 12 pins the version. |
| MCP | Model Context Protocol: a protocol between a model host and servers of tools and resources. |
| MCP Apps | An MCP extension. A tool declares an HTML view, and the host shows the view in a sandboxed frame. |
| A2UI | Agent-to-User Interface: a declarative JSON format for user interfaces. A client draws it with its own widgets. |
| SSE | Server-sent events: a stream of text events in one HTTP response. |
| Run | One AG-UI exchange: one request to the agent endpoint and its stream of events. |
| Sandbox origin | An HTTP listener of the app on a port of its own for each machine agent. It serves only the content of that agent (section 9). |

## 2. Overview

```
+----------------------------- sandbox host (VM) ------------------------------+
|                                                                              |
|  hagent app (Podman)                         machine (Incus container)       |
|  +-------------------------------+           +-----------------------------+ |
|  | surface: meter, budget,       |  host     | 127.0.0.1:3180  channel     | |
|  | scope check, audit, link      |<--endpoint-| /run/hagent/hagent.sock    | |
|  | machine harness (outer shell) |  (1 per   | 127.0.0.1:3128  egress      | |
|  |  - channel server             |  machine) | /opt/hagent (read-only)     | |
|  |  - egress proxy (allowlist)   |<----------| default agent (systemd)     | |
|  |  - port forwarder             |---------->| agent endpoints (ports)     | |
|  +-------------------------------+           +-----------------------------+ |
|              |                                     no network interface      |
|              +--> providers, HA, integration          except lo              |
+------------------------------------------------------------------------------+
```

- The machine has no network interface except `lo`. Every byte in or
  out goes through an Incus device that the outer shell creates.
- Outbound: the agent calls the channel (model, HA, outputs, agents,
  versions) and the egress proxy (web).
- Inbound: the app calls the agent endpoints that the agent declares:
  AG-UI runs, A2A calls, MCP calls and port traffic (section 7).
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
- The app owns the socket. The socket has mode 0666. The owner is the
  host UID that maps to root in the machine: the pinned
  `security.idmap.base` of the machine (decision D1). Root in the machine
  sees `root` as the owner. The machine sees the host directory through
  a read-only bind, so root in the machine cannot delete or replace the
  socket (TASK-210.3, tested).
- Only host root and the machine may reach a socket. Otherwise each local
  user of the sandbox host could connect to a socket, and the channel
  would treat that user as the agent.
  - `channels/` has mode 0711 and the host owner root. Each user may
    pass, no user may list it.
  - `channels/<machine>/` has mode 0700. Its owner is the pinned
    `security.idmap.base` of the machine. LXC mounts the directory with
    that user ID. A directory of host root with mode 0700 fails the start
    ("Permission denied", tested).
  - The proxy device runs as host root. TASK-210.3 tested that the host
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

| In the machine | What | Mechanism |
|---|---|---|
| `/run/hagent/hagent.sock` | The channel socket. | Two `raw.lxc` mount entries (decision D1): a tmpfs on `/run`, then a read-only bind of the host directory at `/run/hagent`. systemd keeps a `/run` that is already a mount point. |
| `http://127.0.0.1:3180` | The channel over TCP, for stock libraries that need a TCP URL. | Proxy device, `bind=instance`, listen `tcp:127.0.0.1:3180`, connect to the host endpoint of this machine. |
| `http://127.0.0.1:3128` | The egress proxy. | Proxy device, `bind=instance`, listen `tcp:127.0.0.1:3128`, connect to the egress socket of this machine (section 10). |
| `/opt/hagent/` | `hagent` program, `env` file, client files. Read-only. | Directory disk device. The app updates files with an atomic rename. |
| `/usr/bin/hagent` | Symlink to `/opt/hagent/hagent`. | In the image. |
| `/mnt/broken/` | A broken version, read-only, only after a revert with this option. | Disk device (section 11). |

Both channel forms reach the same host endpoint, so both carry the
identity of the machine. TASK-210.3 tested both forms on Incus 6.0.4
with the stock `debian/13` image (`app/tests/test_machine_incus.py`).

A machine has no Incus profile. The outer shell gives it exactly three
devices: the root disk on the machine pool, `/opt/hagent` and the TCP
channel proxy. So a network interface in a profile cannot reach a
machine. The allowlist of the outer shell
(`app/src/hagent_app/machine/allowlist.py`) refuses each other config
key, device name and device value before a request goes to Incus. A
create must set each key of the allowlist, so that no machine starts
without its limits, its isolated idmap or the hagent keys. The machine
has `security.guestapi=false`: it has no `/dev/incus`, which shows the
devices (host paths) and the `user.*` keys.

### 3.3 Environment

`/opt/hagent/env` holds these variables. The values are the same in
every machine. They hold no secret. The image loads the file for each
service and each login shell (TASK-210.8).

| Variable | Value |
|---|---|
| `HAGENT_URL` | `http://127.0.0.1:3180` |
| `HAGENT_SOCKET` | `/run/hagent/hagent.sock` |
| `OPENAI_BASE_URL` | `http://127.0.0.1:3180/llm/openai/v1` |
| `OPENAI_API_KEY` | `hagent` |
| `ANTHROPIC_BASE_URL` | `http://127.0.0.1:3180/llm/anthropic` |
| `ANTHROPIC_API_KEY` | `hagent` |
| `HASS_SERVER`, `HA_URL` | `http://127.0.0.1:3180/ha` |
| `HASS_TOKEN`, `HA_TOKEN` | `hagent` |
| `HTTP_PROXY`, `HTTPS_PROXY`, `http_proxy`, `https_proxy` | `http://127.0.0.1:3128` |
| `NO_PROXY`, `no_proxy` | `127.0.0.1,localhost,::1` |

Reasons:

- The OpenAI and Anthropic SDKs refuse to start without a key. Pydantic
  AI refuses an Anthropic model without `ANTHROPIC_API_KEY`. So each key
  variable has the dummy value `hagent`. The channel ignores the value
  of any key or token (section 3.1).
- The OpenAI SDK base URL includes `/v1`. The Anthropic SDK appends
  `/v1/messages` to its base URL. The values follow these rules.
- `NO_PROXY` keeps channel calls out of the egress proxy.

### 3.4 HTTP rules of the channel

- HTTP/1.1. The channel accepts WebSocket upgrades on the HA WebSocket
  path only.
- Streams use SSE with no buffering (tested in the spike).
- A request has an optional header `Hagent-Run`: the AG-UI run ID that
  the request belongs to. The surface uses it only to group records for
  Inspect and Report (section 13). It never changes a scope, a budget or
  an identity.
- Each response has the header `Hagent-Request`: the ID of the record of
  the call.

### 3.5 The default image and the default agent (TASK-210.8)

**Image.** The outer shell makes each new machine from the image alias
`hagent-default` (setting `machine.image`).

- Content: Debian 13 `minbase` with `systemd-sysv`, `dbus`,
  `ca-certificates`, `curl`, `python3` (3.13), `python3-venv`, `procps`,
  `iproute2`, `less`, `jq` and `tzdata`. uv is in `/usr/local/bin`.
  Unpacked size: 363 MiB.
- `/usr/bin/hagent` is a symlink to `/opt/hagent/hagent`. `/opt/hagent`
  is an empty mount point. The disk device of the outer shell covers it,
  so the image puts nothing else there.
- `/etc/systemd/system/service.d/10-hagent-env.conf` gives each service
  `EnvironmentFile=-/opt/hagent/env`. `/etc/profile.d/hagent.sh` loads the
  file in each login shell. `incus exec` without a login shell does not
  load it.
- The image has no tmpfiles entry for `/run/hagent`: decision D1 (a)
  mounts the channel directory there.
- `/etc/machine-id` is empty, so each machine gets its own ID at its
  first start. `/etc/hagent-image` names the image version.
- `systemd-modules-load.service` is masked. A container cannot load
  kernel modules, so without the mask each machine starts `degraded`.

**Build.** `deploy/machine/image/build.sh` runs mmdebstrap in a builder
container. The pins are in `deploy/machine/image/pins.env`:

- the builder `debian:trixie-slim` by digest;
- one time of `snapshot.debian.org` for every Debian package of the
  builder and of the image;
- the Python packages of `machine-agent/uv.lock`, installed offline from
  the build with `--require-hashes` and wheels only;
- uv by version and SHA-256.

`SOURCE_DATE_EPOCH` is the snapshot time, so the tar files and the
compiled Python files hold no build time. Two builds give the same
fingerprint. The image metadata has the templates for `/etc/hostname` and
`/etc/hosts`.

**Default agent.** `machine-agent/` holds the source. It runs as
`hagent-agent.service` (enabled, `Restart=always`).

- It serves AG-UI on `127.0.0.1:8700` with the Pydantic AI 2.80
  `AGUIAdapter`. At each start it declares the port `chat` with the mode
  `agui` through `PUT /ports/chat`, and tries again until the channel
  answers.
- The app sends only the new message of each run (section 7.1). So the
  agent keeps the history of each thread in its machine
  (`/var/lib/hagent-agent/threads/`), with `manage_message_history`
  `server`.
- The model is `HAGENT_AGENT_MODEL` from `/etc/default/hagent-agent`,
  else `chat_model.key` of `GET /self`. When `chat_model.problem` is set,
  the agent refuses each run with 503 "no model" and the cause. It does
  not fall back to another model of `models` (TASK-210.12). A key that starts with
  `anthropic/` uses the Anthropic path of the channel. Each other key uses
  the OpenAI chat completions path.
- An Anthropic call has the output limit `HAGENT_AGENT_MAX_TOKENS`
  (default 4096). Without a limit, Pydantic AI asks for the full output
  limit of the model. The channel reserves the cost of that limit, and
  the reservation is above the default daily budget of 0.50 USD (2.56
  USD for one model). The OpenAI path gets no limit from the agent: the
  channel reserves `chat_max_output_tokens` for it.
- The instructions are `/etc/hagent-agent/instructions.md` (the agent can
  change them), then the operator instructions of `GET /self`.
- The tool `shell` runs one command with `bash -lc` as root. The time
  limit is 120 s by default, at most 600 s. Each output stream is cut
  after 16 KiB.
- A run loads the history at its start and appends its new messages at
  its end, under a lock of the thread. Two runs of one thread at the same
  time both keep their messages, but the second run does not see the
  first one.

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
| `not_supported` | The path or command is outside the subset. | 404 | `invalid_request_error`, `not_supported` | `not_found_error` | 404 | `unknown_command` |
| `scope_denied` | The scope check refused the call. | 403 | `permission_error`, `scope_denied` | `permission_error` | 403 | `unauthorized` |
| `model_not_allowed` | The model is unknown or `allowed_models` does not allow it. | 403 | `permission_error`, `model_not_allowed` | `permission_error` | n/a | n/a |
| `budget_spent` | A budget refused the reservation. | 402 | `insufficient_quota`, `budget_spent` | `billing_error` | n/a | n/a |
| `rate_limited` | A runaway limit refused the call. | 429 | `rate_limit_error`, `rate_limited` | `rate_limit_error` | 429 | `home_assistant_error` |
| `too_large` | The request or a result is past a size limit. | 413 | `invalid_request_error`, `too_large` | `request_too_large` | 413 | `invalid_format` |
| `outputs_too_large` | An output change makes the outputs list too large (design section 11). | 413 | n/a | n/a | n/a | n/a |
| `peer_*` | A peer check refused an A2A call. The codes of design section 7.7. The A2A error format carries the code (section 5.5). | 403 | n/a | n/a | n/a | n/a |
| `egress_denied` | The egress allowlist refused a host. | 403 | n/a | n/a | n/a | n/a |
| `ha_unavailable` | The HA connection is down. | 503 | n/a | n/a | 503 | `home_assistant_error` |
| `upstream_error` | The provider or HA failed. | 502 | `api_error` | `api_error` | 500 | `home_assistant_error` |
| `machine_busy` | The agent endpoint did not answer. Inbound only (section 7). | 503 | n/a | n/a | n/a | n/a |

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
    result message `success: false`.
  - AG-UI: a `RUN_ERROR` event.
- **The HA REST error body** is `{"message": "<text>", "code": "<code>"}`.
  HA Core sends `{"message": ...}` and adds the optional field `code`
  (`HomeAssistantView.json_message`, checked in HA Core 2026.10 by
  TASK-210.4). The code also goes into the text and into the header
  `Hagent-Error`.

## 5. Channel paths

Each row of the summary table has its own section below. "Scope" says
which check applies. "Budget" says whether the call pays.

| Path | Kind | Scope | Budget |
|---|---|---|---|
| `/llm/openai/v1/...`, `/llm/anthropic/v1/...` | native | `allowed_models`, harness model settings | yes: reserve, meter, settle |
| `/ha/api/...`, `/ha/api/websocket` | native | HA level and scope of design section 8 | no |
| `/outputs/...` | hagent | the agent's own outputs and devices | no |
| `/self` | hagent | the agent itself | no |
| `/agents/...` | hagent | the `peers.send_to` list | no |
| `/a2a/<agent>/...` | native (A2A) | peer allowlists of both agents | the receiver pays its own turns |
| `/ports/...` | hagent | the agent's own ports | no |
| `/ui/...` | hagent and AG-UI | the agent's own chat | no |
| `/versions/...`, `/backup` | hagent | the agent's own machine | no (disk cap) |

The channel answers any other path with `not_supported`. Until the task
of a path is done, the path answers HTTP 501 with the code
`not_supported`, a message that names the task, and
`x-should-retry: false` (TASK-210.3). The channel sends
`x-should-retry: false` with each status of 500 or above, because the
SDKs retry such a status. This also covers faults that can pass, such as
`ha_unavailable` (503). That is intended: the SDKs retry at once in a
short loop, and the agent code decides when to try again.

### 5.1 Model APIs: `/llm/openai/v1/...` and `/llm/anthropic/v1/...`

**Subset.** Pydantic AI 2.80.0, `openai` 3.66.0 and `anthropic` 2.18.0
use these paths on their default path. The channel serves only these:

| Path | API | Request | Response |
|---|---|---|---|
| `POST /llm/openai/v1/chat/completions` | OpenAI chat completions | the OpenAI body | JSON, or SSE when `stream` is true |
| `POST /llm/openai/v1/responses` | OpenAI responses | the OpenAI body | JSON, or SSE when `stream` is true |
| `POST /llm/anthropic/v1/messages` | Anthropic messages | the Anthropic body; any query string is ignored | JSON, or SSE when `stream` is true |
| `GET /llm/openai/v1/models` | OpenAI model list | none | the models that the agent may use |

Out of the subset, with `not_supported`: token count paths, response
retrieve, cancel and compaction, files, batches, embeddings, images,
audio and the responses WebSocket. Each is behind an opt-in setting of
Pydantic AI, so a stock agent does not need it. The model list is cheap,
and other tools read it to check a key.

**Request rules.**

- The channel accepts a key in `Authorization: Bearer` or in
  `x-api-key`, and ignores it. It removes both headers and adds the
  upstream key of the surface.
- It passes `anthropic-version` and `anthropic-beta` through.
- `model` must name a model that the meter knows and that the setting
  `allowed_models` allows (TASK-157). The harness settings of the machine
  harness can narrow the list (ADR note of 2026-12-09 on per-harness
  settings). Else: `model_not_allowed`.
- The surface routes the call to the provider and pins the upstream as
  for the other harnesses (design section 16).

**Budget rules.**

- The meter reserves the expected cost before the upstream call, as
  design section 17 says: the prompt with a cold cache, and the full
  output limit. A request without `max_tokens` (OpenAI) reserves the
  output limit of the model from the price table. The channel does not
  add a field to the request.
- The reservation counts against the daily budget of the agent and the
  installation budget. A refusal returns `budget_spent` before any byte
  goes to the provider.
- The meter settles the cost from the usage of the response. OpenRouter
  sends usage with each response, and with the last chunk of a stream.
  A stream that stops with no usage costs an estimate, at most the
  reservation (design section 18).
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
- The reservation: the whole request body as input (3 characters for
  each token, at most the context window), and the output limit of the
  request (`max_tokens`, `max_completion_tokens` or `max_output_tokens`).
  The price table has no output limit for each model. So a request
  without a limit reserves the setting `chat_max_output_tokens`, and the
  meter records the real cost after the call.
- The reservation counts one choice. A chat request with `n` above 1
  makes more output. The tools of the responses API that have a fee of
  their own (`web_search`, `code_interpreter`) are not in the token
  price. After an OpenRouter call, the meter records the real cost
  (`usage.cost`). After a direct OpenAI call, the recorded cost does not
  hold these parts.
- A direct OpenAI chat stream sends its usage only when the request sets
  `stream_options.include_usage`. The channel does not add the field. A
  stream without usage costs an estimate (design section 18). The relay
  counts the UTF-8 bytes of the streamed output (the text, the thinking
  text and the tool call arguments of each delta, also of each choice).
  The estimate is the input of the reservation plus 1 output token for
  each 4 bytes, at most the reservation. The same rule applies to a
  stream that the machine or the provider cuts before its usage, and to
  an Anthropic stream with `message_start` but no `message_delta`.
- A provider reply with HTTP 401 or 403 can hold a part of the key. The
  machine gets `upstream_error` (502) in its place. Only the headers
  `content-type`, `retry-after`, `retry-after-ms`, `x-request-id`,
  `request-id`, `openai-processing-ms` and `x-should-retry` of a provider
  reply reach the machine.
- Another provider error passes with its status and its headers. The
  channel does not add `x-should-retry: false` to it, so the SDK retries
  a short fault (for example 500, 503 or the Anthropic 529). The errors
  of the channel itself (a refusal, the 502 of the key case, a reply that
  is not JSON) carry `x-should-retry: false`.
- The meter records each call with the purpose `machine`.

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
| `GET /ha/api/states` | The states of the entities in the read scope. | filter |
| `GET /ha/api/states/<entity_id>` | One state. | read scope, else `not_found` |
| `GET /ha/api/services` | The services that the agent may call, with the `response` field of each. | filter |
| `POST /ha/api/services/<domain>/<service>[?return_response]` | The HA response. | the full service check of design section 8 |
| `GET /ha/api/history/period/<time>` | History of the entities in the read scope. A request without `filter_entity_id` gets the read scope. | filter |
| `GET /ha/api/logbook/<time>` | Logbook entries of the entities in the read scope. Entries without an entity are left out. | filter |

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
| `subscribe_events` (with or without `event_type`) | Events. | each event is filtered (below) |
| `subscribe_entities` | State changes in the compressed HA form. | filter |
| `unsubscribe_events` | Result. | own subscriptions only |
| `config/entity_registry/list`, `config/device_registry/list`, `config/area_registry/list` | The registry entries. | entities in the read scope, and the devices and areas of those entities |

Out of the subset, with `not_supported` (REST) or `unknown_command`
(WebSocket):

- `POST` and `DELETE` on `/api/states/<id>`, `/api/events/<type>` and
  `fire_event`: they write state or events without the service check.
- `/api/template`, `render_template` and `subscribe_trigger`: a template
  or a trigger can read any entity, so it passes the scope.
- `config/check_config`, `error_log`, `camera_proxy`, `intent`, the
  stream paths, `calendars`, registry updates and `config_entries/*`.
  They need admin rights or they show data outside the scope.
- WebSocket history and statistics commands: no common library uses
  them, and the REST history covers the need.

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
  origin `machine`. So a call of an agent with outputs and the level
  `none` can still change its own outputs, as design section 8 permits.
  Reads need the level `read`, `control` or `admin`.
- `POST /ha/api/services/...` answers `[]`, or
  `{"changed_states": [], "service_response": ...}` with
  `return_response`. The channel does not collect the changed states.
  The REST body holds the target keys (`entity_id`, `device_id`,
  `area_id`, `floor_id`, `label_id`) and the service data together. The
  channel splits them before the scope check.
- `GET /ha/api/services` lists a service when the services list of the
  scope permits it, and the domain is a domain of the control scope or
  of an output, or the service is response-only and on the read path.
- `subscribe_entities` sends the first states as `a` (add), then each
  change of an entity in the scope as `a` with the full new state, or as
  `r` (remove). It sends no `c` (diff) messages. An optional
  `entity_ids` list narrows it.
- The scope check of an event uses a cached scope. A definition change
  of the agent clears the cache at once. The cache also ends after 5 s
  and after a registry reload.
- A machine whose reader is too slow loses its subscriptions when more
  than 2000 events wait on one connection. The channel ends each
  subscription of the connection with a result message with `success:
  false` and the code `home_assistant_error`, and logs one warning.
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
  `code_read` flag, so the retention rule of code agents
  (`code/retention.py`) deletes it on time.
- The table stores the origin `machine` as the flag column
  `tool_audit.machine` with the column `origin` NULL. A change of the
  CHECK of `origin` rewrites the whole table and grows the WAL by about
  the table size. The flag column costs one read of the table at the
  migration and no write. The API shows `origin: "machine"`.

### 5.3 Outputs: `/outputs/...`

The output model of ADR 2026-11-26 and design section 11, with the same
rules: own outputs only, at most `guardrails.max_outputs`, 120 value
changes in 60 s, the 1 MiB bound and managed devices.

| Request | Body | Response |
|---|---|---|
| `GET /outputs` | none | `{"outputs": [<output>], "devices": [<device>]}` |
| `PUT /outputs/<key>` | the output spec: `name`, `platform`, `unit`, `device_class`, `state_class`, `options`, `icon`, `device` | `201` or `200` with `<output>` |
| `DELETE /outputs/<key>` | none | `204` |
| `POST /outputs/<key>/value` | `{"value": <value>, "attributes": {...}}` | `200` with `{"changed": true or false, "value_at": "<time>"}` |
| `PUT /outputs/devices/<key>` | the device spec: `name`, `area` | `201` or `200` with `<device>` |
| `DELETE /outputs/devices/<key>` | none | `204`, or `device_in_use` |

`<output>` has the fields of `docs/link.md`, "Managed outputs". `key` and
`platform` cannot change. The errors are the codes of the output tools:
`bad_request`, `not_found`, `rate_limited`, `outputs_too_large` and
`device_in_use` (409).

### 5.4 Facts: `/self` and `/agents/...`

`GET /self` returns facts about the agent. It shows no secret. The
budget shows the daily budget, the spend of today and the end of the
budget day from the meter (TASK-210.4).

```json
{
  "agent_id": "a1b2c3",
  "name": "Room climate",
  "kind": "machine",
  "channel_version": 1,
  "app_version": "0.6.0",
  "operator_instructions": "...",
  "budget": {"daily_usd": 0.5, "spent_today_usd": 0.12, "day_ends": "2026-12-10T00:00:00Z"},
  "chat_model": {"key": "openai/gpt-5.2", "problem": null},
  "models": ["openai/gpt-5.2", "anthropic/claude-sonnet-5-5"],
  "limits": {"memory_mib": 1024, "cpu_percent": 100, "processes": 1000, "disk_gib": 10},
  "ha": {"level": "control", "entities": 42},
  "egress": {"allow": ["deb.debian.org:443"]},
  "ports": [<port>],
  "peers": {"send_to": ["b4d5e6"], "accept_from": ["b4d5e6"]}
}
```

- `chat_model` is the chat model of the definition. `problem` is null
  when the agent can call the model now. Else it names the cause: the
  provider has no key, `allowed_models` does not allow the model, the app
  does not know the model, or the model providers of the app have not
  started. The relay gives the cause from the key, provider and model
  checks of a model call (TASK-210.12). A model with no known price
  passes here; a call to it fails with `model_not_allowed` and the cause.
- `models` lists the model keys that the agent may call now: the models
  of the catalogue that `allowed_models` of the machine harness allows,
  for each provider with a key. The chat model comes first. The list
  never holds a pattern of `allowed_models` such as `*`. When the agent
  cannot call its chat model, the list is empty. So an agent that takes
  the first key does not use a model that the operator did not choose
  (TASK-210.12).
- `GET /self/scope` returns the resolved read and control scope as lists
  of entity IDs, and the allowed services: `{"level", "read", "control",
  "outputs", "services"}`. The lists hold only entities that HA knows.
  `services` is the services list of the scope (empty: no list).
- `GET /agents` lists the agents in `peers.send_to` that exist and are
  on: `agent_id`, `name`, `kind`, a short description and `a2a` (true
  when the agent accepts A2A calls, section 5.5).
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
- **Receiver kinds.** A machine agent receives A2A on its `a2a` port
  (section 8). An agent of another kind receives a `SendMessage` as a
  peer message (design section 7.7): the text parts, at most 4000
  characters. The reply is a task in the state `TASK_STATE_SUBMITTED`
  with the invocation ID as task ID. The other A2A methods return
  `not_supported` for such a receiver.
- **Senders of other kinds.** A peer message from a code or pipeline
  agent to a machine agent arrives as an A2A `SendMessage` on its `a2a`
  port, or as an AG-UI run with the source `peer` when it has no `a2a`
  port (section 7).
- **Budget.** The receiver pays for its own work from its own budget.
- **Agent card.** The channel rewrites each URL in the card
  (`supportedInterfaces[].url`) to
  `http://127.0.0.1:3180/a2a/<agent>`, so that a stock A2A client in the
  sender calls the channel and not a loopback port of its own machine.
  The app makes the card of a code or pipeline receiver: its name, its
  description, one skill "message" and the HTTP+JSON interface.
- **Errors.** `/a2a` errors use the error format of the A2A 1.0.1
  HTTP+JSON binding, with the hagent code (for example
  `peer_not_accepted`) in the error details. The research did not check
  the exact shape. TASK-210.6 checks it against `a2a-sdk` 1.4.1.
- **Data, not instructions.** The app marks the sender in the A2A
  message metadata (`hagent.sender`: agent ID and name). It does not
  change the text.

### 5.6 Ports: `/ports/...`

| Request | Body | Response |
|---|---|---|
| `GET /ports` | none | `{"ports": [<port>]}` |
| `PUT /ports/<name>` | `{"port": 8080, "mode": "ui", "title": "Heating graph", "path": "/"}` | `201` or `200` with `<port>` |
| `DELETE /ports/<name>` | none | `204` |

`<port>` adds `state` (`active`, `waiting_opt_in` or `refused`) and
`url` (the address for the operator, or `null`). Section 8 gives the
modes and the rules. Errors: `bad_request` (bad name, port or mode),
`not_found`, `rate_limited` (more than 16 ports).

### 5.7 Operator chat: `/ui/...`

The operator chat uses AG-UI 1.0. The main direction is inbound: the app
starts a run on the `agui` port of the agent (section 7). The channel has
three paths for what the agent starts itself:

| Request | Body | Response |
|---|---|---|
| `POST /ui/events` | An SSE stream or a JSON array of AG-UI events of one run that the agent starts itself. It starts with `RUN_STARTED`, with the `threadId` from `GET /ui/thread`, and ends with `RUN_FINISHED` or `RUN_ERROR`. | `200` with `{"run_id": "..."}` after the end. |
| `GET /ui/thread` | none | `{"thread_id": "...", "open_pins": [...]}` |
| `POST /ui/pins` | `{"title": "...", "text": "..."}` or `{"title": "...", "message_id": "..."}` | `201` with `{"pin_id": "..."}` |
| `DELETE /ui/pins/<id>` | none | `204` |

Rules:

- The scope is the agent's own chat. A pin or a message of another
  agent is `not_found`.
- The pin rules of `docs/design-code-first.md` section 11.7 apply: at
  most 20 open pins, a title of at most 120 characters, one HA notice for
  each new pin, at most 10 notices in one hour.
- The surface checks each event against the AG-UI 1.0 schema. A stream
  with a bad event ends with `bad_request`. The events before it stay in
  the record.
- Text of the agent is model text. The UI shows it as such. It never
  shows it as an operator message.

### 5.8 Versions and backup: `/versions/...` and `/backup`

| Request | Body | Response |
|---|---|---|
| `GET /versions` | none | `{"versions": [<version>], "disk_used_bytes": 0, "disk_cap_bytes": 0}` |
| `POST /versions` | `{"label": "before the new pipeline"}` | `201` with `<version>` |
| `GET /backup` | none | `{"exclude": ["/var/cache/**", "/home/agent/models/**"]}` |
| `PUT /backup` | `{"exclude": [...]}` | `200` |

`<version>` has `id`, `time`, `label`, `reason` (`agent`, `schedule`,
`definition_change`, `before_revert`), `bytes` (the exclusive size) and
`broken` (true for the broken version of a revert).

Rules:

- The agent can save a version and read the list. Only the operator
  reverts or deletes a version (section 11).
- A save past the disk cap first removes old versions by the retention
  rule. If it still does not fit, the save fails with `too_large`.
- At most 60 agent saves in one day (runaway limit, `rate_limited`).
- `exclude` holds at most 100 absolute glob patterns in the machine.
  The exclusions apply to the export only, not to versions.

### 5.9 The definition fields that the machine path reads (TASK-210.13)

The machine runs its own loop, tools and memory. So the outer shell and
the surface read only a few fields of the agent definition. The descriptor
of the machine harness lists them in `shown_fields`, the whitelist of the
definition view. `app/tests/test_machine_fields.py` proves each read.

| Field | Reader |
|---|---|
| `name`, `kind` | `GET /self`; the router picks the harness by the kind. |
| `models.chat` | `GET /self` lists it first. The default agent takes the first model at each run. The machine screen shows it, and the operator changes it there. A model change from the machine screen removes `reasoning_effort`. |
| `tools.ha.level`, `tools.ha.scope.*`, `tools.ha.services`, `inputs.*`, `outputs` | The HA path of the channel (section 5.2) and `GET /self/scope`. |
| `peers.accept_from` | `GET /self`. The peer check of a message to the machine reads it. |
| `peers.max_depth`, `peers.max_per_hour` | The peer check of a message to the machine: the lower limit of the two agents applies. |
| `budget.daily_usd` | The meter, for each model call of the channel. `GET /self` gives it in `budget.daily_usd`. |
| `concurrency.*` | The router: the queue of the agent. |
| `on_failure.*` | The router: the result of an invocation that the machine cannot take (section 7.2). |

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

## 6. Limits

The budget is the guardrail. The limits below only stop a runaway, so
each limit is far above normal use. The machine harness settings hold
the values (per-harness settings, ADR note of 2026-12-09). Until the
per-harness settings exist, the `machine` section of `options.json`
holds the machine limits (`deploy/machine/README.md`). The outer shell
applies each limit outside the machine.

The btrfs quota counts the shared data of the image. So the root disk
size is the disk limit plus the setting `image_size_mib` (the Incus API
does not report the unpacked image size). A full machine cannot start,
because Incus writes `backup.yaml` into its volume. The outer shell then
sets the root disk size to the limit, the image and the reserve
(`disk_reserve_mib`, 64 MiB), and starts the machine again. It sets the
size, so a second full start does not grow the disk again. `GET /self`
shows `limits.disk_full`. A stop of a full machine stops it, but Incus
reports an error. The outer shell reads the state after a stop error.

| Limit | Default | Where | When it is hit |
|---|---|---|---|
| Memory | 1 GiB | `limits.memory` | The kernel stops a process in the machine (OOM). |
| CPU | 1 CPU (`limits.cpu.allowance` 100ms/100ms) | Incus | The machine runs slower. |
| Processes | 2000 | `limits.processes` | A fork fails. |
| Root disk | 10 GiB | root disk size | A write fails with "no space". |
| Version disk | 10 GiB of exclusive snapshot data | outer shell | Retention removes old versions. |
| Open channel requests | 256 | channel server | `rate_limited` |
| Channel request body | 32 MiB | channel server | `too_large` |
| Model calls running at the same time | 16 | channel server | `rate_limited` |
| HA calls | 600 in 60 s | channel server | `rate_limited` |
| HA WebSocket subscriptions | 200 for each connection | channel server | `rate_limited` |
| Output value changes | 120 in 60 s | output service | `rate_limited` |
| Ports | 16 | channel server | `rate_limited` |
| Pins | 20 open | pin service | `rate_limited` |
| A2A sends | `peers.max_per_hour` for each pair | peer service | `peer_rate_limit` |
| Egress | 1 GiB a day | egress proxy | `egress_denied` with HTTP 429 |
| AG-UI run of the agent (`POST /ui/events`) | 1 hour, 16 MiB of events | channel server | the run ends with `RUN_ERROR` |
| Runs that the agent starts (`POST /ui/events`) | 600 runs or 512 MiB of events in one hour, for each agent | channel server | `429 rate_limited`; the app records no run |

Root in the machine cannot change a limit (spike, section 5). The
settings view shows the limits. A hit of a limit goes into the record of
the agent and into Report.

## 7. Inbound calls and agent endpoints

The app needs to reach the agent for operator chat, invocations,
triggers, peer messages, A2A calls and MCP Apps views. AG-UI and A2A
treat the agent as the server, and Pydantic AI serves AG-UI with its
`AGUIAdapter`. So the agent serves its inbound protocols on agent
endpoints in its machine, and the app connects to them. There is one
mechanism for every inbound flow: an agent endpoint is a port of
section 8 with a reserved mode.

| Mode | Protocol | What the app sends |
|---|---|---|
| `agui` | AG-UI 1.0, HTTP POST with an SSE response | Operator chat messages, invocations, trigger and wake deliveries, and peer messages when the agent has no `a2a` port. |
| `a2a` | A2A 1.0, HTTP+JSON binding | A2A calls and peer messages from other agents. |
| `mcp` | MCP, streamable HTTP | The `tools/call` and `resources/read` requests of MCP Apps views (section 9). |

A machine has at most one port of each of these modes.

### 7.1 AG-UI runs that the app starts

The app sends a `RunAgentInput` to the `agui` port:

- `threadId`: the operator thread for chat. Each invocation gets a thread
  of its own.
- `runId`: a new ID that the app makes.
- `messages`: the new message. For chat, the operator text and its
  attachments. For an invocation, the invocation data as one user
  message in a data frame.
- `forwardedProps.hagent`: `{"source": "chat" | "invoke" | "trigger" |
  "wake" | "peer", "invocation_id": "...", "result_schema": {...} | null,
  "trigger": {...} | null, "peer": {...} | null}`.
- `resume`: the operator answers to AG-UI interrupts of an earlier run.

The result of an invocation:

- The agent sends a `CUSTOM` event with the name `hagent.result` and the
  result as `value`. Without it, the text of the last assistant message
  of the run is the result.
- With `result_schema`, the surface checks the result against the
  schema. A result that fails the check ends the invocation with the
  error `invalid_result`. The surface does not ask again: the agent owns
  its loop.
- `RUN_ERROR` ends the invocation with the error of the event.
- A run that ends with an interrupt outcome stays open for the operator.
  The app shows each interrupt as a pin and sends the answer in the
  `resume` field of the next run.

### 7.2 When an agent endpoint does not answer

- The machine is stopped: the app starts it, then waits at most 60 s
  for the port.
- The port does not answer or the agent did not declare it: an operator
  message waits in the chat, and the app tries again with a backoff from
  10 s to 10 minutes. An invocation fails with `machine_busy` after 60 s,
  and HA gets the on-failure result (design section 9.7).
- A trigger or a wake waits, as for the code harness, and the next
  attempt delivers all waiting reasons in one run.

### 7.3 Port forwarding

For each declared port, the outer shell adds an Incus proxy device with
`bind=host`. It listens on a UNIX socket in the host directory of the
machine and connects to `tcp:127.0.0.1:<port>` in the machine. The app
connects to that socket. No port of the machine listens on a host network
address. The spike did not test proxy devices with `bind=host`
(TASK-210.6 tests them).

## 8. Port modes

The agent declares each port through `/ports` (section 5.6).

| Mode | Who calls it | Path in the app | Opt-in | Rules |
|---|---|---|---|---|
| `ui` | The operator, in a frame of the agent view | the sandbox origin of the agent, `/<name>/...` | none | Section 9 rules for agent content. The UI shows the port as a tab or a link. |
| `api` | The operator | the sandbox origin of the agent, `/<name>/...` | none | Section 9. Other agents cannot call an `api` port in the first version. They use A2A. TASK-165 can add agent calls with the peer checks. |
| `a2a` | Other agents | channel `/a2a/<agent>/...` of the caller | none | Section 5.5. |
| `agui` | The app | none (internal) | none | Section 7.1. |
| `mcp` | The app, for MCP Apps views | none (internal) | none | Section 9. |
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

## 9. Agent content in the operator browser

`ui` ports and MCP Apps views put HTML of the agent in the browser of
the operator. The UI has no login, and the address guard passes the
browser of the operator. Without the rules below, a page of the agent
could call the management API as the operator.

- **One origin for each agent.** The app serves the content of a
  machine agent only from the sandbox origin of that agent: a listener
  port of its own, from a range in the machine harness settings
  (default 18000 to 18999). The app gives the port at the create of the
  agent and keeps it. The management UI and API never serve agent
  content. Pages of two agents never share an origin, so a page of one
  agent cannot read the ports of another agent. A `ui` page can call its
  own `api` and `ui` ports with normal same-origin requests.
- **The sandbox origin serves:** the `ui` and `api` ports of its agent
  and the MCP Apps sandbox proxy page for the views of its agent. The
  proxy page runs with `allow-same-origin`, as MCP Apps requires.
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
- **MCP Apps views** follow the MCP Apps rules for a web host: a
  double-frame sandbox proxy on the sandbox origin, and the CSP that the
  view declares, else the strict default (`default-src 'none'`). A view
  request (`tools/call`, `resources/read`) goes from the frame to the
  hagent UI by `postMessage`. The UI sends it to the app, and the app
  forwards it to the `mcp` port of the agent. The audit log records each
  forwarded view request. Without an `mcp` port, a view only shows data:
  each view request fails.
- **Delivery of a view.** Pydantic AI forwards MCP Apps tool results to
  AG-UI clients as `ACTIVITY_SNAPSHOT` events (Pydantic AI 2.57 and
  later). The surface takes the view resource (`ui://` URI, MIME type
  `text/html;profile=mcp-app`) from the run or from the `mcp` port, and
  stores it with the chat record. TASK-210.5 checks the exact event
  content against Pydantic AI 2.80.

### 9.1 As built in TASK-210.5

TASK-210.5 built the views and the Origin check. These points differ
from the rules above, or add to them:

- **The event of a view.** Pydantic AI 2.80 sends one
  `ACTIVITY_SNAPSHOT` event for each MCP Apps tool result. Its
  `activityType` is `mcp-apps`. Its `content` holds `resourceUri`,
  `toolInput`, `result` (the MCP `CallToolResult`), `serverId` and
  `serverHash`. The event does not hold the HTML of the view.
- **The HTML of a view.** The UI reads the HTML from the `mcp` port
  (`resources/read`) each time it shows the view. The app does not store
  it with the chat record yet. So a view of an old run shows only while
  the agent serves the resource.
- **The view policy.** Each view gets the strict default policy
  (`default-src 'none'`, inline scripts and styles, images and fonts
  from `data:`). The app does not apply the CSP that a view declares
  (`connectDomains` and the other domain lists) yet.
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
  input and result, and forwards `tools/call` and `resources/read`. It
  refuses each other request of a view (`ui/open-link`, `ui/message` and
  the others) with the JSON-RPC error `-32601`.
- **The Origin check** runs on each standalone install, with or without
  the machine harness (`ingress/origin.py`). A standalone install has no
  login, so the check also stops cross-site requests and DNS rebinding
  from other pages in the browser of the operator. It compares `Host`
  with a list of UI hosts (loopback, `link.host`, `ingress.ui_origins`),
  not with the request itself. It compares `Origin` with `Host`, port
  included, so a sandbox origin on the same host fails. On an HA app
  install, it passes each request from the Supervisor address: Ingress
  forwards the `Origin` and `Host` of the browser (the HA host), and the
  HA login protects Ingress. `docs/api.md` gives the rules.
- **Publish the range.** The sandbox origins are on the host of the UI.
  A container install must publish the port range on the same address as
  the UI port (`deploy/machine/hagent.container.d-machine.conf`).
- **Run records.** The app stores the folded chat items of a run when
  the run ends (`machine_runs.items`). A chat read folds the events only
  of a run that runs. A running run sends its change event at most once
  each second. The pipeline retention deletes the runs of a deleted
  agent. At each start, the app ends each run that an earlier process
  left in `running`.
- **Browser check.** `scripts/view-isolation/` is a manual check in
  Chrome (`serve.py` and `check.mjs`; the head of each file gives the
  steps). It puts a hostile view in the frames of two agents, on the real
  sandbox origins. The view could not read the document, the location or
  the storage of its parents, or its own storage or cookies. It could not
  fetch the API of the UI or the sandbox origin. A form post, a
  navigation of the view itself, a top navigation and `window.open` did
  not reach the UI either. A forged JSON-RPC request of a view reaches the
  UI from the view window, not from the proxy window, so the UI drops it
  (`McpAppView.tsx` checks `event.source`). A view can post a message to
  the view of another agent; the MCP Apps SDK of the receiver checks
  `event.source`, so this is defence in depth only. The check is not part
  of `mise run check`.
- **WebRTC.** The CSP does not cover WebRTC, so a view can open an
  `RTCPeerConnection`. A view can send only data that the agent already
  has, so the design accepts this.
- **Pydantic AI version.** The `ACTIVITY_SNAPSHOT` shape is from Pydantic
  AI 2.80, and the app pins an older version. That is correct: the agent
  runs its own Pydantic AI in the machine, not the version of the app.

## 10. Egress

- The machine has no network interface except `lo`, so no route out and
  no DNS (spike, section 6).
- The proxy device at `127.0.0.1:3128` connects to an egress socket in
  the host directory of the machine. The egress proxy knows the agent
  from that socket, so it applies the allowlist of that agent.
- The allowlist holds `host:port` entries and `*.domain:port` entries.
  The default is empty. Only the operator changes it, in the definition
  of the agent.
- HTTPS goes through `CONNECT`. The proxy checks the host and the port
  and does not read the TLS content. Plain HTTP requests get the same
  check on the `Host` of the request.
- The proxy resolves each name itself. It refuses a target address that
  is private, loopback, link-local or an address of the sandbox host,
  unless the allowlist names that address as an IP literal. This stops a
  name that resolves to the LAN or to the app.
- A refused request gets HTTP 403 with the body `egress_denied: <host>`.
- The proxy records each request: the time, the host, the port, the
  result (allowed or denied) and the bytes in each direction.

## 11. Versions and revert

- **Saves.** The outer shell saves a version (an Incus snapshot):
  - when the agent asks (`POST /versions`);
  - before each change of the definition that the operator saves;
  - on a schedule, by default once a day (`snapshots.schedule`).
- **Retention.** Defaults, as machine harness settings: keep 14
  scheduled versions, the 20 newest agent versions and each
  definition-change version for 30 days. The version disk cap (section 6)
  applies on top: past the cap, the oldest scheduled version goes first,
  then the oldest agent version. A broken version stays until the
  operator deletes it, or for 30 days.
- **Disk use.** The disk use of a version is its exclusive size: the
  data that only this snapshot holds.
- **Revert.** Only the operator reverts, from the UI or the management
  API. The outer shell:
  1. saves the current state as the broken version (`before_revert`);
  2. stops the machine;
  3. restores the chosen version (newer versions stay);
  4. as an option, mounts the broken version read-only at `/mnt/broken`;
  5. starts the machine;
  6. sends an AG-UI run with the source `wake` and the event
     `reverted`: the version, the broken version and whether
     `/mnt/broken` is mounted.
- **`/mnt/broken`.** Root in the machine cannot write or remount it.
  The operator removes it from the UI. A restart keeps it. File owners
  in it depend on decision D1.
- **Export.** The app builds the export of a machine from a snapshot
  path, without the paths in `/backup`. `incus export` has no exclusions,
  so the app does not use it.
- **Delete.** Only the operator deletes a version.

### 11.1 As built in TASK-210.7

- **Version names.** The name of a snapshot holds the reason, the UTC
  time and a random part, for example `agent-20261209t120000z-a1b2c3`.
  The prefixes are `agent`, `schedule`, `definition` and `broken`. So
  retention works also without a record in the database. The table
  `machine_versions` holds the label and the time of each agent save.
  Retention ignores a snapshot with another name.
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
  revert skips the cap. A full root disk gets the reserve, and the save
  runs again.
- **Cap limits.** Section 5.8 lets a save remove versions by the cap
  rule. The cap never removes the only good version:
  - The cap never removes the newest scheduled version or the newest
    agent version.
  - The cap never removes a definition-change version, a broken version
    or the version at `/mnt/broken`.
  - When the versions that the cap cannot remove fill the cap alone, the
    cap removes nothing. The count and age rules still apply.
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
  version. So after the restore the outer shell sets its limits and the
  root disk again, removes a `/mnt/broken` device of the version, and
  forwards the declared ports again. On the VM, Incus refused a restore
  just after the stop with "In use" in three runs in a row, then not
  again; the cause is not known. The
  outer shell tries the restore up to 5 times, 2 s apart. A revert of an
  agent that is off restores the version, but does not start the machine
  and sends no wake run.
- **Revert failures.**
  - The stop or the Incus restore fails: the outer shell starts the
    machine again when the agent is on, and the operator gets the error.
  - The limits or the device removal after the restore fails: the outer
    shell restores the broken version, starts the machine again and
    gives the error. So the machine is never on the target version with
    an error to the operator.
  - The `/mnt/broken` device fails: the revert goes on without it. The
    answer and the wake run have `broken_mounted: false`.
  - A restore brings back the port devices of the version. The outer
    shell forwards the declared ports again. A port device that the
    agent no longer declares stays, as after `DELETE /ports/<name>`. The
    allowlist accepts it, and nothing connects to it.
- **Wake run.** The `reverted` event is in
  `forwardedProps.hagent.event` and in the data frame of the user
  message: `version`, `broken_version`, `broken_mounted` and
  `broken_path`. The app tries again after 10 s, 30 s, 60 s and 300 s
  when the `agui` port does not answer yet. The app does not try again
  when the port took the connection but sent no response headers in
  time: the agent can have taken the run.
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

## 12. Protocol versions and the view format

The research of 2026-12-09 checked these versions on their primary
sources.

| Protocol | Pinned version | Date | Source |
|---|---|---|---|
| AG-UI | spec 1.0; Python `ag-ui-protocol` 1.0.0, npm `@ag-ui/core` 1.0.5 | 2026-09-17 (1.0.0), 2026-11-17 (1.0.5) | [docs.ag-ui.com](https://docs.ag-ui.com), [spec 1.0](https://github.com/ag-ui-protocol/ag-ui/tree/main/docs/spec/1.0), [PyPI](https://pypi.org/project/ag-ui-protocol/) |
| A2A | 1.0.1, header `A2A-Version: 1.0`, HTTP+JSON binding; Python `a2a-sdk` 1.4.1 | 2026-05-28 | [a2a-protocol.org](https://a2a-protocol.org), [spec v1.0.1](https://github.com/a2aproject/A2A/blob/v1.0.1/docs/specification.md), [PyPI](https://pypi.org/project/a2a-sdk/) |
| MCP Apps | spec 2026-01-26 (stable); npm `@modelcontextprotocol/ext-apps` 2.0.4 | 2026-01-26 (spec), 2026-10-27 (SDK) | [spec](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx), [releases](https://github.com/modelcontextprotocol/ext-apps/releases) |
| MCP core | 2026-07-28 | 2026-07-28 | [spec 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28) |
| A2UI (not chosen) | 1.0 | marked current 2026-11-06 | [a2ui.org](https://a2ui.org/specification/v1.0-a2ui/) |
| Pydantic AI (default agent) | 2.80.0 | 2026-12-09 | [PyPI](https://pypi.org/project/pydantic-ai/) |
| HA Core (API subset check) | 2026.12.1 | 2026-12 | [REST API](https://contributors.home-assistant.io/core/internals/rest-api/), [WebSocket API](https://contributors.home-assistant.io/core/internals/websocket-api/) |

Not verified: which MCP core version MCP Apps 2026-01-26 builds on. The
channel does not depend on it, because the `mcp` port is between the app
and the agent only.

A change of a pinned version is a change of this document.

**Choice: MCP Apps, not A2UI.** Reasons:

- The agent builds its views with normal web tools. MCP Apps takes one
  HTML document. A2UI needs JSON against a fixed widget catalog.
- MCP Apps is stable since 2026-01-26, and its SDK is at 2.x. A2UI 1.0
  became current on 2026-11-06, and its renderers are at 0.x.
- Pydantic AI already forwards MCP Apps results to AG-UI clients.
- Security: an MCP Apps view runs code, but in a double-frame sandbox on
  a separate origin with a strict CSP (section 9). Each action of a view
  comes back as a `tools/call` that the app records. A2UI runs no agent
  code, which is safer, but it limits what an agent can show.
- A2UI can come later over AG-UI for native or phone views. AG-UI
  carries both formats.

## 13. Observability

Every model call, HA call, output write, UI event, agent call and egress
request crosses the channel or the egress proxy. The surface records
them. It does not trust the records of the agent.

| Record | Content | View |
|---|---|---|
| Model call | time, model, request shape (as design section 17), usage, cost, status, run ID | Report: cost, runs; meter |
| HA call | time, path or command, target entity IDs, scope decision, result status | Report: run trace; audit log (origin `machine`) |
| Output write | time, key, value, changed or not | `/outputs` view |
| AG-UI run | all events of each run, both directions, with the source | Chat; Report: runs |
| A2A call | time, sender, receiver, method, peer check result, task ID | Report; timelines of both agents |
| Egress request | time, host, port, allowed or denied, bytes | Report: run trace and a list for each day |
| Port call | time, port, mode, method, path, status, bytes | Report |
| Version, revert | time, version, reason, operator | Report; versions view |
| Limit hit | time, limit, value | Report: problems |
| Machine state | start, stop, crash, OOM kill, with times | Report: problems; status sensor |

**Grouping.** The machine has no router invocation for work that the
agent starts itself. Report groups records:

- by invocation, for runs that the app starts (section 7.1);
- by AG-UI run ID, for runs that the agent starts (`POST /ui/events`);
- by the `Hagent-Run` header of channel calls, when the agent sets it.
  Calls without it go into an "outside a run" group for each hour.

The header only groups. The meter, the budget and the scope check never
read it.

**Status sensor.** The status sensor of the agent device shows `idle`,
`running` (an open run), `stopped`, `budget spent`, `turned off`,
`error` (the machine crashed or does not start) and `unavailable`
(section 14).

**Shadow mode.** The machine harness does not set the feature
`shadow_mode` in the first version. If a later version adds it, no
channel response may show the mode (design section 8).

## 14. Availability check

The machine harness checks its prerequisites at each app start and when
the operator asks for a check in Settings. Without them, the harness
reports itself unavailable with a reason, binds no runtime, and the UI
shows it as unavailable (TASK-208.3). Code and pipeline agents work as
before.

| Check | Reason code when it fails |
|---|---|
| The install is a standalone install (not under the HA Supervisor). | `app_install` |
| The Incus API answers on the configured socket or address, with API extensions that the harness needs. | `incus_unreachable` |
| The app has the access of decision D1 (the project exists, or the app can make it). | `incus_access` |
| The storage pool exists and has a supported driver (decision D3). | `pool_missing`, `pool_driver` |
| The pool is not on the root disk of the sandbox host. | `pool_on_root_disk` (warning only) |
| The image of the machine is present or can be fetched. | `image_missing` |
| The `/opt/hagent` source directory exists and holds the `hagent` program. | `client_missing` |
| The egress proxy started. | `egress_down` |

A machine agent of an unavailable harness keeps its definition and its
machine. Its status is `unavailable` with the reason. The app does not
delete a machine because of a failed check.

Implementation (TASK-210.3):

- The check is synchronous and runs before the components start. It
  reads the install type first, then makes GET requests on the Incus
  socket with a time limit of 3 s each.
- The reason is the code, a colon and one sentence, for example
  `pool_missing: The storage pool 'machines' does not exist.`
- `client_missing` checks that the machine directory exists and that the
  app can write to it. The app writes `/opt/hagent` itself at each start.
- `pool_on_root_disk` is a log warning for a pool with a file source.
- `egress_down` comes with the egress proxy (TASK-210.6).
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
  A machine without an agent goes. A machine of an agent that is off
  stops. A machine of an agent that is on starts (machines have
  `boot.autostart=false`), and an agent made while the harness was
  unavailable gets its machine.
- Each change of one agent runs under one lock of that agent. The step
  reads the agent again under the lock, so the end state follows the
  last change. A delete during a slow create leaves no machine.
- The Settings action "check again" is not built yet. The check runs at
  each app start. It runs on the event loop at start. The action must
  run it in a thread.

## 15. Changes to the ADR

This spec changes these points of ADR 2026-12-08 "Add a sandbox harness
with a minimal outer shell". The ADR stays as it is. A note on the ADR
records them when the operator accepts this spec.

| ADR | This spec | Reason |
|---|---|---|
| The channel is a UNIX socket at `/run/hagent/hagent.sock`. | The socket, and also the TCP address `127.0.0.1:3180` to the same host endpoint. | Stock SDKs and HA libraries take a TCP URL, not a socket path. |
| `/ha/websocket` | `/ha/api/websocket` | HA libraries append `/api/websocket` to the base URL. |
| `/ui/...`: AG-UI events in both directions. | The app starts runs on the `agui` port of the agent. `/ui/events` is for runs that the agent starts. | AG-UI and Pydantic AI treat the agent as the server. |
| Port modes `ui`, `api`, `a2a`, `webhook`. | Adds the reserved modes `agui` and `mcp`. | One inbound mechanism for every flow. |
| A2A calls through the channel. | A2A 1.0, HTTP+JSON binding. Peer messages to and from other kinds map to A2A. | A2A 1.0 renamed the methods. Peers must work across kinds. |
| `/bin/hagent` | `/opt/hagent/hagent`, with the symlink `/usr/bin/hagent`. | Spike, section 3. |
| The runtime is a microVM if possible, else a container. | An unprivileged Incus system container. A VM is decision D2. | Spike recommendation. |

## 16. Out of the channel in the first version

- Knowledge stores. A machine agent keeps its knowledge in its machine.
- Decision models (`llm.decide`). The agent can call a decision model
  through the OpenAI path when the provider offers one there.
- The `manage`, `memory`, `skill`, `workspace` and `sandbox` tool
  groups. The machine replaces them.
- Embeddings.

A later task can add a path when two agents need it.

## 17. Open decisions

The operator decides these. Each option fits this spec. The rules that
depend on a decision are listed for each option.

Decided on 2026-12-09:

- D1: option (a), the admin socket with an allowlist.
- D2: option (a), containers only. A VM option can come later.
- D3: option (a), btrfs on the second virtual disk (50 GB). On that disk
  the quota held in 10 of 10 fill runs. ZFS refuses a revert while a newer
  snapshot exists, starts machines more slowly, and needs a DKMS build for
  each kernel update (spike document, section "Pool on the second disk").
  The outer shell keeps the periodic qgroup check, adds the image size to
  the limit, and grows a full disk by a reserve so that the machine can
  start.

**D1. Incus access of the app.**

- (a) The Incus admin socket in the app container, with an allowlist of
  config keys and device types in the outer shell. The outer shell never
  copies agent input into an instance config.
  - Channel path: `raw.lxc` pre-mount of `/run` and the channel
    directory at `/run/hagent`, or the `/.hagent` method of (b).
  - Socket owner: the mapped root, with `shift=true`.
  - `/mnt/broken`: correct file owners (`shift=true`).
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
  no btrfs tools. So a timer on the host runs the check each hour
  (`deploy/machine/hagent-qgroup-check.sh`) and writes the result into
  the machine directory. The app reads it each hour and logs each state
  except `consistent`: a stale result, `rescanned`, `rescan_failed`,
  `quota_off` (quotas are not enabled, so no disk limit holds) and
  `check_failed` (`btrfs qgroup show` failed, for example for a wrong
  pool path).
- (b) LVM-thin on a second virtual disk. Hard size limit for each
  machine. `/mnt/broken` needs a host-side activation and mount outside
  the Incus API. Version disk use comes from the thin volume data. The
  app watches the fill of the thin pool, because a full pool stops all
  machines.
