# hagent design

Status: this document describes the app as it is. hagent runs machine agents
only (ADR 2026-12-18 "Run machine agents only"). `design-machine.md`
describes the machine agent and its channel. This document describes the
parts around it.

TASK-255 removed the pipeline harness, the in-app code harness, the
knowledge stores and the HA app packaging. The section numbers did not
change, because the code and the other documents name them. A section of a
removed part says so. The git history before TASK-255 has the old text.

## 1. Purpose

hagent is an agent manager for Home Assistant (HA). HA is an open-source home
automation platform. It models devices as entities, and device actions as
services.

An agent is a configured program that uses a large language model (LLM) to
do work. An LLM is a model that reads and writes text. In hagent, the user
defines each agent: its instructions, models, tools and permissions. hagent
runs each agent in its own machine and keeps its records.

HA automations call hagent agents. An automation is an HA rule of the form
"when a trigger occurs, if conditions are true, run actions." Agents can also
start themselves on a schedule or on an HA event. A person can talk to an
agent in the management UI.

hagent supplies general primitives. It does not contain logic for one use
case. Each agent builds its own behaviour from the primitives.

## 2. Problem

HA has AI features, but each call starts from zero:

- The `ai_task.generate_data` action returns structured data. It does not take
  a previous conversation as input.
- The `conversation.process` action continues a conversation, but HA deletes
  the session after 5 minutes without activity.

An automation that uses AI therefore must rebuild all context on every run.
It must also contain all its own logic for safety, caching and evaluation.
For example, the owner has heating automations that query days of history
and call a model every 5 to 15 minutes. Each run pays for the full context
again. Nothing remembers past decisions, and nothing improves the logic.

hagent gives each agent a machine that keeps its files, code and memory, and
access to HA with permissions. An agent can write its own programs, and so
replace repeated model calls with cheaper code.

## 3. Terms

| Term | Meaning |
|---|---|
| App | The hagent container. It runs on a Linux host next to HA, not inside HA (section 6.2). |
| Integration | Python code that HA Core loads. It adds entities, actions and configuration screens to HA. |
| Harness | The part of the app that runs one kind of agent (section 6.3). The app has one harness: `machine`. |
| Machine | The Incus system container of one agent. The agent runs its own programs in it (`design-machine.md`). |
| Channel | The HTTP interface between a machine and the app (`design-machine.md` section 5). |
| Agent definition | The configuration of one agent, owned by the user (section 7). The definition is the **core** of the agent: the agent cannot change it. |
| Guardrails | The limits in the core: the budget, the HA scopes and the limits on outputs. |
| Invocation | One call to an agent. |
| Inbox | The queue of a machine agent. Each invocation becomes one inbox item (`design-machine.md` section 7.1). |
| Tool | A function of the app that an agent can call through the channel. |
| Scope | The limits on what a tool may do for one agent: which HA data and actions it may use. |
| Version | An unchanging copy of an agent definition. A change creates a new version (section 10.6). |
| On-failure result | The result that the router gives when the agent gives none (section 9.7). The response path of this result is `fallback`. |
| Trigger | A time or an HA event that starts work for an agent (section 12). |
| Decision model | A model that returns typed answers with probabilities, not text. Examples: the OpenAI Decisions API, and Jev on OpenRouter. |

## 4. Requirements

- R1. Automations call an agent explicitly. This is the primary trigger.
- R2. An agent can start from timers or from HA events.
- R3. The definition names the HA entities that the agent can read and
  control. An agent can also define its own HA entities (section 11).
- R4. An agent can return text or structured output to the caller.
- R5. Each agent has persistent files, code and records.
- R6. Removed by TASK-255.5: the knowledge stores.
- R7. Removed by TASK-255.3: the rules.
- R8. An agent wakes up on a schedule to check and improve its own work.
- R9. The definition lists the tool groups of the agent.
- R10. The HA access of an agent has a scope: read or control of named
  targets, or full administration, including changes to automations.
- R11. Assist is not available for machine agents (section 15).
- R12. hagent supports OpenAI, OpenRouter and Anthropic (section 16).
- R13. hagent runs in a container on a Linux host next to HA.
- R14. Cost is a primary design goal.
- R15. The design is generic. No feature exists for one use case only.
- R16. The user can override every default, for one agent or for one call.
  The installation-wide settings and the settings of the harness are the
  exception: the user changes them once.

## 5. Prior art

- **Jarvis-AIO** is a community integration. It learns routines, and acts
  alone after the user accepts the same suggestion 3 times. It sends events
  through tiers: templates, a cache, a classifier model, then a large model.
  It is one fixed assistant. hagent instead hosts agents that the user
  defines.
- **HA AI Task and conversation agents** are one-shot or short-lived.
- **Memory integrations for Assist** add notes to chat agents. They do not
  add schedules or background invocation.

## 6. Architecture

hagent has two parts: an app and an integration.

```
+--------- HA host ---------+        +----------- hagent host (Linux) ----------+
|  HA Core                  |        |  hagent app (container)                  |
|  +---------------------+  |  link  |  +------------------------------------+  |
|  | hagent integration  |<-+--------+->| agent definitions, router          |  |
|  |  - one device per   |  |        |  | scheduler, outputs, pins           |  |
|  |    agent            |  |        |  | tool executor + scopes             |  |
|  |  - hagent.invoke    |  |        |  | meter, budgets, provider adapters  |  |
|  |  - AI Task entities |  |  HA    |  | radio store, SQLite                |  |
|  +---------------------+  |  API   |  | management UI                      |  |
|  | states, services    |<-+--------+--| machine harness                    |  |
|  +---------------------+  |        |  +-------+--------------------+-------+  |
+---------------------------+        |          | channel, Incus API | HTTPS    |
                                     |  +-------+-------+            |          |
                                     |  | agent machine | ...        |          |
                                     |  +---------------+            |          |
                                     +-------------------------------+----------+
                                                                     |
                                                    OpenAI / OpenRouter / Anthropic
```

**The integration** is thin. It holds no agent configuration:

- It receives the list of agents from the app, and keeps it current. When
  the user creates, changes or deletes an agent in the app, the integration
  adds, updates or removes the matching device.
- It creates one HA device for each agent, with these entities:
  - a status sensor (idle, running, budget spent, turned off, error);
  - a last-result sensor;
  - a cost-today sensor;
  - a last-run duration sensor (`docs/link.md`, "Run durations");
  - an enabled switch;
  - an AI Task entity (section 9.3).
- It creates one more device for hagent itself, with a connectivity sensor
  that shows the state of the link to the app.
- It provides the `hagent.invoke` action (section 9.2).
- It forwards invocations to the app and returns the results.

The radio tap is the one stated exception to the thin integration
(TASK-254.1, operator decision 2026-12-18). Agents need the raw radio data
of HA: each Bluetooth advert that each scanner hears, with its RSSI
(received signal strength). HA does not give this data through its API.
The habluetooth manager filters the advert stream that callbacks and the
WebSocket API see. Only code inside HA Core can read the advert table of
each scanner. So the integration does this work on request of the app:

- The tap is off until the app asks for it in the `hello` or the `radio`
  message. The integration option "Allow the radio tap" can keep it off.
- Each poll reads only the pairs (scanner and device address) with a newer
  advert. It stops at a record limit and at a time budget (default 20 ms)
  on the HA event loop. A poll over the budget skips the next poll. An
  unfiltered dump of all scanner tables blocked a live HA event loop for
  about 4 minutes on 2026-12-18. The tap must never do that.
- Each link message holds at most 256 KiB, and the integration waits for
  each answer before it sends the next.
- The tap resolves private addresses with the IRKs (identity resolving
  keys) of the Private BLE Device integration. The link carries a hash of
  the key, never the key.
- The integration does not need the Bluetooth integration. Without it, the
  tap does nothing.

`docs/link.md` ("Radio tap") gives the messages and the fields. The app
keeps the records in the radio store (TASK-254.2) and gives them to agents
(TASK-254.3, TASK-254.4).

**The radio store** (TASK-254.2, `hagent_app.radio.store`) keeps the radio
records in its own SQLite file, `radio/radio.sqlite` in the data folder.
The live tap sent about 500 records a second on 2026-12-18. The writes of
the app database go through one worker thread that every agent uses. So
the store has its own file, its own writer thread and its own schema (the
SQLite `user_version`, not the app migrations).

- **Raw record**: one advert of one device at one scanner. The store keeps
  each raw record for the raw window (`raw_window_minutes`, default 720, 12 hours)
  and gives it a **seq**: a number that grows by one for each record in
  the order of the writes. A reader resumes the stream after a seq.
- **Minute row**: the RSSI sum, count, minimum and maximum and the last
  payload of one device at one scanner in one minute. The store keeps the
  minute rows for the long window (`long_window_days`, default 10, the HA
  recorder default).
- The store also keeps each device address (first and last time, resolved
  identity, name, manufacturer IDs), the last RSSI of each scanner that
  heard it, each scanner with its HA device and area, and each distinct
  payload once.
- **Session**: one run of the store. The time between two sessions is a
  gap: the records of the link during a restart are lost, and the reads
  show the gap.
- **Gap row**: a time inside a session without data. The store writes one
  when the link is down (`link_down`), when the buffer drops records
  (`dropped`) and when a write fails (`write_failed`). The reads show the
  gap rows with the gaps between sessions. Without them, an agent reads
  "not heard" where the store had no data.

Writes and caps:

- The link handler only appends each message to a bounded buffer. When the
  buffer is full, the store drops the message, counts it and logs it.
- The writer thread writes the raw records each second in one
  transaction. It writes the minute rows, the last RSSI of each scanner and
  the device times from memory once a minute. Each such write touches one
  page for each active device: a write each second wrote about 3 MB a
  second at the live rate. After a crash, the next start builds the lost
  minute rows again from the raw records.
- Retention deletes old data in small steps, in one transaction each 10
  seconds. A delete in autocommit for each scanner wrote each page again
  for each scanner.
- Disk writes in the steady state (a store full to its long window, 500
  records a second, measured on 2026-12-18): about 340 KiB a second,
  about 30 GB a day. With a retention delete in autocommit: about 900
  KiB a second.
- Query times (measured on 2026-12-31 with a limit of 2 vCPU). A **warm**
  read finds the file in the OS file cache. A **cold** read does not.
  - A store of 10 days at 6140 pairs (3.5 GB), warm: one device over 10
    days takes at most 400 ms. One scanner over one hour takes at most 120
    ms.
  - A store at the disk cap with 20 262 pairs, warm: each query takes less
    than 900 ms.
  - Cold: the disk sets the time. At 6140 pairs, one query reads 330 to
    1300 pages of 4 KiB at random places. The test disk needs 6 ms for one
    such read, and a query took 2 to 7 seconds. A cold query takes less than
    1 second only when a read takes less than about 0.7 ms.
- Over the disk cap (`disk_cap_mb`, default 6144), retention deletes the
  oldest data first, the raw records or the minute rows, whichever is older, and logs
  it. It keeps the last minute in each case. A memory cap
  (`memory_cap_mb`, default 64) sizes the SQLite page caches, the buffer
  and the caches. Each has a fixed bound, so memory stays flat.
- After each write, the store gives the written records with their seq and
  the derived events (a new device, a device gone after
  `gone_after_seconds`, a resolved identity seen or gone) to listeners on
  the event loop. A listener must return at once. TASK-254.4 adds its own
  bounded buffer.
- At the start, a device that was present at the last stop and is now
  older than `gone_after_seconds` goes, with reason `restart`. A listener
  that subscribes in the first minute after the start gets these events.
  `present()` gives the present devices and identities at any time.
- While the link to HA is down, the store does not send devices gone for
  silence: no record can come. When the link comes back, each present
  device gets one `gone_after_seconds` from that time first (TASK-254.3).
  The same hold runs from the start of the store until the first link-up
  or the first records.
- The store writes each address and each scanner source in upper case.
  Its reads compare in upper case.
- The memory cap does not count the results of the reads. One `history`
  call returns at most 50 000 rows (default 10 000), and a raw history
  covers at most one hour. Longer ranges use the minute rows in buckets.
- The backup leaves the radio store out: the tap collects the data again.

**The app** does all agent work:

- It runs outside the HA Core event loop, so a slow model call cannot delay
  HA. It continues to run when HA Core restarts.
- It connects to the HA WebSocket API at the URL `HAGENT_HA_URL`, with the
  long-lived access token `HAGENT_HA_TOKEN` of an HA administrator. It uses
  the API for state, events and service calls.
- It keeps each HA WebSocket frame small, because the parse of one frame
  holds the event loop (TASK-188). A frame is one WebSocket message: HA
  sends the full answer of a command in one frame. The parse of a frame of
  50 MB held the loop for 1.1 s, and the live app stalled for 2.89 s on one
  frame. Three rules apply:
  - The app reads history, statistics and the logbook in pages: the same
    command for short time windows, one after the other (`ha/paging.py`).
    Each page aims at 512 KiB. HA has no paged form of these commands. The
    joined pages are equal to the answer of one command, with one
    exception: in a logbook read with no entity filter, a row just after a
    page edge can lack its cause fields (`context_*`). HA fills them only
    from the rows of the same command.
  - A read stops with the error `too_large` above a limit. An answer that
    goes back in a tool result or to a machine can have at most 4 MiB of
    frames. A read can have at most 256 pages.
  - The client parses a frame of 1 MiB or more in pieces of about 5 ms
    (`ha/frames.py`). The loop runs between the pieces. One log line gives
    the size and the command type or event type of each such frame, so
    that a slow frame names its source. The line is a warning from
    16 MiB and an info line below. Other commands, for example
    `get_states` and the registry lists, still come in one frame each. A
    real home sends them as frames of a few MiB at each connect.
- It keeps the agent definitions, the triggers, the outputs and the run
  records in SQLite, in the data folder (section 13.5).
- It serves the management UI over HTTP. Section 6.1 gives the access rules
  and section 7.2 describes the UI.

**The link** is a WebSocket connection from the integration to the app. The
user enters the host name of the app and the link secret in the integration
once. The app makes the secret at its first start.

### 6.1 Access rules for the management UI

The app decides by address, by origin and by session:

- The app listens on port 8099, or on the port in `HAGENT_PORT`.
- The app answers only the addresses and networks in the option
  `ingress.allowed_addresses`. An empty list refuses each request, and the
  app logs a warning at the start. The name `ingress` comes from the
  removed HA app install.
- The address is the one of the TCP peer. An HTTP proxy in front of the app can give
  the address of the client, but only when the operator names the proxy in
  `ingress.trusted_proxies`. With no such proxy, the app reads no forwarded header.
- The Origin check refuses a request for a host name that the app does not
  know, and a write from another origin. `ingress.ui_origins` adds the
  origins at which the operator opens the UI. This check stops a hostile web
  page in the browser of the operator.
- The integration link and the machine channel do not use the address
  list. The link uses its secret. The channel uses the socket of the
  machine. The health route `GET api/health` is open to each address, because it
  tells nothing about the install.
- With the login on, each request also needs a session (below).
- Each person who can open the UI has the rights of the operator. The app
  records a UI change with the actor `person`, with no name.
- The UI uses relative URLs with the base path `/`.

**The login** (TASK-267.1, ADR
[Identify people with the HA login](decisions/2026-12-25-identify-people-with-the-ha-login.md)).
A person signs in with an HA account. The option `login.ha_url` turns the login
on. It is off by default, because it needs HTTPS. The app logs the state of the
login at each start.

- A **session** is the proof that a person signed in. The browser holds a
  random value in a cookie. The app stores only the SHA-256 hash of the value.
- The app uses the OAuth 2 login of HA with PKCE. **PKCE** ties the login code
  to the app that asked for it. A `state` value and a second cookie tie the
  login to one browser. The app exchanges the code at the HA address of the
  app, reads the ID and the name of the user, and revokes the token at once.
  It stores no HA token of a person.
- Each route needs a session, also a new route. Four groups are exempt,
  because they check their caller themselves: the integration link, the
  webhooks of machine ports, the login routes and the routes of connected
  programs (below). The health route needs no session either. The machine channel is
  a different listener and has no session.
- The sandbox origins of machine agents need the same session. A browser sends
  a cookie to each port of a host.
- A browser accepts the cookie only over HTTPS and only from an HTTP answer.
  The forward to a machine drops each cookie.
- A page on another port of the host is the same site for a browser. It can
  start a `GET` with the cookie. So the check refuses an API request that a
  page of another origin started. No `GET` starts or ends a session.
- The app compares the sessions with the user list of HA each minute. It ends
  the sessions of a user that HA removed or turned off. A session continues
  while HA is down.
- A session ends after 30 days without use, and 180 days after the login. The
  end of a session also closes its open streams, WebSockets and terminals.
- Settings > Account lists the open sessions of all people. A person can end each one
  there, for example the session of a lost phone.
- Each handler can read the person of the request (`person_of`).
- The app trusts no header about HTTPS. The `https` origins of
  `ingress.ui_origins` tell it that a TLS proxy is in front.

**Connected programs** (TASK-274, ADR
[Let outside programs reach agents](decisions/2026-12-26-let-outside-programs-reach-agents.md)).
A **connected program** is a program outside hagent that a person gave access to
agents. Claude Code on a laptop is an example. An **access** is the record of this
decision. It holds the person, the agents and the permissions:

| Permission | The program can |
|---|---|
| `message` | send a message to the agent and read the answer |
| `read` | read the files in the last commit of the repositories of the agent |
| `propose` | propose a change to a repository; the agent decides |

- An access is not a session. It opens no route of the management API, and it is
  never the operator. A message of a program answers no question and approves
  nothing.
- The app is the **authorisation server**: it asks the person and gives out the
  secrets. HA only tells the app who the person is. The app accepts no HA token
  and gives none to a program.
- A program connects in one of two ways. With OAuth, the person allows the
  program on a consent page. For a program that runs with no person, the person
  makes an **access token** in the settings.
- The consent page shows the address that published the program, because a program
  can choose any name. A person must select each agent, also when there is only one.
  So a double click on another page gives no access.
- An OAuth program proves its request with PKCE. Its access token ends after an hour.
  Its **refresh token** gets a new one and works one time. When somebody uses an
  old refresh token again after 60 s, the app ends the access, because one of
  the two users stole it. A second use inside the 60 s works: two processes of one
  program can use it at the same time. So a thief inside this time does not show.
- The app stores only the SHA-256 hash of each secret. The log and the export
  hold no secret, and the export also leaves out each access.
- An access of OAuth ends after 30 days without use, and 180 days after the
  consent. Each person of the UI can end any access at once. When HA removes or turns
  off the user, the app ends each access of this user. A sign-out ends none.
  The app takes back each message that no agent read yet and that the access does
  not allow any more. A smaller access has the same effect.
- A caller in the address list can open many short codes and so block new ones for 15
  minutes. The sign-in in the browser and the access tokens still work.
- Connected programs need the login. With the login off, the app refuses them.
- The address list and the Origin check also apply. A program sends no `Origin`,
  or the one of the app.

`POST /mcp` is the way in. **MCP** (Model Context Protocol) is a standard with which
a program finds and calls tools. `api.md` ("Connected programs") lists the tools.

- A message is an invocation with the source `outside`. The normal budget of the agent
  applies. The text starts with a line of the app that names the program and the
  person, so an agent with an old runtime sees it too.
- The program reads only the final answers to its own messages.
- A file comes from the mirror of the repository, not from the machine. So a
  program sees only the committed files, and a symbolic link leads to nothing. The
  app replaces each secret that it knows in a text with `[redacted]`.
- The filter for secrets works only in the MCP tools. `git clone` gives the exact objects
  and the full history of `main`, also a secret that a later commit removed. The consent
  page says so. A secret does not belong in a repository.
- No program writes a file of an agent directly. It clones a repository with git and
  pushes a branch. The branch becomes a **proposal**: the agent gets a message, and it merges
  or declines the change (`design-machine.md` section 21.10).

### 6.2 Installation

hagent has one install form: a container on a Linux host or VM, under Podman
and systemd (ADR 2026-12-08 "Run hagent on a dedicated VM next to HA").
`deploy/standalone/README.md` is the guide. The folder also holds the
Dockerfile, the unit file and the examples of the configuration.
`deploy/machine/README.md` prepares the host for machines (Incus).

The user copies the integration into the HA `custom_components` folder and
adds it by hand, with the host, the port and the link secret.

TASK-255.6 removed the HA app (add-on) packaging. The last version of the
HA app is 0.6.0.

### 6.3 Surface and harnesses

ADR 2026-12-08 "Host several agent harnesses behind one surface" makes the
app a surface with harnesses behind one interface (TASK-208). Since TASK-255,
the machine harness is the only harness. The interface stays.

- A **harness** is the code that runs one agent kind. It decides how an
  agent starts, gets work, thinks, acts and stops. The app has one
  harness: `machine` (ADR 2026-12-08 "Add a sandbox harness with a minimal
  outer shell", `design-machine.md`).
- The **surface** is the part of the app that each harness uses. It owns
  the agent registry, the router, the provider calls, the meter, the
  budget, the HA link, the runtime scope check, the tool audit, the
  own-write tracking, the triggers and the operator UI.
- The **harness interface** is the Python protocol between the surface and
  a harness. The package `hagent_app/harness/` holds it.

**Rule.** The surface never compares the kind of an agent with a kind
name. It asks the harness of the agent. Only the components of one harness
ask whether an agent is of their own kind (`MACHINE.owns`).

**Descriptor.** A harness descriptor is the static data of a harness: the
kind name, a title, a set of features, the harness fields that the kind
takes, and the data of the UI (TASK-208.3). A feature names one thing that
the surface may do for an agent of the harness. The machine harness has two:
`pins`, and `inbox` (a chat message becomes an item of the inbox of the
agent, TASK-210.10). The module `harness/descriptor.py` lists each feature.
The module `harness/kinds.py` registers the built-in descriptor.

A **harness field** is a definition field that only some harnesses take:
`operator_instructions` and the `machine.*` fields. The descriptor names
the harness fields of its kind (`definition_fields`).

The registry has no app imports. So the agent definition reads it: the
field `kind` accepts the kind of each registered harness. A definition
cannot set a harness field that its kind does not take, and the mode
checks ask features. The error texts name the field or the feature, not a
kind (TASK-208.3).

**Agents of a removed kind.** A database of an earlier version can hold
agents of the kinds `pipeline` and `code`. No harness takes them. Such an
agent is an **unsupported agent**: the app does not load it, and it never
runs. `GET api/agents` names it in `unsupported`. Its rows stay in the
database until the operator deletes the agent. Until then, it keeps its name
and its skills. The agents list of the UI shows each unsupported agent with
its reason. The operator can export its definition and delete it
(TASK-292.23).

**Definitions that do not load.** A later release can refuse a definition
that an earlier release saved. An agent with such a current definition is
also an unsupported agent (TASK-292.20). It does not stop the app start or the
other agents. The app keeps its triggers and its machine, and the machine is
off. A time trigger that is due meanwhile records a skipped run, as for an agent
that is off (section 12). This uses up a one-off trigger. The operator restores an
earlier version, or deletes the agent. A save
reads its stored text again before the commit. A text that does not load rolls
the save back.

**UI data.** The descriptor also holds the data of the UI: the definition
fields that the UI shows (`shown_fields`), the chat commands of the harness
(`commands`) and the order of the New agent button (`new_agent_order`). The
available harness with the lowest order is the default (`default_kind`).
`GET api/harnesses` serves the descriptors with a definition schema for
each kind.

**Settings.** A descriptor names the harness settings of its kind
(`settings`, TASK-208.4). A **harness setting** applies only to the agents
of one harness, for example the daily budget. The store keeps it under the
scoped name `<kind>.<name>`. Each harness reads only its own scoped names,
through `SettingsService.harness(kind)`. The other settings are **general
settings**: the provider keys, prices and routing, the low credit warning,
the pin notices, the stall threshold and the database size warning. Each
harness has a daily budget: the meter charges each call of an agent to the
agent, to its ancestors and to the harness of the agent. The frontend builds
the New agent button and the definition view from the descriptors. Each
harness has its own folder in `components/web/src/harnesses/`, with its own
creation screen. A frontend test fails on a kind check outside these
folders.

**Availability.** A descriptor can name a prerequisite check. The app
runs each check at start, with its configuration, before the
components start. A harness with a failed check is **unavailable**: the
route reports it with a reason, the UI shows it disabled, and the router
refuses each invocation of its agents with `harness_unavailable` and the
reason of the check. A check that raises an exception makes only its own
harness unavailable. The app logs the exception. The router imports no
harness module. The machine harness binds its runtime only when its check
passed (`MachineComponent`), because without Incus it has nothing to run.
The router reads the reason of the check before it looks for a runtime, so
an unbound machine agent gets the reason of the check.

The operator can run the check of one harness again: the action "Check
again" on the Settings page of an unavailable agent type
(`POST api/harnesses/{kind}/check`, TASK-210.10). The check runs in a
thread. Only a start binds a runtime, so a check that passes for a
harness with no bound runtime keeps the harness unavailable with the
reason `restart_needed`. The router then never takes work that it has no
runtime for.

**Runtime protocol.** The router is the part of the surface that runs
invocations. It holds one runtime registry (`router.harnesses`). It binds
one `Harness` object for each kind. For each invocation, the router:

1. reads the agent and asks its harness for a refusal (`refusal`);
2. runs the surface checks: agent off, peer link, sub-agent bounds;
3. starts the invocation guard and marks the row running;
4. hands the invocation to the harness (`run`), with a `HarnessRun`.

`HarnessRun` is the surface side of one invocation. The harness ends the
invocation only through it: `finish`, `fallback` or `refuse`. It can also
free the lane (`release`), so that the next invocation starts. The harness
never writes the invocation row, the result or the trace itself.

A stop reaches the harness in two ways:

- The operator cancels an invocation. The router calls `cancelled`, and
  the harness drops the work.
- The app stops. The router asks `keeps_on_stop`. If the harness keeps
  the invocation, its row stays running. At the next start, the router
  asks `resumes` and runs it again. When a caller waits for the result, the
  router calls `expire` instead and ends the invocation.

| ADR operation | Where it is |
|---|---|
| describe | the descriptor |
| validate a definition | the features, which the definition checks read |
| deliver a wake or a chat message | `run` |
| stop | `cancelled` and `keeps_on_stop` |
| status after a restart | `resumes` |
| provision, start, stop, remove | `changed` |
| agent status, list versions, revert | each harness keeps them in its own components |

The router calls `changed` with an `AgentChange` (`created`, `updated` or
`deleted`) after each change event of an agent, outside any invocation.
A create or a change goes to the harness of the agent. A delete goes to
each bound harness, because the kind of a deleted agent is not known.
The machine harness provisions and starts a machine for an agent that is
on, stops it for an agent that is off, and removes it with the agent
(TASK-210.3). The last row has no surface caller yet.

**Safety.** The safety model stays in the surface. Each tool call and
model call of a harness goes through the scope check, the budget, the
meter, the tool audit and the own-write tracking. A harness gets no path
around them.

**Packages.** Each built-in harness has one package, with the name of its
kind:

- `hagent_app/machine/`: the machine harness (TASK-210.3): the Incus
  client and its allowlist, the machine lifecycle, the channel server, the
  `/hagent/bin` and `/hagent/run` files, the availability check and
  `MachineComponent`.

The **common package** `hagent_app/common/` holds the helpers that the
surface and the harness share, for example the attachments, the merge of
trigger fires, the questions and answers of a decision request, the batch
pacer of the prunes (`common/pace.py`) and the shared errors.

**Inspect views.** The inspect routes show some data of one harness only:
the inbox items of machine agents. The harness gives a `TraceView`
(`harness/views.py`, `machine/inspect_view.py`). The app binds the view to
the inspect component (TASK-243).

**Import rule.** A harness imports the surface and the common package only.
A test (`tests/test_harness_imports.py`) reads every import of the harness
packages and fails on a cross import. A second test
(`tests/test_harness_reach.py`) follows the imports that run when a module
loads. It fails when a surface module loads a harness module, except a
recorded edge. Its list `RECORDED` holds the edges that stay, each with a
reason. A third test (`tests/test_harness_fake.py`) registers a fake
harness and runs an agent of it through the surface: wake, chat and stop.

### 6.4 Interpreter settings of the app process

The app runs on one event loop. A **loop stop** is a time in which the loop
runs no callback. Two causes in CPython make long stops (TASK-234):

- The **garbage collection** (GC) of the old objects. The GC visits each
  object that can hold a reference cycle. After the start, the app holds
  about 600,000 such objects. A collection of them stops the loop for about
  120 ms.
- The **switch interval**. A thread that holds the interpreter lock (GIL)
  gives it to a waiting thread only after this time. The default is 5 ms.
  A thread that parses a large body can take the lock from the loop
  several times in one turn of the loop.

`__main__.py` sets two settings:

- `sys.setswitchinterval(0.001)` at the start of the process.
- `gc.collect()` and then `gc.freeze()`, two times. A frozen object goes to
  the permanent generation. No later collection visits it. Reference counting
  still frees a frozen object. Only a frozen object that later becomes part
  of a garbage cycle stays until the end of the process. The collect before
  each freeze frees the garbage cycles.
  1. Before the start of the app, when the modules are loaded. This
     collection visits about 430,000 objects. It needs 250 to 400 ms on the
     development host and up to 1 s on slower hardware. The stall watch and
     the HTTP server do not run yet, so it disturbs nobody.
  2. After the start, when the state cache has the first HA states. This
     collection visits only the 80,000 to 90,000 objects of the start. It
     stops the loop for about 30 ms on the development host.

  Before TASK-284, the app did only the second one, for all objects. The stop
  of 0.3 to 1 s then showed as Slow or Stalled in the status of the app after
  each start.

`scripts/loop_stops.py` is the benchmark. It starts the real app against
the fake HA of the tests. The **load** has 4,000 entities with registries,
40 `state_changed` events per second, 10 agents with 3,000 run records each,
API reads of the run records each 0.5 s, and a turn each 3 s that parses a
chat history of 400 messages. Each run has three phases of 15 s: the load
alone (`base`), plus HA calls with 99,000 empty lists (`ha99k`), and plus
JSON traces with 8 MiB of text (`otel`). The app holds 584,600 objects
after the start (471,200 from the imports) and 612,900 under load. The
**lag** is how much later than due a 10 ms timer of the loop runs.

Result on the development host (Python 3.14.3, 5 runs of each case, a
fresh process for each run, cases in turn). Each cell gives the median and
the range:

| Case | Phase | Longest lag (ms) | p99 lag (ms) | Longest GC (ms) | CPU (s) |
|---|---|---|---|---|---|
| none | base | 130 (114-256) | 2.2 (2.2-5.4) | 119 (109-239) | 1.0 |
| none | ha99k | 173 (148-272) | 53 (46-105) | 150 (138-270) | 15.5 |
| none | otel | 89 (76-230) | 41 (38-47) | 0 (0-16) | 15.2 |
| freeze | base | 19 (14-24) | 2.2 (2.2-2.5) | 8 (5-8) | 0.9 |
| freeze | ha99k | 64 (52-86) | 40 (34-44) | 19 (18-31) | 15.4 |
| freeze | otel | 74 (59-113) | 39 (37-56) | 15 (14-28) | 15.1 |
| switch | base | 135 (123-168) | 2.3 (2.1-3.9) | 125 (119-163) | 1.0 |
| switch | ha99k | 164 (142-230) | 17 (13-19) | 164 (141-184) | 15.5 |
| switch | otel | 80 (53-146) | 20 (15-23) | 3 (0-121) | 15.3 |
| both | base | 17 (14-25) | 2.3 (2.2-3.0) | 6 (5-7) | 0.9 |
| both | ha99k | 61 (36-82) | 14 (13-15) | 28 (21-28) | 15.5 |
| both | otel | 70 (62-117) | 19 (17-22) | 11 (0-18) | 15.3 |

The RSS at the end was 296 to 313 MiB for each case. The case `none` ran
first in each round, so its higher median (310 MiB) is not an effect of a
setting. The freeze shortens the longest lag. The switch interval shortens
the p99 lag when a thread parses. The app served the same number of calls
in each case (median 138 to 156 HA calls and 56 to 61 traces in 15 s, with
overlapping ranges). In `ha99k` and `otel` the app was busy all the time
(15 s of CPU in 15 s), so the CPU time cannot show a small cost of more
lock changes.

A probe started the app, froze the heap, and then made 10 or 20 HA
restarts with a reload of the entity registry each. After `gc.unfreeze()`,
a collection found 36 garbage objects in both runs. So the freeze keeps the
garbage of the first connection once, and the kept garbage does not grow
with each restart. The longest
lag of `otel` (about 70 ms with both settings) comes from the parse of the
trace, not from the GC. The benchmark has no scope check and no audit row
for the HA calls, as in the probe of TASK-210.35.

`scripts/loop_load.py` is the load test (TASK-188). It needs about one minute.
It starts `hagent_app.__main__` with all components against the fake HA and a
fake Incus. The load is that of a busy home: 4,000 entities with 40 events per
second, bursts of 300 events, one restart of HA, 10 machines and 3 browsers. The
machines read all states, a history of some MB, the logbook and the services.
They also call services, write messages, follow entities and send traces of
2 MB. The test names each stop above 250 ms with the stack of its code, and it
ends with an error when it found one. Measure with no other work on the
computer: a busy computer makes each stop longer.

Each value is the result of one run. The runs before and after the change took
turns on a computer with no other work:

| Run | Longest lag | p99 lag | Stops above 250 ms |
|---|---|---|---|
| Before, 1 | 1,483 ms | 120 ms | 10 |
| Before, 2 | 1,522 ms | 161 ms | 8 |
| Before, 3 | 1,687 ms | 149 ms | 12 |
| After, 1 | 89 ms | 53 ms | 0 |
| After, 2 | 176 ms | 54 ms | 0 |
| After, 3 | 136 ms | 54 ms | 0 |

One run after the change on a busy computer (load average 41 on 40 CPUs) had
two stops above 250 ms, of 287 and 270 ms.

The test sends traces as protobuf, as the default agent does. A JSON trace with
one text of 8 MiB is not in this load. It can stop the loop for 0.3 to 1 s, also
before this change.

Rules that keep the stops short:

- A thread makes the text of an answer that can have some MB
  (`json_text.dumps_large`). One call of the JSON encoder holds the GIL to its
  end, also in a thread. So the function gives small parts to the encoder.
- Work on each entity of the home runs in a thread, or in parts with a wait
  between them. When the work depends on a scope, the last check comes after all
  waits, directly before the answer leaves.
- A loop over a queue or a WebSocket must wait after some work. A `get` from a
  queue with items does not wait, so the loop would hold the app until the queue
  is empty.

## 7. Ownership of data

The app keeps the data of the user and the data of the agent apart. This
separation makes scope enforcement possible: no agent tool changes data that
the user owns.

| Data | Owner | Who changes it |
|---|---|---|
| Agent definitions (the core) | The user | The user, in the management UI. Each change creates a new version (section 10.6). |
| Files, code and processes in the machine | The agent | The agent. The user can read the files and restore a version of the machine (`design-machine.md` section 11). |
| Shared skills (section 13.7) | The user | The user, in the management UI. Agents only read them. |
| Triggers | The agent | The agent, in the programs of its machine. Section 12 describes the triggers of the app scheduler. |
| Managed outputs | The agent | The agent, through the channel. A managed output is an HA entity that the agent defines (section 11). Only the agent sets its value. The user can delete it. |
| Managed inputs | The agent | The agent, through the channel. A managed input is an HA entity that the agent defines and that people change (section 11). The agent, each HA user who can use the entity, and automations set its value. The user can delete it. |
| Run records | The runtime | The runtime records them. Retention deletes old records (section 13). |
| Radio records: the radio store (section 6) | The runtime | The radio store records what the radio tap sends. Agents and the user only read it. Retention and the disk cap delete the oldest records. The export leaves the store out. |

An agent can read its own definition. No agent can change a definition: the
app has no tool and no channel route for it. An agent can ask for access with
a harness request, and the user decides (`design-machine.md` section 5.10).

The settings of the installation belong to the user. No agent can change
them.

### 7.1 Agent definition

`docs/api.md` ("Agent definition") lists each field with its rules. The
machine path reads these parts (`design-machine.md` section 5.9):

| Part | Content |
|---|---|
| Name and operator instructions | The name, and the brief of the user for the agent. |
| Model | The program chooses a permitted model. The operator can set a maximum effort for each model in `machine.effort_caps`. |
| HA access | `tools.ha`: what the agent can read and control (section 8). |
| Inputs | Entities or devices that the agent can read too. |
| Radio | `tools.radio`: read access to the radio store (section 8). |
| Notes | `tools.notes`: the right to change the notes of entities and devices (section 8). |
| Guardrails | The number of managed outputs and inputs, their changes in 60 s, and the permitted keys and platforms (section 11). |
| Budget | A daily cost limit. An empty value uses the default agent budget of the settings (section 17). |
| Concurrency | The most unanswered items of each inbox, and what happens to one more (section 9.6). |
| On failure | What the router returns when the agent gives no result (section 9.7). |
| Skills | Up to 20 skills by name and an optional version (section 13.7). |
| Peers | The peer agents whose messages the agent accepts, and the limits (section 7.7). |
| Machine | The egress list, the notice opt-in, the resource limits and the repositories (`design-machine.md`). |

A stored definition of an earlier version can hold fields that the app
removed. The app drops them when it loads the definition.

### 7.2 Management UI

The management UI is a web application that the app serves. One top bar holds
the navigation (TASK-161): the logo, the agent drop-down, the tabs of the
agent, the status pill and the settings gear. The status pill (TASK-231.1)
shows the responsiveness of the app each second: Healthy, Slow or Stalled,
and the current pause. It links to the System health page.

**Agents**

- Create, edit, copy, turn off and delete agents.
- Pick HA scopes from the live list of HA entities, devices, areas and
  labels.
- Chat with the agent (section 9.1).
- The agent drop-down shows each agent with its status and its cost today.
- The agents list shows the number of unread messages of each agent. On a phone,
  the list is a list of chats with the newest message of each agent.

**Installed web app (TASK-267.3)**

A person can install the UI on a phone. The phone then opens it as an app, with
no browser bars. This needs HTTPS.

- A **service worker** is a script that the browser runs between a page and the
  network. The service worker of hagent has no cache. When a page load gets no
  answer, it shows a page that says so. It does not touch the API.
- A bar on each screen says when the page has no contact with the app, with the
  time of the last contact.
- After a restart of the app, an open page looks for a new version and reloads
  itself. When the person typed a text, it waits for the next screen.

**Web Push notices (TASK-267.4)**

**Web Push** is the web standard that brings a notice to a browser or an
installed web app. The **push service** is the server of the browser vendor that
delivers it. A **device** is one browser whose person turned the notices on.

- A device belongs to one login session. The end of the session ends the device:
  a sign-out, a user that HA removed or turned off, or 30 days with no use. The
  app looks at the live sessions again before each request.
- Web Push needs the login. With the login off, no session can own a device or
  end it, and the browser needs HTTPS for Web Push too. The notices then go
  through HA only.
- **The path of a notice.** One message gives one notice on a device:
  1. A normal notice goes to each device. A user of `pin_notify` also gets it on
     the phone through HA, but not when a phone or tablet of the user took it
     through Web Push. A computer is another device, so it does not replace the
     phone.
  2. A critical notice goes through HA for the users of `pin_notify`, because Web
     Push cannot pass the silent mode of a phone. At the same time, Web Push goes
     to their computers and to each device of the other people. A phone or tablet
     of a user gets it through Web Push only when HA reached no phone of the user.
  3. The services of `pin_notify` get the normal notice. The app leaves out
     `notify.mobile_app_*` when HA or a phone or tablet with Web Push already gave
     the notice to the phone of this person.
- **Named people (TASK-267.5).** An agent can name the people who get the notice of
  a message. The rule above then sees only these people. The names never add a way:
  a person who is not in `pin_notify` gets nothing through HA. The services of
  `pin_notify` get no such notice. The names are no permission: all people can read
  and answer the message. `design-machine.md` section 5.7.5 has the details.
- **Phone, tablet or computer.** The app reads the header `User-Agent` when the
  person turns the notices on, and stores the kind of the device (`handheld`). An
  iPhone, an iPad and Android are phones and tablets. Each other system, also an
  unknown one, is a computer: a second notice is better than none.
- The app cannot see that a phone in HA and a browser are the same device. This
  has three limits:
  - An iPad in its default mode names itself a Mac. It counts as a computer, so
    the person can get a second notice through HA.
  - With Web Push on a tablet only, the phone gets no normal notice through HA.
  - A service that HA cannot tie to a person can give a second notice.
- When the push service gives no answer, the app tries one more time and then
  uses HA. The push service can have the notice already. So a second notice is
  possible, but no lost one.
- The notice shows on a lock screen. It holds the title of the message and the
  name of the agent, no more.
- **The address.** The browser gives the address of its push service, and the app
  sends to it. So the app permits only `https` on port 443 and public addresses.
  It follows no redirect and uses no proxy of the environment. It checks the
  address that it connects to, at each send. The app reads only the status of the
  answer. No log and no response holds the address.
- **The key.** A **VAPID key** ties a subscription to this installation (RFC
  8292). The app makes it at the first start with the login on, in the file
  `web-push-key` (mode 0600). The export leaves out the key and the devices.
  After a restore, the app makes a new key, and each person turns the notices on
  again. At start, the app deletes each device of another key.
- The library `http-ece` encrypts the notice (RFC 8291). The app does not use
  `pywebpush`: it sends the request itself, with no check of the address.

**Slash commands**

A **slash command** is a command that the operator types in the chat after
"/". A command never goes to the agent. Most commands open a panel, for
example the definition, the permissions, the skills, the outputs, the
subscriptions or the files. A wide window shows a panel next to the chat. A
narrow window shows it as a full-screen modal. `design-machine.md` section 18
describes each panel.

**Report**

- The totals of the last 24 hours, and the cost of each day.
- The runs (the invocations), with filters. Each run opens its trace.

**Settings**

The settings screen has a sidebar with one category for the general settings
and one category for each harness (TASK-208.4, TASK-231.4). The descriptors
give the categories, so the screen names no harness (section 6.3).

The General category has these pages:

- Appearance: the theme of this browser, Light, Dark or System. The
  browser keeps it.
- Providers: the API keys, the low credit warning and the provider spend by day.
- Pricing: the provider prices and the operator label of each model
  (setting `model_labels`, TASK-223). A label is a tier (light, standard
  or heavy) and a note.
- Notifications: the people and notify services that get a notice of a
  new pin (TASK-158). The screen offers only the HA users that a `person`
  entity links.
- System: the database size warning (TASK-219) and the diagnostics.

The Machine category holds the settings that the descriptor names: the
budgets (section 17), the allowed models, the default skills, the refused
networks, the trace limits and the record retention.

Some settings have no field on the screen. The management API has all of
them.

### 7.3 Built-in reference store

Removed by TASK-255.5, with the knowledge stores.

### 7.4 Pipeline

Removed by TASK-255.3, with the handlers and the rules.

### 7.5 Guardrails at runtime

The app enforces the guardrails of the core outside the agent.

| Guardrail | Where the app enforces it | What happens past the limit |
|---|---|---|
| Known and allowed model | The providers component and the channel, before each model request (TASK-157). | The app refuses a model that it does not know (`model_unknown`) or that the setting `allowed_models` does not allow (`model_not_allowed`), before the request. |
| Budget | The meter, before each model request (section 17). | The app refuses the call. |
| Outputs | The outputs store (section 11). | The app refuses the create or the write. |

TASK-255.3 removed the guardrails of the handlers and the automatic rollback
of pipeline changes.

### 7.6 Sub-agents

A **sub-agent** was an agent that another agent created and controlled.
TASK-255.3 removed the tools and the handlers that used sub-agents. No
harness makes a sub-agent now. These parts stay for stored data:

- The column `agents.parent_agent_id` names the parent. The parents above an
  agent are its **ancestors**.
- `agents/bounds.py` keeps the core of a sub-agent inside the core of each
  ancestor. Section 8 ("Sub-agents") gives the rules for the HA scope.
- The spend of a sub-agent counts toward the budget of each ancestor.
- A delete of an agent deletes its sub-agents too.

### 7.7 Peer messages

A **peer** is another top-level agent: not a sub-agent, and not the agent
itself (ADR 2026-11-24, task-55). A **peer message** is a short text (at
most 4000 characters) from a sender agent to a receiver agent. It starts a
new invocation of the receiver with the source `peer`. Nothing waits: the
sender gets the invocation ID at once. A machine agent uses the `/a2a` paths
of the channel, with these rules and the changes of `design-machine.md`
section 18.16. The receiver answers, if it wants
to, with a message of its own.

**Allowlists.** The user sets two lists in the core of each agent:
`peers.send_to` and `peers.accept_from`. A message goes out only when the
core of the sender lists the receiver in `send_to` and the core of the
receiver lists the sender in `accept_from`. The agents store refuses an ID
that names no agent (`peer_not_found`), the agent itself (`peer_self`) or
a sub-agent (`peer_sub_agent`). It accepts the ID of a deleted agent, so
that a restore of an old version works. The definition view shows such an
ID in place of an agent name.

**Checks.** The peer service (`peers/service.py`) checks each message in
this order, with the current cores of both agents. Each refusal has a
stable code. A refused message submits nothing, so it costs nothing.

| Check | Code |
|---|---|
| The sender is a live top-level agent that is on, and its current core turns on the `peer` group. A running turn keeps its snapshot, so this check lets the user stop it. | `peer_sub_agent`, `peer_not_found`, `peer_off`, `tool_off` |
| The `send_to` list of the sender names the receiver, by ID or name. | `peer_not_allowed` |
| The receiver is a live agent and is on. | `peer_not_found`, `peer_off` |
| The `accept_from` list of the receiver names the sender. | `peer_not_accepted` |
| The depth of the message is at most the lower `peers.max_depth` of the two agents. | `peer_depth_limit` |
| The sender sent fewer messages to this receiver in the last hour than the lower `peers.max_per_hour` of the two agents. | `peer_rate_limit` |

**Depth.** A message from an invocation of another source has depth 1. A
message from a peer invocation has the depth of that invocation plus 1.
The depth travels in the caller data of each peer invocation. So two
agents that answer every message stop at the depth limit. Other paths
start a new chain at depth 1: a schedule, a review or an HA state change
that a peer invocation causes. The hourly limit for each pair bounds those
paths.

**Rate.** The service counts the peer invocations of the receiver from the
sender in the last hour, from the invocation table, so the count holds
across a restart. A message that the router refused at once
(`queue_full`) counts too. A message that was cancelled before it started
does not count. One lock covers the count and the submit. No limit applies
to the total of all senders of one receiver: the hourly limit for each
pair and the daily budget of the receiver are the bounds.

**At the start.** A message can wait in the queue of the receiver. When it
starts, the router runs the sender and link checks again
(`peers/rules.py`). If the link no longer holds (the user removed it,
deleted or turned off the sender, or turned off its `peer` group), the
invocation ends with the code of the check, with no model call. The
receiver's timeline shows it.

**The receiver invocation.** The caller data holds the sender block
`peer`: `agent_id`, `agent_name`, `depth` and the sender `invocation_id`.
The app owns `data.peer` on every source: it drops a `peer`
key that a caller puts in `data`. A program matches the sender by its ID,
because a name can change.

**Framing.** Another agent writes the text, not the user, and it can relay
text that the sender read from HA. So the inbox item of the receiver has the
kind `peer` and names the sender. The user allowed the peer to send messages,
not to give orders. The receiver still acts only inside its own core.

The receiver invocation is independent of the sender:

- It has no parent invocation. The
  receiver pays from its own budget, under its own limits. The cost of
  the sender invocation does not include it.
- A cancel of the sender does not cancel it.
- With the rule `replace_oldest` (section 9.6), a peer message replaces nothing: a
  peer never cancels the work of another agent. A later invocation does
  not replace a peer message either, so a message is
  never lost without a record.

**Tools.** The `peer` tool group (section 8) has `peer.list` and
`peer.send`. It is off by default. An agent receives messages without it.
A sub-agent never has the group or the lists (section 7.6).

**Timeline.** The chat timeline of the receiver shows each peer message
with its sender and text. The timeline of the sender shows each message
that an invocation sent, below the row of that invocation, with the
receiver and the text, or the refusal code.

### 7.8 Rooms

A **room** is a conversation with a name and members (ADR 2026-12-25 "Let agents
talk in rooms", TASK-268.2). A **member** is an agent of the room. All people
can read and post in each room. A **mention** is the list of agents that a
message must wake. It is a field of the message, not a part of its text.
`rooms/store.py` holds the tables and the rules. `rooms/service.py` sends the
mentions to the router.

**Wake.** A mention wakes an agent at once. It starts an invocation with the source
`room`, and the agent gets an inbox item (`design-machine.md` section 5.7.6). A
person can mention all agents at once. An agent cannot (`mention_all_not_allowed`).

**News.** **News** is one inbox item for the new messages of a room that do not
mention the agent (ADR 2026-12-26 "Let agents hear each room message", TASK-276).
`rooms/hearing.py` decides which messages an agent hears. `rooms/news.py` makes the
item. An agent gets news when all of these are true:

- Its program said that it can hear (`design-machine.md` section 5.14). An older
  program gets only mentions.
- A person did not set it to mentions only in this room.
- No person paused the room, and the agent is on.
- Another sender wrote the message. The agent can read it. The sender still is in the
  room, is on and has the permission to talk with the agent.

The app waits until 5 s after the last new message, and at most 30 s after the first
one. News starts no invocation and does not count for `peers.max_per_hour`. The agent
decides if it answers, and its budget pays for this.
A sender can cause up to 60 new news items for the same receiver in one
hour across all rooms. This allows one each minute. Each agent sender in
a batch counts once. A person and a change to a queued item do not count.
The room keeps the messages after this limit. The app skips their notices.

**The quiet state.** Two agents that answer each other have no natural end. A room
becomes **quiet** at the message of an agent that is number 30 in one hour with no
message of a person between them. The next messages of agents are no news, and a mention by an
agent gets the code `room_quiet`. The database holds this state. Only a message of a
person ends it: no time, no restart, no reaction and no pause. The messages of the quiet
time are then a part of the next news. The count is of the room and not of a pair,
because three agents can also continue with no end.

**Permission of two members.** Two agents of a room can talk in one of these
cases:

- `peers.send_to` and `peers.accept_from` permit both directions between them.
- A person added the agent that joined last. This act is the **grant**. It covers
  each agent that was in the room at that time. It does not change the lists of
  an agent. When a person adds a member again, the grant covers all members of
  that time.

**Invite.** An agent adds a peer only with links in both directions between the
peer and each agent of the room. The grant of a member does not replace these
links. A person can add each top-level agent, also an agent that is off.

**Checks of a post.** One database transaction checks the post and stores the
message with its mentions. The store reads the links again for each post. A
refused mention does not lose the message. The answer gives the state of each
mention.

| Check of a mention | Code |
|---|---|
| The mentioned agent is a member. The code is the same when no agent has the ID. | `not_member` |
| The mentioned agent is not the sender. | `peer_self` |
| No person paused the room. | `room_paused` |
| The room is not quiet. This check is only for a message of an agent. | `room_quiet` |
| The mentioned agent is on. | `peer_off` |
| The two agents have the permission. | `peer_not_allowed`, `peer_not_accepted` |
| The pair is below the hourly limit. | `peer_rate_limit` |

The last two checks do not apply to a message of a person.

**Withheld messages.** A member without the permission to talk with the sender
does not get the text. The history shows only the sender and the time to this
member, with `withheld`. When an agent adds a peer, the old messages of an agent that left the
room are also withheld, unless the links with that agent exist. A person sees which
members did not get a text (`withheld_from`). An agent does not see this.

**Rate.** A mention counts for `peers.max_per_hour` of the pair, together with
peer messages and A2A sends (`pair_count` in `peers/service.py`). One lock covers
the count and the send on each of these paths. So two messages at the same time
cannot pass the limit together. When an agent leaves a room, the count stays.

**After a crash.** Each mention has the ID of its invocation in the transaction
of the message. Its state is `pending` until the router has the invocation. At
the next start, the app sends each `pending` mention with the same ID. So a
mention is not lost, and an agent does not get it two times. A mention that
waits for its agent goes on waiting after a restart.

News needs no such state. Each member has a **cursor**: the number of the last message
that the app handed over or left out. The app writes the inbox item and the cursor in one transaction. The time
of the next item comes from the times of the messages, so a restart does not change it.
The hand-over stops before a mention of the member that is `pending`: when the router
refuses it, the message is news.

**A machine that does not start.** News can need a start of the machine. The database
holds this wish (`room_wakes`) until the machine runs. A failed start runs again when a
new message is due, and also after 1 minute, then 2, 4, 8 and 16, and then each 30
minutes. It does not matter who asked for the failed start: news, a mention, the
operator, or the start of the app. When the agent could hear before a start, the
database marks this start as not confirmed until the machine runs. A new message then
makes the wish. A machine that the operator stopped stays off. The wish ends when no news waits.
After a start, a program that never says that it can hear causes no more starts.

**An older release.** An older release can run on this database for a time. At the next
start, a member that joined in that time starts at the newest message. A message of a
person from that time ends the quiet state.

**While a mention waits.** The app runs the checks again before it puts the item
into the inbox, and again at the first read of the item. The checks are the pause
of the room, both members, the state of the sender and the permission. When a
check fails, the item ends and the agent never sees it. The mention then shows
the code. An item that the agent has already stays. The same rule holds for news: it
ends when no message of it passes the checks any more. News of an agent that is off
stays in the inbox, and the agent gets it when it is on again.

A full inbox can refuse a mention after the router took it. The mention then shows
`inbox_full`, and its message is not news. The agent can still read it in the history.

**No disclosure.** For an agent that is not a member, each route gives the same
`not_found` as for a room that does not exist. A message number counts inside one
room, so it says nothing about other rooms.

| Event | Result |
|---|---|
| A person pauses the room | The posts stay and wake no agent. After the pause, the old posts wake no agent and are no news. |
| A machine restarts | The messages of this time are news when the program says again that it can hear. |
| A person sets an agent to mentions only | The agent gets no news of this room. A later change back starts at the newest message. |
| The operator stops the machine of an agent | The item waits in the inbox. |
| A person turns an agent off | The agent stays a member. A mention gets `peer_off`. News waits until the agent is on again. |
| A person deletes an agent | The agent leaves its rooms. Its messages stay with its name. |
| A person deletes the creator | The room stays. The creator has no special right. |
| The last agent leaves | The room stays for the people. |
| A person copies an agent | The copy has a new ID and is in no room. |
| A person restores a version | The agent stays a member. The lists of the restored version apply at once. |
| A sub-agent uses a room | `peer_sub_agent`. Nobody can add a sub-agent. |

**Retention.** The app deletes a message after 90 days. A room keeps at most the
newest 10,000 messages, and the messages of the last hour. The app deletes a room
with no agent and no message after 90 days without a change. A person can
delete a room and its history from the members dialog.

An agent can create a room if fewer than 500 of its rooms changed in the
last 90 days. All rooms of that creator together can hold 256 MiB of
message text. This fits more than 8,000 messages at the maximum size.
Each message counts for at least 1 KiB to allow for its other fields.
The byte limit removes the oldest messages first, even in the last hour.
These messages and mentions still count toward their hourly limits.

## 8. Tools and scopes

The definition turns on tool groups. A tool of the app runs through the tool
executor, which makes the scope check, the audit row and the own-write
record. A machine agent reaches the tools through the channel
(`design-machine.md` section 5).

**Outputs** — `output.set` sets a managed output (section 11). The scope is
the agent's own outputs: the agent ID comes from the invocation, and a key
resolves among the outputs of that agent only.

**Removed groups.** `memory`, `manage`, `workspace`, `sandbox` and `skill`
went with the harnesses that used them (TASK-255.3, TASK-255.4). `knowledge`,
`operator` and `llm` went with the client library `hagent` (TASK-261.5). An agent
calls a model through the `/llm` paths of the channel.

**`peer`** — messages to peer agents (section 7.7): `peer.list` and
`peer.send`. It is off by default. The scope is the pair: the core of the
sender lists the receiver, and the core of the receiver lists the sender.
`peer.send` is audited.

**`radio`** — reads of the radio store (section 6, TASK-254.3). It is
off by default. It has no narrower form: the operator decided on
2026-12-18 that the radio data has no privacy limit. The tools:

- `radio.list_scanners`: the scanners (HA Bluetooth adapters and
  proxies), with their HA device and area.
- `radio.list_devices`: the devices (addresses), the last heard first,
  with the filters `since`, `identity` (a resolved identity ID),
  `resolved`, `manufacturer`, `scanner`, `area` and `limit` (at most 500).
- `radio.get_device`: one device in full, with the last RSSI of each
  scanner. RSSI is the received signal strength in dBm.
- `radio.get_history`: the RSSI history of a device, a scanner or one
  pair, as minute rows (in buckets of 1 to 1440 minutes) or as raw
  records. A raw read covers at most 60 minutes, because the raw table has
  no device index. A read gives at most 500 minute rows or 800 raw rows.
  Without a bucket size, the tool counts the scanner and device pairs of
  the read and picks the smallest bucket that gives all their rows inside
  the limit. When no bucket does, it picks the smallest bucket that
  covers the range in one or two buckets. A cut history gives
  `next_since`, the start of the first time that it left out. When one
  bucket has more rows than the limit, the cut gives a `message` and no
  `next_since`.
- `radio.list_present`: the devices and identities that are present now.

The executor refuses each tool with `tool_off` for a definition without
the group, before the tool reads the store. `authorize` checks the
arguments and reads nothing. A result holds at most 100,000 characters of
JSON. A longer result loses items from the end of its longest list and
gets `truncated: true`. A machine agent reads the same data through the
`/radio` paths of the channel (`docs/design-machine.md` section 5.12).
The radio triggers of section 12 need the group too.

**`notes`** — changes of the notes of entities and devices (TASK-291). It is off by
default and has no narrower form. The tool `notes.set` writes or deletes one note
through the custom integration Entity Notes. A call names the text that the agent read,
and the app refuses it when HA has another text. The audit log keeps the old text. So
`ha.call_service` refuses each service of this integration that can change something, also
with `admin`. The group is only for the change: each machine agent reads the notes in the
directory of its channel (`docs/design-machine.md` sections 5.18 and 5.19).

**`ha`** — Home Assistant, per target (TASK-248). `tools.ha` has five
fields:

| Field | Permitted |
|---|---|
| `read` | A scope. Read states, history and statistics, and find entities by words (`ha.find_entities`). Call response-only services on these entities (see the rules below). |
| `control` | A scope. Service calls on these entities. Control implies read. |
| `services` | `{any, allow}`. `any: true` permits each service that is not indirect. `allow` names more services: exact names or domain wildcards. Each indirect service must be in `allow` by its exact name. |
| `admin` | Full access to HA: all entities, all services, and changes to HA configuration, including automations, scripts, helpers, scenes and dashboards. `admin` has no narrower form. With `admin`, the other fields are empty. |
| `automations` | `{view, run, propose, change}`: the rights on the automations of HA (TASK-290, below). Each one is off by default. |

A **scope** lists entities, devices, areas, floors, labels or domains, or
sets `all`. So one agent can read the whole home and control 4 entities.
The read scope of the agent is `read`, `control` and its inputs together.
Each scope can subtract `entities`, `devices`, `labels` and `domains` in
`except` (TASK-293.3). Subtract the control exceptions before control gives
read access. Apply the read exceptions to all sources of read access and
to control. These rules also apply to `all` and to approved requests.
If a registry change can affect an exception, wait for current data before
granting access to the affected entity.

An agent with no target and no `admin` has no HA access: it receives only
its inputs.

`admin` is a blanket scope on purpose. An agent that can write automations
or scripts can make HA do anything, because HA runs them with full rights.
A narrowed `admin` would therefore be a false limit.

**Rights on automations** (TASK-290). HA runs an automation with full rights.
So an agent that runs or writes one can reach entities outside its scope. The
operator gives each right apart:

| Right | The agent can |
|---|---|
| `view` | Read the list of the automations, the content and the last runs of each one. The content can hold private data. |
| `run` | `{all, entities}`. Start, switch on and switch off the named automations, or each one. |
| `propose` | Send a new or changed automation. A person sees the difference in the chat, and approves or denies it. |
| `change` | Write a new or changed automation with no question. |

- The app does not check the content of an automation against the scope of the
  agent. A template, a device, a script or a blueprint can reach any entity.
  Such a check would be a false limit. The panel and the card say so.
- `read`, `control` and `services` give no right on the content of an
  automation. The rights here give no access to other entities. An exact
  name such as `automation.trigger` in `services.allow` still permits this
  service, as before.
- `admin` includes each right. A definition with `admin` names none of them.
- An agent can ask for `view`, `run` and `propose` with a harness request. Only
  the operator gives `change`.
- The rights of a sub-agent stay inside the rights of its parent.
- No agent can delete an automation.

`docs/design-machine.md` section 5.17 gives the routes and the write.

**Rules for `read` and `control`.** The runtime applies these checks:

- **Resolved targets.** Before each check, the runtime resolves area, label,
  device and floor targets to entity IDs. It checks each entity ID against
  the scope.
- **Hidden entities** (TASK-133, decided 2026-12-09). An area, device,
  floor or label in a `read` or `control` scope resolves with the HA
  target rules. So it leaves out hidden entities, disabled entities and
  entities with an entity category (config or diagnostic). Only the entity
  ID, the domain or `all` admits such an entity. Reason: the scope check
  must never widen access unexpectedly. An integration hides an entity or
  gives it a category without a person, and an operator who picks an area
  sees what HA shows for it. Area membership (as `ha.find_entities` uses
  it) would silently add these entities to each existing area scope at
  the update. A denial of such an entity names the rule and the route: the
  operator adds the entity by its entity ID. Only an entity that a scoped
  device, area, floor or label holds by membership gets this text. Other
  denials stay plain, so an agent cannot probe which entities outside its
  scope exist or are hidden.
- **Service data.** The runtime also checks entity IDs inside the service
  data, not only in the target. A call that names an entity outside the
  scope fails.
- **Group targets.** The app checks the members in the `entity_id` and
  `group_entities` lists in the HA state. It also checks nested groups.
  Two limits apply.
  - Joined media players can list other players in `group_members`.
    The app does not expand this list. A volume change can affect only
    one player, while play or pause can affect all joined players.
    Give control of a joined player only if the agent can control
    playback on all of them.
  - A template entity can act on other entities without listing them.
    The app cannot check those actions. Give control of a template
    entity only if the agent can have all its effects.
- **Indirect services.** Some services run other actions, so they can reach
  entities outside the scope. The runtime denies these services unless the
  scope permits each one by name: `script.*`, `automation.*`, `scene.*`,
  `homeassistant.*` (the generic services), `shell_command.*`,
  `rest_command.*`, `python_script.*`, `pyscript.*`, `hassio.*` and
  `notify.*`. The same rule applies to services that select other things
  through their data or that change the system: `recorder.*`,
  `zwave_js.*`, `zha.*`, `matter.*`, `knx.*`, `mqtt.*`, `group.*`,
  `logger.*`, `system_log.*`, `backup.*` and `hagent.*`.
- **Declared services.** HA declares a target and data fields for each
  service. The runtime uses this metadata as an allowlist. A call on an
  entity needs a declared entity target that accepts the entity domain. A
  data key that the service does not declare fails. Without metadata, the
  call fails.
- **Other domains and no target.** A service can act on an entity of
  another domain, for example a recorder service on a light. A call can
  also name no target. `allow` must name such a service exactly: `any` and
  a domain wildcard never permit it.
- **Response-only services.** A response-only service always returns
  data. HA declares it in the service metadata with
  `"response": {"optional": false}`, for example `weather.get_forecasts`,
  `calendar.get_events` or `todo.get_items`. HA does not promise that such
  a service changes nothing. Some integration services set lock
  credentials and are response-only. The rules for indirect services and
  other domains stop those. `ha.call_service` permits such a service on
  entities in the read scope (the **read path**). The call must set
  `return_response`. It must name at least one
  target entity, and each target entity must have the service domain. Each
  entity that the call names, also in the service data and as a group
  member, must be in the read scope. The service must not be indirect. The
  service must be on the built-in allowlist of data-only services:
  `weather.get_forecasts`, `calendar.get_events`, `todo.get_items` and
  `schedule.get_schedule`. A definition adds another response-only service
  when `allow` names it exactly. The allowlist exists because
  response-only does not mean free of side effects, and
  `media_player.browse_media` can list entities outside the scope. For an
  agent with a control target, `services` must permit the service too.
  The declared target and field checks and the template check apply. A
  service with an optional response or no response fails on the read
  path. Without metadata, or when the registry data does not prove the
  call ("Registry data that changes"), the call fails.
  Such a call is a read: the audit log does not record it as a change to
  HA, and a test invocation performs it, as for the other read tools. A
  call on an entity outside the control scope that is not on the read
  path fails.
- **Scope changes.** A scope that uses areas, labels or devices changes when
  the user moves an entity. The runtime resolves each scope again when the HA
  registries change. If a scope grows, the runtime sends an HA notification
  and shows the change in the management UI.
- **Registry data that changes** (TASK-277, ADR 2026-12-29 "Keep the
  registry snapshot during a burst of changes"). The app holds one copy of
  the HA registries: the *snapshot*. An event says which entry changed, but
  not the new values. So the entry is *in doubt* until a full load that
  started after the event shows it. The rules:
  - An entry in doubt never gives access. An entity is in a scope by area,
    device, floor or label only when no entry on its path (entity, device,
    area) is in doubt. An entity that a scope names by ID or by domain needs
    no registry data.
  - A call that depends on an entry in doubt fails with `registry_changing`:
    "try again in a few seconds". Each other call goes on.
  - A call on an area, a device, a floor or a label fails when an entity of
    the service domain could enter or leave the target. The app does not act
    on a part of a target in silence.
  - The refusal can be wider than the scope needs. The app keeps one list of
    the entities that a change touches, for all ways into a scope. So a change
    of a label also refuses an entity with this label in a scope that names
    only its area.
  - After the last change, the snapshot equals a full load. This takes at
    most the rest of the running load, the work of its listeners (the scope
    monitor), a pause of 1 s and one more load. The pause also holds for a
    load that did not count. Only a new connection does not wait for it.
  - The whole snapshot is *stale* before the first load after a connect,
    after a disconnect, after a refused subscription, after a failed load and
    after an event with no usable ID. A rename must name the old ID in both
    fields of HA (`old_entity_id` and `changes`), else it has no usable ID.
    An update of an entity that no load and no event showed counts as such an
    event too.
    Then each check that needs the snapshot fails with `registry_unavailable`,
    and the message gives the cause. No load starts before the client has all
    its subscriptions back.
  - A grant for a request of an agent waits until nothing is in doubt. One
    exception: an agent whose scope names only entities or domains needs no
    registry data, so a grant for a named entity does not wait.
- **A permission has a basis** (TASK-277). A permission counts only for the
  registry view, the definition and the HA connection that it was made with.
  These three numbers are its *basis* (`tools/basis.py`). Each place that
  waits after a check compares the basis again before it acts. If the basis changed, it checks the original arguments again. It
  refuses when the check fails or when the request would change
  (`request_changed`). The places are the executor after the audit write, the
  reads of the machine channel, the sender of its events, and the event
  triggers. The audit row of such a call says `denied`: HA did not get it.
  The state cache is not a part of the basis. So a change of the members of a
  group during such a wait does not cause a new check.
- **The time of a permission** (TASK-277). A *command* changes something.
  Nothing may wait between its check and the hand-over to the HA connection.
  A *read* has its check at the moment when the app takes the data: from the
  state cache, or before each command to HA. A new page is a new read. Data
  that was permitted at that moment may reach the agent some milliseconds
  later, also when the permission ends in the meantime. The same holds for an
  event that a trigger or a stream accepted. This is not a leak: the agent
  could read the data a moment before. A registry list needs up to three
  commands. All of its lists and the scope come from one registry view.
- **The last check of a large answer** (TASK-188). A large answer of the machine
  channel is an exception to the rule above. A thread makes its text, so the time
  from the data to the write can be a second and more. After the last wait,
  directly before the write, the app checks that the scope of now permits all that
  the answer holds. It does not compare the basis: a machine must not lose a read
  because of an unrelated change (design-machine 5.2, "Reads").

**The old form** (TASK-248.1). Before TASK-248, `tools.ha` had one
`level` (`none`, `read`, `control` or `admin`), one `scope` and a
`services` list, and the definition had `outputs`: entities that the
agent controlled at each level. A pure function (`convert_legacy_ha`)
converts the old form each time the app loads a definition: a stored
version, an API body and `agent.toml`. The mapping:

- level `none` gives no target; level `read` with scope S gives `read`
  S; level `control` with scope S gives `control` S; level `admin` gives
  `admin: true`;
- the outputs go into `control.entities`. An output of an indirect domain
  never permitted an indirect service, so it goes to `read.entities` (at
  level `none` it goes away);
- at `control`, an empty services list gives `any: true`, and a list L
  gives `allow` L with `any: false`;
- at `read`, the list keeps its meaning: `allow` L with `any: true`. With
  no control target, `any` has no effect beyond the read path.

A test (`components/hagentd/tests/test_ha_permissions_matrix.py`) runs a copy of
the old scope check and the new one over 400 generated old definitions with 60
calls each. For each wider decision, the test also compares the service
with the old rules for each entity. The decisions are the same, except with outputs of a direct
domain:

- **Narrower.** Old outputs bypassed the services list. At `control` with
  a list, or at `read` with a list, a call on an output with a service
  outside the list passed. Now the list limits each control target. At
  `read` with outputs, the list gives way to `any`.
- **Wider.** One call can now name a control-scope entity and an output
  together, or a group output whose member is in the control scope, or
  data that names an output of another domain. The old check took the
  outputs path or the control path for the whole call. Each entity of such
  a call was controllable alone before, so no call reaches an entity
  outside the old control, and the old model permitted the service on
  each entity alone. Also, control implies read: an agent at level `none`
  with outputs can now read the outputs and its inputs.
- **Wider, indirect service on a former output (F1, accepted).** An old
  control list can name an indirect service exactly, for example
  `homeassistant.turn_on` or `homeassistant.reload_config_entry`. The old
  outputs path refused each indirect service. Now each former output is a
  control target, and each permitted service applies to each control
  target. So the named indirect service also acts on each former output.
  Each such entity was controllable alone before. A service such as a
  config entry reload acts on each entity of the integration. The
  operator removes the name from `allow` to stop this. This is the only
  wider class that uses a service that the old model refused on an
  entity. A second sample of the matrix test gives weight to this class,
  and a fixed test holds the probe of the review.

The app converts on load and does not migrate the database. Reasons: the
`agent.toml` files in the agent repositories and the old versions in the
version history need the conversion in any case, and a SQL migration
would be a second path with the same result. No SQL query reads the old
fields of a stored definition. New saves store the new form.

**Upgrade and rollback** (deploy notes of TASK-248.1):

- **Rollback.** After the first save in the new form, the old app cannot
  load that definition: the old model forbids the new keys. The scope
  monitor also stores its baseline in a new format. The old monitor reads
  that format as a wrong entity set and sends a false "scope grew"
  notification for each agent. So a rollback after the first new save
  needs a restore of the database backup.
- **Scope monitor.** The first check after the upgrade takes a baseline
  of the old format again, with no report. A scope that grew while the
  app was stopped for the upgrade (for example a new device in a scoped
  area) is in the new baseline, so the monitor never reports that growth.
  This occurs once.

**Grants.** A machine agent asks for access with a harness request
(`docs/design-machine.md` section 5.10). An approval adds the granted
control targets to `control` and the read targets to `read`. No level
rise exists: a grant never makes the read scope controllable. `services`
follows the old rules of the list: a first control with no service gets
`any: true`; a granted service at control with `any: true` and an empty
`allow` sets `any: false` (the old empty list got entries). The undo of a
grant refuses a level rise of the old model with `conflict`. TASK-248.2
maps the request itself to the new model.

**Sub-agents.** The read scope of a sub-agent must be inside the read and
the control scope of the parent. Its control scope must be inside the
control scope of the parent. `any` needs `any` in the parent. For `allow`:

- A domain wildcard needs `any` or the same wildcard in the parent. It is
  never permitted for an indirect domain.
- An exact name of an indirect service needs the same exact name in the
  parent `allow`.
- An exact name of a direct service passes when the parent `allow` names
  it or the parent has `any`. An exact name also permits a call with no
  target or on another domain. This keeps most stored sub-agents of the
  old model working: an empty old list of the parent permitted each
  direct name of the child. One stored pair still fails: a parent at
  `control` with a services list and outputs, and a child with outputs
  and no list. The child converts to `any: true`, and the parent has
  `any: false`. The router refuses each invocation of such a child with
  `exceeds_parent`. TASK-248.2 handles this pair.
- A name in the built-in allowlist of data-only services passes when the
  parent has the read path for it: a read or control target, and, with a
  control target, `services` that permit it.

**Enforcement.** The app has administrator access to HA. HA tokens have no
fine-grained scopes. The runtime therefore checks every tool call against
the scope before it acts. The runtime, not the instructions, enforces the
scope. Tests must show that a call outside the scope never reaches HA.

**No approvals.** TASK-159 removed the approvals: the approval rules of
the definition, the held calls and the phone accept and reject flow. The
operator found the flow too unreliable. The scope of the definition decides
each tool call, and the audit log records it. No call waits for a person. A
machine agent can ask for a wider scope with a harness request, which does
not block it (`design-machine.md` section 5.10). The app keeps these
safeguards:

- the scope check of each tool call;
- the budgets and the runaway limits;
- the audit log;
- pins: an agent asks the operator through a pinned chat message, and the
  pin notifier sends an HA notification with no actions (TASK-158).

**Audit.** The runtime records every call that changes HA and every denied
call. After 1,000 denials for an agent in a UTC day, one row counts the
remaining denials. It writes the row of a change before
the call runs. If the write fails, the call does not run. For `admin` changes, it also saves
the previous version of the changed item.

**Extension.** The tool system accepts more tool groups later, for example
web search or notifications. Each group declares its own scope format.

## 9. Invocation

### 9.1 Sources

An invocation comes from one of seven sources:

1. An automation calls `hagent.invoke`.
2. An automation or script calls an HA AI Task action on the agent's AI Task
   entity (section 9.3).
3. A timer or cron schedule that the agent set.
4. An HA event or state change that the agent subscribed to.
5. A time trigger that delivers to the conversation (sections 12 and 14),
   with the source `review`.
6. A person, through Assist. The machine harness refuses it (section 15).
7. A person or an automation that changes a managed input in HA (section 11),
   with the source `input`.

A peer agent adds the source `peer` (section 7.7). A mention in a room adds the
source `room` (section 7.8). A message of a connected program has the source
`outside` (section 6.1). The app adds the source
`system` for an invocation that it makes on its own. The management UI adds
the source `chat` for a chat message of a person. Only the app makes these
five sources; the integration link refuses them. The sources `parent`,
`fork` and `test` of removed features stay in old records.

Each agent has one chat. A chat message becomes an item of the inbox of the
agent. `design-machine.md` section 18 describes the chat view: the messages,
the turns and the traces of the agent. The chat does not need the Assist
setting of the definition, because only the operator reaches the management
UI (section 6.1).

Every invocation carries its source, the current input values and optional
data from the caller.

### 9.2 The `hagent.invoke` action

The action targets the agent device, or any entity of that device.

| Field | Meaning |
|---|---|
| `data` | Optional context, as a mapping. |
| `wait` | `true` (default): return the result as response data. `false`: return at once, and deliver the result later. |
| `timeout` | Maximum wait in seconds. The default is 30. |
| `on_timeout` | `cancel`: stop the invocation, write nothing, and return an error. `continue`: finish in the background. The default is `cancel` for agents that name control entities (`tools.ha.control.entities`), and `continue` for other agents. |
| `inbox` | The inbox of the machine agent that gets the invocation (design-machine section 5.7.6). The default is `default`. The action refuses the field when the app has a link revision before 19. |
| `result_key` | The name of the question, 1 to 200 characters. The on-failure result `last_result` then gives only a result with the same key (section 9.7). The action refuses the field when the app has a link revision before 26. |

When `wait` is true, the action returns response data:

```yaml
result: ...          # text or structured result, per the result type
writes: [...]        # output entities that this invocation set
path: machine        # machine, or fallback (the on-failure result)
cost_usd: 0.0000     # cost of this invocation
```

When `wait` is false, or the timeout expires with `on_timeout: continue`,
hagent finishes in the background. It then fires an `hagent_result` event
and updates the last-result entity of the agent.

If the app is not reachable, the action fails with an error. The automation
can catch it with `continue_on_error`. The connectivity sensor shows the
state of the link.

### 9.3 The AI Task entity

AI Task is an HA entity type. Automations call it with standard HA actions,
for example `ai_task.generate_data`. Each agent device has one AI Task entity.
Any HA feature that accepts an AI Task entity can therefore use a hagent
agent, with no hagent-specific action.

The entity supports these AI Task features:

| HA feature | hagent behaviour |
|---|---|
| `GENERATE_DATA` | The task becomes an invocation with the source `ai_task`. The task name, instructions and attachments go into the caller data. If the task has a structure, that structure replaces the agent's result type for this invocation. The runtime returns the result as the task data. |
| `SUPPORT_ATTACHMENTS` | The runtime puts the attachments into the caller data. |
| `EVALUATE` | The task supplies questions and a state, and expects answers. The runtime handles it as an invocation with the source `ai_task_evaluate`. |

hagent does not support `GENERATE_IMAGE` in the first version.

HA gives each task a new chat log, and the AI Task action has no input to
continue an earlier conversation. This does not limit hagent: the agent
keeps its own files and memory across all invocations.

### 9.4 The router

The router handles each invocation in this sequence:

1. If the agent is turned off, or its harness is not available, it refuses
   the invocation with an error.
2. It applies the limit of the unanswered items of the agent (section 9.6).
3. It gives the invocation to the harness of the agent (section 6.3). The
   machine harness puts one item into the inbox of the agent
   (`design-machine.md` section 7.1).
4. The harness ends the invocation with a result, or asks for the on-failure
   result (section 9.7).
5. The router records the invocation, the path, the result, the cost and the
   version of the definition.

### 9.5 Agent turn

The app runs no agent turn. The agent in the machine runs its own loop and
calls the model APIs of the channel (`design-machine.md` section 5.1). The
app checks the model, reserves the cost and records each call.

### 9.6 Concurrency

Invocations for one agent can arrive at the same time, for example from an
automation, an event trigger and the review. The router puts each one into the
inbox of the agent as one item, in the order of arrival (`design-machine.md`
section 7.1). The agent decides when it reads an item, and how many items it
works on.

An **unanswered item** is an invocation whose item has no end yet: the router puts
it into the inbox now, it waits there, or the agent has it. The definition sets a
limit of the unanswered items of each inbox, and the rule for one more item:

| Field | Value |
|---|---|
| `concurrency.max_unanswered` | The limit, 1 to 100. The default is 10. |
| `concurrency.when_full` | `refuse` (default): the new invocation fails at once with `queue_full`. `replace_oldest`: the oldest unanswered invocation ends with the status `cancelled`, and the new one takes its place. |

- A replaced item that still waits leaves the inbox, so the agent never gets it. When
  the agent has the item already, the agent can go on with it. The caller does not
  get its result.
- Each replaced invocation has its own end: the caller and the history get it.
- Nothing replaces a peer message, a mention in a room, a message of a connected
  program or a change of a managed input. With `replace_oldest`, these messages do not
  count against `max_unanswered`. They have a limit of their own of 100.
- The changes of managed inputs have a limit of their own with each rule
  (`design-machine.md` section 5.3.1).
- The items stay in the inbox when the app stops. After the start, their invocations
  go on, so they still count, and each one gets its own end. A call whose caller waits
  for the result does not go on: it ends, and its item leaves the inbox
  (`design-machine.md` section 7.1).
- An invocation can end while its item stays in the inbox, for example when the machine
  does not start. Such an item does not count.

**Order of arrival.** The router gives each invocation a number when it arrives. This
number is the only thing that says which of two invocations is newer. The arrivals of
one inbox take turns in the order of the calls. In one turn, the router merges the
arrival, refuses it, or gives it a place and then cancels the oldest ones over the
limit. Nothing of this inbox starts during the turn. Three rules follow:

1. The newest arrival wins.
2. An older arrival never replaces a newer one.
3. The items that wait never pass the limit.

The number is in the database (`invocations.arrival`), so a restart keeps the order.

**Definitions from before TASK-292.24.** They have the fields `mode`, `queue_size`,
`coalesce`, `coalesce_sources` and `coalesce_max_changes`. The app reads them as
follows, with no change of the stored text:

| Old | New |
|---|---|
| `mode: queued` | `max_unanswered` is `queue_size`, `when_full` is `refuse`. |
| `mode: single` | `max_unanswered` is 1, `when_full` is `refuse`. |
| `mode: restart` | `max_unanswered` is 1, `when_full` is `replace_oldest`. |
| `coalesce*` | No field. The merge below is always on. The management API refuses a value that is not the old default. |

**Rollback** (deploy note of TASK-292.24). Each save stores the new fields. The app
from before TASK-292.24 cannot load such a definition, because its model forbids
them. So a rollback after the first save needs a restore of the database backup from
before the upgrade.

**Merged triggers.** An agent that subscribes to noisy entities can get more events
than it can answer. So a new fire of a trigger merges into the item of the same
trigger that still waits in the inbox (`design-machine.md` section 7.1). It needs no
place, so the limit never refuses it. The merge is a part of the arrival. The merged
item takes the number of the new fire, so it is as new as this fire. If a newer
invocation replaces the item later, all of its fires go with it. When the agent has the
item already, the new fire is an item of its own, and the limit applies to it. When the
item of the trigger goes into the inbox now, the new fire waits some milliseconds for
it.

A fire can also arrive while the router puts another item into the inbox. It then waits
in the queue of the router for some milliseconds. Such invocations with the same **merge
key** become one invocation (task-57). The merge key is the source and the trigger ID
(`event` or `schedule`). The same occurs at the start of the app with the queue of
the last run.

- The invocation that goes on (the head) gets the merged input: every change in
  order, the latest state of each entity, and each fire of the schedule.
  `docs/api.md` ("Event and schedule data") gives the shape and the limits.
- A merged invocation (a part) ends with its head: with the status `coalesced` and
  the ID of the head, no model call and no cost. A part of a cancelled head ends
  `cancelled`. When the app stops, a part stays queued. After the start, it is a part
  of its head again.

Chat, Assist, `hagent.invoke`, AI Task, peer and parent invocations carry a request
that a person or another agent waits for, so they never merge.
The router also does not merge the changes of a managed input: the inbox of
the machine agent merges them (`design-machine.md` section 5.7.6).
A review (an invocation with `data.review`, section 14) does not merge in the router
either. One exception (TASK-160): a further
fire of a conversation trigger joins the waiting review of the same
trigger, so that a busy agent does not get a stack of the same turn.
A merge never crosses agents.

Each Assist conversation has its own queue, so that a person does not
wait for background work. Each agent has one chat queue for the same
reason. The limit of these queues is `router.assist_queue_size`, with the rule
`refuse`, outside the limit of the definition.

The machine harness releases the queue as soon as the item is in the inbox.
So a chat message or a trigger never waits for the work before it. Each inbox
other than `default` has its own queue and its own count (TASK-266.2), so items that
nobody reads in one inbox do not fill another one.

A change of the definition takes effect between invocations. An invocation
uses the version that was active when it started.

The runtime keeps the queue in SQLite. When the app starts again after a
stop, it runs the queued invocations. The machine harness keeps a running
invocation whose item is still in the inbox, and the next start resumes it.

### 9.7 On-failure result

When the agent gives no result for an invocation that needs one, the router
returns the **on-failure result** of the definition (`on_failure`). The
response path of this result is `fallback`. This happens when the machine
does not answer before the deadline of the item (`machine_busy`,
`design-machine.md` section 7.1), or when the item fails.

The definition sets the on-failure result (`on_failure.mode`):

| Mode | Result |
|---|---|
| `last_result` (default) | The result of the last successful invocation that asked the same. If no such result exists, the router returns the error `no_last_result`. |
| `fixed` | A value from the definition. |
| `no_change` | No result and no writes. The caller receives an empty result. |
| `error` | An error to the caller. |

The response data and the history mark the path as `fallback`, with the
reason. The status sensor shows the reason.

An earlier invocation asked the same when these facts are equal (TASK-293.4):

- the agent and the source, and the conversation if there is one;
- the **result key**: a name that the caller gives to its question
  (`result_key`). No key is equal only to no key. An AI Task uses its task name;
- the result schema of the request. The order of the keys of an object does not
  matter. No schema is equal only to no schema.

The app does not compare the text or the data. So a caller with more than one
question for an agent gives each question its own key.

### 9.8 Forks

Removed by TASK-255.3. A machine agent runs parallel work in its own
processes.

## 10. Rules

TASK-255.3 removed the rules, with their backtests, trials and handlers.
Section 10.6 stays.

### 10.3 Decision models

A **decision request** gives a decision model a state and typed questions.
The model returns the probability of each answer. A machine agent sends one through
the path `POST /llm/openai/v1/decisions` of its channel (`docs/design-machine.md`,
section 5.1). Section 16 describes the adapter of the app.

### 10.6 Versions

- A version of a definition never changes. A change creates a new version.
- Each invocation record stores the definition version that it used.
- The user can restore an earlier version in the management UI. A restore
  creates a new version with the old content.
- A skill has versions too (section 13.7). A machine has versions of its own
  (`design-machine.md` section 11).

## 11. Outputs and results

- **Controlled entities.** The agent changes an HA entity with a service
  call. The runtime checks the scope. hagent adds no limits beyond the scope.
  An agent that needs limits, for example a maximum change per step, writes
  them into its code. The user can also enforce limits in HA.
- **Managed outputs** (task-64, ADR 2026-11-26). A managed output is an HA
  entity that the agent defines itself, with no helper that the user makes
  by hand. The agent creates, changes and deletes it with the `/outputs`
  routes of the channel (`design-machine.md` section 5.3). The hagent integration creates the entity under the
  device of the agent, through the link (`docs/link.md`, revision 2). The
  platform is a read-only `sensor` (numeric, text or enum) or a
  `binary_sensor`. The rules:
  - Only the owning agent writes the value: with a value route or with
    `output.set`. The entity offers no HA service, so no
    other agent, user or automation can set it. Other agents read it as a
    normal HA entity.
  - The key and the platform are fixed. The HA unique ID is
    `<agent ID>_output_<key>`.
  - **Managed devices** (TASK-137). The agent can also define HA devices
    and put each output on one of them. The integration
    creates each device below the agent device (`via_device`), and sets
    its suggested area once, at the create, from an existing HA area
    only. A device that outputs or inputs still use cannot be deleted
    (`device_in_use`): the agent moves them first, because a move
    changes the HA names of the entities. A runaway bound of 50 devices
    for each agent applies. It is not a core field.
  - `guardrails.max_outputs` limits the number of outputs and managed inputs
    together (default 100).
    `guardrails.max_output_changes` limits the value changes in 60 s
    (default 120, TASK-241.5). A sub-agent has no outputs.
  - The app stores each value, the time of its last change and the time of
    its last write (`last_confirmed`). A write of an unchanged value is a
    confirmation: it changes no HA state.
  - Each value write gets an HA context ID that the app makes. The
    integration writes the state with it, and the own-write tracker knows
    it (section 12).
  - After an app restart or an HA restart, the app sends the stored
    values. The integration uses no HA restore. While the link is down,
    each entity is unavailable.
  - Each agent changes at most `guardrails.max_output_changes` output
    values in 60 s (default 120, 0 to 2000). A write past
    this bound fails with `rate_limited`. A confirmation does not count.
  - When the app cannot read the outputs of an agent, the link snapshot
    has no `outputs` field. The integration then keeps the entities and
    their last values. When the outputs are too large for the link, the
    snapshot also has `outputs_withheld: true`, and the entities show
    unavailable (`docs/link.md`). A create or an update that can make the
    outputs too large fails.
  - The user sees the outputs in the outputs panel and can delete one.
    Deleting the agent deletes its outputs.
- **Managed inputs** (TASK-83, TASK-271). A managed input is an HA entity that
  the agent defines, and that a person, an automation or a dashboard changes.
  The agent uses the `/inputs` routes of the channel (`design-machine.md`
  section 5.3.1). The rules:
  - The platform is a `button`, `select`, `number`, `text` or `switch`. The key
    and the platform are fixed. The HA unique ID is `<agent ID>_input_<key>`.
    An input can be on a managed device.
  - A change in HA becomes an item in an inbox of the agent, with the value and
    the HA user. The app checks the change against the spec. It does not trust
    the integration.
  - Each HA user who can use the entity can change it, also a user who is not
    an administrator. The value is data for the agent. It gives no right in HA.
  - The limits of the outputs also bound the inputs.
  - HA shows an error when the agent is off, or when its inbox does not take the
    change.
- **Text and structured results.** The agent returns the result to the
  caller. The runtime validates a structured result against the JSON schema.
  A result that fails the check is refused, and the agent can correct it until
  the deadline of the item (`design-machine.md` section 7.1).

## 12. Triggers

A **trigger** starts work for an agent at a time or on an HA event
(TASK-160).

**Two places.** A machine agent runs its own triggers, for example with a
timer in the machine or with the event streams of the channel. Such
a trigger makes no invocation of the app. The **app scheduler** runs the
triggers that the app database holds. Since TASK-255, no part of the app
makes a new one. Stored triggers of machine agents still run. The rest of
this section describes the app scheduler.

A trigger has these fields:

- `id`: the ID of the trigger.
- `type`: `time` or `event`. A **time trigger** has one of `cron` (a cron
  expression), `every_seconds` (an interval), `delay_seconds` or `at` (one run). An **event trigger** has
  `entity_ids` (state changes of these entities), `event_type` (another
  HA event type) or `radio_events` (derived events of the radio store, see
  "Radio triggers" below).
- `deliver`: `code` (the default) or `conversation`. See below.
- `instructions` (optional, at most 4,000 characters): text that goes
  with the message of each fire.
- `note`, `data`, `debounce_seconds` and `include_own_writes`: as before.
- `review` (optional, a time trigger with `deliver = "code"` only): the
  **review mark**. With `review: true`, the app marks each invocation of
  the trigger as a review: the data gets `review` with the reason `schedule`
  (section 14). The source stays `schedule`.
- `enabled`: a trigger that is turned off does not fire.

**Delivery.**

- `code`: the invocation has the source `schedule` (time) or `event`. The
  invocation data keeps the blocks `schedule` or `subscription` of the
  releases before TASK-160, and adds `trigger` (ID, type, delivery,
  instructions).
- `conversation`: the invocation has the source `review` and
  `review.reason` `trigger`. Its request text is the instructions of the
  trigger.

Each trigger creates an invocation, and the router handles it like any other
invocation. For a machine agent, both deliveries become a `trigger` item of
the inbox.

These limits apply to both deliveries:

- The minimum interval between trigger runs of the inbox `default` (a
  trigger with another inbox does not wait and does not count, TASK-266.2;
  design-machine section 5.7.6). The default is 60
  seconds. A run that comes sooner after the last run of the agent waits
  until the interval has passed (task-51.3). Two triggers that fire in
  the same minute therefore both run. The rules:
  - At most one run of each trigger waits. A further fire of the same
    trigger joins it: the waiting run keeps the earliest due time and
    counts each due time (`missed_count`). So a runaway trigger stays
    limited.
  - When the slot is free, the waiting run of the agent with the earliest
    due time runs first. It goes through the normal fire path, so a
    trigger that was deleted or turned off in the meantime does not run.
  - A run whose trigger has its next regular due time before the slot is
    free does not wait: it is skipped (`skipped_min_interval`), and the
    regular run takes its place.
  - The waiting run keeps the trigger ID, its due time, its note and its
    data. `scheduler_runs` records the wait as `deferred` (migration
    1320), and the run itself as `submitted`. A waiting one-run trigger
    stays until its run fires.
  - A waiting run lives in memory: a restart drops it, and the missed-run
    policy applies to the trigger.
  - A code delivery of an event trigger has only the debounce period. A
    conversation delivery of an event trigger also waits for the minimum
    interval (TASK-160). Its changes stay in the buffer of the trigger,
    further events join them, and one turn gets them all when the slot is
    free. The buffer keeps the newest changes that one delivery shows
    (`scheduler.max_changes_per_delivery`), and `count` counts all of
    them. `scheduler_runs` records the first wait as `deferred`, and each
    delivered fire as `submitted`, so that it counts for the slot of later
    runs.
- A debounce period for each event trigger, so that a sensor that changes
  often cannot cause many invocations.

**Own writes.** An HA context is a record with an ID that HA attaches to a
service call and to each state change that the call causes. HA creates the
context for each WebSocket `call_service` command. The client cannot supply
one: HA rejects an extra `context` field with `invalid_format`. HA returns
the context in the command result. When an entity writes its state during
the call, the `state_changed` event carries the same context ID, in the
event and in the new state. Task-2 tested this live with an `input_boolean`
helper only.

HA sends the event before the command result. The runtime therefore holds an
event with an unknown context ID while one of its calls is in flight. When
the result arrives, the runtime matches the held events. An event that is
still unmatched after a short hold period is external. The runtime keeps the
ID of a finished call for a TTL (time to live), because one call can cause
several state changes or none.

By default, an event trigger ignores state changes that the agent caused
itself. An agent therefore cannot start itself through its own outputs.
The runtime also marks each state change in history as `agent` or
`external`, so that an agent can tell a person's change from its own.

Limits:

- Late device reports. HA keeps a call's context on an entity for 5
  seconds (`CONTEXT_RECENT_TIME_SECONDS` in `helpers/entity.py`). A device
  that reports its new state later, through a poll or a push, gets a new
  context. The runtime then marks the change `external`. Task-2 did not
  test a real device.
- The match covers only direct effects. An automation that reacts to an
  agent's write runs with a new context. That context has `parent_id` set
  to the agent's context ID (`components/automation/entity.py`). The
  runtime treats such changes as `external` for now. A later decision can
  make event triggers follow `parent_id`. Task-2 read this from source and
  did not test it live.
- The context also carries a `user_id`. All agents share the app's HA user,
  so the `user_id` can tell hagent from a person, but not one agent from
  another. The runtime does not use it for the match.
- A long hold delays external events while a call is in flight. A short
  hold can mark a slow call's own write as `external`.

Task-2 verified the `call_service` behaviour against HA Core 2026.11.1 and
the HA Core `dev` source (commit `fa470750`). `docs/spikes/task-2/` holds the
probe and its result.

**Radio triggers** (TASK-254.3). An event trigger with `radio_events`
fires on the derived events of the radio store (section 6):

- `device_new`: the store hears an address that is not present.
- `device_gone`: a present address went silent, or the store lost track
  of it (for example at a restart).
- `identity_seen`: the first present address of a resolved identity.
- `identity_gone`: the last present address of an identity goes.

`radio_events` names one to four of these kinds. Filters:

- `identity`: the event names this resolved identity ID.
- `address`: the event names this address. The case does not matter.
- `first: true`: a `device_new` event passes only for an address that the
  store never heard before. It needs `radio_events: ["device_new"]`.
- `reasons`: a `device_gone` or `identity_gone` event passes only with one
  of these reasons: `silent`, `cap` or `restart`. It needs a gone kind.

`include_own_writes` does not apply. The trigger needs the `radio` tool
group, when it is made and again at each delivery. A delivery after the
group goes records the event as `denied` with `tool_off`. The check at
delivery needs no HA registry.

The store sends its events to the scheduler after each write, so the
scheduler needs no HA subscription for them. A radio event has no HA
context: its origin is `external`.

Debounce rule of a radio trigger. A trigger never fires once for each
advert:

- The debounce is a quiet period. Each new event moves the timer to one
  debounce after that event. So a burst gives one delivery.
- A steady stream gets one delivery for each maximum wait: 10 debounce
  periods from the first pending event, and at least 60 s.
- A `device_new` or `device_gone` trigger without `identity` or `address`
  has a debounce floor of 60 s. Phones and watches change their random
  address about each 15 minutes, so such a trigger sees a steady stream.
- While the link to HA is down, the store sends no `device_gone` or
  `identity_gone` events. When the link comes back, each present device
  gets one `gone_after_seconds` from that time first. So an HA restart
  does not fire a gone trigger. The store holds the sweep in the same way
  from its start until the first link-up or records. A restart of the store sends its gone
  events with the reason `restart`: a trigger with `reasons: ["silent"]`
  drops them. The delivery has `subscription.event_type` `hagent.radio` and
`events` with the fields of each event in `data` (`kind`, `at`, `address`,
`identity_id`, `identity_name`, `first`, `reason`). The scheduler index
uses the event type `hagent.radio`. No HA event type of a spec can be that
name, so an `admin` agent cannot get the radio events through
`event_type`.

**Missed runs.** If the app was stopped when a time trigger was due, the
trigger runs once when the app starts, if it is less than 10 minutes late.
Otherwise the runtime skips it and records the skip. A trigger that
delivers to the conversation runs once when the app starts, whatever the
delay (TASK-160). Its turn gets the count of the missed due times. A late
turn costs less than a lost wake-up: a deploy over the due time of a daily
wake does not lose that day's turn.

**Turned-off agents.** When a time trigger of a turned-off agent is due,
the runtime does not invoke the agent. The same applies to an agent whose
definition does not load (section 6). It records one run with the status
`skipped_agent_off` (migration 1500). The skip uses up a one-run trigger.
A run that waits for the minimum interval is also skipped when the agent is
off at its time. When the agent is on again, the next due run fires
normally. Event deliveries to a turned-off agent drop with
`agent_unavailable`.

APScheduler runs the time triggers. APScheduler is a Python library for
scheduled jobs. The job store is the APScheduler object that keeps the
jobs. The hagent job store keeps them in memory, and one writer thread
writes each change to a SQLite file. The file has the table format of the
APScheduler SQLAlchemy job store. APScheduler calls the job store on the
event loop, so a SQLite commit there can stop the whole app for seconds.
The writer thread prevents that. It logs a write that takes 1 s or more.
After a failed write, the writer tries again each second with a new
connection. It logs the first failure with its traceback, then one warning
at most each 5 minutes. The app reads the file in a thread when it starts
and restores the jobs. When the app stops, it waits 4 s at most for the
writer. A crash, or a stop that does not finish in that time, loses the
changes that the writer did not write yet. The next start can then run the
last due time of a job again, under the missed-run policy.

hagent runs the event triggers itself, from the HA WebSocket event stream,
because APScheduler has no HA event source.

## 13. Records and data

The app keeps a record of each invocation: its source, path, result and
cost. It also keeps the messages, the inbox items and the traces of a machine
agent. The memory of an agent is its own files in its machine.

**Retention.** A background task deletes old rows in short batches
(`docs/api.md`, "Retention of agent rows"). The harness setting
`record_retention` gives the limits. Traces have their own limits
(`design-machine.md` section 5.11). The provider calls stay for the cost
report and the budgets, and the audit rows of HA changes stay. Denials stay for 30 days or until
the agent is deleted.

The app reports the database size in the diagnostics. Above the setting
`database_warning_mb` (default 4,096 MiB of used pages), HA shows a repair
issue through the link (`docs/link.md`, "Database size").
From System health or Troubleshooting, the operator can request the size of
each table, its largest agents and the last results of the cleanup jobs.
A worker reads the SQLite page statistics and the chat and room byte
counters. It estimates other agent figures from a small sample. The
report marks missing figures and has a two-second limit. The periodic
size check does no scan. See "Read the storage report" in `docs/api.md`.

TASK-255 removed sections 13.1 to 13.4 and 13.6: context compaction, caching
of agent turns, retrieval, the knowledge stores and large tool results. The
agent in the machine does this work itself.

### 13.5 Data folder, export and stop

The app keeps its state in one data folder (`/data` in the container):

| Entry | Content |
|---|---|
| `hagent.db` | The app database. |
| `options.json` | The options of the host. |
| `link_secret` | The secret of the integration link. |
| `radio/` | The radio store (section 6). |
| `machine-repos/` | The mirrors of the repositories of machines (`design-machine.md` section 21). |

The files of a machine are in its Incus storage volume, not in the data
folder.

**Backup.** The backup is a copy of the whole VM
(`deploy/standalone/README.md`). TASK-255.6 removed the HA backup of the
app.

**Export and restore** (TASK-209.3). The **export** is one file with the
state of an installation. A **restore** writes it into an empty data folder
on a new host. The module `hagent_app.backup.export` holds both. Terms:

- **Export file**: a gzip-compressed tar file, mode 0600. It holds
  `manifest.json` and `data/`, a copy of the data folder without the
  left-out entries. The default place is `/data/exports`.
- **Manifest**: the first member. It holds the format version, the time,
  the installation ID, the applied migrations, the database files and the
  agents.
- **Control socket**: a Unix socket in `/run`, through which the export
  pauses the git writes of the running app. It is not an HTTP route: each
  computer that can open the UI could then pause the app.

The export runs while the app runs:

1. It pauses the git writes through the control socket. The app holds each
   new git command that can write and waits until no such command runs. A
   stopped app needs no pause.
2. It copies each database with the SQLite online backup API. The copy of
   `hagent.db` loses the provider API keys (the `api_key.*` rows of
   `app_settings`). `secure_delete` and `VACUUM` remove their bytes.
3. It adds the copies and the other entries of the data folder.
4. It ends the pause. The app also ends a pause by itself after 30 minutes.

The export holds every entry of the data folder except the entries of
`LEFT_OUT` in the module. Each has its reason there. Examples are
`options.json`, the radio store, the repository mirrors, the key of the
GitHub App and the left-over folders of the removed harnesses. A new state
folder of a later version comes along by default. The export never holds the
HA token: the token is in the environment, not in the data folder.

The export holds the machines only with `--machines` (TASK-293.20). The archive of
each machine and `machines.json` then follow `data/`, and the format is 2.
`docs/design-machine.md` (section 19.10) describes it.

The restore runs on a stopped app (`podman run`, not `podman exec`). It
refuses a data folder that is not empty, and an export with a migration
that the image does not know. It extracts a member only if the `data` filter
of `tarfile` accepts it. It leaves out a link to an absolute path or a path
outside the folder, and logs it. It moves `hagent.db` into the data folder
last. If a step fails, it removes the entries that it moved, so the data
folder stays empty.

Identity: the restore keeps the installation ID (in `app_info`) and the
link secret. The HA integration uses the installation ID as the unique ID
of its config entry. So the entry, its entities and their history go on;
the operator changes only the host. Two installs with the same ID must not
run at the same time. `--new-identity` drops both values: the app makes
new ones at the first start. When the new install has the address of the old one, the
integration changes nothing and says that another hagent answers. The operator removes the
config entry, and HA removes its entities. Then the operator adds the integration again.
The agent IDs stay, and the unique ID of each entity holds the agent ID. So in
one HA only one of the two entries has the entities of an agent. The integration
never changes an entity of another entry (TASK-292.21).

**Planned stop.** The operator can plan a stop of all agents before an update. The
agents get time to prepare. Then no agent runs until the operator ends the maintenance
mode, also after a restart of the app. `design-machine.md` section 22 describes it. The
control socket takes this command too, for a deployment on the host.

**Stop.** After SIGTERM, the app stops each component in reverse start
order. Each component stop has 5 seconds at most, and the whole stop has
15 seconds (`STOP_SECONDS`). The HTTP server waits at most 1 second for
open requests and WebSocket connections. The database closes last, after a
WAL checkpoint. A watchdog thread ends the process 20 seconds after the
signal, if a thread keeps it alive. The unit file gives the container 40
seconds.

### 13.7 Skill library

Task-51.2 adds the skill library of the decision record
`docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md`.

Terms:

- **Skill**: a named, versioned document of instructions for one kind of
  task, with optional files.
- **Agent Skills format**: the published format of a skill folder. The
  folder holds `SKILL.md` and optional other files. `SKILL.md` starts with
  a YAML front matter between two `---` lines. The front matter sets
  `name` (1 to 64 lower-case letters, digits and single hyphens) and
  `description` (1 to 1024 characters). It can set `license`,
  `compatibility`, `metadata` and `allowed-tools`. The Markdown after the
  front matter holds the instructions.
- **Shared skill**: a skill of the shared library. The operator owns it.
- **Agent skill**: a skill that an agent of a removed harness wrote. No
  agent can write a new one.
- **Owner chain**: the owners whose skills an agent sees, in this order:
  the shared library, the ancestors of the agent from the top parent down,
  and the agent itself. The ancestors are the parents of a sub-agent
  (section 7.6). An agent with no parent has no ancestors.
- **Attached skills**: the skills that the definition names in `skills`.
  The app puts them into the machine of the agent.

**Format and limits.** The app keeps each skill in the Agent Skills format.
It keeps text files only. `SKILL.md` has at most 64 KiB, and its front
matter at most 8 KiB. A skill has at most 50 other files of at most
256 KiB each, and at most 1 MiB in total. A path has at most 10 parts. A front matter with YAML anchors
or aliases fails, because an alias can expand to a very large value. The
app keeps `allowed-tools` as text and never uses it.

**Storage.** Table `skills` holds one row for each skill: the name, the
owner (none for a shared skill), the source and the current version.
Table `skill_versions` holds each version with the `SKILL.md` text, the
files, the SHA-256 hash, the author and a note. A version never changes.
A write with the same content as the current version adds no version. One
owner has at most one skill with a name. The skills of a deleted agent stay
until the operator promotes or deletes them.

**Visibility.** An agent sees the skills of each owner in its owner chain,
and no other skills. A name resolves down the chain, and the first owner
with the name wins. So a shared skill wins over an agent skill with the same
name, and a parent's skill wins over a sub-agent's skill.

**Sources.** The `source` of a skill is one of:

| Source | Meaning |
|---|---|
| `operator` | The operator wrote the text in the management UI or the API. |
| `url` | An import from a URL: a `SKILL.md` file, a zip archive or a gzip-compressed tar archive. The pin is the SHA-256 hash of the download. |
| `git` | An import from a Git repository, also from GitHub: a URL, a ref (branch, tag or commit) and the folder of the skill. The pin is the commit SHA. |
| `agent` | An agent of a removed harness wrote it. |

**Imports.** Only the operator imports, into the shared library. An import
records the source and the pin. "Update" fetches the source again, with the
same ref or a new one. New content adds a version. The same content only
records the new pin. An imported skill is read-only for agents. The
operator can preview an import before the save. The fetch follows these
rules against SSRF (server-side request forgery: a request through the app
to a host that the operator should not reach, such as HA Core):

- HTTPS only. A URL with a user name or a password fails. The host name
  uses ASCII letters, digits, hyphens and dots only. The operator writes an
  international name in its punycode form (`xn--`), so that the check and
  the connection always use the same name.
- The app resolves the host name once for each connection. Every address
  must be public (`ipaddress` marks it global). An IPv4-mapped, NAT64
  (`64:ff9b::/96`) or 6to4 address counts as its embedded IPv4 address.
  A local-use NAT64 (`64:ff9b:1::/48`), IPv4-compatible (`::/96`) or
  Teredo address fails. The connection goes to the checked
  address. An IP literal host gets the same check.
- An HTTP redirect goes through the same checks, at most 5 times. The
  fetch ignores proxy settings from the environment.
- A download has at most 5 MiB and 30 seconds.
- An archive has at most 500 members. The app decompresses a tar.gz
  archive with a hard limit of 20 MiB before the tar reader sees it, so
  the whole tar data, also the skipped members, has at most 20 MiB. From a
  zip archive the app reads at most 256 KiB of each member and at most
  20 MiB in total. It skips a member with a larger declared size without
  reading it. An extended tar header (a long name or a pax header)
  has at most 64 KiB. A zip member that is encrypted, damaged or
  compressed with an unknown method fails the import with a clear error.
  The import keeps regular files only. It skips links, devices, unsafe
  paths, files that are not UTF-8 text and files over the file limit, and
  it reports each skipped file.
- Git runs with no system or user configuration, no credential prompt, no
  hooks, no submodules and no redirects, with the `https` protocol only.
  `http.curloptResolve` pins every checked address, IPv4 first. libcurl
  tries them in turn and uses no other address. The host name is ASCII
  (see above), so the pin names the same host as the URL. A clone has at
  most 50 MiB on disk and 90 seconds. The import lists at most 500 files
  and reads at most 20 MiB of file data into memory.
- The import makes the temporary clone folder and removes it in a worker
  thread, not on the event loop (TASK-220).

**The finder (TASK-230).** The operator finds a skill in the skills
panel or in the settings, reads it and installs it. The finder is one component of the UI
(`SkillFinder`), so that another screen can use it. It installs into the
shared library. There is no second store. The finder searches two places:

- the shared skills;
- GitHub. The app reads the repositories that set the topic
  `agent-skills`: the 3 best ones for the words and the 5 with the most
  stars. It looks for the words in the folder name of each skill. A pasted
  GitHub URL names one repository, one ref and one folder.

A skill from GitHub is hostile input. These rules apply:

- A request goes only to `api.github.com` and `raw.githubusercontent.com`,
  with HTTPS, also after a redirect. The other checks of an import apply
  too. The app never fetches the pasted URL. It reads the owner, the
  repository, the ref and the folder from it, and builds its own URL.
- A request holds no token, no cookie and no data of the install. The user
  agent is `hagent`. A search sends only the search words.
- The app uses no Git process and no archive for GitHub. It reads the list
  of the files of the commit, then each file. The list gives the type and
  the size of each file, so the app checks the limits before a download:
  at most 200 files in the folder, and the limits of the format for the
  files that it keeps. It skips and reports a symbolic link, a submodule, an
  unsafe path, a file above the limit and a binary file. A download stops at
  the size that the list gives. Each file must have the blob ID (the Git
  hash of the content) that the list gives.
- A front matter can hold a value that the YAML parser cannot read, text
  that is not valid Unicode, or thousands of brackets that keep the parser
  busy. Each of them is an error of the skill (`invalid_skill`), never an
  error of the app. A front matter has at most 20 levels.
- A search has 20 seconds and a preview has 45 seconds. A slow or a broken
  repository costs only its own skills: the finder shows the other ones and
  a message.
- GitHub gives only a part of the file list of a very large repository. The
  app refuses such a repository, because a file of the skill can be missing.
- The files are text in the database. The app writes no file of a skill to
  its disk for an install, and runs none. For a preview, the app starts
  its own scanner in Python isolated mode with an empty environment. It
  sends the file names and text as JSON through standard input.
- The operator sees the repository, the folder, the commit, the text of
  `SKILL.md` and the text of each file before Install. The UI shows them as
  plain text, and each character with no visible form as its code. Two
  characters stay as they are: a space of another width, and the selector
  of the colour form after a symbol. The harness
  `ArtifactScanner` marks a file that looks like an attack on an agent. A
  file with no mark is not safe for that reason.
- A skill can set `disable-model-invocation`. The preview says this, and an
  install is still possible.
- GitHub shows a commit of a fork under the address of the first
  repository. So the preview says when the URL names a commit: the owner
  did not need to accept it.
- An install names the commit and the content hash of the preview. The app
  fetches this commit. Other content fails with `content_changed`. An
  update works in the same way: first the preview of the new commit, then
  the decision of the operator. The app never updates a skill by itself.
  When the content is the same, the app has nothing to show: it saves the
  new ref and the new commit.
- The stored ref is a label: the text that the operator gave. The stored
  commit is the fact. The app does not check that the ref named this commit.
- A skill updates in the way of its import. An import of the kind `git` keeps
  the Git command, also for a URL of GitHub. So an older import with an
  empty path still finds the only `SKILL.md` in a subfolder. The note of the
  first version holds the kind.
- GitHub allows 10 searches each minute and 60 other API calls each hour
  without an account. The app keeps the answers in memory: one hour for a
  search, one minute for the commit of a branch. After a limit it sends no
  request until the reset time. The finder shows the limit as a message
  next to the skills that it found.

**Names.** One name is one skill in the shared library. A second install of
a name fails with `name_taken`, also from another repository. The operator
deletes the first one or updates it.

**Removal.** The app refuses to delete a shared skill that is in use
(`skill_in_use`), and names the users. A user is a live agent with the skill
in `skills`, or the setting `library_skills_default` for new agents. A delete with a force flag does not exist: it
would change the behaviour of an agent with no version of its definition.

**Only the operator installs.** The routes are part of the management API.
No tool of an agent, no path of the machine channel and no page of a
machine reaches them. A machine agent cannot select a skill: only
the operator changes its definition (section 18.12 of `design-machine.md`).

**Attached skills.** The definition field `skills` names up to 20 skills by
name and an optional version. Without a version, the agent gets the current
version. A skill with `enabled: false` is off (TASK-210.29). It stays in the
list, and the agent does not get it. The app writes the skills into
`/hagent/skills` of the machine (`design-machine.md` section 3.6). A new
version of a skill with no pinned version arrives there after at most 60 s.

**Trust.** A skill from the internet is guidance from an untrusted source
(section 19). It cannot change the instructions, the tools, the scopes or the
limits. A skill never grants a tool or a scope: the executor checks each call
against the definition.

**Operator actions.** The management UI and the API (`api/skills`) list,
read, create, edit, import, update, promote and delete skills. Edit applies
only to a shared skill that the operator wrote. Promote moves an agent
skill to the shared library with its history. It fails if the shared
library already has the name. Delete removes a skill and all its versions.

## 14. Wake-ups and review

A **wake-up** is a regular start of the agent to check and improve its own
work. A machine agent arranges its own wake-ups, for example with a timer in
its machine or a trigger of its repository. The app has no default wake-up.

The app itself wakes a machine agent after some changes, for example after a
new definition version (`design-machine.md` section 5.7). Such a wake is an
inbox item with the cause `app`.

A **review** is an invocation whose caller data has `review.reason`. Only
the app writes this key: it drops a `data.review` key that a caller of
another source sends. The app scheduler makes two kinds: a conversation
trigger (source `review`, reason `trigger`) and a time trigger with
`review: true` (source `schedule`, reason `schedule`). A review never merges
with another invocation (section 9.6).

TASK-255 removed the reviews of the pipeline harness, the wake-up note and
the wake reasons of code agents.

## 15. Assist exposure

Assist is the HA voice and chat assistant. The link and the integration can
show an agent as an Assist conversation agent. The machine harness refuses
Assist, because Assist is not designed for machines: the definition forces
`assist.enabled` off, and an Assist invocation ends with
`machine_assist_unsupported` (`design-machine.md` section 7.1). So no agent
has a conversation entity now.

Who can call an agent: `hagent.invoke` and the AI Task entity accept calls
from HA administrators and from calls with no user, for example automations.
HA rejects calls from other users. An agent can hold wide scopes, so this
rule stops a user with fewer rights from acting through it. `docs/link.md`
describes the rule.

## 16. Providers

- **OpenAI**: chat models through the Responses API, and the Decisions API.
- **OpenRouter**: chat models through the OpenAI-compatible API, the
  decisions endpoint, which provides Jev.
- **Anthropic** (provider `anthropic`, TASK-195): Claude chat models
  through the Anthropic Messages API, with the key of the settings
  (`api_key.anthropic`), the environment (`HAGENT_ANTHROPIC_API_KEY`) or
  the options (`anthropic_api_key`). It has no decision models.

Pydantic AI supplies the chat model adapters: `OpenAIResponsesModel` for
OpenAI, `OpenRouterModel` for OpenRouter and `AnthropicModel` for
Anthropic. The app uses them for the model tools of section 8. A machine
agent calls the model APIs of the channel, and the app relays the request
(`design-machine.md` section 5.1). Both paths use the same meter, price table
and catalogue.
Each adapter reports token use, cache-read and
cache-write tokens, and cost for each call. Pydantic AI reports a cost for
each run on both providers, also where the provider response has no cost.

Streamed requests (TASK-76). Each chat request of the app is a streamed
request, also when the caller wants one complete response. The metered
model reads the stream to the end and gives back the response. A reasoning
model can think for minutes before its first output. A read timeout on the
whole reply then ended the request. With a stream, the read timeout applies
to the wait for each chunk. OpenRouter sends keep-alive comments while the
model thinks. Two limits apply to a request: the option
`chat_read_timeout_seconds` (the longest silent gap, default 120 s) and the
fixed request limit `chat_request_timeout_seconds` (the whole request with
its retries, 900 s; TASK-82.1 removed it from the options). The read timeout is on the SDK client of each chat model, with a
10 s connect timeout. Pydantic AI enforces the request limit
(`request_timeout`). The runtime retries a streamed request only before
its first event.

The meter records a successful streamed request with the same fields as an
unstreamed one. A failed stream is recorded as follows:

- The stream has usage (for example in an OpenAI `response.failed` event):
  the meter records it.
- The stream fails before the first chunk of the provider with an HTTP
  error, or a connection that never sent the request: no cost, as for an
  unstreamed request that fails.
- A read timeout, a cancel, the request limit, an error event inside the
  open stream or an error after the first chunk, with no usage, or a
  stream that ends with no usage event: the provider can bill the tokens
  that it got and made. The meter records an estimate (TASK-169): the
  input tokens of the reservation at the uncached input rate, plus the
  streamed output estimate, at most the reservation. An Anthropic stream of
  a machine names its input and its cache tokens at its start, so the
  estimate uses them at their own rates (TASK-210.37). The estimate is not
  the bill. Hidden reasoning tokens send no text, so the output part can
  be low. With no price, the reservation counts.
- A cancel, a timeout or a transport error after the request left the app,
  before the first chunk (TASK-175): the meter records the same estimate.
  The output part is 0, because no chunk arrived.

A request that the provider refuses before it processes it costs nothing
(TASK-169). A refusal is a spent quota or spend limit, a rate limit, a
rejected request (for example HTTP 400, 401, 403 or 404) or another HTTP
4xx status. HTTP 408 (request timeout) is not a refusal. An error event
inside an open stream is not a refusal either: the provider read the
input and can have reasoned. With no output, such a call records an
estimate (TASK-175).

An unstreamed request (a chat request with streaming off, a decision, a
native compaction) that a cancel, a timeout or a transport
error after the send ends with no usage records the same estimate
(TASK-175): the input of the reservation at the uncached input rate, with
no output part.
The provider can have read the input, and the app cannot tell if it did.
A transport error in the phase `pool` or `connect` sent nothing, so it
costs nothing (`none`).
A 2xx response that does not parse records the same estimate: the
provider billed the call, but the app has no usage (review of TASK-175).
The estimate can count a call that the provider never read. Two examples
are a cancel while the request waits for a pool connection, and a read
error on a keep-alive connection that the server closed. The app cannot
tell these cases apart. The estimate errs high, never low, so the budget
stays safe.

Decision requests do not stream. They keep the 60 s read
timeout of the shared HTTP client. A native compaction request
(`/responses/compact`) does not stream either. Its read timeout is the
request limit, and the request limit is also its deadline. An Anthropic
compaction request (the `compaction` parameter of the Messages API) has
the same read timeout. Pydantic AI can stream it when the default output
limit is large, but the caller still gets one response.

Direct Anthropic provider (TASK-195). OpenRouter sends a Claude model the
OpenAI-style chat API, which cannot carry the Anthropic **on-demand
compaction** (beta `compact-2026-09-04`). In an on-demand compaction, the
model writes a summary of the conversation in place of a reply. The
request is a request of the conversation, so it can read the prompt cache.
Later requests send the summary in place of the messages before it. The
provider has no balance endpoint, so the low credit warning (TASK-186) stays
an OpenRouter warning. The meter records an Anthropic call as any other call.
Pydantic AI gives the input as the sum of the uncached input, the cache reads
and the cache writes, as the price table expects.

Pydantic AI also has decision model classes. `OpenAIDecisionsModel` calls
the OpenAI Decisions API. `SystemOneModel` calls Jev through a second
OpenRouter route, `POST /api/v1/systemone`. A probe ran both. These classes
build the questions from the fields of a Pydantic output type, and put the
probabilities in `provider_details`. They differ from what section 10.3
needs:

- A yes/no field gives a confidence margin, not the probability of yes. A
  field of type `float` from 0 to 1 gives the probability.
- Agents write questions at run time, so hagent must build the output type
  at run time.
- A refusal of one question fails the whole request.
- One request has at most 200 questions. The OpenAI API accepts 400.

Decided: hagent's decision adapter calls the two decision endpoints
directly, not through these classes. Direct calls give the probability of
each answer, accept questions that agents write at run time, and keep a
refusal local to its question. The OpenRouter model list (`/api/v1/models`)
does not include the Jev decision models.

Cost source (task-3). OpenRouter returns the cost of each call in
`usage.cost`, for chat and decision calls. OpenAI returns token
counts only. The OpenAI adapter therefore calculates the cost from a price
table. A price table is a list of prices per million tokens for each model,
including cache read and cache write rates. The runtime also needs the price
table for OpenRouter, because it reserves the expected cost before each call.
The price table starts from `genai-prices`, the price library that Pydantic
AI uses. A daily refresh from the OpenRouter models endpoint updates it. A
person can override a price in the management UI. The runtime compares
calculated costs with `usage.cost` and records a difference.
The app names the standard tier of OpenAI (`service_tier: default`) in each chat
request and in each compaction (TASK-292.2). Without it, OpenAI takes the tier of the
project of the operator, and the price table does not have the price of that tier.

Model catalogue (TASK-156). The **model catalogue** lists the chat models
that the app knows for each provider, with their facts: name, context
window, prices, reasoning support and first-seen time. It has no store of
its own. It joins genai-prices (the OpenAI, OpenRouter and Anthropic Claude models), the
daily OpenRouter model list (the models that genai-prices does not list
yet, and the context length, reasoning support and first-seen time) and
the Pydantic AI model profiles (reasoning support and efforts). The app
fetches no OpenAI model list: genai-prices lists the OpenAI models, and
the OpenAI list gives only model IDs. A pattern rule on the model ID keeps
only chat models. The catalogue fills two gaps. When genai-prices has no
price for an OpenAI model, the price table uses the OpenRouter price of
the same model (`openai/<model>`), but only a price with input and output
rates above zero. Else the price stays unknown, so an unknown price never
counts as zero cost. When the model profile gives no context window, the
app uses the catalogue window before the fallback window. The catalogue
only informs: the setting `allowed_models` permits a model.

Known models (TASK-157). A **known model** is a model that the app can
describe. It is in the model catalogue, it has a cache lifetime override,
or the price table has a price for it (an override, the OpenRouter list or
genai-prices). A family rule of the cache lifetimes does not make a model
known. An agent can call each known model that the setting
`allowed_models` allows. The core has no model allowlist and no price
limits. The providers component checks each chat and decision request
that the app charges to an agent, before the request. It refuses an
unknown model with `model_unknown` and a model out of `allowed_models`
with `model_not_allowed`. The route `GET api/models/catalogue` lists the known
models, with the `allowed` flag. It also gives
the operator tier and note of each model (setting `model_labels`,
TASK-223) and the measured use of each model for each purpose over 7 or
30 days (TASK-222). The measured use is an aggregate over all agents. A price that the
app does not know never counts as zero: the meter refuses the call
(`price_unknown`), unless the setting `unknown_price_reserve_usd` is set.
Then it reserves that amount. For an OpenRouter ID, a genai-prices price of the
vendor (`anthropic/<model>` priced under `anthropic`) does not make the
model known: genai-prices matches such an ID by a rule, so a typing error
would get a price. An OpenRouter price with no input or output rate counts
as unknown, not as zero. A save of a definition does not check the
models of its effort caps, because a known model can leave the catalogue.

Cache lifetime (task-29). Providers let the caller choose the lifetime of
a prompt cache entry. The request form depends on the
provider and on the model generation (checked 2026-11-21 in the OpenAI and
OpenRouter prompt caching guides):

| Provider and models | Request form | Lifetimes | Cache-write price |
|---|---|---|---|
| OpenAI GPT-5.6 and later | `prompt_cache_options.ttl` | `30m` (default), `12h` | 1.25x input (30m), 2.5x (12h) |
| OpenAI before GPT-5.6 | `prompt_cache_retention` | `in_memory`, `24h` (GPT-5.5: `24h` only) | no cache-write charge |
| OpenRouter, OpenAI GPT-5.6 and later | `prompt_cache_options.ttl` | as OpenAI | as OpenAI |
| OpenRouter, Anthropic models | `cache_control` with `ttl` | `5m`, `1h` | 1.25x input (5m), 2x (1h) |
| Anthropic, Claude 3 and later (TASK-195) | `cache_control` with `ttl` | `5m`, `1h` | 1.25x input (5m), 2x (1h) |

A cache read costs 0.1x input (0.05x on some GPT-6.x models). The OpenRouter
guide does not mention `prompt_cache_retention`, so the app never sends it
through OpenRouter.

The **lifetime table** holds these facts, keyed by `<provider>:<model>`:
the request form, the lifetimes with their cache-write multiplier, and the
provider default lifetime. Family rules on the model ID give the entry of
each model (TASK-156), so a new model of a known family needs no code
change. The app reads the GPT version as integers, so GPT-5.10 is after
GPT-5.6. An OpenAI rule covers only known shapes of an ID: the base model,
the `-mini` and `-nano` sizes, a one-word tier of GPT-5.6 and later (`-sol`,
`-luna`), and a dated snapshot of each. Variants such as `-pro`, `-codex`,
`-search-api` and `-chat-latest` can refuse the cache field, so they get no
entry. The Anthropic rule covers Claude 3 and later. A rule applies only to
a model of the model catalogue (or its twin), so a typing error gets no
entry. Neither genai-prices nor the model profiles state the request
form, so the rules stay app code. A person can add or replace entries in
the settings (`cache_lifetime_overrides`); an entry there wins over a rule.
The app does not choose a lifetime: the request of the agent names it. The
meter uses the table for the price of a cache write.

The meter records the lifetime of each call: the lifetime that the request
named, or the provider default of the table. Some providers cache with the
default only at cache markers (Anthropic: 5 minutes). For such a model, the
meter records the default only for a request with markers. The price table holds one
cache-write rate per model, and an override can add a rate for each
lifetime. The cache-write rate of a call is, in this order: the override
rate for its lifetime, the input rate times the table multiplier (for a
lifetime that the request named), and the cache-write rate of the price
table. Where OpenRouter returns the cost, that cost counts. The drift check
compares it with the computed cost, which includes the cache writes at the
rate for the lifetime.

Reasoning effort (task-40). A **reasoning effort** tells a reasoning model
how much to think before it answers. The provider bills the reasoning
tokens as output tokens, and on a busy agent they can be more than half of
the output cost. A program in a machine chooses its effort. The
relay checks the request against the optional cap for that model
(see design-machine section 5.1). A model adapter can take `minimal`,
`low`, `medium` or `high`. With no setting, the provider default applies
if the relay permits it.

The chat adapter sends the effort as the unified Pydantic AI `thinking`
setting. Pydantic AI writes it in the form of each provider:

| Provider | Request form | Notes |
|---|---|---|
| OpenAI (Responses API) | `reasoning.effort` | A model without reasoning (for example `gpt-4.1`) gets no `reasoning` field. A level that the model does not accept goes out as the nearest level that it accepts (for example `minimal` as `low` on GPT-5.6). |
| OpenRouter | `reasoning: {"effort": ..., "enabled": true}` | Sent for every model. `minimal` goes out as `low`. OpenRouter and the routed model decide what to do with the field. |

The adapter does not use the provider-specific settings
`openai_reasoning_effort` and `openrouter_reasoning`. A probe showed that
Pydantic AI sends `openai_reasoning_effort` also to a model without
reasoning, and OpenAI refuses such a request.

The meter records the requested effort of each call
(`provider_calls.reasoning_effort`), not the level after the mapping, and
whether the request carried an effort (`reasoning_effort_sent`). The trace of
an invocation shows it. The Cost view shows the reasoning tokens next to the
output tokens.

Reasoning summaries (TASK-81, TASK-103). A **reasoning summary** is a
readable summary of the reasoning of a model. Without it, OpenAI returns
the reasoning only in encrypted form. Each chat request therefore carries
the unified Pydantic AI setting `thinking_summary=True`. Pydantic AI sends
it to OpenAI (Responses API) as `reasoning.summary="auto"`, only when the
request reasons: the model reference sets an effort, or the model reasons by
default. GPT-5.1 and later
do not reason by default, so with no effort they get no summary.
OpenRouter gets nothing for it.

With `auto`, OpenAI often returns no summary text. So an OpenAI request
that reasons also carries the provider-specific setting
`openai_reasoning_summary="detailed"`. Pydantic AI sends that setting also
to a request that does not reason, so the chat adapter adds it only when
the request reasons. It uses the same test as Pydantic AI, from public data.

OpenAI refuses a summary when the organization is not verified, and a
model can refuse `detailed`. The refusal is an HTTP 400 error that names
the summary. The chat adapter then sends the request again: first with
`auto`, then without a summary. When a request gets past the error, the
adapter remembers the provider, the model and the refused level until the
app restarts, so later requests to that model do not ask for that level.
The meter records one call for the request, and a refused request costs
nothing.

The user enters API keys in the management UI settings. The app never sends
keys to HA and never writes them to logs.

## 17. Cost controls

- An agent can write its own programs, so that repeated work needs no model
  call.
- Each agent has a daily budget (`budget.daily_usd`), else the default agent
  budget of its harness. When it is spent, the channel refuses the model
  calls of the agent (`design-machine.md` section 5.1). The status sensor
  shows the reason. The programs of the agent go on.
- The harness has a daily budget too (TASK-208.4). It covers all agents of
  that harness. The meter refuses a call with no agent and no harness.
- The spend of a sub-agent counts toward the budget of each ancestor
  (section 7.6).
- A peer message runs on the budget of the receiver. A depth limit and an
  hourly limit for each pair bound message loops, and a refused message
  costs nothing (section 7.7).
- Before each model call, the meter **reserves** the expected cost against
  the budgets, so that parallel calls cannot spend more than the budget. The
  expected cost of a chat call counts the prompt with a cold prompt cache,
  and the full output limit. The input is at most the context window of the
  model (TASK-163).
- A refused reservation names the budget that refused it, with its spend,
  its open reservations, its limit and the amount that did not fit.
- A budget is spent while its rest is 0 or less. A refused reservation also
  **holds** its budget (TASK-131): while the rest is smaller than the refused
  amount, the budget counts as spent. A hold ends after 30 minutes
  (`HOLD_CHECK_INTERVAL`, TASK-164) or at an app start. For the model API
  of the channel, the first check makes no hold. If the reservation then
  fails, the hold uses the cost of the same call with no cache marks and
  the lowest output limit. The agent can try that cheaper call.
- Cost sensors in HA show the cost of each agent each day.

## 18. Failure handling

| Failure | Behaviour |
|---|---|
| The app stops. | `hagent.invoke` and the AI Task entities fail with an error. The connectivity sensor turns off. The machines run on, without the channel. When the app starts again, it runs the queued invocations and resumes the items of the inbox (section 9.6). |
| The event loop of the app is blocked for good (TASK-293.2). | The stall watch writes the stack of the loop to the log. The health command of the image gets no answer from `GET api/health` in 30 s. After 5 such checks in a row (5 to 8 minutes), Podman kills the container, and systemd starts it again. The next start goes on as after a stop of the app. A start, a stop and a migration count as no failure, because the app has no open port then. So a long migration never ends in a restart. |
| HA Core restarts. | The app reconnects and restores its subscriptions. The machines run on. A call to HA fails with an error until the connection is back. |
| A chat model call fails. | The runtime retries the request with backoff. It never repeats the whole turn. An agent run retries with the Pydantic AI capability `RetryOnModelErrors`. A model that a Pydantic AI capability gives to an agent of its own retries in `RetryingModel`. The wait doubles after each attempt. In an agent run, the wait has jitter. When the provider sends `retry_after`, an agent run waits that long. It does not retry when that wait is longer than `retry_max_delay`. `RetryingModel` adds no jitter to this wait. It reads `retry_after` only for an in-flight 402 (next row). In an agent run, one `chat_request_timeout_seconds` deadline covers all attempts and waits. This row applies to the model tools of section 8. The channel retries a request of a machine only for an in-flight 402 (next row). |
| OpenRouter refuses a chat model call with HTTP 402 for the cost of the other open requests (`in_flight_budget_exhausted`, TASK-186). | A second `RetryOnModelErrors` retries only this error. It waits for the `Retry-After` of the error plus a random part of up to half of it, else for a backoff from 5 s with jitter. The random part spreads the retries of agents that got the error at the same moment. It has its own limits: `retry_in_flight_attempts` (default 8) and `retry_in_flight_max_delay` (default 120 s). In an agent run, the `chat_request_timeout_seconds` deadline limits the total wait. `RetryingModel` follows the same rule, with the same jitter, but it has no deadline: the attempt limit and the longest wait limit it. The two capabilities count the attempts of one step together. For example, after 3 in-flight 402s, a 503 is not retried, because the transient retry allows 3 attempts in all. The attempts do not multiply. For a model call of a machine, the relay of the channel retries it (design-machine section 5.1). Every other HTTP 402 fails at once. The turn error and the log name the reason of the 402. |
| The OpenRouter credit balance is low (TASK-186). | The app reads the balance every 15 minutes, and soon after an OpenRouter HTTP 402. OpenAI and Anthropic have no balance endpoint, so they give no warning (TASK-195). Below the setting `low_credit_threshold_usd` (default 5 USD), HA shows the repair issue `low_credit` through the link. A balance at or above the threshold clears it. |
| OpenRouter reports a higher spend than the app recorded (TASK-293.12). | Each read of the credit balance also gives `total_usage`, the spend of the account. The app stores its change for each budget day (table `provider_spend`) and compares it with the cost of the OpenRouter calls that it recorded in the same time. Above the setting `spend_difference_usd` (default 1 USD) for today or yesterday, HA shows the repair issue `spend_difference` with both numbers through the link. The report of an agent and the provider settings show both numbers for each day. OpenAI and Anthropic have no endpoint for the spend, so the app does not compare them. |
| The database is large (TASK-219). | The app reads the size of the database every 15 minutes. Above the setting `database_warning_mb` (default 4,096 MiB of used pages), HA shows the repair issue `database_size` through the link. A prune of old rows, or a higher threshold, clears it. The file keeps its size after a prune; SQLite uses the free pages again. |
| A chat model stream stops. | No chunk for `chat_read_timeout_seconds`: the call fails with a timeout and the runtime retries it. A request that runs longer than `chat_request_timeout_seconds` fails with `ModelRequestTimeout`, with no retry. After the first chunk, a stopped stream with no usage costs an estimate from the input and the streamed output, at most the reservation (section 16). |
| A service call fails. | The tool returns the error to the model. |
| The budget is spent. | The channel refuses model calls until the next day. The programs of the agent go on. |
| The provider quota is spent, or the provider rate limit stops the calls. | A refused call costs nothing. The channel passes the error to the agent (`design-machine.md` section 4). |
| The machine does not answer. | The app starts a stopped machine. An invocation that needs a result ends at its deadline with the on-failure result (section 9.7). |

## 19. Security

- The app has administrator access to HA. The scope check is the only barrier
  between an agent and full access. It must have complete test coverage.
- `admin` is a blanket scope. The user gives it only to agents that the user
  trusts with full control of HA.
- The scope check resolves targets to entity IDs, checks service data, and
  denies indirect services such as scripts and automations unless the scope
  names them (section 8).
- Agents cannot change their definitions or their access.
- Calls that change HA and denied calls go to an audit log. `admin` changes keep the previous version.
- Text from outside the instructions can contain instructions that an
  attacker planted. This includes HA entity names, messages of peers and web
  pages. The scope and the egress list limit what a misled agent can do.
- Skills from the internet are untrusted guidance. They
  never grant a tool or a scope. A skill import fetches only public
  addresses over HTTPS, with size, time and archive limits (section 13.7).
  Imported skills add a supply-chain risk: the operator chooses each
  import, and each version keeps its source pin.
- Only the addresses of `ingress.allowed_addresses` reach the management UI,
  and with the login on it also needs a session (section 6.1). The UI can
  change any agent definition, so it is as sensitive as HA admin access. The
  login is off until the operator sets `login.ha_url`.
- A connected program reaches only the agents and the permissions of its access
  (section 6.1). Its text can hold instructions of an attacker, so an agent treats it
  as a request and not as an approval.
- API keys stay in the app. The UI shows them only masked.
- The code of an agent runs in its machine, not in the app container. The
  machine reaches the app only through its channel, and other hosts only
  through the egress proxy (`design-machine.md` sections 3 and 10).
- A model call of a machine must not open a second way to other hosts. So the model
  relay passes only the fields, the tools and the media of closed lists. It always
  refuses a field that it does not know. By default it also refuses a tool that the
  provider runs, a remote MCP server and media by URL. The operator can permit three
  kinds for one agent: `web_search`, `mcp` and `media_url`. For `mcp` and `media_url`,
  the host must also be on the egress list of the agent. The provider makes these
  connections, so the egress proxy does not see them (`design-machine.md` section 5.1).

### 19.1 Code sandbox

Removed by TASK-255.4, with the bubblewrap sandbox of the app container.
`design-machine.md` describes the isolation of a machine.

## 20. Example: a heating agent

Removed by TASK-255: the example used rules and knowledge stores.

## 21. Out of scope for the first version

- Agents that call agents that they did not create, other than by peer
  messages that both cores allow (section 7.7).
- Access from outside HA, for example through the Model Context Protocol
  (MCP) or the Agent2Agent (A2A) protocol.
- Installation through HACS or an app repository.
- Image generation through the AI Task entity.

## 22. Decided

| Question | Decision |
|---|---|
| Runtime location | A container on a Linux host next to HA (ADR 2026-12-08, ADR 2026-12-18). |
| Agent runtime | One Incus system container (machine) for each agent. The app has no other harness. |
| Providers | OpenAI and OpenRouter; Anthropic directly for chat models (TASK-195). |
| Installation | By hand (section 6.2). |
| Where agents are defined | In the app, through its own management UI. The integration creates one HA device per agent automatically. |
| AI Task entity | Each agent exposes one, with the `GENERATE_DATA`, `SUPPORT_ATTACHMENTS` and `EVALUATE` features. |
| `admin` scope | A blanket scope: full access to HA, with no narrower form. |
| Indirect services | Denied for `read` and `control` scopes unless the scope names each one (section 8). |
| Prompt injection | The scope check, the egress list and the budget limit the effect. |
| Concurrency | A limit of the unanswered items of each inbox. One more item fails, or replaces the oldest. |
| On-failure result | `last_result` by default. Used when the agent gives no result in time. |
| Versions | Definitions have unchanging versions and a restore. |
| Own writes | Recognised by HA context IDs, and ignored by event triggers by default. |
| Timeout | `on_timeout: cancel` by default for agents that name control entities. |
| Default daily budget | The setting `agent_daily_budget_usd` of the harness. |
| Invocation defaults | `hagent.invoke` waits for the result by default, with a 30-second timeout. Each call can override both. |
| HA user for the app | A separate HA administrator with a long-lived token. The runtime scope check enforces agent scopes. |
| Python version | Python 3.14 for the app and the integration. HA Core requires 3.14 and loads the integration with its own interpreter. The app uses the same version for consistency. |
| Scheduler | APScheduler, with an in-memory job store that a writer thread saves to SQLite. |
| Management UI stack | A React single-page application with TanStack Router, TanStack Query and TanStack Table, built with Vite. The app serves the built files. A JSON API supplies data, and a WebSocket sends change events. |
| Tooling | mise installs the tools. uv manages Python and dependencies. Backlog.md tracks work. pre-commit runs ruff (lint, static analysis and formatting) and ty (type checking) before each commit. `mise run check` runs strict mypy. |

## 23. Open questions

None at present.

## 24. References

- [Jarvis-AIO](https://github.com/sam3gp8/jarvis-aio)
- [HA AI Task action](https://www.home-assistant.io/actions/ai_task.generate_data/)
- [HA conversation API](https://developers.home-assistant.io/docs/intent_conversation_api)
- [OpenAI Decisions guide](https://developers.openai.com/api/docs/guides/decisions)
- [OpenRouter decisions endpoint](https://openrouter.ai/docs/guides/features/decisions)
- [Jev on OpenRouter](https://openrouter.ai/docs/guides/community/jev)
- [Pydantic AI OpenRouter models](https://pydantic.dev/docs/ai/models/openrouter/)
- [APScheduler](https://apscheduler.readthedocs.io/)
- [Incus](https://linuxcontainers.org/incus/)
