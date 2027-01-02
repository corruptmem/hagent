# hagent management API

This document is the contract between the hagent app and the management UI.
It describes the JSON API and the change-event WebSocket. Design section 22
sets the UI stack. Design section 7 sets the data that the API manages.

## Terms

- **Management API**: the JSON API that the app serves for the management
  UI. Only the UI uses it.
- **Agent definition**: the configuration of one agent that the user owns
  (design section 7.1).
- **Version**: one saved state of an agent definition. A version never
  changes. Each change to a definition adds a new version (design section
  10.6).
- **Current version**: the newest version of an agent. The runtime uses it
  for new invocations.
- **Live agent**: an agent that the user did not delete.
- **Change event**: a short message that says that a record changed.

## General rules

- The app serves the API on its HTTP port: 8099, or `HAGENT_PORT`. The UI
  must use relative URLs, for example `api/agents`, not `/api/agents`.
- The app accepts connections only from the addresses of the option
  `ingress.allowed_addresses` (see "Ingress options"). The default is an
  empty list, which admits nobody. The app refuses other addresses with 403
  `forbidden`. It uses the address of the TCP peer. Only a proxy of the option
  `ingress.trusted_proxies` can give another address of the client. Before the
  app is ready, it refuses all requests with 503 `not_ready`. Two paths are
  exempt. HA Core connects directly to the integration link, `api/link/ws`, and the
  link checks a shared secret instead (see "Integration link"). The health route,
  `api/health`, tells nothing about the install (see "Health").
- With the login on, each request needs the cookie of a session (see
  "Login"). Else the API answers 401 `login_required`. The login is off by
  default. The network in front of the app then admits the operator
  (`deploy/standalone/README.md`).
- The **Origin check** (TASK-210.5) protects the API. A hostile page in a
  browser on the LAN could otherwise send requests to the API. The check
  applies to each `api/` path except `api/link/ws`:
  - The `Host` header must be a **UI host**: `localhost`, `127.0.0.1` or
    `[::1]` on any port, `link.host` with the app port or with no port,
    or the host and port of an origin in `ingress.ui_origins` (see
    "Ingress options"). Else the API answers 403 `foreign_host`, also for
    a `GET`. This stops DNS rebinding: a rebound host name is not a UI
    host.
  - An `Origin` header must have the same host and port as `Host`, else
    403 `foreign_origin`. When `ingress.ui_origins` names this host only with
    `https`, the scheme must be `https` too (TASK-292.32). For another host both
    schemes pass: the app does not know if a TLS proxy is in front of it.
    The sandbox origins of machine agents use other ports, so the API refuses
    them (see "Views of a machine agent").
  - A request that can change data (not `GET`, `HEAD` or `OPTIONS`) must
    have an `Origin` header or the header `X-Hagent-UI: 1`, else 403
    `origin_required`. The UI sends `X-Hagent-UI: 1` with each request.
    A script or `curl` call must send it too.
  - Before the app is ready, the check refuses each request with 503
    `not_ready`.
- Each answer has `Content-Security-Policy: frame-ancestors 'self'`, also the
  pages of the UI (TASK-292.15). So a page of another origin cannot show hagent in
  a frame and lead a click of the operator on it. A route with a policy of its own
  adds this rule to it. The login page permits no frame at all.
- Request and response bodies are JSON objects, with the content type
  `application/json`.
- IDs are 32 lower-case hexadecimal characters.
- Times are ISO 8601 text in UTC, for example
  `2026-11-14T23:03:00.123456+00:00`.
- A field name in this document uses dots for nested fields. For example,
  `tools.ha.admin` is the field `admin` in the object `ha` in the object
  `tools`.
- JSON has no `NaN`, `Infinity` or `-Infinity`. The API refuses a body
  with these tokens, or with a number that is too large for a float, for
  example `1e999` (`invalid_json`). A response never holds them: the app
  writes a number that is not finite as `null`.

## Errors

Each error response has this body:

```json
{"error": {"code": "version_conflict", "message": "...", "details": {}}}
```

- `code` is a stable identifier. The UI uses it to select a behaviour.
- `message` is English text for a person.
- `details` is optional. Its content depends on the code.

| Status | Code | Cause |
|---|---|---|
| 400 | `invalid_json` | The body is not JSON, or it holds a number that is not finite. |
| 400 | `invalid_body` | The body is JSON, but a field is missing or has the wrong type. |
| 400 | `invalid_query` | A query parameter is missing or is not valid. |
| 401 | `login_required` | The login is on, and the request has no session. |
| 403 | `forbidden` | The connection does not come from an allowed address. |
| 404 | `not_found` | The path does not exist. |
| 404 | `agent_not_found` | The agent does not exist, or the user deleted it. |
| 404 | `version_not_found` | The agent has no version with this number. |
| 405 | `method_not_allowed` | The path does not accept this method. |
| 409 | `name_conflict` | Another live agent has the same name. Names are not case-sensitive. |
| 409 | `version_conflict` | The `base_version` is not the current version. `details.current_version` gives the current version. |
| 422 | `definition_invalid` | The definition is not valid. `details` lists the errors. |
| 503 | `not_ready` | The app is starting or stopping. Try again later. |

For `definition_invalid`, each item of `details` has these fields:

| Field | Content |
|---|---|
| `loc` | The path of the field, as a list. For example, `["tools", "ha", "admin"]`. An empty list means the whole definition. |
| `msg` | English text for a person. |
| `type` | A stable identifier of the error kind. |
| `ctx` | Optional. A `limit_above_setting` issue has `value` (the exact value in the definition), `limit` (the exact limit of the setting) and `kind` (the harness kind). |

A change of
`kind` gives the `type` `kind_fixed`.

## Login

With the login on, a person signs in with HA. The app then sets the cookie
`__Host-Http-hagent_session`. `design.md` section 6.1 gives the rules.

These paths need no session: `api/login`, `api/login/callback`, `api/health`, `api/link/ws`,
the webhooks (`hooks/...`) and the paths of connected programs (below). Each other path needs one, also a file of the UI
and each path of a sandbox origin. With no session, the app sends a page load to
`api/login`. It answers 401 `login_required` to each other request.

The app also refuses an API request with no `Origin` header whose
`Sec-Fetch-Site` header is not `same-origin` or `none` (403 `foreign_origin`). A
page on another port or site started such a request.

When a session ends, the app closes the open streams and WebSockets of the
session. A script cannot read the status of a refused WebSocket. So the UI calls
`GET api/session` after a WebSocket closes.

### GET api/login

The page with the button "Sign in with Home Assistant". The query `next` is the
path of the UI to open after the login. The app uses `/` for each value that is
not a plain path of the UI. With a session, or with the login off, the app
redirects to this path. At an address that is not an `https` origin of
`ingress.ui_origins`, the page shows the HTTPS address with status 400.

### POST api/login

The form of the page, with the field `next`. The app redirects (303) to the
login page of HA. With the login off: 409 `login_off`.

### GET api/login/callback

HA sends the browser here with `code` and `state`. The app sets the session
cookie and redirects to the `next` path. On a failure it shows the login page
with a message: 400 (the login is not open any more), 403 (HA refused it) or 502
(HA does not answer). A login must end in 30 minutes, and it works one time.

### POST api/logout

End the session of this browser, and its open streams. The response is `{}`.

### GET api/sessions

The sessions of all people, the last login first (TASK-293.14). Each person who signs in
has all rights of the operator, so each one sees all sessions:

```json
{
  "sessions": [
    {
      "id": "0123456789abcdef",
      "person": {"id": "0123456789abcdef0123456789abcdef", "name": "Person A"},
      "device": "Firefox on Linux",
      "created_at": "2026-12-29T14:20:00+00:00",
      "used_at": "2026-12-30T09:05:00+00:00",
      "current": true
    }
  ]
}
```

`device` has fixed words from the `User-Agent` header at the login. It is `null` for a
session from before the update. `used_at` is the last request, or now while a stream of
the session is open. After a restart it can be up to one hour old. `current` marks the
session of the caller. The answer holds no cookie value and no hash of one. With the login
off, the list is empty.

### DELETE api/sessions/{session_id}

End one session and close its open streams and WebSockets. The response is `{}`. An
unknown ID gets 404 `not_found`. The end of the own session also drops the cookie. The
notices of the device end with the session. The connected programs of the person stay:
`DELETE api/programs/{id}` ends one.

### GET api/session

The person who signed in, and the build of the app:

```json
{
  "login": true,
  "person": {"id": "0123456789abcdef0123456789abcdef", "name": "Person A"},
  "build": {
    "version": "0.6.0",
    "commit": "1a2b3c4d",
    "built_at": "2026-12-29T14:20:00+00:00"
  }
}
```

With the login off, `login` is `false` and `person` is `null`.

The **build** is the running program of the app. The app reads these values one
time, at the start. With the login on, only a caller with a session gets them.

| Field | Meaning |
|---|---|
| `build.version` | The version of the file `VERSION`, as `X.Y.Z`. |
| `build.commit` | The short commit of the sources (8 characters). The suffix `-dirty` means that the sources had changes. |
| `build.built_at` | The time of the image build, in UTC. |

A field is `null` when the app has no value, or when the value has a wrong form.
A **source run** is an app that starts from a source checkout, not from an
image. It has no `commit` and no `built_at`. The UI then shows "development
build".

### Connected programs

A **connected program** is a program outside hagent that a person gave access to
agents (`design.md` section 6.1). An access has `permissions`: `message`,
`read` and `propose`. All of this needs the login.

**The page in the settings.** These routes need a session.

`GET api/programs` lists each access, the newest first. `available` is `false`
when the login is off.

```json
{"available": true,
 "programs": [{"id": "<32 hex>", "kind": "oauth", "name": "Claude Code",
   "client_id": "https://vendor.example/client.json",
   "user_id": "<HA user ID>", "user_name": "Person A",
   "agents": ["<agent ID>"], "permissions": ["message", "read"],
   "created_at": "...", "expires_at": "...", "used_at": null}]}
```

- `kind` is `oauth` or `token`. A token has the `client_id` `null`.
- `expires_at` is `null` for a token with no end.

`POST api/programs/tokens` with `{"name", "agents", "permissions", "days"}` makes an
access token. `days` is 1 to 3650, or `null` for no end. The answer is 201 with
`{"program": {...}, "token": "hagent_pat_..."}`. The app shows the token only here.
There are at most 200 programs (409 `too_many`).

`PATCH api/programs/{program_id}` with `{"agents", "permissions"}` changes an access.
`DELETE api/programs/{program_id}` ends it at once. Both give 404 `not_found` for an unknown
ID. Each change sends the event topic `programs`.

**The texts for a program that knows only the address** (TASK-298). They tell a coding agent
how to sign in, send messages and propose changes. They need no session:

| Route | Content |
|---|---|
| `GET /llms.txt` | What hagent is, and a link to each skill. The format is [llms.txt](https://llmstxt.org), the type is `text/plain` |
| `GET /.well-known/agent-skills/index.json` | The list of the skills in the format [Agent Skills Discovery 0.2.0](https://github.com/cloudflare/agent-skills-discovery-rfc) |
| `GET /.well-known/agent-skills/{name}/SKILL.md` | One skill, as `text/markdown`: `hagent-connect`, `hagent-messages` or `hagent-changes` |

A **skill** is a Markdown file with instructions for an AI agent.

```json
{"$schema": "https://schemas.agentskills.io/discovery/0.2.0/schema.json",
 "skills": [{"name": "hagent-connect", "type": "skill-md", "description": "...",
   "url": "/.well-known/agent-skills/hagent-connect/SKILL.md",
   "digest": "sha256:<64 hex>"}]}
```

- The texts are public. They are the same in each installation, and they name no agent, no
  repository, no person and no setting.
- Each text holds the address of this hagent, so that a downloaded skill says where it
  belongs. The address comes from `ingress.ui_origins`. The `Host` header only selects one of
  these addresses. `digest` is the SHA-256 of the bytes that the same address serves.
- `HEAD` works too. The answers have an `ETag` and `Cache-Control: no-cache`: a client can keep
  a text, but it must ask each time if the text changed (304).
- The answer is 404 `not_found` for an unknown skill. With the login off, and at an address
  that is not an `https` origin of `ingress.ui_origins`, it is 404 for each of these routes.
  No program can connect there, so the instructions would be wrong.
- The answers have no CORS header: a page of another site cannot read them.

A program that opens the address of hagent finds `/llms.txt`: the login page has a link to it
(`rel="describedby"`), and the text of the error `login_required` names it.

**The sign-in of a program.** These routes follow OAuth 2.1. The app answers each other
path of `.well-known/{tail}` with 404:

| Route | Content |
|---|---|
| `GET /.well-known/oauth-protected-resource/mcp` | The resource and its authorisation server (RFC 9728) |
| `GET /.well-known/oauth-authorization-server` | The addresses and the methods of the server (RFC 8414) |
| `GET /oauth/authorize` | The consent page. It needs a session, and it sends the browser to the login first |
| `POST /api/oauth/consent` | The form of the consent page. It needs a session |
| `POST /oauth/token` | The grants `authorization_code`, `refresh_token` and `urn:ietf:params:oauth:grant-type:device_code` |
| `POST /oauth/revoke` | Ends the access of the token |
| `POST /oauth/device_authorization`, `GET /oauth/device` | The short code for a computer with no browser. Only for the client `hagent-remote` |

- `client_id` is the HTTPS address of a **client ID metadata document**: a public
  JSON file of the program with its name and its return addresses. The app reads it from
  a public address only. The app has no registration of clients.
- PKCE with `S256` is necessary. `resource` must be `<address of the UI>/mcp`.

**The tools.** `POST /mcp` takes MCP requests with `Authorization: Bearer <token>`.
It knows the revision 2026-07-28, and 2025-11-25, 2025-06-18 and 2025-03-26 with
their handshake. It holds no state between requests.

| Tool | Permission | Arguments |
|---|---|---|
| `list_agents` | none | none |
| `send_message` | `message` | `agent`, `text` (1 to 8000 characters), `wait_seconds` (0 to 50) |
| `get_reply` | `message` | `message_id`, `wait_seconds` |
| `list_files` | `read` | `agent`, `repository`, `path` |
| `read_file` | `read` | `agent`, `repository`, `path` |

- `agent` is the ID or the name of an agent of the access.
- `list_agents` gives `permissions`: what the access allows. It gives `git_urls` for each agent when the access has `read`: the name of each
  repository and its address for `git clone`.
- `send_message` and `get_reply` give `{"message_id", "agent_id", "status", "replies"}`.
  `status` is `waiting`, `working`, `done` or `failed`.
- A program can send 120 messages in an hour. A git push counts as one.
- A program can make 300 tool calls in 60 s. Each program has its own count
  (TASK-292.33). A call above a limit fails with `rate_limited`.
- A file can have at most 512 KiB, and it must be UTF-8 text.
- A tool that fails gives `isError: true` with the text `<code>: <message>`. The codes
  include `agent_not_found`, `no_permission`, `access_ended`, `agent_off`,
  `rate_limited`, `not_found`, `not_ready`, `not_text` and `too_large`.

**Git.** `https://<host>/git/<agent ID>/<repository>.git` works with `git clone`,
`git fetch` and `git push`. The password is the token of the program, with any user name.

| Route | Permission |
|---|---|
| `GET /git/{agent}/{repository}/info/refs?service=git-upload-pack` | `read` |
| `POST /git/{agent}/{repository}/git-upload-pack` | `read` |
| `GET /git/{agent}/{repository}/info/refs?service=git-receive-pack` | `propose` |
| `POST /git/{agent}/{repository}/git-receive-pack` | `propose` |

`{repository}` is the name of the repository with `.git` at its end.
A clone gives `main` and the branches of the program. A push makes, moves or deletes one
branch that is not `main`. The agent sees it as `program/<program>/<branch>` of its origin.
`design-machine.md` section 21.10 gives the rules, the limits and the errors.

**The command-line program.** `GET /hagent-remote` gives `hagent-remote` as plain text
(TASK-274.3, `docs/hagent-remote.md`). The route needs no session, because the file holds
no secret. The program uses the routes above. With the login off, the answer is 409
`login_off`.

### The person of a record

The app records the person of the session with each of these records
(TASK-267.2):

- an operator message in the chat, and a reply to a pin
- an answer to a question
- a decision on a harness request, and its undo
- a version of an agent definition

Each record has two fields. `user_id` is the ID of the HA user. `user_name` is
the name that the person had at that time. A later change of the name in HA does
not change the record. Both fields are `null` in these cases:

- the login is off
- the record is older than this function
- the app made the record, for example the expiry of a request

A person chooses the name, so a name is data. Show it as text. The app makes it
one line of at most 100 characters, and removes control characters and invisible
characters. When nothing is left, the name is the ID.

Only the session sets the person. No request body can set it:

| Routes | `user_id`, `user_name` or `person` in the body |
|---|---|
| Send a message, answer a question, reply to a pin | The app ignores the field. |
| Create, edit, copy and restore an agent | The app ignores the field. |
| `POST api/machine/agents`, and the reset of an agent | The app refuses the request with 400. |
| Approve, deny and undo of a harness request | The app refuses the request with 400. |
| The rooms (`api/rooms`) | The app refuses the request with 400. |

A request of the HA integration can name an HA user in its `caller` data (the
`invoke` message of `docs/link.md`). HA gives this value, not a session. The app keeps it in the
stored request, and never copies it to the two fields.

## Maintenance mode

The operator plans a stop of all agents, and ends it (TASK-288). `design-machine.md`
section 22 describes the states. Each route gives the same answer:

| Route | Content |
|---|---|
| `GET api/maintenance` | The state |
| `POST api/maintenance` | Plan a stop. The answer has the status 201. |
| `POST api/maintenance/cancel` | Cancel a stop in the state `planned` |
| `POST api/maintenance/end` | End the mode, also in the state `stopping` |

The body of `POST api/maintenance` has three optional fields: `prepare_seconds` (0 to
86,400), `expected_seconds` (0 to 604,800) and `reason` (at most 500 characters, one line).
The two other `POST` routes take no body.

```json
{"state": "planned", "now": "2026-12-30T10:00:20+00:00",
 "current": {
   "id": "<32 hex>", "state": "planned", "origin": "ui", "by": "<name or null>",
   "reason": "An update of hagent", "prepare_seconds": 300, "expected_seconds": 300,
   "created_at": "...", "stops_at": "...", "closed_at": null, "reached_at": null,
   "ended_at": null, "seconds": null, "fault": null,
   "agents": [{"agent_id": "<32 hex>", "name": "Heating", "status": "ready",
               "ready_at": "...", "note": "The pump is off.", "starts_again": true}]},
 "last": null,
 "defaults": {"prepare_seconds": 300, "expected_seconds": 300},
 "limits": {"prepare_seconds": 86400, "expected_seconds": 604800, "reason": 500}}
```

- `state` is `off`, `planned`, `stopping` or `maintenance`. With `off`, `current` is null.
  `maintenance` says that Incus showed no running machine. The state goes back to `stopping`
  until a new check after a restart of the app, when a machine runs again, and when Incus
  gives no list. `closed_at` and `reached_at` stay.
- `last` is the newest stop that ended or that somebody cancelled, or null. It has no
  `agents`. `seconds` is its real length, from `closed_at` to `ended_at`.
- `origin` is `ui`, or `host` for a program on the host. `by` is the name of the person of
  the session.
- `now` is the time of the app. Count down with it, because the clock of the browser can
  be wrong.
- `fault` says why `stopping` does not go on: the app cannot check the machines, or a call
  or a machine does not end. A machine can still run then. Else it is null.
- `status` of an agent is `preparing`, `ready`, `stopping` or `off` (its machine does not
  run). `starts_again` says if the end starts it.
- `note` is text of the agent. Show it as text.

| Status | Code | Reason |
|---|---|---|
| 400 | `invalid_request` | An unknown field, or a value outside its limits |
| 409 | `maintenance_open` | A stop is planned already, or the mode is on |
| 409 | `no_shutdown` | No stop is open |
| 409 | `already_stopping` | It is too late for a cancel. Use the end. |
| 409 | `not_in_maintenance` | The stop did not begin yet. Use the cancel. |
| 503 | `starting` | The app starts now |

Each change sends the event topic `maintenance`, also when another set of agents
`starts_again`. A start or a restart of a machine in the
mode gives 409 `maintenance`.

## Web Push

A **device** is one browser that gets the notices of the agents through its push
service (TASK-267.4). It belongs to the login session of the browser, and the
end of the session ends it. A person sees and changes only the own devices.

### GET api/push

```json
{"available": true, "public_key": "<base64url>",
 "devices": [
   {"id": "<32 hex>", "name": "Chrome on Android", "created_at": "...",
    "this_browser": true, "endpoint_sha256": "<64 hex>"}
 ]}
```

- `available` is false when the login is off. `public_key` is then null, and
  `devices` is empty.
- `public_key` is the VAPID key for `PushManager.subscribe`.
- The app makes `name` from the header `User-Agent`.
- `endpoint_sha256` is the SHA-256 of the endpoint. The page compares it with the
  subscription of the browser. It is null for another device. No response holds an
  endpoint.

### PUT api/push/device

Turn the notices on for this browser. The body is the subscription:

```json
{"endpoint": "https://<push service>/...", "keys": {"p256dh": "<base64url>", "auth": "<base64url>"}}
```

A session has one device. A second request replaces it. The response is the
object of `GET api/push`.

Errors: 400 `invalid_body`; 400 `invalid_subscription` (the endpoint is not a
public `https` address on port 443, or a key is not valid); 401 `login_required`
(the session ended); 409 `login_off`.

### DELETE api/push/devices/{device_id}

Turn the notices off for one device of the person. The response is the object of
`GET api/push`. 404 `device_not_found`; 409 `login_off`.

### POST api/push/devices/{device_id}/test

Send a test notice to one device of the person, and wait for the push service.
The response is `{"result": "<result>"}`:

| Result | Meaning |
|---|---|
| `sent` | The push service took the notice. |
| `gone` | The subscription ended. The app removed the device. |
| `refused` | The push service refused the notice. |
| `unreachable` | The push service gave no answer, or it has a fault. |

Errors: 404 `device_not_found`; 409 `login_off`.

## Health

### GET api/health

The event loop of the app answers this request, so an answer shows that the loop runs.
The route needs no session and no allowed address. The response is always `{"ok": true}`.

The health command of the image calls it (`python -m hagent_app.health 30`). The command
fails only when the app holds its port and does not answer in 30 s. It finds the port in
the file that the app writes when it listens (`HAGENT_PORT_FILE`). While the app starts
or stops, it has no open port, and the command does not fail. `design.md` section 18
gives the result of a failure.

## Agent definition

The definition holds the fields of design section 7.1. The definition is
the **core** of the agent: the part that the user owns and the agent cannot
change through any tool (ADR 2026-11-22). The app rejects unknown fields. The types are strict: for example, the app rejects the text
`"0.5"` where it expects a number.

`GET api/agents/schema` returns the JSON schema of the definition. The UI can
build its forms from it. `GET api/agents/defaults` returns a definition with
every default value.

| Field | Type | Default | Rules |
|---|---|---|---|
| `name` | text | (needed) | 1 to 64 characters. Unique among live agents. |
| `kind` | `machine` | `machine` | The kind of agent: the harness that runs it (see "Harness descriptors"). The kind is fixed when the agent is made: an edit, a restore or a reset cannot change it. A stored agent of a removed kind (`pipeline`, `code`) is an unsupported agent (see "List agents"). |
| `instructions` | text | (needed) | 1 to 100,000 characters. A machine agent does not read it: use `operator_instructions`. |
| `operator_instructions` | text or `null` | `null` | 1 to 100,000 characters, not blank. The brief of the operator for the agent. The machine reads it through its channel. |
| `machine.effort_caps` | object | `{}` | Maximum reasoning effort by exact model key, for example `{"openai/gpt-5.2": "low"}`. |
| `guardrails.max_outputs` | integer | 100 | 0 to 500. The most managed outputs and managed inputs of the agent, counted together (see "Managed outputs" and "Managed inputs"). 0 refuses each new one. |
| `guardrails.max_ha_changes` | integer or null | null | 0 to 600. TASK-293.11. The most HA service changes and admin changes of one agent in a rolling 60 s window. Omit the field or set it to null to disable this extra limit. The app omits it on save when disabled. Zero refuses every such change. See "HA scope". |
| `guardrails.max_output_changes` | integer | 120 | 0 to 2000. TASK-241.5. The most output values that the agent changes in 60 s, through the machine `/outputs` routes. A write past the bound fails with `rate_limited` and stores nothing. A confirmation of an unchanged value does not count. The changes of the managed inputs in HA, and the input values that the agent sets, have the same bound with counts of their own (TASK-271). 0 refuses each change. The bound is a runaway guard only: set it far above the legitimate rate. A machine agent that runs more than one repository has one bound for all of them. |
| `guardrails.output_keys` | list of key patterns | `[]` | The **outputs allowlist** of keys: at most 50 patterns of the characters `a-z`, `0-9`, `_`, `*` and `?` (shell patterns). A new output or input needs a key that matches one pattern. `[]` permits each key. The outputs store refuses another key with `not_allowed`. |
| `guardrails.output_platforms` | list of platforms | `[]` | The outputs allowlist of platforms: `sensor`, `binary_sensor`, `button`, `select`, `number`, `text`, `switch`, `date`, `time`, `datetime`, `climate`, `fan`, `light`, `todo`, `event`, `image` and `device_tracker`. `[]` permits each platform. The outputs store refuses another platform with `not_allowed`. |
| `inputs.entities` | list of entity IDs | `[]` | |
| `inputs.devices` | list of device IDs | `[]` | |
| `result.type` | `none`, `text` or `structured` | `text` | |
| `result.schema` | object or `null` | `null` | Needed for `structured`, with `"type": "object"`. Not permitted for the other types. A create or a save runs the safe validator on it. A schema that it refuses gives `definition_invalid` with one item: `loc` `["result", "schema"]`, the reason in `msg` and the type `invalid_schema`. |
| `tools.self` | true or false | `false` | |
| `tools.peer` | true or false | `false` | `peer.list` and `peer.send`: messages to the peer agents of `peers.send_to` (see "Peer tools"). A machine agent does not need it: its channel has the peer routes. |
| `tools.radio` | true or false | `false` | TASK-254.3. The `radio` tools and the `/radio` paths of the machine channel: the scanners, the devices and the RSSI history of the radio store, and the event triggers with `radio_events` (design section 8 and section 12). A machine agent reads it (`docs/design-machine.md` section 5.12). |
| `tools.notes` | true or false | `false` | TASK-291. The right to write, change and delete the notes of all entities and devices in HA (`docs/design-machine.md` section 5.17). Each machine agent can read the notes without it. |
| `tools.config_files` | true or false | `false` | TASK-300. The right to read the config files of HA and to propose changes (`docs/design-machine.md` section 5.20). A person approves each change. `tools.ha.admin` does not include it. |
| `tools.ha.read` | scope | empty | TASK-248. The entities that the agent can read. See "HA scope". |
| `tools.ha.control` | scope | empty | TASK-248. The entities that the agent can control. Control implies read. See "HA scope". |
| `tools.ha.services.any` | true or false | `false` | TASK-248. True permits each service that is not indirect. It never permits an indirect service. |
| `tools.ha.services.allow` | list of service names | `[]` | TASK-248. The services that the agent can call in addition to `any`. Each indirect service must be named here. At most 500. |
| `tools.ha.admin` | true or false | `false` | TASK-248. Each entity and service, and the admin tools. Then `read`, `control` and `services` must be empty. |
| `assist.enabled` | true or false | `false` | |
| `budget.daily_usd` | number or `null` | `null` | 0 to 1000. The daily budget of the agent in USD. `null` uses the default agent budget of the settings (see "Settings"). |
| `concurrency.max_unanswered` | integer | 10 | 1 to 100. TASK-292.24. The most invocations of one inbox that have no answer yet (design section 9.6). The chat has a limit of its own. The changes of managed inputs do not count: 200 of them can wait for each agent. |
| `concurrency.when_full` | `refuse` or `replace_oldest` | `refuse` | TASK-292.24. What happens to one more invocation. `refuse`: it fails with `queue_full`. `replace_oldest`: the oldest one ends with the status `cancelled`. Nothing replaces a message of an agent, a room or a connected program: at most 100 of them wait. |
| `concurrency.mode`, `concurrency.queue_size` | old fields | | TASK-292.24. The app still reads them and stores the new fields in their place (design section 9.6). Not together with a new field. |
| `concurrency.coalesce`, `concurrency.coalesce_sources`, `concurrency.coalesce_max_changes` | old fields | | TASK-292.24. They have no effect. The app takes only the old defaults: `true`, `["event", "schedule"]` and `100`. Another value gives `definition_invalid`. |
| `on_failure.mode` | `last_result`, `fixed`, `no_change` or `error` | `last_result` | The result when the agent cannot give one (design section 9.7). The response path of this result is `fallback`. |
| `on_failure.value` | any JSON value | `null` | Needed for `fixed`. Not permitted for the other modes. |
| `peers.send_to` | list of agent IDs | `[]` | At most 50, each once. The peer agents that the agent may send messages to. Each ID names an agent that is not this agent: else `definition_invalid` with the type `peer_not_found` or `peer_self`. The ID of a deleted agent passes, so that a restore works; a message to it fails. |
| `peers.accept_from` | list of agent IDs | `[]` | As `peers.send_to`. The peer agents whose messages the agent accepts. |
| `peers.max_depth` | integer | 3 | 1 to 10. The most messages in one chain (see "Peer tools"). The app uses the lower value of the sender and the receiver. |
| `peers.max_per_hour` | integer | 60 | 1 to 120. The most messages from one sender to one receiver in one hour. Peer messages, A2A sends and mentions in rooms count together. A stored definition keeps its written value: an agent from before TASK-268.2 keeps 12. The app uses the lower value of the sender and the receiver. |
| `machine.egress` | list of text | `[]` | At most 200 entries. The hosts that the machine can reach: `host:port` or `*.domain:port`. `*.domain` covers the names below `domain`, not `domain`. The host is an ASCII name (`xn--...` for an international name), an IPv4 address or an IPv6 address in brackets. A save writes lower case, removes a dot at the end and removes a repeated entry. A private address works only as an IP address on the list. On the main HTTP port of hagent and on the ports of the sandbox origins, an IP address on the list opens nothing: the machine cannot reach hagent itself. Only the operator changes the list. Design-machine section 10 has the rules. |
| `machine.egress_ends` | object: an entry of `machine.egress` and its end | `{}` | TASK-293.16. The end is an ISO 8601 time with its offset from UTC. A save writes it in UTC with whole seconds. After the end, the entry stays in the list, but it opens nothing. An entry that is not in this object has no end. A save removes the end of an entry that is not in `machine.egress`. The data of an agent with no end does not have the key. Send the object back with each save: without it, each entry has no end. |
| `machine.egress_standard` | true or false | `false` | TASK-321. True also opens the hosts of the setting `egress_standard_hosts` (the **standard list**) to the machine. The hosts are never copied into `machine.egress`, so a change of the setting reaches the agent with no new version. The data of an agent with false does not have the key. A new agent gets true (see "Create an agent"). Only the operator changes it. |
| `machine.provider_tools` | list of `web_search`, `mcp` and `media_url` | `[]` | TASK-293.5. The work that the model provider can do in a model call of the machine. `mcp` (a remote MCP server) and `media_url` (an image or a file that the provider loads) also need the host in `machine.egress` or in the standard list of the agent, with the port 443. A save removes a repeated entry. The data of an agent with an empty list does not have the key. Only the operator changes the list. Design-machine section 5.1 has the rules and the prices. |
| `machine.notify_critical` | true or false | `false` | True lets a message of the agent with `notify: "critical"` send a critical notice (see "Notices of machine messages"). |
| `machine.limits` | object | `{}` | The fields `memory_mib` (128 to 1048576), `cpus` (0.1 to 256), `disk_gib` (1 to 65536) and `processes` (100 to 1000000); each is null or absent for the machine setting. A save above the machine setting (`memory_mib`, `cpu_percent` / 100, `disk_gib`, `processes`) gives `definition_invalid` with the error type `limit_above_setting`. The app applies the values to the machine and to its disk at the next converge, with no restart. Only the operator changes the limits. Design-machine section 19 has the rules. |
| `machine.repos` | object | `{}` | TASK-241.7. The settings of each git repository that the machine registers (`PUT /self/repos/{name}` of the channel), by its name (a-z, 0-9, `_` and `-`, at most 64 characters). At most 16 entries. Each entry holds `remote`: an object with the fields of `remote` (a GitHub repository over HTTPS, `push`, `allow_public`), or missing. The app pushes `main` of the mirror of the repository there (design-machine section 21). `way` is `copy` (the app copies `main` from the machine) or `origin` (the app is the git origin of the repository, TASK-299.1, design-machine section 21.11). The data does not have the key with `copy`, the default. The data of an agent with no entry does not have the key. Only the operator changes it: the channel has no route that sets it. A copy of an agent has none. |
| `machine.template` | object | `{}` | TASK-297.1. What the operator chose for the template in the machine image: `{"skills": {"<name>": true}, "settings": {"<key>": <value>}}`. At most 50 entries each. A value is true or false, a number, a text of one line (at most 1,000 characters) or null. The manifest of the image has the names, the types and the defaults. A create refuses a choice that the manifest does not take (`definition_invalid` with the type `template_choice`). A later save does not check it; the machine then does not get this choice. The data of an agent with no choice does not have the key. Only the operator changes it. Design-machine section 3.5.1 has the rules. |
| `skills` | list of skill references | `[]` | At most 20, each name once. A **skill reference** is `{"name": "<skill name>", "version": <integer> | null, "enabled": true | false}`. A `version` of `null` loads the current version. `enabled` is optional, with the default `true`. `false` keeps the skill in the list, but the agent does not get it (TASK-210.29). The app returns `enabled` only when it is `false`. The app gives the skills to the machine (see "Skills"). A save does not check that the skill exists. |

A definition of an earlier version can hold fields that the app removed, for
example `knowledge`, `workspace`, `sandbox` or `rules`. It still loads. The
app drops these fields, and the next save leaves them out.

Formats:

- A **model key** is a provider and model name joined by a slash.
  A **reasoning effort** tells the model how much to think. A cap can
  be `minimal`, `low`, `medium` or `high`. A cap cannot grant access.
  A cap has no effect for a model that `allowed_models` does not allow or that
  the app does not know, and the save works. So check the key for typing errors.
  Only this API can set or remove a cap. A cap holds only for
  the exact key: a dated name or the OpenRouter key of the same model has none.
  So name exact keys in `allowed_models` if a cap must hold.
  A machine program chooses the model and effort. See section 5.1 of
  design-machine for the request checks.
- An **entity ID** is `<domain>.<object ID>`, in lower-case letters, digits
  and underscores. For example, `climate.<room>`.
- A **service name** is `<domain>.<service>`. The service can be `*` for
  all services of the domain.
- A list must not contain the same item twice. A list holds at most 500
  items.

### Event and schedule data

A **trigger** (TASK-160, design section 12) has `type` `time` or `event`,
and `deliver` `code` (the default) or `conversation`. The app makes an
invocation with the source `event` (an event trigger) or `schedule` (a time
trigger) for the delivery `code`. The delivery `conversation` gives the
source `review` (see "Conversation triggers"). The agent gets this caller
data as `data`. The subscriptions of a machine agent use the same forms
(see "Subscriptions of a machine agent").

Each code delivery has the block `trigger`:

```json
{"trigger": {"id": "<declared ID or item ID>", "item_id": "<item ID>",
             "type": "time", "deliver": "code", "due_at": "...",
             "missed_count": 1, "note": "...",
             "instructions": "the instructions of the trigger, or absent",
             "every_seconds": 300, "data": {"purpose": "control step"}}}
```

The block also repeats the spec of the trigger, so that a receiver (and
the trigger card of the chat) needs no other request. Each field is absent
when the spec does not set it:

- A time trigger: `cron`, `every_seconds`, or `at` (the run time of a
  one-run trigger, ISO 8601).
- An event trigger: `entity_ids` or `event_type`, and `debounce_seconds`
  (the effective debounce period: the spec value, at least the
  floor of the app).
- Each trigger: `data`, the spec data.
- Each trigger: `inbox`, the inbox of a machine agent that gets the items
  (TASK-266.2). The block has no `inbox` for the inbox `default`.
- A time trigger with the review mark: `review: true`.

`due_at` and `missed_count` belong to a time trigger. An event trigger
has no `due_at` in a code delivery.

The blocks `subscription` and `schedule` below are the forms before
TASK-160. They stay, so code that reads them still works. The client
library gives `invocation.trigger` and `invocation.instructions`.

An `event` invocation of a state change trigger:

```json
{"subscription": {"id": "<item ID>", "event_type": "state_changed"},
 "count": 2,
 "changes": [{"origin": "external", "own": false, "time": "...",
   "entity_id": "light.<room>",
   "old_state": {"state": "off", "attributes": {}, "last_changed": "...",
                 "last_updated": "...", "last_reported": "..."},
   "new_state": {"state": "on", "attributes": {}, "last_changed": "...",
                 "last_updated": "...", "last_reported": "..."}}]}
```

- `count` is the number of changes in the debounce period. `changes` holds
  the last `scheduler.max_changes_per_delivery` of them, in order.
- `old_state` and `new_state` each have `state`, `attributes` and the three
  times of a state read: `last_changed`, `last_updated` and
  `last_reported` ("HA state times"). An attribute-only update moves
  `last_updated`, but not `last_changed`. HA before 2024.3 sends no
  `last_reported`. The delivery then gives `last_updated` in its place, as
  the state cache does. `old_state` is null for a new entity. `new_state`
  is null for a removed entity.
- An event trigger of another event type gives `events` in place of
  `changes`. Each entry has `origin`, `own`, `time` and `data`.
- An event trigger with `radio_events` (TASK-254.3) gives `events` too.
  `subscription.event_type` is `hagent.radio`, and the trigger block holds
  `radio_events`, `identity`, `address`, `first` and `reasons` when the
  spec has them. The `data` of each entry holds the radio event: `kind`
  (`device_new`, `device_gone`, `identity_seen` or `identity_gone`), `at`
  (seconds since the epoch), `address`, `identity_id`, `identity_name`,
  `first`, `reason` and `last_seen`. `origin` is `external` and `own` is
  false. The debounce of a radio trigger is a quiet period with a maximum
  wait (design section 12).

A `schedule` invocation:

```json
{"schedule": {"id": "<item ID>", "type": "cron", "due_at": "...",
              "missed_count": 1, "cron": "*/5 * * * *", "note": "..."},
 "data": {"...": "the data of the schedule item"}}
```

**Reviews (task-59).** A **review** is an invocation whose caller data has
`review.reason`. Only the app writes this key, and only for these sources:

| Trigger | Source | `review.reason` |
|---|---|---|
| Trigger with `deliver = "conversation"` | `review` | `trigger` |
| Time trigger with `review: true` (delivery `code`) | `schedule` | `schedule` |

A trigger with `deliver = "conversation"` cannot set `review: true`: it is
a review already. The link refuses the sources `review` and `system`. The
app drops a `data.review` key from the caller data of every other
invocation, for example from `hagent.invoke`, an AI Task or a parent agent,
as it does for `data.peer` and `data.fork`. So such a caller cannot make a
review. Invocations of earlier versions can also have the source `system`
and the reasons `instructions_changed`, `manual` and `wake_up`.

**Coalesced invocations (task-57).** The router merges
waiting invocations of one agent that have the same **merge key**. The
merge key is the source and the trigger that made the invocation (`event`
or `schedule`). A review (`data.review`) and an
Assist or chat message never merge. An invocation waits in the router only while the
one before it goes into the inbox, or from the last run of the app. In the inbox, a
new fire merges into the item of the same trigger that waits, by the rules of
`docs/design-machine.md` section 7.1: the item then holds the newest data and a
`count`.
The rules of the router:

- A new invocation merges into the waiting invocation with the same merge
  key. It takes no place, so `concurrency.max_unanswered` never refuses it. The same
  is true for a merge in the inbox. Each merge key thus holds at most one waiting
  invocation.
- After a restart, the waiting invocations of the last app run with the same
  merge key merge again.
- The invocation that runs is the **head**. A merged invocation is a
  **part**. Its row stays `queued` until the head ends. Then:
  - The head ended (`ok`, `fallback` or `error`): the part ends with the
    status `coalesced`, no path, no result, no cost and `coalesced_into`
    (the ID of the head).
  - The head was cancelled: the part ends `cancelled` with
    `coalesced_into`.
  - The app stopped while the head waited or ran: the part stays `queued`.
    After the next start, it is a part of the head again.
- No model call happens for a part, and the integration gets no result
  event for it.
- Two triggers, or an event and a schedule, never merge.
  Invocations of other sources never merge and keep their places in the
  queue. A head runs at its own place, so it can run before a
  non-mergeable invocation that arrived after the head and before a part.
- Merges never cross agents. Peer messages never merge, so the peer rate
  limit counts as before.

The head keeps its source, its caller metadata and its own keys
(`subscription` or `schedule`). The merge changes or adds these keys:

| Key | Content |
|---|---|
| `changes` | `event`: the state changes of every part, in the order of arrival. Each entry also has `latest`: `true` for the last change of its entity. |
| `events` | `event` of another event type: the events of every part, in order. |
| `count` | `event`: the sum of `count` of the parts. |
| `latest` | `event`: `{"<entity ID>": <new state>}`, the new state of each entity from its last change. |
| `schedules` | `schedule`: each fire, in order, with the keys of `schedule` and the `data` of the item. At most the newest 20. |
| `coalesced` | `{"count": <parts>, "omitted": <entries>}`: the number of parts, and the number of entries that a limit dropped. |

`changes` and `events` hold at most 100 entries each. The limit keeps the last change of each
entity first, then the newest other entries. `count` and `latest` stay
complete. The trace of the head lists the parts (see "Read an invocation
trace").

### Conversation triggers

A trigger with `deliver = "conversation"` (TASK-160) makes an invocation
with the source `review`. Its caller data holds
`{"review": {"reason": "trigger", "trigger": <the trigger block>}}`. Its
request text is the instructions of the trigger.

- The trigger block is the block of "Event and schedule data", with the
  time or the event of the trigger and its `data`. A fire of an event
  trigger adds `count` and `changes` (state changes) or `events` (another
  event type), and `due_at` is the time of the delivery.
- A fire of an event trigger that comes before the minimum interval waits
  in the buffer of the trigger. Further events join it, and one invocation
  gets them when the slot is free. `count` counts all changes, and `changes`
  holds the newest `scheduler.max_changes_per_delivery`. `scheduler_runs`
  records each run with the source `review`: `deferred` for the first wait,
  `submitted` for a delivered fire, `skipped_unavailable` when the delivery
  failed.
- Missed runs: a conversation trigger that was due while the app was
  stopped runs once when the app starts, whatever the delay. Its
  `missed_count` counts the missed due times. A code delivery keeps the
  grace period of 10 minutes.

### HA scope

TASK-248. `tools.ha` gives the HA access of the agent per target:

- `read` and `control` are scopes. A **scope** has these fields: `all`
  (true or false), `entities`, `devices`, `areas`, `floors`, `labels` and
  `domains` (lists). `entities` has at most 400 entries; each other list
  has at most 200.
- Control implies read. The read scope of the agent is `read`, `control`
  and the inputs together.
- `services` is `{"any": true | false, "allow": [...]}`.
- `admin: true` gives each entity and service. It has no narrower form
  (design section 8).

Set `guardrails.max_ha_changes` well above the normal rate to stop a
runaway agent. The Outputs panel shows the field beside the limit for output
values. It asks before it raises or removes the limit.
The app counts each service call that can change HA, including calls by an
admin and calls to run automations. It also counts `ha.admin_change`.
Reads, dry runs and scope refusals do not count. A direct service that HA
declares as data only is a read. If the service data is missing or stale,
the app counts the call. The app reserves a slot after the scope check
and before it sends the change. A failed HA call still counts.
The agent shares one window across transports and definition
versions. The app keeps the counts in memory. A restart clears them.
Past the limit, HA gets no call. REST returns 429 and `rate_limited`.
The HA WebSocket uses `home_assistant_error` (design-machine section 4).
The channel limit of 600 HA calls in 60 s still applies.

The rules of the fields:

- With `all: true`, leave the lists of targets empty. Each scope can also
  have an `except` object (TASK-293.3). It takes `entities`, `devices`,
  `labels` and `domains` with the same list limits. Omitted lists are empty.
  For example, `{"all": true, "except": {"domains": ["lock"]}}` omits locks.
- A read exception blocks read and control, including access from inputs.
  A control exception removes control and the read access that comes with
  it. An independent read target or input can still give read access.
  Exceptions apply to direct and indirect targets, group members, service
  data and approved requests. A device or label exception includes hidden,
  disabled and diagnostic entities and entities for configuration. A label
  can be on an entity, its device or its area.
- With `admin`, `read`, `control` and `services` must be empty.
- `services` needs a target in `read` or `control`.
- `devices`, `areas`, `floors` and `labels` resolve with the HA target
  rules (TASK-133): they leave out hidden entities, disabled entities and
  entities with an entity category (config or diagnostic). To permit such
  an entity, list it in `entities`. A read of such an entity outside the
  scope fails with `out_of_scope`, and the message says that the entity
  is hidden or has an entity category, and that the operator can add it by
  its entity ID. Only an entity that a scoped device, area, floor or label
  holds gets this text. Each other denial has the plain message, so it
  tells nothing about entities outside the scope.
- An entry of `allow` is an exact name (`light.turn_on`) or a domain
  wildcard (`light.*`).
- Indirect services must be named one by one in `allow`. A wildcard such
  as `script.*` is not permitted, and `any` never covers them. The
  indirect domains are `script`, `automation`, `scene`, `homeassistant`,
  `shell_command`, `rest_command`, `python_script`, `pyscript`, `hassio`,
  `notify`, `recorder`, `zwave_js`, `zha`, `matter`, `knx`, `mqtt`,
  `group`, `logger`, `system_log`, `backup` and `hagent`.

`ha.call_service` is available to an agent with a read or a control
target, and to `admin`. The **control path** permits a call when each
entity that it names is in `control`, and `services` permits the
service. A call with no target, or with an entity of another domain,
needs the exact name of the service in `allow`.

The **read path** permits only response-only services: HA declares the
response as required (`"response": {"optional": false}`), for example
`weather.get_forecasts`. The service must also be on the built-in
allowlist (`weather.get_forecasts`, `calendar.get_events`,
`todo.get_items` and `schedule.get_schedule`), or `allow` must name it
exactly. The call must set `return_response` to true. It must name at least
one target entity, each with the service domain. Each entity that it names
must be in the read scope. An agent with no control target always has the
read path. An agent with a control target has it only when `services`
permits the service too.

A call that names an entity outside the control scope never gets the
control path. Any call on such an entity other than the read path fails
with `out_of_scope`.

#### The old form

Before TASK-248, `tools.ha` had `level` (`none`, `read`, `control` or
`admin`), one `scope` and a `services` list, and the definition had the
field `outputs` (entities that the agent controls at each level). The app
converts the old form to the new form each time it loads a definition: a
stored version and an API body. New saves store the new
form. For a transition, `POST api/agents` and `PUT api/agents/{id}`
accept the old form, convert it and return the new form. TASK-248.4
removes the old form from the API. A body with fields of both forms fails
with `definition_invalid` (type `legacy_ha`, `loc` `["tools", "ha"]`).
An empty top-level `outputs` list adds no access, so the app drops it,
also next to `tools.ha` in the new form. A non-empty `outputs` list next
to the new form fails as above. A malformed old field (for example a
`level` that is not a string) fails with `definition_invalid` too.

| Old form | New form |
|---|---|
| level `none` | empty |
| level `read`, scope S | `read` S |
| level `control`, scope S | `control` S |
| level `admin` | `admin: true` |
| `outputs` O | `control.entities` gets O. An output of an indirect domain goes to `read.entities` (at `none`, it goes away): an output never permitted an indirect service. |
| level `control`, `services: []` | `any: true` |
| level `control`, `services` L | `allow` L, `any: false` |
| level `read`, `services` L | `allow` L, `any: true`: the list keeps its meaning (response-only services of the read path). |

The conversion gives the same decision for each call, except with direct
outputs (design section 8, "The old form", lists the cases). One wider
case uses a service that the old model refused: an indirect service that
an old control list names exactly now also acts on each former output.

The denial codes of the read path:

| Code | Reason |
|---|---|
| `not_response_only` | With no control target: the service can change HA. |
| `not_allowlisted` | The service is response-only, but it is not on the allowlist and `services` does not name it. |
| `return_response_required` | The call does not set `return_response`. |
| `service_metadata` | With no control target: HA declares no metadata for the service. |
| `cross_domain` | A target entity has a domain other than the service domain. |
| `no_target` | The call names no target entity, and `allow` does not name the service. |
| `indirect_service` | The service is indirect, and `allow` does not name it. |
| `out_of_scope` | An entity is outside the read scope, or the call names `all` or `none`. |
| `registry_unavailable` | The app has no current registry data. The message gives the cause: no connection to HA, the first load, a failed load or a refused subscription. |
| `registry_changing` | HA changed a registry entry that the call depends on, and the app loads it. HA is available. Try again in a few seconds. |
| `request_changed` | The definition or the HA registries changed during the call, and the call would now send another request. HA got nothing. Try again. |

Each tool that sends a command to HA returns `too_large` if the JSON text
for HA has 4 MiB or more. The app does not send the command.

For `ha.call_service`, the app also returns `too_large` if the data and
target together exceed any of the following limits.

- 262,144 characters of text, including keys.
- 32,768 text parts. Each string, including each key, counts as one part
  plus one for each comma in that string.
- 6,144 JSON values, including keys, objects and lists.

For these three limits, the audit row keeps only the domain and service
names, up to 100 characters each. Scoped calls cannot use the HA target
key `exclude`.

The declared target and field checks (`target_not_declared`,
`unknown_field`) and the template check (`template`) apply too.

A permitted call on the read path is a read. The audit log does not record
it as a change, and a dry run performs it. For an `ha.call_service` call that
passes the scope check, the audit log records the path as its level:
`read`, `control` or `admin`.

The app does not check that HA entities, devices, areas or labels exist. HA
can be offline, and entities change. The tool executor resolves the scope
at run time.

## Agent object

The API returns an agent as this object:

```json
{
  "id": "<agent ID>",
  "name": "Heating",
  "enabled": true,
  "version": 3,
  "created_at": "<time>",
  "updated_at": "<time>",
  "definition": {"name": "Heating", "...": "..."}
}
```

- `version` is the current version.
- `enabled` is not part of the definition. A change to it adds no version.
- `updated_at` moves when the definition, the name or `enabled` changes.
A list returns the same object without `definition`.

## Endpoints

All paths are relative to the base path of the UI (see "UI files").

### List agents

`GET api/agents`

Returns `{"agents": [<agent without definition>, ...], "unsupported":
[...]}`. `agents` is sorted by name. An agent in the list has no
`definition`. It has one field of its definition: `kind`.

`unsupported` lists the stored agents that the app cannot run, sorted by
name. The app does not load these agents: they do not run, and `GET
api/agents/{id}` returns 404 `agent_not_found`. Their rows stay in the
database. Each item has these fields:

| Field | Content |
|---|---|
| `id`, `name`, `kind`, `version` | As in an agent. |
| `reason` | `kind`: no harness takes the kind, for example of a pipeline agent or a code agent (TASK-255). `definition`: the current definition does not load, because this release refuses it (TASK-292.20). |
| `problem` | Why, in words. |
| `restore_version` | For `definition`: the newest version that loads, or `null`. Otherwise `null`. |

Until its delete, such an agent keeps its name and its skills. "Export an
agent" and "Delete an agent" work for each of them. For the reason
`definition`, "List versions", "Read a version" and "Restore a version" also
work. After a restore, it is a normal agent again.

### Create an agent

`POST api/agents`

Body: `{"definition": <definition>}`.

The app creates the agent and version 1. It returns the agent with status
201.

A machine agent starts from the default image (the setting `default_image`,
TASK-264.2), as `POST api/machine/agents` with no `image`. The image errors of
that route apply, and the request can last some minutes. With no
`machine.egress` and no `machine.egress_standard` in the body, the app sets
`machine.egress_standard` to true. A body with one of the two fields stays as it
is, also with an empty list. `GET api/agents/defaults` has the switch on. A copy
keeps the switch of its source. A copy of a machine agent starts from the image of its source, with the same
hash. When the source has no image record, the copy starts from the default
image. While the machine harness does not run, both routes give 503
`harness_unavailable` for a machine agent.

The UI creates a machine agent with "New machine agent".

### Read an agent

`GET api/agents/{id}`

Returns the agent.

### Export an agent

`GET api/agents/{id}/export`

Returns the agent as a file (`Content-Disposition: attachment`):
`{"id", "name", "kind", "enabled", "version", "created_at", "updated_at",
"definition"}`. `definition` is the current definition as it is stored. The
app does not check it, so the route also works for an agent that the app
cannot run (`unsupported` in "List agents"). A stored text that is not JSON,
or that has a number that JSON does not have (`NaN`, or one that is too large), is
a string. 404 `agent_not_found`: no such agent, or a deleted one.

### Edit an agent

`PUT api/agents/{id}`

Body: `{"definition": <definition>, "base_version": <integer>}`.

- The body holds the full definition, not only the changed fields.
- `base_version` is optional. Send the version that the user edited. If it
  is not the current version, the app returns `version_conflict` and saves
  nothing. The UI then loads the agent again.
- If the definition is equal to the current definition, the app adds no
  version and returns the agent.
- Otherwise the app adds a version and returns the agent.

### Turn an agent on or off

`PUT api/agents/{id}/enabled`

Body: `{"enabled": true | false}`. Returns the agent. The app adds no version.

### Copy an agent

`POST api/agents/{id}/copy`

Body: `{"name": "<name>"}`, or no body. Without a name, the app uses
`<name> (copy)`, with a number suffix if the name is in use.

The copy starts at version 1, with the current definition of the source.
The app returns the copy with status 201.

### Delete an agent

`DELETE api/agents/{id}`

The delete also deletes old rows below the agent (design section 7.6).
Each deleted agent sends its own `deleted` change event. Returns
`{"deleted": true}`. The app ignores the query parameter `private_store` of
an earlier version.

The optional query parameter `base_version` is the current version that the client
knows. If the agent has another current version, the app deletes nothing and answers
409 `version_conflict`, with `current_version` in `details`. A `base_version` that is
not an integer gives 400.

The app keeps the versions of a deleted agent, because history records
refer to them. The name of a deleted agent is free again.

### List versions

`GET api/agents/{id}/versions`

Returns `{"versions": [<version without definition>, ...]}`, newest first.
A version object has these fields:

| Field | Content |
|---|---|
| `version` | The version number. Version 1 is the first. |
| `change` | `create`, `edit`, `copy` or `restore`. |
| `source_agent_id` | For `copy`: the source agent. For `restore`: the same agent. Otherwise `null`. |
| `source_version` | For `copy`: the version of the source agent. For `restore`: the restored version. Otherwise `null`. |
| `created_at` | The time of the change. |
| `note` | Why the version exists, at most 2000 characters, or `null`. Only the approval of a harness request sets it (see "Harness requests"). |
| `request_id` | The ID of the approved harness request, or `null`. |
| `user_id`, `user_name` | The person who made the version, or `null` (see "The person of a record"). |
| `loads` | `false` when this release refuses the stored definition. "Read a version" and "Restore a version" then return 422 `definition_invalid`. |
| `definition` | The definition. Only in "Read a version". |

### Read a version

`GET api/agents/{id}/versions/{version}`

Returns the version with its definition.

### Compare two versions

`GET api/agents/{id}/diff?from=<version>&to=<version>`

Returns this object:

```json
{"from": 1, "to": 2, "changes": [
  {"path": "budget.daily_usd", "old": null, "new": 2},
  {"path": "outputs", "old": [], "new": ["climate.<room>"]}
]}
```

- `changes` is sorted by `path`.
- A list is one value. The app does not compare list items one by one.

### Restore a version

`POST api/agents/{id}/versions/{version}/restore`

Body: `{"base_version": <integer>}`, or no body.

The app adds a new version with the definition of the earlier version. It
does not remove the versions after it. The app validates the old definition
again. If the old definition is equal to the
current definition, the app adds no version. `base_version` works as in
"Edit an agent". Returns the agent.

### Definition schema and defaults

- `GET api/agents/schema` returns the JSON schema of a definition.
- `GET api/agents/defaults?kind=<kind>` returns `{"definition":
  <definition>}` with every default value. Without `kind`, the route uses
  the default harness. `budget.daily_usd` is the setting
  `agent_daily_budget_usd` of that harness. The program chooses the model.
  The channel offers the previous choice first if permitted. Next come
  `openai/gpt-6-luna` if a pattern permits it, literal entries in setting order,
  and catalogue matches. See "Read the model permissions of a machine".
- `GET api/agents/{id}/defaults` returns
  `{"definition": <definition>}`: the **default
  definition** of one agent. It is the definition that "Reset to default"
  saves with the default choices. The UI marks each field that differs
  from it.

### Harness descriptors

`GET api/harnesses` returns the descriptor of each harness (TASK-208.3,
design section 6.3). A **harness** is the code that runs one agent kind.
A **harness field** is a definition field that a harness must name to take,
for example `operator_instructions` and `machine.egress`. The machine
harness is the only harness since TASK-255.4. The UI builds the agent screens, the New agent button and
the definition view from the descriptors. It never compares a kind with a
kind name.

```json
{"default_kind": "machine",
 "harnesses": [
  {"kind": "machine", "title": "Machine",
   "features": ["inbox", "pins"],
   "definition_fields": ["machine.egress", "machine.egress_standard",
                         "machine.limits",
                         "machine.notify_critical", "machine.provider_tools",
                         "machine.repos", "machine.template",
                         "operator_instructions"],
   "other_fields": [],
   "hidden_fields": [],
   "shown_fields": ["name", "kind", "..."],
   "tabs": ["machine"],
   "commands": [],
   "new_agent_order": 0,
   "settings": ["daily_budget_usd", "agent_daily_budget_usd",
                "allowed_models", "..."],
   "available": true, "unavailable_reason": null,
   "schema": {"...": "..."}}]}
```

| Field | Meaning |
|---|---|
| `kind` | The value of `kind` in a definition of the harness. |
| `title` | A short name for people. |
| `features` | The features of the harness (`harness/descriptor.py` lists each one). |
| `definition_fields` | The harness fields that the kind takes. A definition of the kind cannot set another harness field (422 `definition_invalid`). |
| `other_fields` | The harness fields of other harnesses. The definition view hides them. |
| `hidden_fields` | The common fields (paths or path prefixes) that the harness does not read. The definition view hides them. |
| `shown_fields` | The whitelist of the definition view (TASK-210.13), or `null`. When it is a list, the definition view shows only the rows whose path is in the list. Each entry is one exact row path, not a prefix, and `hidden_fields` is empty. The machine harness has a list: the fields that the machine path reads. |
| `tabs` | The screens of the harness, the first one first, for example `machine`. |
| `commands` | The chat commands that only this harness has. |
| `new_agent_order` | The order of the harness for the New agent button. A lower number comes first. |
| `settings` | The harness settings of the harness, by plain name (TASK-208.4, see "Settings scopes"). Each harness has `daily_budget_usd` and `agent_daily_budget_usd`. |
| `available` | `false` when this install cannot run the harness. |
| `unavailable_reason` | One sentence for the operator when `available` is `false`, else `null`. |
| `schema` | The JSON schema of a definition of the kind: the schema of `GET api/agents/schema` with `kind` fixed to the kind and with no harness field of another harness. |

The list keeps the order of registration. `default_kind` is the kind of
the harness with the lowest `new_agent_order`. A tie goes to the harness
that registered first. The main part of the New agent button makes an
agent of the available harness with the lowest `new_agent_order`. The
menu lists the other harnesses in the same order.

The app runs the **prerequisite check** of each harness at start. A
harness with a failed check stays in the list with `available: false`. The
router refuses each invocation of an agent of that harness with the error
`harness_unavailable` and the reason. The agents of the harness stay in
the agent list.

The prerequisite check is the only way for a harness to report that this
install cannot run it. The app binds a runtime for each registered
harness, so `available` comes only from the check. A check that raises an
exception makes its harness unavailable with the reason "The prerequisite
check failed. See the app log.". The other harnesses do not change.

#### Check again

`POST api/harnesses/{kind}/check` runs the prerequisite check of one
harness again (TASK-210.10). The Settings page of an unavailable agent
type shows this action as "Check again". The request has no body. The
check runs in a thread, and one check runs at a time. The answer is the
descriptor of the harness, as in `GET api/harnesses`, with the new
result.

- A failed check makes the harness unavailable with its reason.
- A passing check makes the harness available, but only when its runtime
  runs. Only an app start binds a runtime. A harness that was unavailable
  at start stays unavailable with the reason `restart_needed: The check
  passes now. Restart the app to start the harness.`
- The check of one harness does not change the other harnesses.

| Status | Code | When |
|---|---|---|
| 200 | | The check ran. |
| 400 | `bad_request` | The harness has no prerequisite check. |
| 404 | `not_found` | No harness has this kind. |
| 503 | `not_ready` | The app has not started. |

### Reset to default

`POST api/agents/{id}/reset`

Body (each field is optional):

```json
{"keep": {"name": true}, "preview": false,
 "base_version": 4}
```

The reset target:

- The agent returns to the definition of `GET api/agents/defaults`,
  but `budget.daily_usd` is `null`: the agent then follows the default
  agent budget of the settings, also after a later change. `keep.name`
  (default `true`) keeps the agent name.

With `"preview": true`, the app saves nothing and returns:

```json
{"preview": true, "version": 4,
 "definition": {"...": "..."},
 "changes": [{"path": "concurrency.max_unanswered", "old": 20, "new": 10}]}
```

`changes` has the format of "Compare two versions".

Without `preview`, the app adds a normal new version (`change` is `edit`)
and returns the agent. A restore of the previous version undoes the reset.
`base_version` works as in "Edit an agent". If the target is equal to the
current definition, the app adds no version.

Errors: 400 `invalid_body` (an unknown field, or a `keep` or `preview`
value that is not `true` or `false`), 404 `agent_not_found`, 409
`name_conflict` (`keep.name` is `false` and another agent has the default
name), 409 `version_conflict`, 422 `definition_invalid`.

### Default skills of a new agent

A **skill** is a named set of instructions (see "Skills"). The setting
`library_skills_default` of the machine harness names the shared skills
that a new machine agent gets. TASK-255.4 removed the route
`GET api/agents/library-skills` and the skill library that shipped with the
app: `GET api/skills` lists the shared skills.

### Chat

Each agent has one **chat**: the messages between the operator and the
agent. The invocation of a chat message has the source `chat` and the fixed
conversation ID `chat` (design section 9.1). The integration link refuses
the source `chat`, so only these routes make chat messages.

The chat messages of one agent run one at a time in one **chat queue**.
The chat queue is outside `concurrency` of the agent, so a chat
message does not wait for an invocation from another source (design
section 9.6). The queue holds at most `router.assist_queue_size` messages.

The **timeline** of an agent is the list of its invocations from all
sources, newest first.

A chat message refuses an agent that is turned off with 409 `agent_off`.
The read routes also work for an agent that is
turned off. An unknown agent gets 404 `agent_not_found`.

#### Read the timeline

`GET api/agents/{id}/chat/timeline?limit=<n>&before=<cursor>`

Returns one page of the timeline, newest first. `limit` is the most
invocations on the page, 1 to 100. The default is 30. Without `before`,
the page starts at the newest invocation. With `before`, the page starts
after that cursor. `next_cursor` is the cursor of the next (older) page,
or null on the oldest page.

```json
{
  "agent_id": "<agent ID>",
  "agent_enabled": true,
  "next_cursor": "<cursor or null>",
  "entries": [
    {
      "type": "turn",
      "invocation_id": "<32 hex>",
      "source": "chat",
      "text": "Turn on the <room> light",
      "created_at": "2026-11-21T10:00:00+00:00",
      "finished_at": null,
      "status": "running",
      "invocation_status": "running",
      "path": null,
      "fallback_reason": null,
      "error": null,
      "reply": null,
      "turn_id": "<32 hex>",
      "stop_reason": null,
      "tool_calls": [
        {"seq": 1, "tool": "ha.call_service", "arguments": {"...": "..."},
         "ok": false, "error_code": null, "result": "...", "result_cut": false}
      ],
      "cost_usd": 0.0011,
      "model_calls": null,
      "peer": null,
      "fork": null,
      "review": null,
      "trigger": null
    }
  ]
}
```

An entry has the `type` `turn` and is one invocation of any source.

| `status` | Meaning |
|---|---|
| `queued` | The invocation waits in its queue. |
| `running` | The invocation runs. |
| `ok` | The invocation ended with a result. `reply` holds it. |
| `budget` | The budget blocked the invocation (`fallback_reason` is `budget`). |
| `failed` | The invocation failed. `fallback_reason` and `error` say why. |
| `cancelled` | The invocation was cancelled. |

- `text` is the text of the request, or null if the request has no text
  (for example an automation).
- `reply` is the result of the invocation. Its type follows `result.type`
  of the definition. A fallback result also shows here.
- `tool_calls` is an empty list and `stop_reason` is null: they belonged to
  the removed harnesses. `turn_id` is set only for an old invocation.
- `cost_usd` is the cost of the provider calls of the invocation. While
  the invocation runs, it is the cost so far. For a machine agent, it is
  the cost of the trace of the inbox item, as in "Turns and traces".
- `model_calls` is the count of the model calls of a machine turn, from the
  same records. It is null for an invocation with no inbox item, for example
  a trigger that merged into a waiting item.
- Some turns of a machine agent have no entry in the timeline. The app puts
  a request decision (`request_decision`), an expired question
  (`question_expired`) and a wake after a definition change or a revert
  into the inbox with no invocation, and the timeline lists only
  invocations. `GET api/agents/{id}/machine/turns` lists these turns with
  their cost and model calls.
- `peer` names the sender of a message from a peer agent (source
  `peer`): `{"agent_id", "agent_name", "depth"}`. It is null for the
  other sources.
- `fork` describes an old fork (source `fork`) of a removed harness:
  `{"task", "origin", "started_by", "handler"}`. It is null for the other
  sources.
- `review` is the review reason (see "Event and schedule data"), and
  `trigger` is the trigger block of a review with the reason `trigger`.
  Both are null for every other invocation.
- `invocation_id` opens the trace ("Read an invocation trace").
- The timeline leaves out an invocation of another source that the router
  refused at once (for example `queue_full`). A refused chat message and a refused peer message show.
- The app replaces each API key and the link secret with `[redacted]`.

Errors: 400 `invalid_query` when `limit` or `before` is not valid, or
when the cursor names no invocation of the agent; 404 `agent_not_found`.

#### Chat of a machine agent

A machine agent has no AG-UI chat (ADR 2026-12-10, TASK-210.16). Its
chat is **messages** and an **inbox** (`design-machine.md` sections 5.7,
7.1 and 18):

- A **message** is a text that the agent posts through its channel. A
  message can be a **draft** (its text grows until the agent makes it
  final), a **step** (one line of progress), or a **question** (a pin
  with 2 to 6 choices).
- The **inbox** holds the work for the agent: operator messages, answers,
  triggers, peer messages, invocations and wakes. Each one is an **inbox
  item**. The agent reads items with a lease and acks them. An agent can have
  more than one inbox, each with a name. `default` is the inbox of the chat
  (TASK-266).

A chat message to a machine agent (`POST api/agents/{id}/chat/messages`)
becomes a `message` item. The invocation of the message ends when the
item ends. Its result is the text of the last agent message in reply to
the item, or null. The timeline route still lists the invocation; the
chat view reads `GET api/agents/{id}/machine/chat` instead.

The routes in this section answer 404 `agent_not_found` for an unknown
agent and 404 `not_found` for an agent of another harness.

##### Send a message to a machine agent

`POST api/agents/{id}/chat/messages`

```json
{"text": "Check the hall.", "in_reply_to": "post-<32 hex>",
 "options": {"depth": "deep"}, "attachments": ["file-<32 hex>"]}
```

- `in_reply_to`: optional, a message of the agent. The item quotes it.
- `options`: optional, values of the message options that the agent
  declared (see "Message options"). The app adds the default of each
  missing key.
- `attachments`: optional, at most 10 operator files from
  `POST .../machine/files` that no message uses yet.
- `client_id`: optional, 1 to 64 letters, digits, `-` or `_`. The sender
  gives each message its own ID. A second send with the same ID to the same
  agent makes no second message: it answers with the IDs of the first one
  (TASK-292.41). So a send again after a lost answer is safe. The database
  holds one record for each agent and ID, and no time limit ends it. The ID
  is free again only when the delivery ended with no item. The app removes
  the record after the item and its invocation. The item of the agent does
  not hold the ID. Any other value gives 400 `invalid_body`.
- `model` and `reasoning_effort`: refused with 400 `bad_request`.

The answer (202):

```json
{"invocation_id": "<32 hex>", "item_id": "inbox-1234",
 "options": {"depth": "deep", "dry": false}}
```

`item_id` is null when the invocation ended before the item was put, for
example when the app refused it.

Errors: 400 `invalid_body`, `bad_request` or `invalid_options`; 404
`agent_not_found`; 409 `agent_off`; 409 `inbox_full` (the inbox holds
1000 waiting items); 429 `queue_full`; 503 `not_ready`.

##### Read the chat

`GET api/agents/{id}/machine/chat?before=<cursor>&limit=<n>`

Returns one page of entries, newest first. `limit` is 1 to 200 (default
50). `next_cursor` is the `cursor` of the oldest entry of the page when
older entries exist, else null. The newest page (no `before`) also has
`read_to`: the number to send when a person saw this page (see "Unread
messages").

```json
{"agent_id": "<agent ID>",
 "entries": [
   {"type": "message", "cursor": "<time>~post-<32 hex>", "id": "post-<32 hex>",
    "role": "agent", "kind": "text", "text": "The hall is at 19.5 °C.",
    "state": "final", "interim": false, "title": null,
    "in_reply_to": "inbox-1234",
    "started_by": "inbox-1234", "choices": null, "question": null,
    "pin": null, "notify": null, "notice": "none", "notice_to": null,
    "to": null, "expires_at": null,
    "trace": {"trace_id": "<32 hex>", "span_id": "<16 hex>"},
    "attachments": [], "created_at": "...", "updated_at": "...",
    "turn": {"trace_id": "<32 hex>", "item_id": "inbox-1234",
             "inbox": "default",
             "cause": "operator", "cause_text": "Operator message",
             "started_at": "...", "ended_at": "...",
             "cost_usd": null, "model_calls": null}},
   {"type": "step", "cursor": "...", "id": "post-<32 hex>",
    "text": "Read 3 sensors", "at": "...", "trace": null, "turn": {...}},
   {"type": "message", "cursor": "<time>~inbox-<20 digits>",
    "id": "inbox-1234", "role": "operator", "kind": "message",
    "text": "Check the hall.", "options": {"depth": "deep"},
    "chips": [{"key": "depth", "label": "Depth", "value_label": "Deep"}],
    "failed": false, "created_at": "..."}],
 "next_cursor": null, "read_to": 57}
```

- The `chips` of an operator message have the labels of the time of the send
  (TASK-292.13).
- An agent message has `role` `agent`. `state` is `draft`, `final` or
  `cut` (the draft stopped: the machine stopped, or the agent did not
  extend it for 10 minutes).
- A question has `choices` (`[{"id", "label"}]`) and `question`:
  `{"state", "answer"}`. `state` is `open`, `answered`, `expired` or
  `withdrawn`.
- `notice` is `none`, `sent` (the notice goes to the Web Push devices and
  the targets of `pin_notify`; `notice_to` has the result), `no_target`
  (nobody has a Web Push device and `pin_notify` is empty, or this is true for each
  person of `to`, so nothing went out),
  `limited` (the runaway limit of the pin notices held it back) or
  `downgraded` (`notify: "critical"` went out as a normal notice: the
  definition has no `machine.notify_critical`).
- `notice_to` says who got the notice (TASK-267.4): a list of
  `{"kind", "id", "name", "via", "ok"}`. `kind` is `person` or `service`. `via` is
  a list of paths: `push` (Web Push) and `ha`. It holds each path that took the
  notice, or with `ok` false each path that the app tried. A person with a
  computer and a phone can have both. `ok` is true when the push service or HA took the
  notice. This does not prove that the device showed it. `via` is empty for a person
  of `to` who has no path. `notice_to` is null when
  no notice went out and while the send runs. It is `"unknown"` for a message
  from before this function, and after a restart during the send. The entry of a
  harness request has `notice` and `notice_to` too.
- `to` names the people for whom the message is (TASK-267.5): a list of
  `{"id", "name"}`, or null for everyone. Only they get the notice. It is no
  permission: each person can read the message and answer the question.
- A message of a connected program has `role` `program`. `program` holds `program`
  (the name), `user_id` and `user_name` (the person who connected it). The other
  fields are the same as for an operator message.
- An operator message has `role` `operator` and `kind` `message` or
  `answer`. `failed` is true when its item failed (the agent did not
  take it).
- `turn.inbox` is the inbox of the item, or null with no item. A turn of
  another inbox than `default` is work of a service: the chat does not show it
  as "working".
- An entry of the type `request` is a harness request (see "Harness
  requests"). It has `cursor`, `turn` and the fields of the request.
- `turn.cost_usd` and `turn.model_calls` are the sums of the metered
  model calls of the trace (TASK-210.18). They are null when the message
  has no trace. `started_at` and `ended_at` come from the inbox item, or
  from the first and the last app record of the trace. No value of a turn
  comes from a span.

Errors: 400 `invalid_query`.

##### Use a chat panel (TASK-270.2)

A final agent message can include a `panel` (design-machine section 5.7.2).
The chat gives `panel_sender` from the agent record and `panel_enabled` from
its current state. Show the summary `text` when the page cannot draw the
panel. The view remains available when the agent is off.

`WebSocket api/agents/{id}/machine/panel-values`

The page opens one socket for the visible live components in this chat.
The same session and agent checks apply as for the chat. Send a list of
1 to 24 references. Each list replaces the previous subscription. Close
the socket when the last component goes out of view.

```json
[{"message":"post-0123456789abcdef0123456789abcdef","revision":1,"component":"now"}]
```

The app reads the entity ID and period from the open panel on that post.
The first frame gives all `refs` and their `values` in the same order.
Later frames give only the references that changed and their new values.
Match each by message, revision and component. Keep the other values.
The app groups state changes for up to 300 ms and graph updates for up to
three seconds. A `null` goes through at once. Each value has one of these
forms.

- `null` clears the display. This includes a missing or changed panel, an
  unavailable entity or HA connection, and loss of read access.
- `EntityState` gives `name`, `unit` and `state` as strings. HA state changes
  update the display. A timestamp sensor also gives the home time zone
  in `zone`. The page uses UTC if it cannot use the home time zone.
- `EntityHistory` gives `name`, `unit`, `zone` (the home time zone), `end`
  and up to 192 `points`. Each point is a pair of time and reading.
  Times are milliseconds since the Unix epoch. A missing or nonnumeric
  reading makes a gap. Up to 24 hours each reading holds until the next
  one or the end. For a dense series the app keeps the gap boundaries and
  the lowest, highest and last readings in each time interval. Too many
  gaps give `fragmented: true`. Above 24 hours `measure` names the hourly
  statistic. In order of preference it is `mean`, `state`, `change` or
  `sum`. A missing hour breaks the line. While loading or after a failure
  the object can give `loading: true` or `unavailable: true`.
- `{"limit":true}` means that the page has more than six graphs or that
  the cache has no free place.

The app accepts 16 sockets in total and six per agent. It refuses more
with HTTP 429. Each page can start 12 reads per minute. All pages of one
agent share a limit of 24 per minute. These reads use a separate counter
from the channel. At most four reads run at once, two per agent. Pages
share a queue and a cache of 128 results. The app refreshes graphs every
minute for periods below 24 hours and every five minutes for longer
periods, including 24 hours. A failed read retries after one minute.
A graph can stay on screen for up to one minute past its refresh time.
After that the app sends `loading: true` until it has a result. It checks
access again on each delivery.

Five seconds after the last frame the app sends an empty text frame.
Sensor events that leave the graph unchanged do not restart this timer.
The page clears the display after 15 seconds of silence or on disconnect.

`POST api/agents/{id}/machine/messages/{message_id}/panel-action`

```json
{"revision":1,"data_revision":1,"key":"click_17","action":{"surfaceId":"walk",
 "sourceComponentId":"send","name":"choose","context":{"route":["park"]}}}
```

Each person who can write in this chat can press a button. The app takes
the identity from the session. With login off the identity fields are null.
A press never approves a request. Only the button and event of this
message and revision can send an item. Send the `data_revision` that the
page shows. A press still works after a data refresh. The inbox item gives
both this number and `current_data_revision` at the time of the press.

Use a fresh `key` (1 to 64 ASCII letters, digits, underscores or hyphens)
per press. After a lost response repeat the entire original body, even if
the panel data has changed. A different body or person with the same key
gets 409. A retry can get the receipt even after the agent turns off.
The app returns 202 with
`{"item_id":"inbox-1234"}` also on a retry by the same person. The item and
the receipt commit together. A receipt lasts as long as the post.
The default mode `once` accepts one press. The panel then has state `sent`.
Its `submission` gives `user_id`, `user_name` and `values` to all readers of
the chat. The keys of `values` are the IDs of inputs that the app checked
in the accepted press. Show only these values in the receipt. An input
that was absent from the action has no recorded value.
Mode `repeat` stays open until the agent closes or replaces the panel.
There is no time expiry.

The errors are 400 for an invalid action, 404 for a missing panel or
another agent, 409 for a changed, sent or closed panel, a key conflict,
a full inbox or a disabled agent, 413 above 8 KiB of action JSON, and 429
after 30 presses per agent in one minute or at 100,000 stored receipts per
agent. At either limit, retries still return the original receipt. When
the app removes a post, its receipts no longer count toward the limit.

##### Unread messages

The app counts the unread messages (TASK-267.3), so two devices of one person
show the same count. The **reader** is the person of the session. With the login
off, all requests are one reader. A request cannot name a reader.

`GET api/chats` gives one row for each machine agent:

```json
{"chats": [
  {"agent_id": "<agent ID>", "unread": 2,
   "newest": {"role": "agent", "text": "The hall is at 19.5 °C.",
              "at": "2026-12-10T09:00:00+00:00"}}]}
```

- `unread` counts the messages of the agent and the cards of harness requests. A
  draft counts from its end. A step, an operator message and an interim message (a text
  before more work of the same turn, `interim: true`) do not count. The app
  counts to 100, so 100 means "100 or more".
- `newest` is the newest message, or null. `role` is `agent`, `operator`, `program` or
  `app` (the card of a harness request). `text` is the start of the text in one
  line, at most 200 characters. The app removes its secrets before it cuts the
  text.
- For a new reader, each message before the first request counts as read.
- With no machine harness, `chats` is empty.

`POST api/agents/{id}/machine/chat/read` says that the reader saw the chat. The
body is `{"to": <read_to of the chat page>}` and has no other key. The response
is `{"read": true}` when the position moved, else `{"read": false}`. The position
never goes back. A number above the newest message counts as the newest message.
A move sends the change event `chats` `read`.

Errors: 400 `bad_request`; 404 `agent_not_found`; 503
`harness_unavailable` (the machine harness does not run).

##### Answer a question

`POST api/agents/{id}/machine/messages/{message_id}/answer`

```json
{"choice": "yes", "text": "For 1 hour."}
```

`choice` is the `id` of a choice. `text` is optional, at most 2000
characters. The app puts an `answer` item into the inbox, marks the
question `answered`, and unpins its pin. It returns the message (200).
The `answer` of the question has `user_id` and `user_name` (see "The person of
a record").

Errors: 400 `bad_request` (no such choice); 404 `not_found`; 409
`conflict` (answered or withdrawn); 409 `expired`.

An operator unpin of the pin of an open question (`POST
api/agents/{id}/pins/{pin_id}/unpin`, or a pin reply with `unpin`)
withdraws the question. A pin reply to a message of a machine agent is
an operator message with `in_reply_to`.

##### Inbox items

`GET api/agents/{id}/machine/inbox?state=<state>&before=<item ID>&limit=<n>`

Returns `{"items": [<item>], "next_cursor": <item ID or null>, "inboxes":
[{"inbox": "default", "waiting": 3}], "more_inboxes": 0}`, the items newest
first. `state` is optional: `queued`, `leased`, `acked`, `expired` or
`failed`, or a group: `waiting` (`queued` and `leased`) or `ended` (the other
three). `limit` is 1 to 200 (default 50). `before` is the `next_cursor` of the
page before. An operator cancel of an invocation ends its queued item as
`expired`, with `"ended_by": "cancel"` in `data`.

```json
{"id": "inbox-1234", "inbox": "default", "kind": "message", "cause": "operator",
 "cause_text": "Operator message", "created_at": "...", "state": "leased",
 "attempt": 1, "lease_until": "...", "deadline": null,
 "invocation_id": "<32 hex>", "traceparent": "00-<32 hex>-<16 hex>-01",
 "data": {"text": "Check the hall.", "options": {}, "options_version": 0,
          "attachments": [], "in_reply_to": null,
          "user_id": null, "user_name": null},
 "ended_at": null, "removable": false, "removed": false,
 "stoppable": true, "stopped": false,
 "stop_confirmed": false, "answered": false,
 "resendable": false, "resent_from": null, "resent_as": null}
```

- The list has the items of all inboxes. `inbox` is the name of the inbox of
  the item (TASK-266.1).
- `inboxes` has each inbox with waiting items (`queued` or `leased`), in each
  answer and for each `state`: `default` first, then the inbox with the most
  items, at most 50. `more_inboxes` is the number of the others (TASK-266.3).
- `ended_at` is the time of the end, else null.
- `removable` is true when the operator can remove the item now.
- `removed` is true when the operator removed the item.
- `stoppable` is true when the operator can stop the turn of the item now.
- `stopped` is true when the operator stopped the turn of the item. `stop_confirmed` and
  `answered` tell more about the stop (below).
- `resendable` is true when the operator can send the failed item again now. It is
  false for an agent that is off.
  `resent_from` is the ID of the failed item that this item repeats, and `resent_as`
  is the ID of the item that repeats this one. Else they are null (TASK-293.7).

The channel of the agent does not send these ten fields.

`kind` is `message`, `answer`, `trigger`, `peer`, `room`, `room_news`, `invocation`,
`question_expired`, `request_decision`, `wake`, `shutdown` or `event`. An `event` has the
cause `machine`: a program in the machine added it. Its `data` has `name`,
`text`, `data`, `count`, `first_at` and `last_at`. The Inspect trace of an invocation of a
machine agent (`GET api/inspect/invocations/{id}`) has the field
`inbox_items`: the item of the invocation, or an empty list.

`POST api/agents/{id}/machine/inbox/{item_id}/remove`

The operator removes an item that waits (TASK-210.26). The request has no
body. The agent never gets the item. The answer is the item, with the state
`expired`. `data` then has `"ended_by": "operator"` and `ended_by_user`. This object
holds `user_id` and `user_name` of the HA user. With the login off, it is null. The row stays as the record.

- Only a `queued` item of the kind `message`, `trigger`, `peer`, `room`, `room_news`, `event` or
  `invocation` can go. `design-machine.md` section 18.9 gives the reason.
- Before its first lease, the agent cannot read the item on any route of the
  channel. After it, the item cannot go.
- A `message` that closed a question cannot go. Its `data` has
  `answers_question`, the ID of the question. A pin reply with `"unpin": true`
  on an open question makes such a message.
- The invocation of a `message`, `trigger`, `peer` or `room` ends as `cancelled` with
  the error code `inbox_removed`. An `invocation` ends with the fallback result
  of its definition.
- The message stays in the chat of the operator with `"removed": true`.

Only the management API has this route. The channel of the agent has none.

Errors: 404 `not_found`; 409 `not_removable` (the agent needs this item); 409
`conflict` (the agent has the item already, or the item ended).

`POST api/agents/{id}/machine/inbox/{item_id}/stop`

The operator stops the turn of an item that the agent has (TASK-293.1). The
request has no body. The answer is the item, with the state `expired`. `data` then
has `"ended_by": "operator"` and `ended_by_user` (`{"id", "name"}` of the HA user, or
null).

- Only a `leased` item can stop, of each kind. The agent never gets it again.
- The app closes the open drafts of the item, and it refuses each later answer. The
  agent sees the end of the item and ends its work (`design-machine.md` section 5.7.6).
  The machine goes on.
- `stop_confirmed` in the answer is false. It gets true when the agent says that its
  work is over. The event `machine_chat` `acked` comes then. An older agent program does
  not know the stop: it goes on with its work and never confirms. Only a stop of the
  machine ends such work.
- `answered` is true when the answer of the agent was there before the stop. It stays in
  the chat.
- The invocation of the item ends as `cancelled` with the error code `inbox_stopped`.
  An `invocation` ends with the fallback result of its definition.
- The message stays in the chat of the operator with `stopped`, `stop_confirmed` and
  `answered`.

Only the management API has this route. The channel of the agent has none.

Errors: 404 `not_found`; 409 `conflict` (the agent does not have the item).

`POST api/agents/{id}/machine/inbox/{item_id}/resend`

The operator sends a `failed` item again (TASK-293.7). The request has no body. The
app adds a new `queued` item with the same kind, cause and data to the same inbox and
asks for a start of the machine. The answer is the new item, with `resent_from`. The old item stays
`failed`, and gets `resent_as`. `design-machine.md` section 18.9 gives the rules.

Errors: 404 `not_found`; 409 `not_resendable` (an `invocation`, a `shutdown` or
a `room_news` item);
409 `conflict` (the item did not fail, or it went again already); 409 `agent_off`;
409 `inbox_full` or `rate_limited`, the limit of a new item of its kind; the message
says which one, and the operator can try again later; 409 with the code of the room for a `room` item that the room does
not permit now, for example `room_paused`.

In the chat, an operator message has `resendable` too.

##### Problems of a machine agent

`GET api/agents/{id}/machine/problems`

Returns what stops the work of the agent now (TASK-210.33, TASK-210.36,
TASK-210.38, `design-machine.md` section 18.8): a full disk, an inbox that the
agent does not read, or a cause of no model call. It also warns of a public
remote of a repository (TASK-66.11).
The list is empty when the agent can work and there is no warning.

```json
{"problems": [{"code": "model_call_refused",
               "message": "The provider refused the call of openai/gpt-5.2 (HTTP 400): ...",
               "since": "2026-12-10T10:00:00+00:00", "until": null,
               "inbox": null, "log": []}],
 "waiting": 10, "hold": "model", "last_read": "2026-12-10T10:05:00+00:00"}
```

- `code` is `disk_start_failed`, `disk_full`, `agent_not_started`, `inbox_not_read`,
  `model_not_callable`, `budget_spent`, `model_call_refused`, `inbox_behind`,
  `inbox_limit`, `memory_kills`, `remote_public` or `restart_needed`. A disk problem
  comes first, then `memory_kills`, `inbox_not_read` and `inbox_behind`. `inbox_limit`,
  `remote_public` and `restart_needed` come last, in this order.
- `remote_public` (TASK-66.11): the last check found the GitHub repository of a
  remote public (design-machine section 21.7). It stops no work of the agent.
  `message` names the repository. `since` is the time at which the check saw it
  change from private, or `null`. With `allow_public`, the problem shows for 7
  days after a change that happened while the remote had `allow_public`.
- `restart_needed` (TASK-259): the machine runs since before an update of hagent
  that needs a restart of the machine. The agent works until then. The next start
  of the machine ends this problem.
- `memory_kills` (TASK-301): the kernel stopped a process of the machine in the last 24
  hours, because the memory of the machine was full. `message` has the number and the
  memory limit. `since` is the time of the last one. The agent works.
- `agent_not_started` (TASK-293.19): the program of the agent ended 3 times or more and
  did not read the inbox `default` in this time. `log` has the last lines of its log and
  the causes that systemd names, at most 13 lines with 300 characters each. The machine wrote them, so show them as plain text.
  `log` is empty for each other code. The next read of the inbox ends this problem.
- `model_not_callable` (TASK-247): the app blocks the first choice for a program
  with no model setting of its own. Another model can still be callable.
- `model_call_refused`: the provider refused the last call, or the app refused it
  for an effort cap.
- `inbox` is the name of the inbox for `agent_not_started`, `inbox_not_read` and
  `inbox_behind`, else null (TASK-266.3). Each inbox has at most one of the two problems. At most 3 of
  them come: `default` first, then the inbox with the oldest item. The last
  `message` gives the number of the other inboxes.
- `inbox_behind` (TASK-266.3): a program reads the inbox, but 20 items or more
  each wait for 30 minutes and no read took them. It does not come with
  `budget_spent`.
- `inbox_not_read`: the machine runs, an item waits in the inbox, and no program
  read it for 5 minutes. For the inbox `default`, it does not come with
  `budget_spent`. `message` names
  the time with no read and the possible causes. It holds no next step: the UI
  adds it.
- `inbox_limit` (TASK-266.1): a limit refused an inbox item of a program in the
  machine in the last 24 hours. `message` names the limit. The chat still
  works. There is one problem for each limit, and for each full inbox.
- `budget_spent`: the budget has no rest, or it refused a call of this agent in
  the last 30 minutes. A refused call of another agent does not count.
- `message` is text for a person, at most 500 characters for a refused call.
  It can hold a text of the provider.
- `since` is the time of the last refused call or inbox item. For
  `inbox_not_read` and `agent_not_started` it is the time of the last read of that inbox, or `null` when
  no read came since the app started. For `inbox_behind`, 20 items wait since this
  time. Else it is `null`.
- With `waiting` above 0, `model_call_refused` is a refusal of the last 30
  minutes. With `waiting` 0, it is the last model call of the agent, and the
  cause can be gone.
- A switched-off agent has no `model_call_refused`.
- `until` is the start of the next budget day for `budget_spent`, else `null`.
- `waiting` counts the items of the inbox `default` that are `queued` or
  `leased`.
- `hold` (TASK-307) says what the agent does with the items of the inbox `default` that
  it has. It is `null` when the agent has no item. An item stays `leased` after a crash,
  so its state does not tell this. No event comes when `hold` changes with the time.
  - `working`: a lease runs, and no value below is true. An open model call is always
    `working`.
  - `budget`: a lease runs, and a budget of the agent is spent. The newest item is at
    least 15 seconds old, because an agent can answer at once that the budget is spent.
  - `model`: a lease runs, and the last model call failed, or the app blocks the model.
    The failure and the newest item are at least 15 seconds old, so a quick new try does
    not show.
  - `lost`: each lease ended with no renewal. After a start of the app, the agent has one
    minute to renew its leases.
- `last_read` is the time of the last read of the inbox `default` by the agent. It is the
  time of now while a long poll is open, and `null` when no read came since the
  app started.

An agent of another harness gives 404 `not_found`.

##### State of the machine pool

`GET api/machine/pool`

Returns the faults of the quotas of the **machine pool** now: the btrfs file
system that holds the disks of all machines (TASK-210.32, `design-machine.md`
decision D3). The System health page shows them.

```json
{"available": true,
 "problems": [{"code": "override_off", "message": "The switch ..."}]}
```

- `available` is false while the machine harness does not run. The list is
  then empty.
- `code` is `pool_unknown`, `quota_off`, `quota_inconsistent` (no disk limit
  holds), `override_off` (a machine with a full disk cannot always start) or
  `service` (the quota service of the host does not run, or could not repair
  the pool). A host that holds the disk limits with other means than btrfs quotas
  can say so in its status file. Then a quota that the app cannot see is no fault.
- `message` is text for a person. It names the effect and the next step.

##### Machines without an agent

An **unknown machine** is a machine that no agent of the database has
(TASK-292.8, `design-machine.md` section 14). The app stops it and never deletes
it by itself.

`GET api/machine/unknown`

```json
{"available": true,
 "machines": [{"name": "hagent-3f2a…", "reason": "no_agent", "agent": null,
               "state": "stopped", "created_at": "2026-12-09T00:00:00Z",
               "versions": 3, "deletable": true, "adoptable": true,
               "error": null}]}
```

- `available` is false while the machine harness does not run.
- `reason` is `no_agent`, `other_installation` (the machine has the ID of another
  install, and the app does not change it), `other_name` (an agent has the ID of
  the machine, but its machine has another name) or `delete_failed` (a person
  deleted the agent, but Incus did not delete the machine: the app tries again, and
  `error` says why it failed).
- `agent` is the name of the agent of the database with the ID of the machine, else
  `null`. `versions` is the number of its saved versions.

`DELETE api/machine/unknown/{name}` stops and deletes the machine with its
versions. It returns `{"deleted": true}`. 409 `agent_exists`: an agent of the
database has the ID of this machine.

`POST api/machine/unknown/{name}/adopt` with `{"name": "Heating"}` makes an agent
with this name and the ID of the machine. It returns 201 with `agent_id` and
`name`. The agent is off and has no permissions. When `agent` is not `null`, send
`{}`: the answer is 200, and the agent has its machine again. 409
`not_adoptable`: hagent cannot run this machine.

Both give 404 `not_found` for the machine of an agent, 409 `not_writable` for a
machine whose name does not start with `name_prefix`, and 502 `incus_failed`.

##### Harness requests

A **harness request** is a request of a machine agent for a permission
(`design-machine.md` section 5.10, TASK-210.17, TASK-260). The agent makes it
on its channel. Only the routes of this section decide it. `kind` names the
permission:

- `ha_scope`: more HA access. The field `ha` holds what the agent asks for.
- `egress`: hosts of the network that the machine can reach. The field
  `egress` is a list of 1 to 20 hosts (`host:port` or `*.domain:port`).
- `radio`: the radio data (`tools.radio`). The field `radio` is `true`.
- `notes`: the right to change notes (`tools.notes`). The field `notes` is `true`.
- `config_files`: the right to the config files of HA (`tools.config_files`, TASK-300).
  The field `config_files` is `true`.
- `automations`: rights on the automations of HA (TASK-290). The field
  `automations` has at least one of `view: true`, `run` (`true`, or a list of entity
  IDs) and `propose: true`.
- `automation_change`: a new or changed automation (TASK-290). The field `change` is
  `{"action", "automation_id", "entity_id", "name", "base", "digest", "direct",
  "writing", "operation", "undoing"}`. `action` is `add` or `edit`. `base` and `digest` name the content
  before and after. `direct` is true for a change with no question. `writing` is true
  while the app does not know if HA did the write or the undo: nobody can then
  decide or undo the request. `name` shows each hidden character as its number.
  `operation` is the ID of the write or the undo that waits, else `null`. `undoing` is
  true for an undo. `target` is the entity that has the ID in HA now, or `null`. `right_off` is true when
  the agent could not send this change now: an approval still works. `grant` is `null`.
- `file_change`: a change of config files of HA (TASK-300). The field `change` is
  `{"files", "digest", "reload", "restart", "unused", "unchecked", "no_undo", "active", "problem",
  "writing", "operation", "undoing", "right_off", "link_problem"}`. Each of `files` is
  `{"path", "action", "base", "digest", "ha_writes"}`. `action` is `add`, `edit` or
  `delete`. `base` and `digest` are the digests of the old and the new content, or `null`
  for no file. `ha_writes` is true for a
  file that HA writes itself. `reload` lists the reload actions that make the change
  active, and `restart` the integrations that need a restart of HA. `unused` lists the
  files that the configuration does not use. `unchecked` lists the integrations that
  HA did not check: before the write, the ones that HA does not run yet, and always the
  ones with no package. `no_undo` is `null`, or the reason why an undo cannot work. The
  digest of the change covers it. When it changes after the approval, the approval fails
  with `conflict`, and the request has a new digest. `active` is `null` before the write, and false while a reload or
  a restart is necessary. `problem` is `null`, or `{"code", "message", "at", "undo"}`: why
  the last approval or undo wrote nothing. `link_problem` is `null`, or the text that
  says why no write can work now, for example the option of HA that is off. The other
  fields are as for `automation_change`. `grant` is `null`.

`GET api/agents/{id}/machine/requests?state=<open or all>`

Returns `{"requests": [<request>]}`, newest first, at most 100. The default
of `state` is `open`.

```json
{"id": "req-<32 hex>", "kind": "ha_scope", "state": "open",
 "title": "HA access request: control 1 entity, call 1 service",
 "reason": "I need the hall light for the night mode.",
 "ha": {"read": {"entities": [], "domains": []},
        "control": {"entities": ["light.<room>"], "domains": []},
        "services": {"any": false, "allow": ["light.turn_on"]}},
 "message_id": "post-<32 hex>", "created_at": "...", "expires_at": "...",
 "decision": null,
 "entities": [{"entity_id": "light.<room>", "name": "Hall", "known": true}],
 "grant": {"base_version": 3,
           "read_add": {"entities": [], "domains": []},
           "control_add": {"entities": ["light.<room>"], "domains": []},
           "services_add": ["light.turn_on"],
           "services_any": {"from": false, "to": false},
           "changes": ["Control: 1 entity", "Services: light.turn_on"]},
 "grant_problem": null}
```

- `state` is `open`, `approved`, `partially_approved`, `denied`,
  `expired`, `withdrawn` or `revoked`. An open request expires after 7
  days. `revoked` means that the operator undid a grant after the expiry.
- `title` is app text. It names the permission and holds no text of the
  agent. The pin of the request has the same title. The phone notice has a
  short title for an HA request: the count and the kinds of access.
- `reason` is text of the agent. Show it as a quote of the agent below the
  title, never as a title or as a fact.
- `ha` is there only for `ha_scope`. It holds what the agent asks for
  (TASK-248.2). `read` and `control`
  hold entities and domains. `services.allow` holds exact service names,
  and `services.any` asks for each service that is not indirect. A request
  has no level. A request from before TASK-248.2 had `level` and a list of
  services. The app returns it in this shape: the list becomes
  `services.allow`, and the level goes. The level never gives control or
  `any`.
- `entities` gives the friendly name of each requested entity. `known` is
  false when HA has no such entity, and null while the states are not
  loaded.
- `grant` is what an approval of the whole request changes now. An
  approval adds exactly the parts of the grant to the definition:
  `read_add` to `tools.ha.read`, `control_add` to `tools.ha.control`,
  `services_add` to `tools.ha.services.allow`. `services_any` gives
  `tools.ha.services.any` before (`from`) and after (`to`). An approval
  takes no part away, with two effects of a first control target. First,
  `any` goes off unless the operator approves it: `any` has no effect with
  no control target, and an old read agent has it on after the conversion
  of TASK-248.1. Second, the read path then needs `services` too, so
  without `any` a data service on a read target (for example
  `weather.get_forecasts`) needs a listed name. The card says both.
- `changes` is app text for the card, one line for each change, for
  example `Control: 4 entities` and `Services: input_number.set_value`.
  A line says which services the agent can call on new control
  targets: `Any service stays on: ...` when `any` is already on,
  `Any service: on (now counts for the new control targets ...)` when
  the operator approves a latent `any` at a first control target, `No
  service: ...` when the services are empty, or `No service on <targets>:
  ...` when `any` is off and `allow` names no service of the domain of a
  new target. `Any service: off ...` and `Read data services: ...` name
  the effects of a first control target. `Read: the <n> inputs become
  readable too` names the inputs that a first HA access makes readable.
  `Indirect services: ...` names each new indirect service, which can run
  with no target. The list is empty when the approval changes nothing
  now.
- `grant` is null for a decided request, and when the app cannot approve
  the whole request now. `grant_problem` then gives `code` and `message`.
  For `definition_invalid` it also gives `details`, in the shape of the
  `details` of that error. The app runs the checks of a definition edit
  for it. So it also shows a problem of another field, for example a chat
  model that is not allowed.
- For `automations`, `entities` names the automations of `run`. `grant` has the
  form below. `add` holds `view`, `run`, `run:<entity ID>` or `propose`.
- For `egress`, `radio`, `notes` and `config_files`, `entities` is empty and `grant` is
  `{"base_version", "add", "changes"}`. `add` lists the hosts that an approval
  adds to `machine.egress`, or it is `["radio"]`, `["notes"]` or `["config_files"]`. `changes` starts
  with `Network: adds <n> hosts: <host>, ...`, `Radio: on ...` or `Notes: on ...`. A host of the
  request that is not in `add` is on the allowlist already. A line `Wildcard <host>: ...` says
  what each wildcard opens. A line `Local address <host>: ...` names each IP
  address that is not on the internet. The entry opens the address, but not the
  ports of hagent itself.
- For `limits` (TASK-301), the request has `limits`: the asked totals by field
  (`memory_mib`, `disk_gib`, `cpus`, `processes`). `entities` is empty, and `grant` is
  `{"base_version", "base_limits", "limits", "changes"}`. `base_limits` holds the live
  limits that the grant starts from. A line of `changes` is, for example, `Memory:
  1228 to 2048 MiB (1.7 times)`. An open request also has `machine`: `{"limits": [<row>],
  "memory_kills", "memory_kills_day", "last_kill_at"}`, or null while the app cannot read
  the machine. A row is `{"field", "unit", "now", "wanted", "factor", "used", "peak",
  "setting", "needs_setting", "host_total", "host_free", "all_limits", "over_host"}`.
  `all_limits` is the sum of this limit over all machines after the approval. `over_host`
  is true when this sum is more than the host has. A number that the app does not know is
  null. Above the machine setting or the host, `grant` is null, and `grant_problem` has
  the code `conflict`.
- The `decision` on a request for `limits` also has `changes`, `written` and `before` (design-machine
  section 5.10).
- `decision` is null, or `{"by", "user_id", "user_name", "at", "note",
  "version", "granted", "not_granted"}`. `by` is `operator` or `app`.
  An approval with a `duration` also has `ends_at`, the end of the hosts. The key is
  absent when each host is open for longer already.
  `user_id` and `user_name` name the person (see "The person of a record").
  `version` is the new definition version, or null.
  `granted` and `not_granted` have the shape of the field of the kind (`ha`,
  `egress`, `radio` or `notes`). Both are null for a denied or expired request. For a
  full approval, `not_granted` names nothing: empty lists and `services.any`
  false for `ha`, `[]` for `egress`, and `false` for `radio` and `notes`. An old decision comes back in the
  current shape, as `ha` does.
- `undos` lists the undos of the decisions on the request, oldest first
  (TASK-210.42). Each entry is `{"by", "user_id", "user_name", "at",
  "decision", "decided", "version", "taken_back", "kept"}`. `decision` is the undone state
  (`approved`, `partially_approved` or `denied`), and `decided` is the
  undone `decision` object. `version` is the definition version of the
  undo, or null when it changed nothing. `taken_back` lists the parts that
  the undo took back, as text (for example `light.<room>`, `light.*`,
  `light.<room> (read only)`, `any service`, or `light.<room> (control
  back to read only)` for an old level rise). An undo before TASK-248.2
  can name `control level`. `kept` lists `{"part", "reason"}` for each
  part of the grant that the undo kept.

`POST api/agents/{id}/machine/requests/{request_id}/approve`

```json
{"note": "Only at night.", "base_version": 3, "dry_run": false,
 "subset": {"read": {"entities": ["light.<room>"]}}}
```

`base_version` is required, except with `dry_run: true`. The other fields
are optional. The app saves the grant as a new definition version, and puts
a `request_decision` item into the inbox.

- `base_limits` is required for a request for `limits`, except with `dry_run: true`: the
  value of the grant that the operator saw. When the machine has other limits now, the
  approval fails with `conflict`. The app changes Incus first and saves after it. When
  Incus fails, the approval and the undo fail with 503 `machine_unavailable`, and the app
  saves nothing.
- `subset` is the part that the operator approves, in the shape of the field
  of the kind. Without the field, the app grants the whole request. A `null`
  is a wrong subset: the approval and the dry run fail with 400. For `egress`, it
  is a list of hosts of the request. The app refuses a list that leaves out a
  host which a wildcard of the list covers, unless the agent could reach it
  before. For `limits`, it is an object with some of the asked fields, each with at most
  the asked value. The other rules here are for `ha_scope`. A requested control entity
  can be in `subset.read`: the agent then gets read access only.
  `subset.services.any` can be true only when the request asks for it. The
  app checks an old `level` field and ignores it.
- The app refuses a subset that opens a part that the subset leaves out.
  The result must not give control of a requested entity or domain that
  the subset does not control, unless the agent controlled it before. The
  result must not give read access to a requested entity or domain that the
  subset leaves out, unless the agent could read it before. The result must
  not permit a requested service that the subset leaves out on a part
  that the approval adds: a new control target of the domain of the
  service with `services.any` or a wildcard, a new read target of the
  domain with a data-only service, or a permission that is new for the
  targets of the domain.
- `dry_run: true` saves nothing. It returns `{"grant": <grant or null>,
  "grant_problem": <problem or null>}` for the subset. `grant_problem` has
  the code `definition_invalid` and its issue list in `details`. Each other
  error is an error response, as for an approval.
- `base_version` is the `base_version` of the grant that the operator saw.
- `duration` is only for `egress` (TASK-293.16): `1h`, `1d` or `always`. It is the time
  that the hosts of the approval stay open, from the approval. Without the field, they
  stay open. An approval never makes the time of a host shorter.
- `note` is at most 2000 characters. The agent gets it.

Returns the request (200). Errors: 400 `bad_request` (a wrong body, no
`base_version`, a subset that is not a part of the request, a subset
that opens a part that it leaves out, or a wrong `duration`); 404 `not_found`; 409
`conflict` (the request is not open); 409 `version_conflict` (the
definition changed after `base_version`); 422 `definition_invalid` (the
definition has no place for a part); 503 `ha_unavailable` (the app has no
current list of the HA entities). After an error, the request stays open.

For `automation_change` and `file_change`, the body is `{"digest": "<digest>", "note": "..."}` with
no other field. `digest` is the digest of the content that the operator saw. The app
writes this content into HA, or nothing. The definition does not change. Errors: 400
`bad_request` (HA refuses the content); 409 `conflict` (another digest, the request is
not open, the automation or its entity ID changed in HA after the proposal, or
another change of it waits for HA); 503 `ha_unavailable`.

For `file_change`, HA checks the configuration first, so the answer can take some time.
After 20 s, the answer is the request with `writing: true`, and the write goes on. More
errors: 400 `bad_request` with the errors of HA in `message`; 409 `conflict` when a file
changed after the proposal. After an error, the request stays open, and nothing is
written.

`GET api/agents/{id}/machine/requests/{request_id}/content`

Only for `automation_change` and `file_change`. What the operator must see before an
approval. For `automation_change`:

```json
{"digest": "<digest>", "name": "Night light",
 "diff": [{"mark": "@", "text": "6 equal lines"},
          {"mark": "-", "text": "    brightness_pct: 100"},
          {"mark": "+", "text": "    brightness_pct: 20"}],
 "names": {"entities": ["light.<room>"], "services": ["light.turn_on"],
           "devices": [], "areas": [], "floors": [], "labels": [],
           "blueprint": null, "templates": false}}
```

- `diff` is the difference in YAML. `mark` is a space, `-`, `+` or `@`. `@` stands
  for equal lines that the difference leaves out. Nothing else is left out. A hidden
  character shows as its number, for example `[U+202E]`.
- `names` is what the new content and its filled blueprint name. A later change of
  the blueprint is not in it. The list can be incomplete. `templates` is
  true when a template can name more.

For `file_change`:

```json
{"digest": "<digest>",
 "files": [{"path": "packages/heating.yaml", "name": "packages/heating.yaml",
            "diff": [{"mark": "+", "text": "  password: x", "warnings": ["secret"]}]}]}
```

- `path` is the path in the field `change` of the request. Match the two files with it.
  Show `name`: a hidden character of the path shows there as its number.
- `mark` and `text` are as above. A line end that is not a plain one shows, and a last
  line with no line end has the mark `[U+: no line end]`.
- `warnings` lists `secret` (the line looks like a secret), `uses_secret` (it uses a value
  of `secrets.yaml`) and `runs` (it can start a program or send data). A line with
  no warning can still have such an effect.

Errors: 404 `not_found` (also for a request of another kind).

`POST api/agents/{id}/machine/requests/{request_id}/activate`

Only for `file_change` with `active: false`. The body is `{"action": "reload"}`: the app
calls the actions of `reload` in HA. Or it is `{"action": "restart", "confirm": true}`:
the app restarts HA. `active` becomes true when HA runs again. Returns the request.
Errors: 400 `bad_request` (another action, or a restart with no `confirm: true`); 404
`not_found`; 409 `conflict` (nothing to do); 502 `upstream_error` (HA refused the
action); 503 `ha_unavailable`.

`POST api/agents/{id}/machine/requests/{request_id}/deny`

The body is empty or `{"note": "Not now."}`. The definition does not
change. Returns the request (200). Errors: 400 `bad_request`; 404
`not_found`; 409 `conflict`.

`POST api/agents/{id}/machine/requests/{request_id}/release`

Only for `automation_change` and `file_change` with `writing: true`. The body is `{"operation": "<ID>"}`
with the `operation` that the card showed. A person ends the wait for HA. When HA shows the result, the app records it. Else the request goes back
to its state before the write or the undo. A change with no question ends as
`withdrawn`. HA can still make the change later. Returns the request. Errors: 404
`not_found`; 409 `conflict` (nothing waits, another operation
waits, or the write started less than 60 s ago, or 420 s for `file_change`).

`POST api/agents/{id}/machine/requests/{request_id}/undo`

The body is `{"decided_at": "<decision.at>"}`. `decided_at` is the
`decision.at` that the operator saw. It is required. Each decision
(approve, deny, and each new decision after an undo) writes a new
`decision.at`, also a denial. When the decision of the request has another
`at` now, the undo fails with 409 `conflict`. So a card in an old tab
cannot undo a later decision. Undo the decision on an `approved`,
`partially_approved` or `denied` request (TASK-210.42). Only this route
undoes a decision. The channel of the agent has no such route.

- An undo of a grant saves a new definition version that takes back each
  part that is still from the grant. A part is still from the grant when it
  is in each version since the grant, and no later grant of another request
  names it. A later grant is a grant that still holds and has a higher
  definition version. A grant that saved no version is later when it saw the
  version of this grant or a later one. An approval from before TASK-260 does
  not say which version it saw, so it counts as later. The app keeps each other part and
  gives the reason in `kept`. The note of the version names the request.
  The version has no `request_id`, so the agent gets a `definition_changed`
  wake.
- For `egress` and `radio`, the undo removes the hosts or the switch by the rule
  above, and it needs no HA data. It also removes a host that the standard list of the
  agent opens (TASK-321). The text of that host in `taken_back` then ends with
  `(still reachable through the standard list)`. When the undo would remove nothing and the agent
  still has a part of the grant, it fails with 409 `conflict`. The next rules
  are for `ha_scope`.
- For `limits`, the undo gives the machine and the definition their old values back. It
  keeps a limit that has another value now, and a limit when the machine uses more than
  90 % of the old one. It fails with 409 `conflict` when it can give back no limit. The
  agent gets a `limits_changed` wake.
- For `automation_change`, the undo of an approval or of a change with no question
  puts the content before the change back into HA, or deletes a new automation. The
  state is then `revoked`. It fails with 409 `conflict` when HA has another content
  than the change wrote, and with 503 `ha_unavailable` when HA does not answer.
  The body can have `entity_id`: the `target` that the card showed. Without it, the
  app uses the entity ID of the change. The undo fails with 409 `conflict` when
  another entity has the ID in HA. HA has no write with a condition: an edit in HA in
  the milliseconds before the undo can be lost.
- For `file_change`, the undo puts the old content of each file back. It fails with 409
  `conflict` when a file is not as the change left it. The body has no `entity_id`.
- Each entity that a later grant names keeps its current read and control
  access. The app keeps the part (an entity, a domain or `any`) that
  the entity needs, and gives the reason in `kept`.
- A grant from before TASK-248 could raise the level from read to
  control. Such a grant moved the read scope into `tools.ha.control`. The
  undo moves each such target back to `tools.ha.read`, with the same rules
  as each other part.
- The result never gives the agent an access that it does not have now,
  and it keeps the access of each entity and service that the grant did not
  change. The app compares each pair of a service and an entity, by the
  control path and by the read path of the service check. An agent with
  no control target has the read path with no services limit: the
  data-only services of `READ_ALLOWLIST` and each exact name of `allow`.
  When the earlier `any` value would break this rule, the app keeps
  `any`. When the undo would take the last control target away and that
  breaks the rule, the app keeps the control parts, if it can still take
  back another part. When the services without the parts of the grant
  would break it, the app keeps these services. When the result still
  breaks the rule, or the undo would take nothing back, the undo fails
  with 409 `conflict` and the reason.
- An approval that added nothing has no `version`: the agent had the access
  already. The undo of it takes nothing back for each kind, and it does not fail.
  `taken_back` and `kept` are empty, and the agent keeps the access.
- Before `expires_at`, the request is `open` again: `decision` is null,
  and the card is pinned again. The operator can decide it again.
- After `expires_at`, an undo of a grant still takes the scope back. The
  state is then `revoked`, and `decision` stays. An undo of a denial after
  `expires_at` fails with 409 `conflict`.
- When another open request of the agent asks for the same access, the
  request cannot open again: an undo of a grant gives `revoked`, and an
  undo of a denial fails with 409 `conflict`.

Returns the request (200). Errors: 400 `bad_request` (no `decided_at`, a
value that is not a text, or another field); 404 `not_found`; 409
`conflict` (no decision to undo, another decision, the request cannot open
again, or the undo would break a rule); 422 `definition_invalid` (the definition without the grant is not
valid); 503 `ha_unavailable` (the app has no current HA registry for an
undo of a grant). After an error, nothing
changes.

An unpin of the pin of a request removes only the pin.

##### Turns and traces

TASK-210.18 (`design-machine.md` sections 5.11 and 18). Terms:

- A **trace** is a tree of steps with one trace ID. A **span** is one step
  of a trace. The agent sends the spans to its channel.
- A **turn** is the work under one trace ID of one agent.
- An **app record** is a row that the app wrote itself: a model call, an HA
  call, a message or a harness request.

The spans are text of the agent, and nobody checked them. Show them as
text only, with the label "reported by the agent". The app records are
the source of the cost, the budget and the audit.

`GET api/agents/{id}/machine/turns?type=&q=&since=&until=&before=&limit=`

Returns one page of the turns, newest first.

- `type`: `message` (operator messages, answers and peer messages),
  `trigger` (triggers and invocations with another cause than a
  schedule), `schedule`, or `error` (the item failed or expired, or a
  model call, an HA call or a span has an error). Without it: each turn.
- `q`: at most 200 characters and no control character (else 400
  `invalid_query`). The case of ASCII letters does not matter. It finds the trace ID, or a part of one of
  these texts: the cause, the item text and the trigger data, the agent
  messages, the HA calls (tool, request, reason and error), the model calls
  (model and error), and the spans (the name, and the status message of a span
  with an error). It does not read the attributes of the spans.
- `since` and `until`: ISO times with a time zone. `since` is inclusive.
- `before`: the `next_cursor` of the page before. `limit`: 1 to 200
  (default 50).

```json
{"agent_id": "<agent ID>",
 "turns": [
   {"trace_id": "<32 hex>", "item_id": "inbox-1234", "inbox": "default",
    "cause": "operator", "cause_text": "Operator message",
    "started_at": "...", "ended_at": "...",
    "cost_usd": 0.0123, "model_calls": 3,
    "kind": "message", "state": "acked", "text": "Check the hall.",
    "removed": false, "stopped": false, "stop_confirmed": false,
    "answered": false, "ha_calls": 2, "errors": 0,
    "spans": 14, "reported_errors": 1, "dropped": 0}],
 "next_cursor": null, "older": 0, "searched_to": null,
 "dropped_spans": [
   {"hour": "2026-12-10T07:00:00Z", "reason": "hourly_limit", "count": 12}],
 "outside": [
   {"hour": "2026-12-10T07:00:00Z", "model_calls": 1, "cost_usd": 0.001,
    "ha_calls": 4}]}
```

- A turn with spans only has the times at which the app got its spans as
  `started_at` and `ended_at`.
- `kind`, `state` and `text` come from the inbox item. They are null for
  a turn that the agent started. `text` has at most 200 characters.
- An item of an inbox other than `default` is a turn when a record or a span
  has its trace.
- `removed` is true when the operator removed the item of the turn.
- `stopped` is true when the operator stopped the turn. `stop_confirmed` and `answered`
  are as in an item of the inbox.
- `older` is the number of turns after this page in the time window. It is
  null for a page with `type` or `q` that has a next page.
- `searched_to` is null, or the time of the last turn that the app read. One
  request searches for at most 2 seconds. The page can then have fewer turns
  than `limit`, or none. `next_cursor` goes on with the search.
- `errors` counts the app records with an error or a denial, and a failed
  item. An item that the operator cancelled or removed is no error. `reported_errors` counts the spans with the status `error`.
- `spans` counts the stored spans. `dropped` counts the spans of this trace
  that a limit dropped, when the trace has a stored span or an app record.
- `dropped_spans` gives each dropped span of the agent by hour (UTC) and
  reason: `request_limit`, `hourly_limit`, `daily_limit`, `hourly_bytes`
  (the size of one hour), `time` (older than the retention, or more than 1
  hour in the future) or `invalid`. The reason `open_requests` counts
  requests, not spans: the agent had too many open trace requests, or the
  requests of all agents held too much memory. At most 200 rows.
- `outside` gives the model calls and the HA calls without a trace for each
  hour (UTC) of the last 24 hours, inside `since` and `until`. Only the first
  page (no `before`) has it. On a next page it is null. `dropped_spans` is the
  same on each page.

A turn leaves the list at the end of the trace retention (see the setting
`trace_limits`). Its app records stay.

`GET api/agents/{id}/machine/turns/{trace_id}`

Returns one turn: an object of `turns` above. It also answers for a turn
that left the list while its app records exist. 404 `trace_not_found`.

`GET api/agents/{id}/machine/outside/{hour}/model_calls?after=&limit=`

Returns one page of the model calls without a trace in one UTC hour, oldest
first (TASK-252). `hour` is an `outside` hour of the turn list:
`YYYY-MM-DDTHH:00:00Z`. `after` is the `next_after` of the page before
(default 0). `limit`: 1 to 200 (default 50). 400 `invalid_query` for another
value.

```json
{"agent_id": "<agent ID>", "hour": "2026-12-10T07:00:00Z",
 "model_calls": 120, "cost_usd": 0.42,
 "records": [
   {"type": "model_call", "id": 12, "span_id": null, "at": "...",
    "ended_at": "...", "provider": "openai", "model": "gpt-5-mini",
    "status": "ok", "error": null, "input_tokens": 20,
    "cache_read_tokens": 4, "cache_write_tokens": 0, "output_tokens": 5,
    "cost_usd": 0.0001}],
 "next_after": 12}
```

- `model_calls` and `cost_usd` count the whole hour.
- A record has the form of a record of the trace route below. The app has
  no prompt and no reply of such a call: it has no span.
- `next_after` is null on the last page.

`GET api/agents/{id}/machine/outside/{hour}/ha_calls?offset=&limit=`

Returns one page of the HA calls without a trace in one UTC hour, in groups
of tool and target, the largest group first (TASK-252). `offset` is the
`next_offset` of the page before (default 0). `limit`: 1 to 200 (default 50).

```json
{"agent_id": "<agent ID>", "hour": "2026-12-10T07:00:00Z",
 "ha_calls": 40000,
 "groups": [
   {"tool": "ha.get_state", "target": "sensor.tank", "count": 39990,
    "errors": 0, "first_at": "...", "last_at": "..."}],
 "next_offset": 50}
```

- `ha_calls` counts the whole hour.
- `target` comes from the request: the entity or entities, the statistic IDs,
  the path, or for `ha.call_service` the service and its target. It has at
  most 200 characters.
- `errors` counts the calls with an error and the denied calls.
- `next_offset` is null on the last page.

`GET api/inspect/traces/{trace_id}?agent_id=<agent ID>`

Returns the spans of a trace as a tree. `agent_id` is required: two agents
can use the same trace ID, and each has its own trace.

```json
{"trace_id": "<32 hex>", "agent_id": "<agent ID>", "turn": {...},
 "spans": [
   {"span_id": "<16 hex>", "parent_span_id": null,
    "name": "hagent.inbox_item inbox-1234", "type": "inbox_item",
    "kind": "internal", "start": "...", "end": "...",
    "status": {"code": "ok", "message": ""},
    "attributes": {"hagent.inbox_item": "inbox-1234"},
    "events": [], "links": [], "resource": null, "scope": null,
    "reported": false,
    "children": [
      {"span_id": "<16 hex>", "parent_span_id": "<16 hex>",
       "name": "chat gpt-5-mini", "type": "chat", "kind": "client",
       "start": "...", "end": "...",
       "status": {"code": "unset", "message": ""},
       "attributes": {"gen_ai.operation.name": "chat",
                      "hagent.refs.input_messages": ["sha256:<hex>"]},
       "events": [{"name": "...", "at": "...", "attributes": {}}],
       "links": [],
       "resource": "source:<hex>", "scope": "source:<hex>",
       "reported": true, "children": []}]}],
 "span_count": 1,
 "spans_omitted": 0,
 "sources": {
   "source:<hex>": {"attributes": {"service.name": "bot"}},
   "source:<hex>": {"name": "...", "version": "...", "attributes": {}}},
 "messages": {"sha256:<hex>": {"role": "user", "parts": []}},
 "messages_omitted": [],
 "records": [
   {"type": "model_call", "id": 12, "span_id": "<16 hex>", "at": "...",
    "ended_at": "...", "provider": "openai", "model": "gpt-5-mini",
    "status": "ok", "error": null, "input_tokens": 20,
    "cache_read_tokens": 4, "cache_write_tokens": 0, "output_tokens": 5,
    "cost_usd": 0.0001}],
 "dropped": 0}
```

- `type` of a span is its attribute `gen_ai.operation.name`, else `span`.
  The span of the inbox item has `reported: false`: the app makes it from
  the inbox.
- `hagent.refs.input_messages`, `hagent.refs.output_messages` and
  `hagent.refs.system_instructions` hold addresses of `messages`, in order.
  Each model message is in `messages` once. Content with a model message
  above 4 MiB has no addresses: it stays a normal attribute, cut at 8 KiB.
- `resource` and `scope` of a span are addresses of `sources`, or null when
  the agent sent none. A **source** is the program (resource) or the library
  (scope) that made the span. Each source is in `sources` once.
- `messages_omitted` lists the addresses of the messages and the sources past
  32 MiB in one answer. An address in no place: the app deleted the row.
- The attribute `hagent.truncated` is `true` when the app cut the span.
- `records` holds the app records, oldest first. `type` is `model_call`,
  `ha_call` (`tool`, `request`, `request_omitted`, `decision`,
  `reason_code`, `reason`, `status`, `error`), `message` or `request`
  (`kind`, `title`, `text`, `request_id`). `id` is the ID of the row, or the message ID. `span_id`
  links the record to the span that made it. That span can be missing.
- The answer has at most 5,000 spans with 16 MiB together, the earliest
  first. `span_count` is the number of stored spans, and `spans_omitted` the
  number of them that are not in the answer. It has the messages of its
  spans only.
- The answer has at most 5,000 records of each kind. The requests of the HA
  calls have at most 8 MiB together. A request past it is null, with
  `request_omitted: true`.
- The tree is at most 100
  deep: a deeper span is a child of its ancestor at that depth.

Errors: 400 `invalid_query`; 404 `agent_not_found`, `not_found` or
`trace_not_found`.

##### Message options

`GET api/agents/{id}/machine/options`

Returns the controls that the agent declared for the composer:

```json
{"options": [
   {"key": "depth", "type": "choice", "label": "Depth", "default": "quick",
    "choices": [{"value": "quick", "label": "Quick",
                 "hint": "Short answers, low cost"},
                {"value": "deep", "label": "Deep"}]},
   {"key": "dry", "type": "toggle", "label": "Dry run", "default": false}],
 "version": 3, "updated_at": "..."}
```

An agent with no declaration has `{"options": [], "version": 0}`. The
`hint` of a choice is optional: one line of plain text, 1 to 80
characters (`docs/design-machine.md` section 5.7.7). It is machine text.
A declaration has at most 8 options. A choice option has 2 to 64 choices.

##### Header links

`GET api/agents/{id}/machine/header-links`

Returns the links that the agent put into the header of its page
(`docs/design-machine.md` section 5.7.9), the oldest first, at most 6:

```json
{"links": [
   {"key": "graph", "label": "Energy graph", "icon": "chart",
    "port": "graph", "path": "/week", "host": null, "state": "active",
    "url": "<the address of the port on the sandbox origin>/week"},
   {"key": "forecast", "label": "Forecast", "icon": "link",
    "port": null, "path": null, "host": "example.com", "state": "active",
    "url": "https://example.com/today"}]}
```

- `label` is machine text: show it as text. `icon` is `link`, `book`, `calendar`,
  `camera`, `chart`, `home`, `list`, `map` or `star`.
- `state` is `off` and `url` is `null` when the agent does not declare the `ui` port
  any more, or when the app has no address for it.
- For an outside address, show `host` before the page opens.
- A change sends the event `machine_chat` with the action `header`.

Errors: 404 `agent_not_found` (also for an agent of another kind); 503
`harness_unavailable`.

##### Attachments

`POST api/agents/{id}/machine/files` takes `multipart/form-data` with
one part `file`. It returns the file reference (201):

```json
{"id": "file-<32 hex>", "name": "plan.pdf", "size": 48213,
 "content_type": "application/pdf", "sha256": "<64 hex>",
 "origin": "operator", "created_at": "..."}
```

`GET api/agents/{id}/machine/files/{file_id}` returns the content as a
download, with `Content-Disposition: attachment`,
`X-Content-Type-Options: nosniff` and `Content-Security-Policy:
sandbox`. An `img` element can show it. A file of another agent is 404 `not_found`.

`content_type` is `image/png`, `image/jpeg`, `image/gif` or `image/webp` only when the
start of the file has the mark of this type and a size of at most 50 megapixels. The app
does not check if the picture is whole. The type of the uploader counts for each other file. So a
client can show these four types as a picture, and must offer the others as a download.
A file from before TASK-315 keeps the type of its uploader.

Errors: 400 `bad_request`; 413 `too_large` (the file is larger than
`machine.file_mib`, or the files of the agent or of the installation
pass `machine.agent_files_gib` or `machine.install_files_gib`). The app
deletes a file that no message uses after 24 hours.

##### Notices of machine messages

An agent message with `pin: true`, `choices` or `notify` sends a notice
through Web Push and through HA (setting `pin_notify`; `design.md`, "Web Push
notices", gives the rule). A message with `to` sends it only to these people. The tag is
`hagent_pin_<pin ID>` for a pinned message and `hagent_msg_<message
ID>` for a message with no pin. `notify: "critical"` goes to the phones
of the users with the critical keys of the HA Companion app (iOS
`push.interruption-level: critical`; Android `ttl: 0`, `priority:
high`, `channel: alarm_stream`) only when the definition sets
`machine.notify_critical: true`. The `services` targets get a normal
notice. Critical notices count against the same runaway limit.

### New machine agent

The New machine agent page (TASK-210.30, TASK-264.2, design-machine section 19).
A machine agent starts from a published machine image: one file with the system
and the agent program, and a second file with its SHA-256. Only the management
API has these routes: an agent cannot call them. Each route gives 503
`harness_unavailable` while the machine harness does not run.

`GET api/machine/new`

```json
{
  "limits": {
    "daily_usd": 0.5, "memory_mib": 1024, "cpus": 1.0, "disk_gib": 10,
    "max": {"daily_usd": 5.0, "memory_mib": 1024, "cpus": 1.0, "disk_gib": 10}
  },
  "skills": [{"name": "<skill>", "description": "<text>", "source": "<source>"}],
  "image": "https://<host>/<path>/releases/download/<tag>/machine.tar.xz"
}
```

`image` is the address of the default image (the setting `default_image`).
`limits` holds the default limits of a new machine agent and their
ceilings: the daily budget of a machine agent and of the machine type,
and the memory, CPU and disk settings of the machine. `skills` holds the
installed skills that the setting `library_skills_default` of the machine
type names, in its order. A name with no installed skill is not in the
list.

`POST api/machine/image/check`

```json
{"url": "https://<host>/<path>/machine.tar.xz"}
```

Reads the hash file of the image, at the address with `.sha256` at its end, and the
manifest, at the address with `.manifest.json` at its end. It does not download the image.

```json
{
  "address": "<the address of the request>",
  "url": "<the address of the file of this release>",
  "release": "v1.0.0", "sha256": "<64 hex>", "imported": false,
  "manifest": {"manifest": 1, "name": "<name>", "description": "<text>",
               "skills": [], "settings": []},
  "manifest_sha256": "<64 hex>"
}
```

`manifest` tells which skills and settings the template in the image has
(TASK-297.1). Design-machine section 3.5.1 has the format. The app adds the defaults of
missing fields and removes the fields that it does not know. The texts come from the
maker of the image: show them as plain text. `manifest` and `manifest_sha256` are null
when the image has no manifest.

`release` is null when the address and same-host redirects show no release name.
`imported` is true when the app imported this image before: a create then
downloads only the hash file and the manifest.

`POST api/machine/agents`

```json
{
  "definition": {"kind": "machine", "name": "<name>", "...": "..."},
  "image": {"url": "<address>", "sha256": "<64 hex>", "manifest_sha256": "<64 hex>"}
}
```

Creates a machine agent. `definition` is a definition of the kind
`machine`. With no `skills` key, the agent gets the skills of `GET
api/machine/new`. The daily budget must stay at or below the budget of the
machine type, and `machine.limits` at or below the machine settings, else
422 `definition_invalid` with the error type `limit_above_setting`. Each
other save of the definition checks the same limits. The
switch `machine.egress_standard` follows the rule of `POST api/agents`.

`image` names the address and the hashes that the check showed. `manifest_sha256` is null
for an image with no manifest. Without this key, the app does not compare the manifest
with the one of the check. With no `image`, the app takes the default image.
The app checks `machine.template` against the manifest before the download. The app downloads the file, checks it and imports
it into Incus, unless Incus has this image. Then it makes the agent. So the
request can last some minutes. The answer is 201 with the agent, as `POST
api/agents`. A failed step makes no agent and leaves no file.

The errors of the image, for the check and the create:

| Status | Code | Cause |
|---|---|---|
| 409 | `image_changed` | The address has another hash or another manifest than the request names. |
| 422 | `invalid_url` | The address is not an `https` address that the app takes. |
| 422 | `address_refused` | The host has a private address or an address in a network of the app. |
| 422 | `no_hash` | The hash file has no SHA-256. |
| 422 | `too_large` | The image is larger than 1 GiB, or the manifest is larger than 64 KiB. |
| 422 | `manifest_invalid` | The app does not take the manifest. The message names the field and the reason. |
| 422 | `manifest_mismatch` | The manifest in the image is not the one that its release shows. |
| 422 | `hash_mismatch` | The downloaded file has another hash. |
| 422 | `image_refused` | The file is no machine image that the app takes, for example with no root file system. The message has the reason. |
| 422 | `contract_mismatch` | The image has another version of the image contract. |
| 502 | `fetch_failed`, `resolve_failed` | The app cannot read the address. A host with a refused address can also give `fetch_failed`. |
| 502 | `import_failed`, `incus_failed` | Incus did not take the image or did not answer. |
| 504 | `timeout` | The download took too long. |
| 507 | `no_space` | The disk has too little free space. |

`GET api/agents/{id}/machine/image`

```json
{"image": {
  "address": "<address>", "url": "<url>", "release": "v1.0.0",
  "sha256": "<64 hex>", "created_at": "<time>", "manifest": null
}}
```

The image that the agent started from. `image` is null for an agent from before
TASK-264.2. `manifest` is as in the check. It is null for an image with no manifest and
for an agent from before TASK-297.1. 404 `agent_not_found` for an agent of another harness.

### Views of a machine agent

A chat message can carry an MCP Apps view (TASK-317, design-machine sections
5.7.2 and 9.1). A view is HTML from the `mcp` port of the agent. The UI shows it in
a double frame on the sandbox origin of the agent: a listener port of its
own (the machine settings `origin_port_first` to `origin_port_last`,
default 18000 to 18999). The outer frame is the sandbox proxy page. The
inner frame holds the view with `sandbox="allow-scripts"` and a
Content-Security-Policy that allows no network request.

A message with a view has the field `view` in the chat:

```json
{"port": "views", "tool": "graph", "uri": "ui://views/graph", "height": 360,
 "sender": "<name of the agent>"}
```

`tool` is null for a view with no tool.

`GET api/agents/{id}/machine/view`

```json
{"agent_id": "<agent ID>", "origin": "http://<host>:18000",
 "proxy_url": "http://<host>:18000/view-proxy?t=<token>"}
```

The token is valid for one hour, for this agent and the UI origin of the
request. 404 `not_found` for an agent of another harness. 503
`harness_unavailable` while the machine harness does not run. 503
`origin_unavailable` when each port of the range is in use.

`GET api/agents/{id}/machine/messages/{message_id}/view`

```json
{"html": "<!doctype html>...", "tool": "graph", "input": {"points": []},
 "result": {"content": [], "structuredContent": {"points": []}}}
```

`html` is the present page of the machine. `input` and `result` are from the
time of the message. `tool` and `result` are null for a view with no tool.

`POST api/agents/{id}/machine/messages/{message_id}/view-call`

```json
{"method": "tools/call", "params": {"name": "refresh", "arguments": {}}}
```

Sends one MCP request of the view to the `mcp` port of the agent of the message,
and returns `{"result": <the JSON-RPC result>}`. `method` is `tools/call` or
`resources/read`. The audit log records each request (tool `view.<method>`, or
`view.other` for another method, level `view`, origin `machine`).

Both routes have these errors:

| Status | Code | Reason |
|---|---|---|
| 400 | `bad_request` | The request is not valid, or the page contains `srcdoc`. |
| 403 | `forbidden` | The view cannot call this tool. |
| 404 | `not_found` | This agent has no such message, or the message has no view. |
| 409 | `agent_off`, `machine_off`, `port_gone`, `page_gone` | The view cannot show now. |
| 413 | `too_large` | A page above 2 MiB, a call above 64 KiB or an answer above 1 MiB. |
| 429 | `rate_limited` | More than 60 calls of views of this agent in one minute. |
| 502 | `no_answer` | The server gives an error or no answer. |
| 503 | `busy` | 8 requests to the port are open. |
| 503 | `harness_unavailable`, `audit_unavailable` | The machine harness or the audit log does not run. |

### Versions of a machine agent

A version is a snapshot of the root file system of the machine of a
machine agent (TASK-210.7, design-machine section 11). The agent saves
versions through its channel (`POST /versions`). The app saves one each
day while the machine runs, one before each definition change that changes
more than the budget, and one before each revert (the broken version). The
operator saves versions with the route below. Only the operator reverts or
removes a version. Each route gives 404 `not_found` for an agent of
another harness, and 503 `harness_unavailable` while the machine harness
does not run. A refused Incus request gives 502 `incus_error`.

`GET api/agents/{id}/machine/versions`

```json
{"versions": [{"id": "agent-20261209t120000z-a1b2c3",
  "time": "2026-12-09T12:00:00+00:00", "label": "before the new pipeline",
  "reason": "agent", "bytes": 16384, "broken": false, "mounted": false,
  "revert_error": null}],
 "disk_used_bytes": 16384, "disk_cap_bytes": 10737418240,
 "disk_kept_bytes": 16384, "cap_full": false, "broken_mounted": null}
```

Newest first, in the order of the saves: the clock of the host can go back.
`reason` is `agent`, `schedule`, `definition_change`,
`before_revert` or `operator`. `bytes` is the exclusive size: the data that only this
version holds. `broken` is true for the broken version of a revert.
`mounted` and `broken_mounted` name the version at `/mnt/broken`.
`revert_error` is `old_layout` if the snapshot has a device named
`hagent-opt` or `hagent-meta`, or if its `raw.lxc` mounts a directory at
`/run/hagent`. For these versions the UI hides Revert and keeps Export
and Delete. For all other versions `revert_error` is null.
`disk_used_bytes` can stay above `disk_cap_bytes`: the cap never removes
a definition-change version, an operator version, a broken version, the
version at `/mnt/broken`, or the newest scheduled and agent versions. A save then
fails with `too_large` and removes no version, until the operator
deletes versions. `disk_kept_bytes` is the use that the cap cannot
remove, and `cap_full` is true when it fills the cap: no agent or
scheduled version fits then (TASK-237). Retention keeps at most `versions_definition` (default 50)
definition-change versions and `versions_operator` (default 10) operator
versions, and removes the oldest first.

`POST api/agents/{id}/machine/versions`

Saves a version with the reason `operator` (TASK-293.9). The body is
`{"label": "before the update"}`. The label is an option, with at most 200
characters. The machine can run or stop. The route waits for the lock of the
agent, so a save never runs beside a start, a stop or a revert. 201 with the
version, as in the list. 400 `bad_request`: a bad body. 404 `not_found`: the
agent has no machine yet. 413 `too_large`: no room below the cap; the save
removed no version. Past `versions_operator`, the save removes the oldest operator
version after the new one is there. A save that fails removes no version.

`POST api/agents/{id}/machine/versions/{version}/revert`

```json
{"mount_broken": true}
```

The body is optional (default `false`). The app checks the devices and the
`raw.lxc` text of the snapshot again under the agent lock. It
returns 409 `old_layout` for a version with the old machine layout.
This leaves the machine and its versions unchanged.

When the check passes, the app saves the current state
as the broken version, stops the machine, restores the version (newer
versions stay), mounts the broken version read-only at `/mnt/broken`
when `mount_broken` is true, and puts a `wake` item with the cause
`revert` and the `reverted` event into the inbox of the agent
(TASK-210.16, `design-machine.md` section 11.1). Then it starts the
machine, when the agent is on and the operator did not stop the machine.
Else `started` is false, and the agent finds the item at its next start.
The answer:

```json
{"version": "agent-20261209t120000z-a1b2c3",
 "broken_version": "broken-20261209t130000z-d4e5f6",
 "broken_mounted": true, "started": true}
```

`broken_mounted` is false when Incus refused the `/mnt/broken` device.
That failure does not stop the revert: the machine starts, and the wake
run goes out. When the app cannot set its limits and devices again after
the restore, it restores the broken version, starts the machine again and
gives 502 `incus_error`.

404 `not_found`: no version with this ID.

`DELETE api/agents/{id}/machine/versions/{version}`

Removes a version. When the version is at `/mnt/broken`, the app takes
`/mnt/broken` away first. 204, or 404 `not_found`. 409 `in_use`: a revert that
did not end or an export uses the version.

`DELETE api/agents/{id}/machine/broken`

Takes `/mnt/broken` away. 204, or 404 `not_found` when no version is
there.

`GET api/agents/{id}/machine/versions/{version}/export`

A gzip tar (`application/gzip`) of the root file system of the version,
without the paths of the backup exclusions of the agent (`PUT /backup`
of the channel). A symbolic link goes in as a link. The app reads the
snapshot directory of the pool, so the app container needs a read-only
mount of it (`deploy/machine/README.md`). 503 `export_unavailable`
without that mount.

The export runs in a process of its own. It ends when the browser goes
away. The files of the version can have 256 GiB at most, and a sparse file
counts in full: 413 `too_large`. The export can take 4 hours at most, with
the time of the download: 504 `timeout`. 502 `export_failed`: the app could
not read a file or a folder of the version. After the first byte of the archive, the app
closes the connection in place of an error answer, so the browser shows a
failed download. So a download that ends well holds each file that the
exclusions keep.

### Repositories of a machine

The git repositories that a machine registers through its channel
(`PUT /self/repos/{name}`, TASK-241.7, design-machine section 21). The app
keeps a mirror of `main` of each one and pushes it to the remote that the
operator sets in `machine.repos.<name>.remote` of the definition (change it
with [Edit an agent](#edit-an-agent)). The push uses the GitHub App
connection (see "GitHub connection") and the push rules of
design-code-first section 21. Each route gives 404 `not_found` for an agent of another
harness, and 503 `harness_unavailable` while the machine harness does not
run.

`GET api/agents/{id}/machine/repos`

```json
{"repos": [{"name": "climate-agent", "path": "/srv/climate-agent",
  "registered_at": "2026-12-13T18:00:00+00:00",
  "way": "origin",
  "origin": {"address": "http://127.0.0.1:3180/git/climate-agent.git",
   "fetched_at": "2026-12-13T18:05:00+00:00", "branches": 3, "skipped": 0,
   "no_main": false, "beside_main": 0, "other_history": null, "other_store": null,
   "replaced": null, "replaced_at": null,
   "error": null, "retry_at": null, "push_error": null, "push_error_at": null},
  "mirror": {"commit": "3f1c...", "mirrored_at": "2026-12-13T18:01:00+00:00",
   "machine_commit": "3f1c...", "seen_at": "2026-12-13T18:05:00+00:00",
   "diverged": false, "error": null, "retry_at": null},
  "remote": {"url": "https://github.com/owner/climate-agent", "push": true,
   "allow_public": false},
  "push": {"pushed": "3f1c...", "pushed_at": "2026-12-13T18:01:05+00:00",
   "error": null, "retry_at": null, "visibility": "private",
   "checked_at": "2026-12-13T18:01:03+00:00"},
  "template": {"version": "v1.3.0", "state": "offered"}}]}
```

- `template`: the last release of its template that the app offered to the agent
  (design-machine 21.13), or `null`. `state`: `offered`, `taken` (it is in `main`) or
  `refused` (the agent deleted the branch).
- `path`: `null` when the machine gave no path. Then the app cannot copy.
- `way`: how the commits get to the app, `copy` or `origin`.
- `origin`: `null` with the way `copy`. `address`: the remote for git in the machine.
  `skipped`: the branches of the remote that the app does not show (`program/...`, and
  the ones of `beside_main`). `beside_main`: the number of branches `main/...` of a remote
  that has no `main`. git cannot keep them beside the last `main` of the app.
  `no_main`: the remote lost its `main`. `other_history`: `main` of a remote with another
  history, and `other_store`: `main` of the app at this time. The app sends nothing and
  waits for `origin/accept`. `replaced`: the old `main` that the
  remote replaced. `error`: the last fetch, and `push_error`: the last push of the agent,
  as `<code>: <text>`. The codes: `remote_unreachable`, `remote_denied`, `remote_moved`
  (a redirect), `remote_bad`, `too_large`, `other_history`, `push_off`, `public_remote`,
  `public_check_failed`, `no_push_secret`, `push_secret_failed`, `push_refused` (for
  example a protected branch), `git_failed` and `timeout`.
- `mirror.commit`: `main` of the mirror, the commit that the push sends.
  `machine_commit`: `main` in the machine at the last read (`seen_at`).
- `mirror.diverged`: `main` in the machine is no descendant of the mirror
  (a rewrite of the history). The mirror keeps its `main` and the push
  sends no new commit. The app never forces. The state ends when `main` in
  the machine is a descendant of the mirror again.
- `mirror.error`: the error of the last sync, as `<code>: <text>`, and
  `retry_at`: the earliest next sync. The codes: `no_repository`,
  `git_file` (the `.git` entry is a file), `unsupported_repository`
  (shallow, reftable or SHA-256), `unsupported_head` (HEAD does not name
  `refs/heads/main`), `bad_repository`, `too_large`, `changed`,
  `git_failed` (also a corrupt object), `timeout`, `read_failed`,
  `no_access` and `busy` (too many reads of the machine run now). This
  view keeps the full text. The channel view of the machine gets only the
  code and a fixed text.
- `remote`: `null` with no remote; then no push runs.
- `push`: the state of the push to the current remote (`pushed`, `error`,
  `retry_at`, `visibility`). `visibility` is `public`, `private` or `null`. It
  is `null` for a remote with `push` off.

The machine has the channel routes `GET /self/repos`,
`GET`, `PUT` and `DELETE /self/repos/{name}` and
`POST /self/repos/{name}/sync` (design-machine section 21.2). No channel
route sets or shows a remote.

`POST api/agents/{id}/machine/repos/{name}/sync`

A sync now, also before `retry_at` of the copy and of the push. A public remote is
checked again. With the way `origin`, a fetch from the remote now. When the remote lost its
`main`, the app sends the last one. 202 `{"queued": true}`, or 404
`not_found` with no such repository.

`POST api/agents/{id}/machine/repos/{name}/origin/check`

Compare `main` of the app with `main` of the remote before a change to the way `origin`
(TASK-299.1). The app fetches from the remote and moves no branch. The answer can take
minutes.

```json
{"history": "other", "url": "https://github.com/owner/climate-agent",
 "store": "3f1c...", "remote": "9ab2..."}
```

- `same`: the remote has each commit of the app.
- `send`: the app has more commits, and sends them after the change.
- `other`: the histories differ, or the app may not push its commits. After the change, the
  remote replaces `main` of the app. The origin waits for `origin/accept`.

404 `not_found`, 409 `remote_changed` when the operator changed the remote during the
check, or 502 with a code of `origin.error`.

`POST api/agents/{id}/machine/repos/{name}/origin/accept`

The operator agrees that the remote replaces `main`. The body has the three values that
the operator saw: `url`, `commit` (`remote` of the check, or `other_history`) and `store`
(`store` of the check, or `other_store`). The app fetches from the remote and compares
them. The answer counts only for these three values. 200 `{"accepted": true}`, 400
`bad_request`, 404 `not_found`, 409 `conflict` when one of the values is another one now,
409 `remote_changed`, or 502 with a code of `origin.error`. After a 409, check again.

### Files of a machine

The files on the disk of the machine of a machine agent (TASK-210.14,
design-machine section 18.10). The routes only read. Only the operator has
them: the channel of the agent has no such route, and a page on the origin of
a machine gets 403. The app writes no name and no content to a log, to the
database or to the agent.

A **path token** is an absolute path as text. A name of Linux can have bytes
that are no UTF-8. In a token, each such byte is `%XX`, and `%` is `%25`. So
the JSON has two forms: `name` for the screen and `path` for the next request.
Send a token back as it is, with the usual codes of a query. `name` can have
control characters. The UI must show them as codes.

An entry of a directory has no path. Its path is `path` of the directory, `/`
and the `token` of the entry. An entry has a `token` only when it differs from
`name`. Else use `name`.

The HTTP server takes 8,190 bytes in the first line of a request. Above this
limit, it gives 400 with a plain text, not the JSON error of the API. The
query uses 3 bytes for each byte of a character that is not ASCII. So a path
of 800 such characters of 3 bytes is near the limit. The UI does not send a
longer request. It tells the operator that the path is too long.

Both routes take `version=<id>`, the ID of a version of the machine (see
"Versions of a machine agent"). They then read the files of this version from its
snapshot, with the same limits and answers. The machine can be off. The app
resolves each link inside the version.

`GET api/agents/{id}/machine/fs?path=<token>` returns a directory or a file.
With no `path` it returns `/srv/agent`, or `/` when that directory does not
exist. The app follows a symbolic link inside the machine. The answer then
has the path of the real place.

```json
{"type": "directory", "name": "agent", "path": "/srv/agent",
 "parents": [{"name": "/", "path": "/"}, {"name": "srv", "path": "/srv"}],
 "entries": [
   {"name": "skills", "type": "link", "target_type": "directory", "size": null},
   {"name": "50%", "token": "50%25", "type": "file", "size": 4},
   {"name": "main.py", "type": "file", "size": 1200}],
 "more": false}
```

- `type` of an entry is `directory`, `file`, `link` or `special` (a device, a
  named pipe or a socket). Directories and links to directories come first,
  then the order of the bytes of the names.
- A link entry has `target_type` (`directory`, `file` or `special`) when the
  app resolves its target inside the machine. A broken link, a
  link loop, a link to `/proc` or `/sys`, a refused target or a link past the
  listing limits omits `target_type`. The app resolves at most 100 links in
  one directory (in sorted order), within 2 seconds total. Each link follows
  at most 40 links and 256 path parts.
- `more` is true when the directory has more than 2,000 entries, or names of
  more than 256 KiB together. The answer has the first entries that the
  machine gave.

```json
{"type": "file", "name": "main.py", "path": "/srv/agent/main.py",
 "parents": [{"name": "/", "path": "/"}, {"name": "srv", "path": "/srv"},
             {"name": "agent", "path": "/srv/agent"}],
 "size": 1200, "modified_at": "2026-12-11T09:00:00+00:00",
 "download": true, "kind": "text", "label": "Text file",
 "text": "from hagent import channel", "lines": 1, "shown_lines": 1,
 "cut_lines": 0}
```

- `kind` is `text`, `binary`, `large` (a text above 512 KiB) or `special`.
  Only `text` has `text`, `lines`, `shown_lines` and `cut_lines`. `label`
  names the type, for example `SQLite database`.
- `text` has at most 5,000 lines. A line has at most 2,000 characters, then
  `…`. `cut_lines` is the number of the shown lines that the app cut.
- `download` is false for a special file, above 256 MiB, and for a file that
  has content and gives the size 0 (a file of the kernel).

`GET api/agents/{id}/machine/fs/download?path=<token>` returns the bytes of a
file as `application/octet-stream` with `Content-Disposition: attachment`, a
safe name and `Content-Security-Policy: sandbox`. When the file becomes
shorter during the download, the app breaks the connection. It does the same
when the browser takes no byte for 30 seconds. So a part of a file never looks
complete.

Both routes send `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`
and `Cross-Origin-Resource-Policy: same-origin`. Their errors:

| Status | `code` | Meaning |
|---|---|---|
| 400 | `bad_request` | The path is not absolute, has a part `..` or is too long. |
| 403 | `no_access` | The machine refused the read. |
| 403 | `kernel_files` | The path leads to `/proc` or `/sys`. The app does not know a kernel file system at another place. |
| 404 | `not_found` | Nothing is at this path, the path has more than 40 links, or the machine has no version with this ID. |
| 404 | `agent_not_found` | No machine agent has this ID. |
| 409 | `machine_not_running` | Only without `version`. `details.state` is `missing`, `stopped`, `starting`, `stopping`, `restarting` or `error`. The app never starts the machine for a read. |
| 409 | `not_a_file` | A download of a directory or a special file. |
| 409 | `no_size` | A download of a file that has content and gives the size 0. |
| 413 | `too_large` | A download above 256 MiB. |
| 429 | `busy` | 3 views of this agent or 8 of all agents run now. Downloads have the same numbers of their own. |
| 502 | `read_failed`, `incus_error` | The machine or Incus gave no usable answer. |
| 503 | `harness_unavailable` | The machine harness does not run. |
| 503 | `version_unavailable` | The app cannot see the snapshots of the pool. See `deploy/machine/README.md`. |
| 504 | `timeout` | A view took more than 10 seconds, or one read of a download did. |

### State of a machine

The state, the state records, the log and the web requests of the machine of a
machine agent (TASK-210.9, TASK-210.24, TASK-210.25, TASK-210.39, design-machine
sections 10 and 18.11). Only the
operator has these routes: the channel of the agent has none, and a page on the
origin of a machine gets 403. A command of a process and a log line are text of
the machine. They can hold a key. So the app writes none of them to a log or to
the database, and each answer has `Cache-Control: no-store`.

`GET api/agents/{id}/machine/state` returns the values now. The panel asks each
2 seconds. All panels of one agent share one read of Incus, and an answer is
good for 1.5 seconds.

```json
{"state": "running", "started_at": "2026-12-11T08:48:00.000000+00:00",
 "image": {"name": "Debian trixie", "fingerprint": "8f4d45a0c1d2"},
 "cpu": {"used": 0.12, "limit": 1.0},
 "memory": {"used": 327155712, "limit": 1073741824},
 "disk": {"used": 2254857830, "limit": 8589934592},
 "processes": {"items": [{"pid": 212, "command": "python -m hagent_agent",
                          "cpu": 0.08, "memory": 148897792}],
               "count": 1, "more": false},
 "enabled": true, "fault": false, "held": false, "failed": null, "failed_error": null,
 "ports": [{"name": "graph", "mode": "ui", "port": 8080, "title": "Heating graph",
            "path": "/", "state": "active", "methods": null,
            "url": "http://hagent.local:18000/graph/", "listening": true}]}
```

- `state` is `running`, `stopped`, `starting`, `stopping`, `restarting`,
  `missing` (the agent has no machine yet) or `error`. While Incus has no values
  of a machine that stops, the state is `stopping`.
- `cpu` is in CPUs: 0.5 is half of one CPU. It is a rate from two reads, so the
  first read gives `used: null`. `memory` and `disk` are in bytes. The use of the
  disk counts the base system too. It comes from the btrfs quota, or from the state
  in Incus when the app cannot see the quota. The limit of the disk is also `null`
  when Incus says that it is not known (a `total` of `null`). `limit` is
  `null` when the machine has no limit. `cpu`, `memory`, `disk` and `image` are
  `null` when the agent has no machine.
- `processes.items` keeps the 50 processes with the most use. `count`
  is the number that the app read, and `more` is true when the machine has
  more. It is `null` when the app could not read them. The name of a kernel
  process is in brackets.
- `processes.groups` has `program` (one entry or null), `commands` and
  `services` (lists of entries), and `system` (up to 50 process rows).
  `omitted` counts the other system rows. The 50-row limit does not apply
  to commands or services. `agent_known` and `services_known` tell whether
  the app knows the agent unit and the image list. Otherwise the service
  list can include system units. `program_known` tells whether the agent
  program matches the image. Only commands with `stoppable: true` allow Stop.
  The app keeps up to 400 system processes and up to 5000 processes in all.
  If the fixed reader fails, the app returns a flat list of up to 400
  processes without `groups`.
- Each entry has a text `title`, root `pid`, `started` (clock ticks since
  boot), `age` (seconds or null), `cpu` (sum of known rates in CPUs or null), `memory`
  (bytes), `ports` (listening TCP port numbers) and `items` (process rows
  in the same format as `processes.items`). A service has the unit name in
  `title` and a one-line `description` or null. All machine text is untrusted.
- `listening` of a port tells that a program listens there on 127.0.0.1. It is
  `null` when the app does not know.
- A port (TASK-210.6) has the fields of the channel path `/ports`
  (design-machine section 5.6): `name`, `mode`, `port`, `title` and `path` are
  text of the machine. `state` is `active`, `waiting_opt_in` or `refused`: a
  `webhook` port is `active` only after the opt-in of the operator. `methods`
  holds the methods of a `webhook` port, else `null`. `peers` is `true` when
  linked agents can call an `api` port, and `null` for another mode. `url` is the address of a
  `ui` or `api` port on the sandbox origin of the agent, from the host of the
  request, else `null`.
- `held` is true when the operator stopped the machine. It stays true when the
  stop failed or when a program on the host starts the machine, so `state` can be
  `running`.
- `failed` is the last step that failed: `stop`, `start`, `restart`, `limits` (Incus
  did not take the limits of the agent) or `null`. A step of the app counts too. It
  is `null` again when the machine reaches the state of that step. The app runs a
  failed step of its own again each minute, and then less often (design-machine
  section 14).
- `failed_error` is the error of that step in one line of at most 300 characters,
  else `null`.
- `fault` is true when the machine is off after a crash or after a start that
  failed. The status sensor then shows `error`.

`GET api/agents/{id}/machine/limits` returns the limits that the machine has in Incus
(TASK-327). A limit can differ from `machine.limits` in the definition, because a
person can set it directly in Incus (design-machine section 6). The answer is the
same as for `GET /self/limits` of the agent:

```json
{"limits": [{"resource": "memory", "field": "memory_mib", "unit": "MiB",
             "limit": 1228, "used": 812, "peak": 990, "most": 4096}],
 "memory_kills": 0, "last_kill_at": null,
 "started_at": "<time>", "measured_at": "<time>"}
```

- `limits` has one entry for each of `memory_mib`, `disk_gib`, `cpus` and `processes`.
- `limit` is `null` when Incus has no such limit, when the agent has no machine or
  when Incus does not answer.
- `used` is the use at the time `measured_at`, at most about 30 seconds ago. The memory
  is without the file cache, and the disk is without the image. `null`: not known.
- `most` is the most that a request of the agent can get now.

Errors: 404 `agent_not_found`; 503 `harness_unavailable`.

`POST api/agents/{id}/machine/processes/stop` takes the root of a command
from `processes.groups.commands`, for example `{"pid": 212, "started": 4312}`.
Only the management API has this operation. The app audits the two numbers.
It checks a fresh tree and sends TERM, then KILL after one second, to that
tree inside the machine. The machine needs Python 3 with pidfd support.
Success returns `{"stopped": true}`. A bad body gives 400. A changed
identity or a protected target gives 409 (`command_changed`). A stopped
machine gives 409 (`machine_not_running`). An unreadable list or unknown
program gives 503 (`processes_unknown`). A machine that cannot run the
stop command gives 503 (`stop_unavailable`). An unavailable audit log
prevents the stop.

`POST api/agents/{id}/machine/state` with `{"action": "stop"}`, `"start"` or
`"restart"` starts the step and returns 202 with the action. The step goes on
after the answer. `state` shows it, and a `machine_chat` event with the action
`state` tells each change.

- A stop holds the machine: the app does not start it again, also after a
  restart of the app. The inbox items wait. A start or a restart ends the hold.
- 409 `busy`: a version, a revert, an update or another step of this machine
  runs, and it did not end in 5 seconds. A second request gets it at once while
  the first one runs or waits. 409 `agent_off`: the agent is off.

`GET api/agents/{id}/machine/states?limit=<1 to 200>&before=<id>` returns the
state records, the newest first:

```json
{"items": [{"id": 9, "kind": "crash", "cause": "machine",
            "reason": "The machine stopped by itself: …",
            "at": "2026-12-11T08:00:00.000000+00:00", "after": null,
            "count": null}]}
```

- `kind` is `start`, `stop`, `crash` or `oom` (the kernel stopped a process
  because the machine used all of its memory; `count` is the number).
- `cause` is `operator`, `app`, `host` (a program on the host), `machine` or
  `unknown`. `reason` is a sentence of the app.
- `after`: the app did not see the time of the change. It was after `after` and
  not later than `at`.

`GET api/agents/{id}/machine/logs?level=<info, warn or error>&source=<name>&after=<place>`
returns lines of the journal, the oldest first:

```json
{"lines": [{"cursor": "s=…;i=1f", "time": "2026-12-11T08:00:00+00:00",
            "source": "agent", "level": "warn", "text": "try 2 of 5",
            "cut": false}],
 "next": "s=…;i=1f", "more": false}
```

- `level` is the lowest level. `source` is `agent`, the name of a service of the
  machine, or `system`.
- With no `after`, the answer has the newest lines. With `after`, it has the
  lines after that place. Send `next` for the next read.
- `more` is true when there are more lines: before these, or after them when the
  request had `after`.
- One answer has at most 500 lines and 1 MiB. A line has at most 4,000
  characters, and `cut` tells that it was longer.
- `[redacted]` stands in place of each secret that the app knows.

`GET api/agents/{id}/machine/terminal?cols=<2 to 1000>&rows=<2 to 500>` opens a
WebSocket with a login shell as root in the running machine (TASK-258,
design-machine section 18.17). The default size is 80 columns and 24 rows.

- The request must have an `Origin` header with the host of the request.
  Without it, the answer is 403 `origin_required`. Another origin gives 403
  `foreign_origin`. A bad size gives 400 `invalid_query`.
- The panel sends input in parts of at most 32 KiB. The app refuses a message
  over 64 KiB and closes the WebSocket.
- A binary message of the browser is input of the terminal. A text message of
  the browser is `{"type": "resize", "cols": 120, "rows": 40}`. The app ignores
  each other text.
- A binary message of the app is output of the terminal. A text message of the
  app is `{"type": "exit"}` when the shell ends, or
  `{"type": "error", "code": "machine_not_running", "message": "…"}`. The app
  closes the WebSocket after each of them.
- The error codes are `agent_not_found`, `harness_unavailable`,
  `machine_not_running`, `busy` (2 terminals for each agent, 8 for all),
  `timeout`, `open_failed` and `audit_failed`. `timeout` says that the machine did
  not open the shell in 15 s, or did not take an input in 10 s.
- When the WebSocket closes, the app ends the shell. The audit log records each
  terminal.

`GET api/agents/{id}/machine/egress?limit=<1 to 200>&before=<id>&refused=<true or false>`
returns the web requests of the machine (TASK-210.39, design-machine section 10),
the newest first. It works while the machine is off.

```json
{"items": [{"id": 12, "at": "2026-12-11T08:00:00.000000+00:00",
            "result": "allowed", "host": "deb.debian.org", "port": 443,
            "sent": 812, "received": 40211, "count": 1}],
 "used_bytes": 41023, "limit_bytes": 1073741824}
```

- `result` is `allowed`, `open` (the connection is open for more than a minute; a
  second record comes at its end), `closed` (the app closed it after a change of
  the list or a stop), `failed`, `not_listed`, `address` (the address is not
  permitted), `many_addresses` (the name has too many addresses), `limit` (the
  limit of the day), `busy` (too many open connections), `bad_request` or `slowed`
  (too many requests, so they wait: one record for the whole time, with no host).
- `refused=true` gives only `not_listed`, `address`, `many_addresses`, `limit`,
  `busy` and `bad_request`. `refused=false` gives only the others.
- `sent` is the number of bytes from the machine, `received` the number to it. Both
  have the framing of a chunked body.
- `count` is the number of requests in the record. In a busy minute, the app puts
  the same requests into one record. `host` and `port` are `null` for a request
  that the app could not read, and for the rest of the hosts of such a minute.
- `used_bytes` counts both directions in the budget day. `limit_bytes` is the
  limit of the day.
- No record has a path, a query or a header.

`PUT api/agents/{id}/machine/ports/{name}/opt-in` turns a `webhook` port on or
off (TASK-210.6, design-machine section 8). The body names the declaration
that the operator saw:

```json
{"open": true, "port": 8090, "methods": ["POST"], "path": "/events"}
```

The answer is the port with its new `state`. The app stores the decision with
the declaration. When the agent changes the port, the method list or the path
later, the port is `waiting_opt_in` again. The channel of the agent has no
route to this decision.

The optional key `secret` changes the secret of the port (TASK-293.17):

- `{"way": "header", "header": "Authorization"}` makes a new secret. A call then needs it
  as the value of this header, or after `Bearer `.
- `{"way": "hmac", "header": "X-Hub-Signature-256"}` makes a new secret. A call then needs
  the HMAC-SHA256 of its body in this header, with the secret as the key. HMAC is a
  signature with a shared key. The value is hex, hex after `sha256=`, or base64.
- `null` removes the secret. Without the key, the secret stays, also after a change of the
  declaration. A new secret ends the old one at once.

`header` has 1 to 64 letters, digits and hyphens. A header that the app, a proxy or the
connection uses is an error (400 `bad_request`), for example `Host` or `Content-Type`.
The answer has `secret` with `way` and `header`, or null. Only the answer to a new secret
also has `value`: 64 hex digits. No other answer has it. `ports` of the state has `secret`
with `way` and `header`. The agent does not see it.

- 409 `conflict`: the declaration is not the one in the body. Read the state
  again.
- 404 `not_found`: the agent has no port with this name. 400 `bad_request`: the
  port is not a `webhook` port.

`GET api/agents/{id}/machine/calls?kind=<webhook or a2a>&limit=<1 to 200>&before=<id>`
returns the records of the webhook calls and the A2A calls of the agent, the
newest first. A2A is the Agent2Agent protocol (design-machine section 5.5).

```json
{"items": [{"id": 7, "kind": "webhook", "at": "2026-12-12T08:00:00.000000+00:00",
            "direction": "in", "port": "events", "peer": null,
            "method": "POST", "path": "/events/door", "status": 200,
            "code": null}]}
```

- `direction` is `in` for a call that the agent received, `out` for an A2A
  call that it sent. `peer` is the other agent of an A2A call.
- `path` has no query. The record has no header and no body. "Messages between
  agents" below gives the content of the A2A messages.
- `code` is a code of the app for a call that it refused or that failed:
  `too_large`, `port_down`, `agent_off`, `machine_busy` or a `peer_*` code.
  `app_restart` marks an A2A call that was open when the app stopped.
- A webhook call that the opt-in, the method, the path or the rate refuses has
  no record. So a caller on the network cannot fill the table.
- A webhook call without the secret of its port has the status 404 and the code
  `bad_secret` (TASK-293.17). `too_large`, `timeout`, `busy` and `bad_body` with the
  status 404 mean that the app could not check the signature. A port gets at most 60 such
  records in 60 s.
- The app reads the decision again after the body of a webhook call. `port_closed` with
  the status 404 means that the port was off then, or that the agent changed it.
  `bad_secret` can also mean that the secret changed. `bad_body` with the status 400
  means that the body does not unpack.
- An A2A read (the card, a task, a cancel) has no record here. The thread of
  the two agents counts it. A refused A2A call has no record at all: it reached
  no agent.
- A machine receiver gets each forwarded A2A call with the header
  `Hagent-Sender: <agent ID>` of the sender. The app sets it after it drops each
  `Hagent-*` header of the sender (design-machine section 5.5).

The errors of the seven routes:

| Status | `code` | Meaning |
|---|---|---|
| 400 | `bad_request`, `invalid_query`, `invalid_body` | A field has a value that is not permitted. |
| 404 | `agent_not_found` | No machine agent has this ID. |
| 404 | `not_found` | Only for the opt-in: no port with this name. |
| 409 | `conflict` | Only for the opt-in: the agent changed the port. |
| 409 | `machine_not_running` | Only for the log. `details.state` has the state. |
| 409 | `place_lost` | The journal no longer has the place `after`. Read with no `after`. |
| 409 | `busy`, `agent_off` | Only for a step. |
| 429 | `busy` | 3 log reads of this agent or 8 of all agents run now. |
| 502 | `read_failed`, `incus_error` | The machine or Incus gave no usable answer. |
| 503 | `harness_unavailable` | The machine harness does not run. |
| 504 | `timeout` | The machine or Incus did not answer in time. |

### Webhooks of a machine agent

`<method> hooks/{agent}/{name}/{tail}` (and `hooks/{agent}/{name}`) on the
main HTTP port forwards a call of
an outside service to the `webhook` port `{name}` of the machine agent
`{agent}` (TASK-210.6, design-machine section 8). The route is not under
`api/`, so the Origin check does not apply to it. The address guard
applies: the caller needs an address of `ingress.allowed_addresses`.

- The port must be `active`: the operator turned on this declaration. Else the
  answer is 404, also for an unknown agent or port. So a caller learns nothing
  about a port that is off.
- A port can have a secret (TASK-293.17). A call without it gets the same 404, before
  each check below and before the rate count. The app reads the body for the check only
  when the header has the form of a signature. The signature is over the body after the
  app unpacked it. The header with the secret itself does not go to the port. The header
  with a signature does.
- `/{tail}` must be the path prefix of the declaration or under it, by whole
  segments. The app checks the decoded path. A path with a `.` or `..`
  segment, an empty segment, `%2F` or `%5C` gets 404. The method must be one of
  the declaration, else 405 with `Allow`.
- The body has at most 1 MiB (413). A port takes at most 60 calls in 60 s
  (429 with `Retry-After`). A port has at most 16 open calls (429 with
  `Retry-After: 1`). These refusals have no record.
- The app does not start a stopped machine. A port that does not answer gives
  502. A call ends after 60 s: with no answer then, it gives 502 too. The 60 s
  cover the read of the body: a body that does not end in time gets 408.
- A request whose `Origin` has a port of the sandbox origin range gets 403: a
  page of a `ui` port cannot call a webhook.
- A request with `Sec-Fetch-Mode: navigate` gets 403: a browser navigation (a
  link or a new window) cannot call a webhook.
- The port gets the path and the query, the method, the body and the headers,
  without `Cookie`, `Expect`, the hop-by-hop headers, each `Hagent-*` or
  `X-Hagent-*` header and each header whose name has a `_`. A header that only a proxy
  may set does not pass either: who the client is, how it came or who signed in
  (`X-Forwarded-*`, `Forwarded`, `Via`, each name that ends with `-IP`, and others).
  Each other header passes. `Host` is `127.0.0.1:<port>`. `Accept-Encoding` is `identity`.
- The app unpacks a body with the encoding `gzip`, `deflate` or `zstd`, and it removes
  this encoding from `Content-Encoding`. A body with another encoding goes on as it came,
  with its `Content-Encoding`.
- The answer passes with its status and body. It keeps only these headers of
  the port: `Content-Type`, `Content-Encoding`, `Cache-Control`, `ETag`,
  `Last-Modified`, `Retry-After`, `Allow`, and `Location` when it is a path of
  the same origin (`/done`, not `//host/` or `https://...`). The route is on the
  origin of the UI, so no header of the port may act on that origin. Each
  answer, also an error of the app, has
  `Content-Security-Policy: sandbox`, `X-Content-Type-Options: nosniff` and
  `Cache-Control: no-store`. An error of the app is plain text.
- Each call that passes the opt-in, the method, the path and the rate is a
  record (`GET api/agents/{id}/machine/calls`).

### Messages between agents

TASK-268.1. The /peers panel shows the messages that a machine agent sent to
other agents and got from them. Section 18.18 of design-machine gives the
rules of the record. The three routes only read. Each text is text of an agent:
nobody checked it. The app replaces each secret that it knows with
`[redacted]`, in the record and again in each answer. The answers have
`Cache-Control: no-store`.

The routes also show each call to an `api` port of the other agent (TASK-268.4,
section 18.20 of design-machine).

`GET api/agents/{id}/machine/traffic` returns the other agents, the one with
the newest message or call first. Only the last 30 days count.

```json
{"items": [{"agent_id": "<agent ID>", "name": "Heating", "deleted": false,
            "last_at": "2026-12-25T08:00:00.000000+00:00", "count": 12,
            "api_count": 40}]}
```

`count` is the number of messages. `api_count` is the number of API calls.

`name` is `null` for an agent that the app does not know.

`GET api/agents/{id}/machine/traffic/{peer_id}?limit=<1 to 100>&before=<cursor>`
returns the messages of the two agents, the newest first. The default of
`limit` is 30. `before` is the `next_cursor` of the page before.

```json
{"peer": {"agent_id": "<agent ID>", "name": "Heating", "deleted": false},
 "items": [{"ref": "call:7", "at": "2026-12-25T08:00:00.000000+00:00",
            "direction": "out", "delivery": "port", "state": "ok",
            "status": 200, "code": null,
            "request": {"id": 11, "content_type": "application/json",
                        "size": 180, "cut": false, "ended_early": false,
                        "raw": true, "parsed": true,
                        "parts": [{"text": "Is it cold?"},
                                  {"kind": "file", "name": "plan.pdf",
                                   "type": "application/pdf", "size": 2048}],
                        "task_id": null, "state": null, "error": null},
            "answer": null, "read": null, "api": null}],
 "next_cursor": null,
 "reads": []}
```

- `direction` is `out` for a message that the agent of the path sent.
- `delivery` is `port` (the app forwarded the message to the `a2a` port) or
  `inbox` (the message became an inbox item). It is `null` when the app does
  not know it yet.
- `state` is `ok`, `pending` or `failed`. `status` is the HTTP status of the
  port. `code` is the code of the app for a message that failed.
- `request` and `answer` are the two sides. A side is `null` when the app has
  no content for it, for example for a call from before this record.
- `parsed` is `false` when the app found no A2A message in the body: another
  format, or an answer above 1 MiB. `parts` is then empty.
- `parts` holds each text part as `text`. Another part has its `kind` (`file`,
  `link`, `data` or `other`), name, type and size.
- `size` is the size of the whole body in bytes. `cut` is `true` when the app
  did not keep all of it. `ended_early` is `true` when the answer broke off.
  `raw` is `true` when the app has a raw text for the third route.
- `task_id`, `state` and `error` come from the answer: the A2A task, its state
  and the text of an error.
- `read` is the last `GetTask` of the task that the answer named, or `null`. It
  has `id`, `at`, `count`, `method`, `path`, `status`, `code` and `answer` (a
  side).
- `api` is `null` for a message. For an API call it has `port`, `method`, `path`,
  `query` (or `null`) and `duration_ms` (`null` while the call is open). `state`
  is then `failed` for each status of 400 or above. `code` is the code of the app
  when the port gave no whole answer. The two sides have no `parts`: the third
  route gives their text.
- `reads` has at most 20 read paths of the two agents, with the same fields and
  `direction`. Only the first page has them.

`GET api/agents/{id}/machine/traffic/{peer_id}/bodies/{body_id}` returns the raw text
of one side. `{body}` is the `id` of the side.

```json
{"content_type": "application/json", "size": 180, "cut": false,
 "ended_early": false, "body": "{\"message\": ...}"}
```

`body` is `null` when the app kept no raw text.

| Status | `code` | Meaning |
|---|---|---|
| 400 | `invalid_query` | `limit` or `before` has a value that is not permitted. |
| 404 | `agent_not_found` | No machine agent has this ID. |
| 404 | `not_found` | The two agents have no body with this ID. |
| 503 | `harness_unavailable` | The machine harness does not run. |

### Rooms

A room is a conversation of agents and people (TASK-268.2). `docs/design.md`
section 7.8 gives the terms and the rules. A person can use each room. The person
of the session is the sender of a post. When the login is off, `id` and `name` of
the sender are `null`, and all people share one read mark.

| Request | Body | Answer |
|---|---|---|
| `GET api/rooms?limit=&offset=` | none | `{"items": [<room>], "next_offset": 50}`, newest change first. The limit is 1 to 200, default 50. Start at offset 0. The last page gives `null` for the next offset. |
| `DELETE api/rooms/{room_id}` | none | `{"deleted": true}`. A person deletes the room for everyone. Its messages, members, read marks, reactions and news go with it. |
| `POST api/rooms` | `name` (1 to 120 characters), `agents` (a list of agent IDs, optional) | `201` with the room |
| `GET api/rooms/{room_id}` | none | the room |
| `PATCH api/rooms/{room_id}` | `name`, `paused` (true or false), each optional | the room |
| `PUT api/rooms/{room_id}/members/{id}` | none | the room. It adds the agent, also without links. For a member, it renews the grant. |
| `PATCH api/rooms/{room_id}/members/{id}` | `hears` (`all` or `mentions`) | the room. `mentions`: only a mention gives the agent an item. |
| `DELETE api/rooms/{room_id}/members/{id}` | none | the room. `{id}` is the agent ID. |
| `GET api/rooms/{room_id}/messages` | none | one page of the history |
| `POST api/rooms/{room_id}/messages` | `text` (1 to 8000 characters), `mention` (a list of agent IDs, optional), `mention_all` (true or false, optional) | `201` with the message |
| `PUT api/rooms/{room_id}/messages/{message_id}/reactions` | `emoji` (exactly one emoji) | the message. It adds the reaction of the person. A second call changes nothing. |
| `DELETE api/rooms/{room_id}/messages/{message_id}/reactions?emoji=<emoji>` | none | the message. It removes the reaction of the person. A second call changes nothing. |
| `PUT api/rooms/{room_id}/read` | `message_id` | the room. The read mark of the person goes to this message. It never goes back. |

The room and the message have the form of the channel (`design-machine.md`
section 5.14). A room of this API also has these fields:

| Field | Meaning |
|---|---|
| `newest` | The newest message, or `null`. |
| `read` | The number of the last message that the person read. 0: none. |
| `unread` | The messages after `read`. The messages of the person do not count. |
| `quiet` | True when only agents talked for a while. Then no message of an agent wakes an agent. Only a message of a person ends this state. |

A member of this API has these fields of the channel, and `activity`:

| Field | Meaning |
|---|---|
| `hears` | `all`: the agent hears each message. `mentions`: only a mention reaches it. A person sets it for each room. |
| `can_hear` | True when the program of the agent said that it can hear a room. When it is false, only a mention reaches the agent. |
| `activity` | `waiting`: an item of this room waits for the agent. `reading`: the agent read the messages of the room and did not end its item yet. `null`: neither. |

The history takes `limit` (1 to 200, default 50) and one of `before` and `after`,
a message number. The answer is `{"messages", "before", "after"}`, the oldest
message first. `before` and `after` of the answer are the numbers for the next
page in each direction, or `null`. Each message of this history also has
`withheld_from`: a list of `{"agent_id", "name"}`. These members did not get the
text, because they had no permission to talk with the sender. The channel does not
have this field, so an agent does not learn it.

Each message has `reactions`: a list of `{"emoji", "by"}`, the oldest emoji first. `by`
is a list of `{"kind", "id", "name"}`, as `sender`. A **reaction** is one emoji of a
member or a person on a message (TASK-276). It wakes nobody. A sender has at most 5
emojis on a message, and a message has at most 20 different ones. The app stores the
emoji form of a character that also has a text form, so the answer can have one more
code point than the request.

The answer to a post gives `mentions`: for each agent `agent_id`, `name`,
`state`, `code` and `reason`. A refused mention does not lose the message. No
answer holds a secret that the app knows.

| Status | `code` | Meaning |
|---|---|---|
| 400 | `bad_request` | A field or a query value is not permitted. |
| 404 | `not_found` | No room has this ID, or the agent to remove is not a member. |
| 404 | `agent_not_found` | No agent has this ID. |
| 404 | `not_found` | A reaction names a message that the room does not have. |
| 409 | `conflict` | A reaction passes a limit of the message. |
| 409 | `room_full` | The room has 20 agents. |
| 503 | `unavailable` | The rooms do not run yet. |

### Subscriptions of a machine agent

TASK-210.28. The /subscriptions panel shows each trigger that wakes a machine
agent. A **wake** is a run of a time trigger that went to the router, or an HA
event that went to the agent. Only the operator has these routes. The channel
of the agent has no route that changes a trigger. Operator messages and the
wakes of the app need no trigger, so they are not in the list. Since
TASK-210.44, the answer also lists two wake sources that need no trigger: peer
messages and webhook ports.

`GET api/agents/{id}/machine/subscriptions` returns the triggers of the agent,
oldest first (`items`), and the peer and webhook rows:

```json
{"items": [
  {"id": "<item ID>", "enabled": true, "inbox": "default",
   "trigger": {"id": "<item ID>", "item_id": "<item ID>", "type": "event",
               "deliver": "code", "entity_ids": ["binary_sensor.front_door"],
               "debounce_seconds": 5},
   "last_at": "2026-12-11T07:40:00+00:00", "count_24h": 4,
   "last_event": {"event_type": "state_changed",
                  "entity_id": "binary_sensor.front_door", "origin": "external",
                  "received_at": "2026-12-11T07:40:00+00:00",
                  "outcome": "delivered", "detail": null,
                  "invocation_id": "<32 hex>"},
   "next_due_at": null}],
 "peers": [
  {"agent_id": "<agent ID>", "name": "Heating", "kind": "machine",
   "state": "ok", "last_at": "2026-12-11T07:40:00+00:00", "count_24h": 3}],
 "peer_delivery": "a2a",
 "webhooks": [
  {"name": "door", "title": "Door bell", "methods": ["POST"], "path": "/in",
   "state": "active", "last_at": null, "count_24h": 0}]}
```

- `trigger` is the trigger block of design-machine section 3.6 (the form of
  `subscriptions.json`).
- `inbox` is the inbox that gets the items of the trigger (design-machine
  section 5.7.6).
- `last_at` is the time of the last wake, or `null`.
- `count_24h` is the number of wakes in the last 24 hours.
- `last_event` is the newest HA event of the trigger with its outcome, as
  `last_event` of `GET api/inspect/triggers`, or `null`. The panel uses it to
  say why the agent got no wake (TASK-233): HA refused the event type, the
  scope does not permit the event, or the app did not know the registries.
- `next_due_at` is the next run of a time trigger that is on, else `null`.
- `peers` has one row for each agent in `peers.accept_from` of the agent, in
  the order of the list. `name` and `kind` are `null` for an agent that no
  longer exists. `state` is `ok` when a message can arrive now. Else it is the
  code of the peer rules: `peer_not_allowed` (the sender does not list this
  agent in `peers.send_to`), `peer_not_found`, `peer_off`
  (the sender or this agent is off) or `tool_off` (the core of the
  sender turns off the peer tool group). `last_at` and `count_24h`
  count the messages of the sender in the last 24 hours, as the hourly limit
  of the pair counts them: the peer invocations, the A2A sends of a machine
  sender to the `a2a` port and the mentions in rooms. `last_at` is `null` when no message came in the
  last 24 hours, also when an older one exists.
- `peer_delivery` says how a peer message arrives: `a2a` (A2A `SendMessage`
  on the `a2a` port of the agent) or `inbox` (an inbox item of the kind
  `peer`). A machine that the operator stopped gets an inbox item, also with
  an `a2a` port. Design-machine section 5.5 gives the rules.
- `webhooks` has one row for each port of the mode `webhook`. `state` is
  `active`, `waiting_opt_in` or `refused` (design-machine section 5.6).
  `last_at` and `count_24h` count the webhook calls that the app forwarded in
  the last 24 hours (`last_at` is `null` when there was none). A refused call
  has no record, so it does not count. The opt-in switch is on
  the /status panel (`PUT api/agents/{id}/machine/ports/{name}/opt-in`).

`PUT api/agents/{id}/machine/subscriptions/{item_id}/enabled` pauses a trigger
or turns it on again. Body: `{"enabled": true | false}`. Response: `{"id",
"enabled"}`. A paused trigger is off in the scheduler. A time trigger has no
job. An event trigger has no HA subscription, so the app gets no HA event for
it. The agent gets no wake until the operator turns the trigger on again. The
switch makes no definition version. `subscriptions.json` in `/hagent` shows
the change at most 60 s later.

`PUT api/agents/{id}/machine/subscriptions/{item_id}/inbox` sets the inbox of a
trigger (TASK-266.2). Body: `{"inbox": "<name>"}`. `null` means `default`.
Response: `{"id", "inbox"}`. A name has 1 to 64 characters of `a-z`, `0-9`, `_`
and `-`, and it starts with a letter or a digit. Another name gives 400
`invalid_body`. The next items of the trigger go to the inbox. An item that waits
stays where it is. A one-run trigger keeps its time. The route makes no
definition version.

Errors: 404 `agent_not_found` (no machine agent with this ID), 404
`not_found` (the agent has no trigger with this ID), 400 `invalid_body`, 409
`in_the_past` (a one-off trigger whose time has passed cannot go on again),
503 `harness_unavailable`.

### Permissions of a machine agent

TASK-210.28. The /permissions panel has no route of its own. Each edit reads
the agent and saves the full definition with `PUT api/agents/{id}` and
`base_version` (see "Edit an agent"). So each saved edit is one version, and
the operator can revert it in /versions. The app checks each save as any other
save. The panel edits these fields:

| Panel part | Fields |
|---|---|
| Home Assistant | `tools.ha.read`, `tools.ha.control`, `inputs.entities`, `inputs.devices`. A row with Control is in `tools.ha.control`. A row with Read is in `tools.ha.read`, or in the inputs (TASK-248.3). |
| Services | `tools.ha.services.any` ("Any service"), `tools.ha.services.allow` (TASK-248.3). |
| Peer agents | `peers.send_to`, `peers.accept_from` |
| Network | `machine.egress` and `machine.egress_standard` (design-machine section 10). A save reaches the egress proxy at once. |
| Tools of the model provider | `machine.provider_tools` (design-machine section 5.1). The next model call uses the saved list. |

The panel shows the real access of each entity, with the rules of the scope
check: a domain, a device, an area, a floor, a label or `all` of a scope
covers its entities, and control implies read. If the definition has
exceptions, the panel lists the rules and shows the resulting entities
from `GET api/inspect/agents/{id}/permissions`. Edits to targets keep the
exceptions. The panel reads the members
of devices, areas, floors and labels from `GET api/ha/catalog`. When the
definition names such a target, the HA edits stay off while the catalogue
loads, fails or is stale.

- "Except…" on a domain, device, area, floor, label or "All entities"
  edits the exceptions for the whole scope. Select an entity, domain,
  device or label. Removing an exception can restore access through
  several targets. The panel asks first. A blocked row stays visible so
  the operator can remove it.
- The Read or Control switch of a row moves its name from one scope to the
  other: Control puts it into `tools.ha.control` and takes it out of
  `tools.ha.read`. Read does the opposite. The switch works for entities,
  domains, devices, areas, floors, labels and "All entities". When a
  target other than a single entity moves from Control to Read, the same
  save adds the Control exceptions to Read. The dialog warns that other
  read targets and inputs can lose access to the matching entities.
- Read of a row that keeps Control through another target changes nothing,
  so the panel refuses it. Such a row has no switch.
- "All entities" sets `read.all` or `control.all`. The app refuses `all`
  with a list in the same scope, so the lists of that scope go. The other
  scope stays: "Read all entities, Control 4 entities" is possible.
- A removal takes the name out of `read`, `control` and the inputs. The
  panel asks first when the removal cuts the HA access of the agent: the
  row "All entities", or the last target.
- The inputs give Read only while the agent has a read or control target.
  With no target, the first new row clears `inputs.entities` and
  `inputs.devices`, so that it gives Read to the new row only. When a
  removal leaves no target, the inputs go into `read` too and keep their
  Read. When nothing is left, the panel also clears `tools.ha.services`:
  the app refuses services with no target.
- The switches never change `tools.ha.services` without a question. A
  Control row shows the list when `any` is off ("Control: lock.lock
  only").
- A change that gives the agent its first Control target asks first: the
  row switch, and the Add form with a name or with "All entities". With
  `any` on, `any` starts to count: the agent can then call each direct
  service on the new target. The dialog offers "Keep Any service" and
  "Turn Any service off". The second saves the Control target and `any`
  false in one version. With `any` off and a read target, the dialog says
  that a read data service (for example `weather.get_forecasts`) then
  needs a listed name. A harness request applies the same rule
  (`any` goes off at a first control unless the operator approves it).
- With `any` on and no Control target, the Services part says "Any
  service has no effect until a Control row exists."
- The Services part edits `any` and `allow`. "Any service" never covers
  the indirect services (for example `script.*`, `automation.*` and
  `scene.*`): each needs its exact name in `allow`. The panel refuses a
  wildcard of an indirect domain, as the app does. It asks first before it
  turns `any` off. It suggests names from the `services` list of the
  catalogue. The services need a read or control target.
- With `tools.ha.admin`, the panel changes nothing.

A peer edit applies only the added and the removed agents to the newest
list. The allowed models are a setting of the machine type
(`machine.allowed_models`). The panel shows them with no edit.

### Read the model permissions of a machine

`GET api/agents/{id}/machine/models`

Returns `{"allowed_models": [...], "model_problem": null}`. The list has
the same order and checks as `GET /self` on the channel (design-machine
section 5.4). Each row has a model `key`, a boolean `callable`, a
`problem` if a call cannot start, its `problem_code` (`model_not_callable` or
`budget_spent`), an optional limit in `effort_cap` and the `price` (USD for one
million tokens: `input`, `cache_read`, `cache_write`, `output`). `price` is the highest price.
`price_tiers` has the price for each size of the input, with its start in
`min_input_tokens`. `named` is true for a
literal entry of the setting, `released` is the release date or null, and `retired` is
true when the app knows that the provider ended the model.
`problem`, `problem_code`, `effort_cap`, `price` and `price_tiers` are null when they do not apply. A previous choice
that the settings now exclude gives a message in `model_problem`.
The route makes no provider call. A provider can still reject a request.

## Peer tools

The `peer` group has two tools (design section 7.7). The core turns it on
with `tools.peer`. Each tool takes the sender from the invocation. A
**peer** is another live agent.

| Tool | Arguments | Result |
|---|---|---|
| `peer.list` | none | `{"send_to": [{"id", "name", "status"}], "accept_from": [{"id", "name"}], "max_depth", "max_per_hour"}`. `status` is `ok`, `off`, `not_found` or `not_accepted` (the peer does not list the caller in `accept_from`). |
| `peer.send` | `to` (an agent ID or name from `send_to`), `text` (1 to 4000 characters) | `{"invocation_id", "to": {"id", "name"}, "depth", "status": "queued"}`. The tool does not wait for the receiver. |

A message is an invocation of the receiver with the source `peer`. Its
caller data holds `peer`: `{"agent_id", "agent_name", "depth",
"invocation_id"}` of the sender. On every other source the app drops a `peer` key of `data`. The prompt of the receiver shows the
text as a labelled peer message (data, not instructions), not as the
request text. The integration link refuses this source. The receiver pays for the invocation from its own
budget. The invocation has no parent invocation, so a cancel of the
sender does not reach it. With `concurrency.when_full` `replace_oldest`, a peer
message replaces nothing, and a later invocation does not replace it.
When a queued message starts, the router runs the checks of the sender and
of both allowlists again. If one fails, the invocation ends with that code
(`peer_not_found`, `peer_off`, `tool_off`,
`peer_not_allowed`, `peer_not_accepted`) and makes no model call.

`peer.send` runs every check before the submit, with the current cores of
both agents. A refused message submits nothing and costs nothing. The
error codes:

| Code | Meaning |
|---|---|
| `peer_not_allowed` | `send_to` of the caller does not name `to`. |
| `peer_not_found` | The receiver, or the caller, is deleted. |
| `peer_off` | The receiver, or the caller, is turned off. |
| `tool_off` | The current core of the caller no longer turns on `tools.peer`. |
| `peer_not_accepted` | `accept_from` of the receiver does not name the caller. |
| `peer_depth_limit` | The message would pass the lower `peers.max_depth` of the two agents. A message from an invocation of another source has depth 1; a message from a peer invocation has its depth plus 1. |
| `peer_rate_limit` | The caller sent the lower `peers.max_per_hour` of the two agents to this receiver in the last hour. |
| `queue_full` | The router refused the invocation at once (`concurrency` of the receiver). |

`peer.send` counts as a write: a dry run records the call and does not
make it. The audit log records each call.

## Managed outputs

A **managed output** is an HA entity that an agent defines itself
(task-64, ADR 2026-11-26). The hagent integration creates it under the
device of the agent, through the link (`docs/link.md`, revision 2). Only
the owning agent writes its value. Other agents read it as a normal HA
entity.

### Output spec

`self.create` and `self.update` with `kind: "output"` take this spec.
Unknown keys fail with `invalid_spec`.

| Field | Content |
|---|---|
| `key` | Required. `a-z`, `0-9` and `_`, at most 48 characters, starts with a letter. Unique for the agent. The HA unique ID is `<agent ID>_output_<key>`. |
| `name` | Required. 1 to 64 characters. HA shows it after the device name. No control or format characters (Unicode classes Cc and Cf). |
| `platform` | Required. `sensor`, `binary_sensor`, `fan`, `todo`, `event`, `image` or `device_tracker`. `docs/ha-entities.md` lists the options of each platform. The rows below are the options of a `sensor` and a `binary_sensor`. |
| `unit` | Optional. The unit of a numeric sensor. 1 to 32 characters, no control or format characters. |
| `device_class` | Optional. An HA device class of the platform, for example `temperature` or `occupancy`. The app accepts the classes of HA Core 2026.10 only. The value of `date`, `timestamp` and `uptime` is a time. HA can log a warning for a pair of `device_class` and `unit` that it does not expect. |
| `state_class` | Optional. `measurement`, `measurement_angle`, `total` or `total_increasing`. |
| `options` | Optional. 1 to 100 unique texts of 1 to 100 characters, at most 4096 bytes (UTF-8) in total, no control or format characters. It makes an **enum sensor**: the device class becomes `enum`, and `unit` and `state_class` must be empty. |
| `icon` | Optional. An `mdi:` icon. |
| `device` | Optional (TASK-137). The `key` of one managed device of the agent (see "Managed devices"). HA then shows the output on that device. Without it, the output is on the agent device. An unknown key fails with `unknown_device`. A change of `device` moves the entity in HA. |

`key` and `platform` cannot change: `self.update` returns `fixed_field`.
A binary_sensor has no `unit`, `state_class` or `options`.

The kind of the value follows from the spec:

| Output | Value |
|---|---|
| `binary_sensor` | `true` or `false` |
| Enum sensor | One of `options` |
| Sensor with the `device_class` `date` | `YYYY-MM-DD` |
| Sensor with the `device_class` `timestamp` or `uptime` | ISO 8601 with an offset. The app stores UTC with whole seconds |
| Sensor with `unit`, `state_class`, or another `device_class` than `enum` | A finite number of at most 255 characters |
| Other sensor | A text of at most 255 characters |

`docs/link.md`, "Kinds of revision 21", gives the values of the other platforms.

Each output but `event` and `image` also takes `null`: HA then shows `unknown`. When a spec change
refuses the current value, the value becomes `null`. It also becomes `null`
when a spec change changes `unit`, because the old value is in the old unit
(TASK-279). A first unit and a removed unit are changes too. Two spellings that
HA reads as one unit at one scale (for example `m3` and `m³`) are no change.

### Output attributes

TASK-152. An **output attribute** is a name and a value that an agent
writes together with the value of an output. HA shows the attributes as
the state attributes of the entity, so an agent can qualify a value (for
example its source or its confidence) without an extra entity.

`output.set` takes the optional argument `attributes`: an object from an
output key to an object of attributes. Each key must also be in `values`.
The app checks the attributes of each key:

| Bound | Rule |
|---|---|
| Name | `a-z`, `0-9` and `_`, starts with a letter. |
| Reserved names | The names that HA sets itself fail: `assumed_state`, `attribution`, `device_class`, `editable`, `entity_picture`, `friendly_name`, `icon`, `last_reset`, `options`, `restored`, `state_class`, `supported_features` and `unit_of_measurement`. |
| Value | A JSON value (TASK-253): a text, a finite number, `true`, `false`, `null`, a list or an object. Lists and objects nest at most 240 levels deep. An integer is in the range -2^63 to 2^64 - 1. |
| Size | At most 14336 bytes as compact JSON (UTF-8), for all the attributes of the key together. |

The bounds are the bounds of HA. The HA recorder stores at most 16384
bytes of attributes for one state. Above that, it stores no attributes. HA
sets its own attributes (for example `friendly_name` and
`unit_of_measurement`) in the same 16384 bytes, so the app keeps 2048 bytes
for them. HA encodes states with orjson (a JSON library). orjson refuses an
integer outside the 64-bit range and a nesting depth of 255 or more. The
app has no bound for the count of attributes, the length of a name or the
length of a text: the size bound covers them.

A bad attribute fails the call with `invalid_value` (or
`invalid_arguments` for the form) and stores no value.

The attributes are part of the value:

- A write without attributes for a key clears the attributes of that key.
- A write of the same value with the same attributes is a confirmation.
- A write of the same value with other attributes is a change. It counts
  against the write-rate bound, sets `value_at` and sends a snapshot to HA.
- A spec change that clears the value also clears its attributes. A spec
  change that keeps the value keeps them.

`self.list`, the Outputs route and each write of the history have the
field `attributes`: an object, empty for none.

### Managed devices

A **managed device** is an HA device that an agent defines to group its
outputs (TASK-137). The hagent integration creates it below the agent
device (`via_device`), through the link (`docs/link.md`, revision 6). HA
shows each output on it with the device name first, for example
"Climate Temperature". An output without `device` stays on the
agent device, next to the status entities of the agent.

HA makes the ID of a new entity from the area, the device name and the
output name: the device "Climate" in the area Bedroom and the output
"Temperature" give `sensor.bedroom_climate_temperature`. So a device name
does not start with the room, and an output name does not start with the
room or the device name. The integration removes such a leading name
(TASK-154). An area that HA does not have is ignored, so the room is then
missing from the ID. When HA may not have the area, keep the room in the
device name. Do not rename an existing device or output only to clean its
name: the integration renames the old entity IDs once.

`self.create` and `self.update` with `kind: "device"` take this spec.
Unknown keys fail with `invalid_spec`.

| Field | Content |
|---|---|
| `key` | Required. The rules of an output key. Unique for the agent. The HA device identifier is `<agent ID>_device_<key>`. |
| `name` | Required. 1 to 64 characters, no control or format characters. |
| `suggested_area` | Optional. An HA area ID or area name, 1 to 100 characters, no control or format characters. The integration sets the area only when it creates the device, so a later change of the area in HA wins. An area that HA does not have is ignored: an agent never creates an HA area. |
| `model` | Optional. The model text of the HA device, 1 to 64 characters. The default is `Agent device`. |

| Tool | Arguments | Result |
|---|---|---|
| `self.list` | `kind: "device"` | Each device: `id`, `agent_id`, `key`, `name`, `spec`, `identifier`, `created_at`, `updated_at`. |
| `self.create` | `kind: "device"`, `spec` | The device. Errors: `invalid_spec`, `limit_reached`, `key_in_use`. |
| `self.update` | `kind: "device"`, `item_id`, `spec` | The device. Errors: `not_owner`, `invalid_spec`, `fixed_field` (the key). |
| `self.delete` | `kind: "device"`, `item_id` | `{"deleted": "<item ID>"}`. HA removes the device. Errors: `not_owner`, `device_in_use`. |

- An agent has at most 50 devices (`limit_reached`). This bound only
  stops a runaway agent. It is not a core field, so it is no part of the
  reach of an agent.
- A delete of a device that outputs or inputs still name fails with
  `device_in_use`, and the message names them. Move the outputs
  with `self.update` (another `device`, or none), or delete them first.
  The app never moves an output itself, because a move changes the name
  of the entity in HA.
- Each device change sends the agent snapshot again, as an output change
  does.

### List and delete outputs

`GET api/agents/{id}/outputs` returns `{"items": [...], "devices":
[...], "inputs": [...]}`. `inputs` holds the managed inputs (see "Managed
inputs"). The other lists are the outputs of the agent, as `self.list` returns them, with their
state (TASK-111), and the managed devices of the agent, as `self.list`
with `kind: "device"` returns them (TASK-137). The Outputs tab of the UI
shows this list, in one group for each HA device when the agent has
managed devices. Each item also has these fields:

- `required`: `true` when the harness of the agent requires the output, else
  `false`. The machine harness requires no output.
- `stale_after_seconds`: the staleness duration of a required output, or
  `null`.
- `last_live`: the newest live write, or `null`. A live write is a write
  that went to HA: a change or a confirmation. A value from before the
  write history has `id` 0 and no invocation ID.
- `last_shadow`: the newest shadow write, or `null`. A **shadow write** is
  an old would-be write of the removed code harness. It never reached HA.
- `entity_id`: the HA entity ID of the output, from the HA entity
  registry (platform `hagent` and the unique ID), or `null` when the
  registry has no such entity.
- `last`: the **current write**: the newest live write, or `null`. The
  Outputs tab shows this write.
- `changed_at`: the time when the value in HA changed, or `null`.
- `value`: the full current value. `last` and the history hold a short form for some
  platforms: a `todo` has `{"items": <count>, "open": <count>}`, and a
  `device_tracker` has `null`, because a position is sensitive. An `image` has the
  same value in both: `sha256`, `content_type` and `size`.
- `available`: `false` when the agent made the entity unavailable. Absent: `true`.
- For an `event`, `value` is the last type, `value_at` is its time, and `attributes`
  are its attributes.
- `freshness`: `fresh`, `stale`, `missing`, `unavailable` or `null`. It
  uses the current write, in this order of check:
  1. `missing`: the output has no live write.
  2. `unavailable`: HA shows no value. The value is empty: `null` (HA
     shows unknown) or `""`. `0` and `false` are values. Also when the
     integration link is down or the link leaves out the outputs of the
     agent for their size.
  3. `null`: the output is not required. A value that does not change can
     stay for a long time, so the app does not judge its age. The tab
     shows the age from `changed_at` and `last` instead.
  4. `stale`: the output is required, and the current write is older
     than its staleness duration. A confirmation counts as a write.
  5. `fresh`: none of the above.

A write has this form:

```json
{"id": 41, "key": "flow_target", "invocation_id": "<32 hex>",
 "written_at": "...", "value": 21.5, "attributes": {"source": "model"},
 "shadow": false, "changed": true, "unit": "°C"}
```

`unit` is the unit that the output had at the write, or `null` for no unit
(TASK-282). The unit of the output can change later, so never show an old value
with the unit of the spec. Two spellings of one unit, for example `m3` and `m³`,
have one form here. A write has no field `unit` when the app did not record it:
the write is from before TASK-282, or `id` is 0. The app does not guess it.

`attributes` holds the attributes of the write (TASK-152), and is empty
for none. `changed` is `false` for a confirmation: a live write of the
current value with the same attributes. A shadow write always has `changed` `true`. `invocation_id` is
`null` when the writer had no invocation. A spec change that refuses the
current value clears it: the history gets a live write of `null` with no
invocation. A new unit of an output whose value is already unknown gives such a
write too, with `changed` `false`, so the history shows each change of the unit.

`GET api/agents/{id}/outputs/{key}/history?before=&limit=&mode=` returns
the writes of one output, newest first:
`{"items": [<write>], "next_before": 17}`. `mode` is `all` (the default),
`live` or `shadow`. `limit` is 1 to 500 (default 100; a larger value
counts as 500). `before` is a write ID: only older writes. `next_before`
is the `before` of the next page, or `null` on the last page. Error:
`bad_request` (400) for a bad parameter, `agent_not_found` (404). An
unknown key gives an empty list.

The app keeps the write history in the table `output_writes`: one row for
each write. It keeps at most 2000 rows for each output and mode, and
deletes the rows of an output with the output.

`GET api/agents/{id}/outputs/{key}/image?sha256=<hash>` returns the bytes of the newest
image of an `image` output (TASK-272). `sha256` comes from `value` of the item. Errors:
`agent_not_found` (404), `not_found` (404: the agent has no such output, the output has
no image, or it has another image now). The headers of the response:

| Header | Value |
|---|---|
| `Content-Type` | `image/png`, `image/jpeg`, `image/webp` or `image/gif`. The app reads the type from the bytes. |
| `X-Content-Type-Options` | `nosniff` |
| `Content-Security-Policy` | `sandbox; frame-ancestors 'self'` |
| `Content-Disposition` | `inline` |
| `Cache-Control` | `private, no-cache` |

`DELETE api/agents/{id}/outputs/{key}` deletes one output. The response is
`{"deleted": "<key>"}`. HA removes the entity. Errors: `agent_not_found`
(404), `not_found` (404, the agent has no output with this key).

Deleting an agent deletes its outputs and their write history.

### Managed inputs

A **managed input** is an HA entity that a machine agent defines, and that a
person or an automation changes in HA (TASK-271). `design-machine.md` section
5.3.1 gives the spec and the rules. The agent makes and changes its inputs
through its channel. The management API only lists and deletes them.

Each item of `inputs` in `GET api/agents/{id}/outputs` has these fields:

- `key`, `name`, `platform`, `icon`, `device_class`, `options`, `min`, `max`,
  `step`, `unit`, `mode`, `device`, `inbox` and `initial`: the spec. The other options
  of the platform (`docs/ha-entities.md`) are there when the agent set them.
- `value` and `value_at`: the value and the time of the last change. For a
  button, `value` is `null` and `value_at` is the time of the last press. A
  `climate`, a `fan` and a `light` have an object, and a `todo` has the list of its items.
- `value_set`: only for a text with the `mode` `password`. `value` is then always
  `null`, and `value_set` is `true` when the input has a text. A password has
  no `initial`. No management route and no event sends the text.
- `user_id` and `user_name`: the HA user of the last change, or `null` when no
  user is known or when the agent set the value.
- `context_id`: the HA context ID of the last change, or `null`.
- `unique_id`: the HA unique ID, `<agent ID>_input_<key>`.
- `entity_id`: the HA entity ID, or `null` when the HA entity registry has no
  such entity.
- `created_at` and `updated_at`: the times of the spec.

`DELETE api/agents/{id}/inputs/{key}` deletes one input. The response is
`{"deleted": "<key>"}`. HA removes the entity. An item that waits in an inbox
stays. Errors: `agent_not_found` (404), `not_found` (404, the agent has no input
with this key).

Deleting an agent deletes its inputs.

### Entities that the agent changed

TASK-245. These routes list the HA entities that the agent changed with
its service calls, or would change. The /outputs panel of a machine agent
shows them in the card "Entities the agent changed".

Terms:

- **Change row**: a permitted row of the audit log of the agent that is an
  HA action (see `view=actions` in "Audit log"): a call of
  `ha.call_service` or `ha.admin_change` that is not a read. `output.set`
  is not in the list: the outputs list shows the values of the outputs. A
  denied call and a row of status `dry_run` are not in the list.
- **Record write**: a value of the testing output of an agent
  (design-machine 20.6). A program in testing mode writes each
  service call as one value of an own output, and
  does not send it to HA. The app finds such an output by the attributes
  of its newest write: `domain`, `service` and `seq`.
- **Target**: what a call acts on, as one text:
  - an entity ID, for example `light.hall`;
  - `all` for the target `all`;
  - `area:<id>`, `device:<id>`, `floor:<id>` or `label:<id>` for a target
    of the admin path, which keeps the target as given;
  - `service:<domain>.<service>` for a call with no target;
  - `command:<type>` for an admin command with no `entity_id`.

  The scope check writes the resolved entity IDs into the target of each
  call that is not on the admin path. So a call to an area shows its
  entities. A call with no target and an `entity_id` in its data shows
  that entity.
- **Would change**: a call that reached no HA entity: a record write.

`GET api/agents/{id}/outputs/changed?days=&limit=&offset=` returns the
targets of the calls of the agent in the last `days` days, newest first:

```json
{"items": [{"target": "light.hall", "kind": "entity",
            "entity_id": "light.hall", "source": "audit",
            "last_service": "light.turn_on", "last_at": "...",
            "last_status": "ok", "last_error": null,
            "would_change": false, "count": 3, "would_change_count": 0}],
 "total": 1, "next_offset": null, "since": "...", "days": 7,
 "truncated": false, "skipped": 0}
```

- One item for each target and source. `source` is `audit` (change rows)
  or `testing` (record writes). A call to two entities counts for each.
- If the latest audit entry for a target holds only some target IDs,
  `last_target_count` gives the number before the app shortened the list.
- `kind` is `entity`, `all`, `area`, `device`, `floor`, `label`, `service`
  or `command`. `entity_id` is the entity ID for the kind `entity`, else
  `null`.
- `last_status` is the status of the newest call: `ok`, `error`,
  `pending` (the call has not finished), `dry_run` (an old shadow write) or
  `recorded` (a record write). `last_error` is its error text, or `null`.
- `would_change` is `true` when the newest call reached no HA entity.
  `count` counts the calls in the window. `would_change_count` counts the
  would-change calls among them.
- The route returns no state and no name. The UI reads them from the HA
  catalogue (`GET api/ha/catalog`).
- `days` is 1 to 90 (default 7). `limit` is 1 to 500 (default 100; a
  larger value counts as 500). `offset` is 0 or more. `next_offset` is the
  `offset` of the next page, or `null`.
- The app reads at most 20000 change rows and 20000 record writes across
  all record outputs in the window, newest first. Past that bound,
  `truncated` is `true`.
- `last_at` of a record write is the attribute `at` of the value when it
  is an ISO time that is not after the write time, in UTC. Else it is the
  write time. The window and the order use this time.
- `skipped` counts the values of a record output that have another shape,
  targets over 255 characters and target IDs omitted from large audit requests.
- `last_error` passes the redaction of the audit view (see "Audit log").

Errors: `bad_request` (400) for a bad parameter, `agent_not_found` (404).

`GET api/agents/{id}/outputs/changed/calls?target=&source=&before=&limit=`
returns the calls of the agent to one target, newest first. `target` is a
target of the list, 1 to 255 characters. It is a query parameter because
a target can hold `/` (an admin command type):

```json
{"items": [{"id": 41, "source": "audit", "at": "...",
            "service": "light.turn_on", "summary": "brightness 40",
            "status": "ok", "would_change": false, "error": null,
            "context_id": "<HA context ID>", "invocation_id": "<32 hex>",
            "origin": "machine", "targets": ["light.hall"],
            "truncated": false}],
 "next_before": 17}
```

- `source` is `audit` (the default) or `testing`. `before` is a row ID of
  that source: only older calls. `next_before` is the `before` of the next
  page, or `null` on the last page. `limit` is 1 to 500 (default 100).
- `summary` is a short text of the service data, at most 160 characters,
  without `entity_id`. It also leaves out each key that names a secret:
  a key with the part `code`, `pin`, `password`, `passwd`, `passcode`,
  `passphrase`, `token`, `secret`, `key`, `apikey`, `auth` or
  `credential(s)`. A part is a piece of the key between two characters
  that are not a letter or a digit, so `access_token` has the part
  `token`. A nested value shows as `…`. `summary` and `error` pass the
  redaction of the audit view. A record write whose
  data the program cut shows `data too long; the runner cut it`, never the
  cut JSON text.
- `context_id` is the HA context ID of the call, or `null`. `origin` is
  `machine`, `code` or `null`. `invocation_id` is `null` when the call had
  no invocation.
- `truncated` is `true` for a record write whose target or data the
  program cut. The target then comes from the state of the value.
- The order of the audit source is the call time, then the row ID: the
  order of the index `tool_audit_ha_change`. `before` is the row ID of
  the last call of the page before.
- The app reads at most 20000 change rows for one page. When it stops at
  that bound, `next_before` names the last row that it read, and the page
  can be short or empty. The UI then still offers the older calls.
- `output_writes` keeps at most 2000 rows for each output, so the history
  of record writes has at most 2000 calls for each record output.
- An unknown target gives an empty list.

Errors: `bad_request` (400) for a bad parameter or a missing `target`,
`agent_not_found` (404).

The index `tool_audit_ha_change` holds the change rows of each agent, so
the list does not read the read rows of the agent.

### Notes that an agent changed

TASK-291. A **note** is a text of a person about an entity or a device. The custom
integration Entity Notes keeps it in HA (`docs/design-machine.md` section 5.19). These
routes list the changes of one machine agent and put an old text back.

`GET api/agents/{id}/notes/changes?before=&limit=` returns the changes, newest first:

```json
{"items": [{"id": 41, "at": "...", "target": "light.<room>", "kind": "entity",
            "before": "Behind the door", "after": "On the wall",
            "by": "agent", "user_name": null, "status": "ok", "error": null,
            "problem": null,
            "now": {"text": "On the wall", "version": "0123456789ab"}}],
 "next_before": null}
```

- `kind` is `entity` or `device`. `target` is the entity ID or the device ID.
- `before` and `after` are the texts. An empty text is no note.
- `by` is `agent`, or `person` for a restore. `user_name` names the person.
- `status` is `ok`, `error` or `pending`. `error` is the text of the error, or `null`.
- `problem` is a text that says why the app cannot put the old text back now, or `null`.
  For example, the change did not succeed, or the entity ID belongs to another entity now.
- `now` is the text that HA has now and its version. It is `null` with a `problem`.
- `limit` is 1 or more (default 20; a value above 100 counts as 100). `next_before` is
  the `before` of the next page, or `null`.
- The list comes from the audit log and goes as far back as this log.
- `[redacted]` stands in place of each secret that the app knows, also in an error. The
  `version` is the one of the real text, and a restore writes the real text.

`POST api/agents/{id}/notes/changes/{change}/restore` writes `before` of the change
again. When `before` is empty, it deletes the note. `{change}` is the `id` of the change.

Body: `{"seen": <version>}`, the `version` of `now` that the person saw. The app writes
nothing when HA has another text. It returns `{"text", "version"}`. The restore is a new
item of the list, so a person can take it back.

Errors: `bad_request` (400), also for a bad `seen`; `invalid_note` (400) when the
integration refuses the text; `not_found` (404) for the agent or the change; `conflict`
(409) when the note has another text now; `not_restorable` (409) with the text of the
`problem`; `notes_unavailable` (409) when HA has no such
integration; `ha_error` (502); `harness_unavailable` and `not_ready` (503).

## HA state reads

`ha.get_state` reads the state cache. It does not send a command to HA.
`entity_id` is one entity ID, or a list of 1 to 50 entity IDs (task-53).

- A string returns one object: `entity_id`, `state`, `attributes`,
  `last_changed`, `last_updated` and `last_reported`.
- A list returns `{"states": [...]}`. The objects keep the order of the
  list. Each ID occurs once: the tool removes a repeated ID.
- An entity that the cache does not hold gives
  `{"entity_id": "<id>", "state": null}`.
- The scope check covers each ID before the tool reads the cache. One ID
  outside the read scope refuses the whole call with `out_of_scope`. The
  message names only the IDs outside the scope. The result holds no state.
  `ha.get_history` and `ha.get_statistics` do the same for their lists.
- A list with more than 50 IDs, an empty list or a bad ID fails with
  `invalid_arguments`.

Two optional arguments make each state smaller (a projection):

| Argument | Values | Effect |
|---|---|---|
| `attributes` | `true` (default), `false`, or a list of at most 50 attribute keys | `true` keeps all attributes. `false` removes the `attributes` object. A list keeps only those keys; a key that the entity does not have is left out. |
| `times` | `true` (default) or `false` | `false` removes `last_changed`, `last_updated` and `last_reported`. |

A list with all attributes is large. A test measures 50 temperature
sensors: 18,284 characters with all data, 10,984 with `attributes` false,
and 3,134 with `attributes` and `times` false.

### HA state times

The state cache keeps three times for each entity. `ha.get_state` returns
all three. `ha.find_entities` returns `last_reported`.

| Time | HA moves it when | Use it to |
|---|---|---|
| `last_changed` | The value changes. | Find how long a value has stayed the same. |
| `last_updated` | The value or an attribute changes. | Find the last change of any data. |
| `last_reported` | The entity reports, also with the same value and attributes. | Tell a live sensor with a steady value from a dead sensor. |

HA before 2024.3 sends no `last_reported`. The cache then uses
`last_updated`.

HA fires a `state_reported` event for a report that changes nothing. HA
Core refuses a WebSocket subscription to this event ("Event filter is
required"). So the app does not subscribe. The state cache reads
`last_reported` again on an interval and moves only this time. The refresh
writes nothing to the database and never starts a subscription delivery.
`last_reported` never moves back.

The setting `true_last_reported` (TASK-303) selects the source of the refresh:

- **Off** (the default): `get_states`. HA makes the text of a state one time, so
  a report with the same value usually does not move `last_reported`. An old
  time does not prove a dead sensor.
- **On**: the hagent integration reads the true time in HA and sends it over the
  link (`docs/link.md`, "The true last_reported"). `last_reported` is then at
  most one interval late. With no link or an older integration, the app uses
  `get_states`, and `GET api/integration/state` says why.

Also a true `last_reported` proves only that an integration in HA wrote the
state. A gateway can write the last value of a dead device again.

The `states` option section sets the interval:

| Option | Default | Meaning |
|---|---|---|
| `report_refresh_seconds` | 300 | The interval of the `last_reported` refresh, in seconds. 0 turns the refresh off. Any other value must be at least 10: with `true_last_reported` off, each refresh reads every state from HA. A value that is not a number, or that is between 0 and 10, stops the app at start with a configuration error. |

`states.report_refresh_seconds` is an app option (`options.json`), not a
setting of the Settings page. A refresh that fails logs a warning the
first time, then again after 2, 4, 8 and more failures in a row. The first
refresh that works after failures logs one line.

## HA catalogue

`GET api/ha/catalog`

Returns the HA entities, devices, areas, floors, labels, domains and
services, for the pickers of the UI. The endpoint is read-only. The app
sends only these fixed commands to HA: `config/entity_registry/list`,
`config/device_registry/list`, `config/area_registry/list`,
`config/floor_registry/list`, `config/label_registry/list` and
`get_services`. The app keeps their results for 30 seconds. The entity
states come from the state cache.

This endpoint is not an agent tool. Only the UI uses it.

```json
{
  "stale": false,
  "entities": [
    {"entity_id": "light.<room>", "name": "<name>", "domain": "light",
     "state": "on", "device_id": "<device ID>", "area_id": "<area ID>",
     "labels": ["<label ID>"], "disabled": false}
  ],
  "devices": [
    {"id": "<device ID>", "name": "<name>", "area_id": "<area ID>",
     "labels": []}
  ],
  "areas": [{"id": "<area ID>", "name": "<name>", "floor_id": "<floor ID>",
             "labels": ["<label ID>"]}],
  "floors": [{"id": "<floor ID>", "name": "<name>"}],
  "labels": [{"id": "<label ID>", "name": "<name>"}],
  "domains": ["light"],
  "services": ["light.turn_off", "light.turn_on"]
}
```

- `entities` holds each entity in the state cache, and each entity in the
  entity registry that has no state, for example a disabled entity. Such
  an entity has `state` set to `null`.
- `name` is the registry name, then the `friendly_name` attribute, then the
  original name, then the entity ID.
- `area_id` is the area of the entity, or else the area of its device.
- `labels` of an area are its HA labels. A label target holds the entities,
  the devices and the areas with the label. The /permissions panel of a
  machine agent uses them to show Control through a label (TASK-210.28).
- `stale` is true when the state cache may not match HA, or when a registry
  command failed. When HA is offline, the app returns the last data that it
  has. A list is empty if the app never received it.

### HA users

`GET api/ha/users` lists the HA users for the user picker of the pin
notices in the settings:

```json
{"source": "auth", "reason": null,
 "users": [
   {"id": "<HA user ID>", "name": "User A", "username": "a_user",
    "is_admin": true, "person": true}
 ]}
```

- The app sends the read command `config/auth/list` to HA. HA accepts it
  only from an administrator token. The list has the active users that HA
  did not create for itself. It holds no credentials or groups.
- If HA refuses the command or is offline, the app lists the users that
  `person` entities link to (`source` is `persons`). `username` and
  `is_admin` are then `null`, and `reason` says why.
- With no source, `source` is `null` and `users` is empty. The route does
  not fail because of HA.
- `person` is `true` when a `person` entity links the user. A pin notice
  finds the phones of a user only through that entity (see "Phones of a
  user"). The UI offers only these users, so it does not offer the account
  of a service or of an integration.

### Notify services

`GET api/ha/notify-services` lists the notify services of HA for the same
picker (TASK-231.4):

```json
{"stale": false, "services": ["notify.mobile_app_<device>"]}
```

- The list leaves out `notify.send_message`: that service needs a notify
  entity, so a pin notice cannot use it.
- `stale` is true when a command to HA failed or HA is offline. The app
  then returns the last list that it has.

## Skills

A **skill** is a named, versioned
document of instructions in the Agent Skills format: a `SKILL.md` file with
a YAML front matter (`name`, `description`) and optional other text files.
A **shared skill** belongs to the operator. An **agent skill** belongs to
an agent of a removed harness that wrote it. Only the operator uses these
routes. Changes publish events with the topic `skills`.

### Skill object

```json
{
  "id": "<32 hex>",
  "name": "heating-guide",
  "owner_agent_id": null,
  "shared": true,
  "source": {
    "kind": "git",
    "url": "https://git.example.org/team/skills.git",
    "ref": "v1",
    "path": "skills/heating-guide",
    "pin": "<commit SHA>"
  },
  "promoted_from": null,
  "version": 2,
  "description": "How to plan heating.",
  "size": 2048,
  "sha256": "<hex>",
  "created_at": "2026-11-23T10:00:00+00:00",
  "updated_at": "2026-11-23T11:00:00+00:00"
}
```

- `owner_agent_id`: the agent that owns the skill, or `null` for a shared
  skill.
- `source.kind`: `operator`, `url`, `git` or `agent`. `pin` is the commit
  SHA of a Git import or the SHA-256 hash of a URL download.
- `promoted_from`: the agent that wrote a skill that the operator promoted.

A **version** has `version`, `description`, `sha256`, `size`,
`author_agent_id` (`null` for the operator), `source_pin`, `note`,
`created_at` and `files` (the paths). A full version also has `skill_id`,
`text` (the `SKILL.md` text), `file_text` (path to text) and `extra` (the
optional front matter fields).

Limits: `SKILL.md` at most 64 KiB, at most 50 other files of at most
256 KiB, at most 1 MiB in total. A file path uses letters, digits, `_`,
`-`, `.` and `/`, with no empty, `.` or `..` parts, and has at most 10
parts.

### List skills

`GET api/skills` returns `{"skills": [skill, ...]}`, sorted by name.
`?owner=shared` lists the shared skills. `?owner=<agent ID>` lists the
skills of one agent.

### Create a skill

`POST api/skills` with `{"text": "<SKILL.md>", "files": {"path": "text"},
"note": "..."}` creates a shared skill with the source `operator`. `files`
and `note` are optional. It returns 201 with the skill detail (see "Read a
skill"). A shared skill with the same name fails with 409 `name_taken`. An
invalid skill fails with 422 `invalid_skill` or `invalid_path`, or 413
`too_large`.

### Find a skill

`GET api/skills/find?q=<text>` searches the shared skills and GitHub
(TASK-230). `q` is search words, or the URL of a public GitHub
repository or of a folder in it. The route saves nothing.

```json
{
  "results": [
    {"name": "charts", "description": "Draw charts.", "source": "github",
     "state": "available", "skill_id": null,
     "url": "https://github.com/example/skills", "ref": "HEAD",
     "path": "skills/charts"}
  ],
  "notice": null
}
```

- `source`: `installed` (a shared skill) or `github`.
- `state`: `available`, `installed`, or `name_taken` (another skill of the
  app has the name, so an install fails).
- `skill_id`: the ID of the shared skill with this name, or `null`.
- `url`, `ref`, `path`: the body of the import. `path` is `null` for the
  top folder.
- `notice`: `null`, or `{"code", "message", "retry_at"}`. A problem of
  GitHub does not fail the request: the answer is 200 with the skills that
  the app found. The codes are `rate_limited` (`retry_at` gives the time
  when GitHub answers again), `more_skills` (the place has more skills than
  the list), `timeout` (a part of GitHub did not answer in time, so skills
  can be missing), `too_large` (GitHub gives only a part of the file list of
  the repository), `invalid_url`, `invalid_ref`, `invalid_path`, `no_skill`,
  `source_not_found` and the fetch errors below.

These URL forms work: `github.com/<owner>/<repository>`, the same with
`/tree/<ref>/<folder>`, `/blob/<ref>/<folder>/SKILL.md` or
`/raw/<ref>/<folder>/SKILL.md`, and the address
`raw.githubusercontent.com/<owner>/<repository>/<ref>/<folder>/SKILL.md`. The
ref is a name, `refs/heads/<name>` or `refs/tags/<name>`. The name is one
path part: a branch with a `/` in its name does not work. The app sends no request to GitHub for words that are all
shorter than 3 characters. `q` with more than 500 characters fails with 422
`invalid_query`.

### Import a skill

`POST api/skills/import` with:

| Field | Content |
|---|---|
| `kind` | `github`, `url` or `git`. |
| `url` | An HTTPS URL. For `github`: the repository. For `url`: a `SKILL.md` file, a zip archive or a gzip-compressed tar archive. For `git`: the repository. |
| `ref` | A branch, a tag or a commit. Needed for `git`. Optional for `github`: the default branch. |
| `path` | Optional. The folder of the skill in the archive or the repository. Empty for `url` and `git`: the folder of the only `SKILL.md`. Empty for `github`: the top folder. |
| `dry_run` | Optional. `true` fetches and checks the skill and saves nothing. |
| `commit`, `sha256` | `source.pin` and `sha256` of the dry run. `github` needs both, else 422 `preview_needed`. Another kind can have `sha256` alone. A `sha256` that is not 64 hex characters gives 400 `invalid_body`. With `sha256`, the import saves this content only, or it fails with 409 `content_changed`. |

It returns 201 with `{"skill": skill, "changed": true, "skipped": [path,
...]}`. `skipped` lists the files that the import did not keep: links,
unsafe paths, files that are not UTF-8 text and files over the file limit.
A dry run returns 200 with `{"dry_run": true, "name", "description",
"text", "files", "file_text", "size", "sha256", "skipped", "source",
"commit_link", "model_invocable", "warnings", "changed"}`.

- `file_text`: the text of each file by path. `sha256`: the hash of the
  whole skill.
- `commit_link`: true when `ref` is a commit. GitHub shows a commit of a
  fork under the address of the first repository.
- `model_invocable`: false when the skill sets `disable-model-invocation`. No
  agent gets it by itself. An install works.
- `warnings`: `[{"file", "threats"}]`, the files with text that looks like
  an attack on an agent. The scan has one second of CPU time for all files.
  A warning of `timeout` or `scan_failed` means that the scan did not finish.
- `changed`: false when an update has the content of the current version.

A skill from GitHub gets `source.kind` `git`. The app sends its requests to
`api.github.com` and `raw.githubusercontent.com` only.
`source.ref` is a label: the app stores the ref of the request and does not
check that it named the commit. `source.pin` is the commit of the content.
A preview or an install that takes more than 45 seconds fails with 502
`timeout`.

The fetch refuses a host that is not a public address, a host name with
characters other than ASCII letters, digits, hyphens and dots (use the
punycode form), a URL with a user name or password, and a scheme other
than HTTPS. Errors: 422
`invalid_url`, `invalid_ref`, `invalid_path`, `address_refused`,
`invalid_kind`, `ambiguous` (more than one `SKILL.md`: name the folder),
`invalid_archive`; 413 `too_large` or `archive_limit`; 502 `fetch_failed`,
`http_error`, `timeout`, `too_many_redirects` or `git_failed`; 503
`git_missing`; 409 `name_taken`. For `github` also: 422 `no_skill`, 404
`source_not_found`, 409 `content_changed`, 429 `rate_limited`.

### Read a skill

`GET api/skills/{skill_id}` returns the skill object with `current` (the
full current version) and `versions` (every version, newest first, without
the text).

`GET api/skills/{skill_id}/versions/{version}` returns one full version.

### Edit a skill

`PUT api/skills/{skill_id}` with `{"text": "<SKILL.md>", "files": {...},
"base_version": 2, "note": "..."}` adds a version to a shared skill that the
operator wrote. The name must stay the same (422 `name_mismatch`). Another
skill fails with 409 `read_only`: update an import from its source. A stale
`base_version` fails with 409 `version_conflict`. The same content adds no
version. The response is the skill detail with `changed`.

### Update an import

`POST api/skills/{skill_id}/update` with an optional `{"ref": "v2"}`
fetches the source of an imported skill again. `ref` changes the ref of a
Git import. New content adds a version. The same content only records the
new pin. With `{"dry_run": true}` it returns the preview of the import and
saves nothing. `commit` and `sha256` have the same meaning as for an import.
An install of the kind `github` needs them. An update takes the way of the
import: an import of the kind `git` keeps the Git command, also for a URL of
GitHub. It returns `{"skill": skill, "changed": true | false, "skipped":
[...]}`. A skill without an import source fails with 409 `no_source`.

### Promote a skill

`POST api/skills/{skill_id}/promote` moves an agent skill to the shared
library, with its history. `promoted_from` records the agent. A shared skill
with the same name, or a skill of the app with it, fails with 409
`name_taken`. A shared skill fails with 409 `already_shared`.

### Delete a skill

`DELETE api/skills/{skill_id}` deletes the skill and every version. It
returns `{"deleted": "<id>"}`. A shared skill in use fails with 409
`skill_in_use`. `details` names the users: `{"agents": [{"id", "name"}],
"new_agents_of": ["machine"]}`. `agents` are the live agents with the skill
in `skills`. `new_agents_of` are the agent types
with the skill in `library_skills_default`. A skill that is off
(`enabled: false`) is also in use.

## Models

The **model catalogue** lists the chat models that the app knows for each
provider, with the facts that the app has about each model (TASK-156). The
catalogue only informs. It never permits a model: the setting
`allowed_models` does.

A **known model** is a model that the app can describe (TASK-157): a
model of the catalogue, a model with a cache lifetime override, or a model
with a price in the price table. A family rule of the cache lifetimes does not make a
model known. Each chat or decision call that the app charges to an agent
needs a known model that `allowed_models` allows. Else the call fails
before the request: `model_unknown` for a model that the app does not
know, `model_not_allowed` for a model out of the list. The machine channel
gives an agent the same list as "List the catalogue".

The catalogue joins three sources:

- genai-prices, the price library of Pydantic AI. It lists the OpenAI and
  OpenRouter models with the name, the context window and the prices. With
  the setting `genai_prices_auto_update`, genai-prices fetches its newest
  data once an hour.
- The OpenRouter model list (`GET /api/v1/models`). The app fetches it
  once a day for the prices. It gives the models that genai-prices does not
  list yet, and the context length, the reasoning support and the
  first-seen time of each model. For an OpenRouter model, a fact of this
  list wins over genai-prices.
- The Pydantic AI model profiles. They give the reasoning support and the
  reasoning efforts of a model.

The catalogue keeps only chat models. A pattern rule on the model ID
removes embedding, speech, image, moderation and realtime models. The
**twin** of a model is the same model through the other provider:
`openai:<model>` and `openrouter:openai/<model>`.

The catalogue fills two gaps:

- Price: when genai-prices has no price for an OpenAI model, the price
  table uses the OpenRouter price of its twin. The twin price must give an
  input and an output rate above zero. Else the price stays unknown, and
  the meter treats the model as a model with no price.
- Context window: when the model profile gives no context window, the app
  uses the catalogue window of the model or of its twin. Else it uses the
  fallback window (200,000 tokens).

### List the catalogue

`GET api/models/catalogue` returns the catalogue:

```json
{
  "sources": {
    "genai_prices": {"snapshot": "2026-12-05T00:57:49"},
    "openrouter": {
      "refreshed_at": "2026-12-05T01:00:00+00:00",
      "error": null,
      "error_at": null
    }
  },
  "refresh_enabled": true,
  "total": 1,
  "models": [
    {
      "provider": "openai",
      "model": "gpt-6.2-sol",
      "name": "GPT-6.2 Sol",
      "context_window": 1050000,
      "prices": {"input": 2.0, "output": 10.0, "cache_read": 0.1,
                 "cache_write": 2.5},
      "reasoning": true,
      "reasoning_efforts": ["high", "low", "max", "medium", "xhigh"],
      "first_seen": null,
      "sources": ["genai-prices"],
      "allowed": true,
      "tier": "standard",
      "note": "good at code review",
      "has_key": true,
      "usage": {
        "window_days": 7,
        "by_purpose": [
          {
            "purpose": "machine",
            "calls": 3807,
            "error_rate": 0.0058,
            "errors": {"refusal": 2, "timeout": 5, "other": 15},
            "ttft_p50_s": 2.1,
            "ttft_p90_s": 4.8,
            "decode_tps_p50": 61.5,
            "usd_per_call_mean": 0.026,
            "usd_per_call_p90": 0.041,
            "estimated_calls": 3,
            "first": "2026-12-02",
            "last": "2026-12-09"
          }
        ]
      }
    }
  ]
}
```

(The values of `usage` in this example are invented.)

Query parameters, each optional:

| Parameter | Effect |
|---|---|
| `provider` | `openai`, `openrouter` or `anthropic`: only the models of this provider. The `anthropic` models are the Claude models of genai-prices (TASK-195). |
| `q` | Only the models whose ID or name contains this text, case ignored. At most 200 characters. |
| `reasoning` | `true`: only the models that take a reasoning setting. `false`: only the others. |
| `limit` | At most this many models, 1 to 5000. `total` counts the matches before the limit. |
| `usage` | `7d` (the default) or `30d`: the window of the `usage` block. `none`: no `usage` field (TASK-222). |
| `purpose` | Only the figures of this meter purpose, for example `machine`. Lowercase letters, digits and `_`, at most 64 characters. |
| `sort` | The order of the models (TASK-226). `price`: the input rate plus the output rate (USD per million tokens), lowest first. A model with no input or no output rate comes last. `tier`: the operator tier (setting `model_labels`): `light`, `standard`, `heavy`, then the models with no tier. Models with the same sort value keep the catalogue order. The app sorts all matches, then applies `limit`. Without `sort`, the catalogue order stays. |

- `sources.genai_prices.snapshot` is the time of the genai-prices data.
- `sources.openrouter.refreshed_at` is the time of the last good fetch of
  the OpenRouter list, or `null`. `error` and `error_at` hold the last
  failed fetch since then, or `null`.
- `refresh_enabled` is `false` when the option
  `refresh_openrouter_prices` is off.
- `prices` holds the base rates in USD per million tokens, or `null` when
  no source gives a price. A rate that the source does not give is `null`.
- `reasoning` is `true` when the model takes a reasoning setting, or
  `null` when no source says. `reasoning_efforts` lists the efforts that
  the OpenAI profile gives.
- `first_seen` is the time of the first OpenRouter fetch that listed the
  model, or `null` for a model that only genai-prices lists.
- `price_known` is `true` when the meter has a price for a call to the
  model. When it is `false` (no price, or a dynamic one), a call fails with
  `provider_error` (`PriceUnknownError`), unless the setting `unknown_price_reserve_usd` is set.
  `prices` can show rates of one source while the meter refuses the model,
  for example when the OpenRouter list gives a dynamic price.
- `allowed` is `true` when the setting `allowed_models` of at least one
  harness allows the model. `allowed_kinds` lists the kinds of those
  harnesses (TASK-208.4).
- `tier` and `note` are the operator label of the model (setting
  `model_labels`, TASK-223), each `null` when not set.
- `usage` is the measured use of the model (see "Measured use of a
  model"), or `null` when the window has no call of the model.
- `has_key` is `true` when an API key is set for the provider of the
  model (TASK-229). A key is "set" when the settings or the options hold
  a key for the provider. The app does not call the provider to test the
  key, so a wrong or expired key still gives `true`. With `false`, each
  call to the model fails. The answer never holds the key value. The permissions
  panel of a machine shows the cause for a model with no key.

A bad query parameter returns 400 `invalid_query`.

### Measured use of a model

TASK-222 (TASK-172 finding). The `usage` block of a model gives the use
of the model by all agents of the installation in the window. The meter
row of each provider call is the source. The block holds no agent ID, so
an agent cannot see the work rhythm of another agent.

The block has `window_days` and `by_purpose`. `by_purpose` holds one
entry for each **purpose** (the job of a call, for example `machine`), the
purpose with the most calls first.
Without the `purpose` filter, it holds at most 5 purposes. Compare models
only for the same purpose: one model can cost 40 times more per call for
one purpose than for another.

| Field | Meaning |
|---|---|
| `calls` | The count of calls in the window. Always present. |
| `error_rate` | The share of calls that failed, 0 to 1. |
| `errors` | The count of failed calls of each class. `refusal`: the provider refused the request before it read it. `timeout`: the error names a timeout. `other`: each other error, also a call that completed without a usage report from the provider. |
| `ttft_p50_s`, `ttft_p90_s` | The time to first token (TTFT) in seconds: the time from the send of a request to the first streamed event. p50 is the median; p90 is the value below which 90 % of the calls fall. Only streamed calls count. |
| `decode_tps_p50` | The median decode rate: output tokens per second after the first event. A call with fewer than 50 output tokens does not count. Hidden reasoning can make the rate low. |
| `usd_per_call_mean`, `usd_per_call_p90` | The cost of one call in USD. A call with an estimated cost (`cost_source` `estimated` or `reserved`) does not count. A refusal does not count: it did no work. |
| `estimated_calls` | The count of calls with an estimated cost. |
| `first`, `last` | The dates of the first and the last call in the window. |

Each field except `calls` and `estimated_calls` is `null` when the
purpose has fewer than 20 calls. A percentile or a mean is also `null`
when it has fewer than 20 samples. So `first` and `last` do not show the
dates of a few calls of one agent. The app caches the figures of each
window for 10 minutes. An index on `provider_calls` (`model`, `purpose`,
`started_at`) serves the query. The app reads the index in short steps:
one seek for each model and each purpose, and pages of at most 500 rows.
Other database work runs between the steps.

### Refresh the catalogue

`POST api/models/catalogue/refresh` fetches the OpenRouter model lists now,
also when the stored copy is less than one day old. It takes no body. It
returns `{"sources": {...}}` with the new state. A failed fetch keeps the
stored copy.

| Status | Code | Reason |
|---|---|---|
| 409 | `refresh_disabled` | The option `refresh_openrouter_prices` is off. |
| 502 | `refresh_failed` | The fetch failed. The message gives the reason. |

### The price that an override replaces

`GET api/models/list-price?model=<price provider>:<model>` gives the price of
a model without its price override (TASK-292.18). It is the price that the
meter uses when the setting `price_overrides` has no row for the model.

```json
{"model": "openai:gpt-6.2-sol", "source": "genai-prices:openai",
 "prices": {"input": 2.0, "output": 10.0, "cache_read": 0.1,
            "cache_write": 2.5}}
```

The rates are in USD per million tokens, for the lowest price tier. A rate
that the source does not give is `null`. `source` and `prices` are `null`
when no source has a fixed price for the model. A `model` with no provider
or no model ID gives 400 `invalid_query`.

## Settings

These routes manage the settings of the installation (design section 7.2).
The settings area of the UI uses them.

Terms:

- **General setting**: a setting of the whole app, for example the
  provider prices. Its stored name is its plain name.
- **Harness setting**: a setting that applies only to the agents of one
  harness (TASK-208.4). The descriptor of the harness lists it (`settings`
  in "Harnesses"). The app stores it under its **scoped name**
  `<kind>.<name>`, for example `machine.allowed_models`. A harness reads only
  its own scoped names. Two harnesses can have different values of the
  same setting.

- **Stored value**: a value that the user set. `null` means that the user
  set no value.
- **Default**: the value from the app options. The app uses it when the
  stored value is `null`.
- **Hint**: the masked form of an API key: `…` and the last four
  characters. A key with fewer than 20 characters has no hint.

The API never returns an API key, also not in an error or a change event.
The app never writes a key to the log.

### Settings object

`GET api/settings` returns the settings object:

```json
{
  "keys": {
    "openai": {"set": true, "hint": "…abcd", "source": "settings",
               "default_source": "environment",
               "saved_at": "2026-12-08T09:30:00+00:00"},
    "openrouter": {"set": false, "hint": null, "source": null,
                   "default_source": null, "saved_at": null},
    "anthropic": {"set": false, "hint": null, "source": null,
                  "default_source": null, "saved_at": null}
  },
  "settings": {
    "low_credit_threshold_usd": null,
    "price_overrides": null,
    "...": null,
    "machine.daily_budget_usd": 5.0,
    "machine.record_retention": null,
    "...": null
  },
  "defaults": {
    "low_credit_threshold_usd": 5.0,
    "price_overrides": {},
    "...": null,
    "machine.daily_budget_usd": 5.0,
    "machine.record_retention": {"audit_read_days": 14,
                                 "audit_reads_per_agent": 100000,
                                 "chat_days": 400, "chats_per_agent": 20000},
    "...": null
  },
  "scopes": [
    {"scope": "general", "title": "General",
     "settings": ["low_credit_threshold_usd", "price_overrides", "..."]},
    {"scope": "machine", "title": "Machine",
     "settings": ["machine.daily_budget_usd", "..."]}
  ],
  "model_label_suggestions": {
    "openai:gpt-6-luna": {"tier": "light",
                          "note": "a model for light work"}
  }
}
```

`settings` and `defaults` hold each stored name of each scope.
`model_label_suggestions` (TASK-223) holds suggested labels for the
setting `model_labels`. The UI offers
them; the app stores none of them. `scopes`
lists the general scope first, then one scope for each harness in the
order of `GET api/harnesses`. `scopes[].settings` lists the stored names
of the scope in display order. The UI shows one tab for each scope.

`keys.<provider>.source` says where the key in use comes from:
`settings` (the UI), `environment` (`HAGENT_OPENAI_API_KEY`,
`HAGENT_OPENROUTER_API_KEY` or `HAGENT_ANTHROPIC_API_KEY`), `options` (the `providers` option section),
or `null` (no key). A key in the settings wins over the other sources.
`keys.<provider>.default_source` is the source that the app uses when the
settings hold no key: `environment`, `options` or `null`. A key with
`source` `settings` is therefore modified.
`keys.<provider>.saved_at` is the UTC time (ISO 8601) of the last save of
the key in the settings (TASK-231.8). It is `null` when `source` is not
`settings`.

### Settings scopes

The general settings are `low_credit_threshold_usd`,
`spend_difference_usd`, `price_overrides`,
`genai_prices_auto_update`, `openrouter_anthropic_first_party`,
`cache_lifetime_overrides`, `pin_notify`,
`database_warning_mb`, `stall_threshold_ms`, `true_last_reported` and `model_labels`. Each other setting is a harness setting. A harness
has a harness setting only when its descriptor lists it. Each harness reads
only its own settings. TASK-255 removed the pipeline and code harnesses
with their settings. The table `code_settings_backup` keeps the last values
of the code harness.

TASK-305 removed the general settings `anthropic_max_output_tokens` and
`compaction_max_output_tokens`. They had no effect: a machine names the limit in
its own request. The app ignores a stored value of them, and a change or a reset
that names them. The other settings of the request still apply.

The app reads the setting names of an old history entry as the names that
took their values. A name of a removed setting names no setting. A restore
of an old entry therefore works.

The settings (the plain names):

| Setting | Content |
|---|---|
| `daily_budget_usd` | Harness setting. The daily budget of all agents of the harness together, in USD, 0 to 10000. The calls of no agent that the harness pays count too (TASK-231.6). When it is spent, the turns of these agents stop until the next day. Agents of another harness continue. The default is the option `installation_daily_budget_usd`. |
| `agent_daily_budget_usd` | Harness setting. The default daily budget of an agent of the harness in USD, 0 to 10000. It applies to an agent whose definition has `budget.daily_usd` set to `null`, and it is the budget of a new agent in `GET api/agents/defaults?kind=<kind>`. |
| `low_credit_threshold_usd` | TASK-186. The credit balance of the OpenRouter account below which HA shows the repair issue `low_credit`, in USD, 0 to 10000. 0 turns the warning off. The default is 5. Only the operator changes it, so that an agent cannot turn off the warning. See "Budgets of all agents today" and `docs/link.md`, "Credit balance". |
| `spend_difference_usd` | TASK-293.12. HA shows the repair issue `spend_difference` when OpenRouter reports this amount in USD more for a day than the app recorded, 0 to 10000. 0 turns the check off. The default is 1. Only the operator changes it, so that an agent cannot turn off the check of its spend. See "Provider spend by day". |
| `price_overrides` | Prices in USD per million tokens, keyed by `"<price provider>:<model>"`, for example `"openai:gpt-6"`. Each value has `input`, and can have `output`, `cache_read`, `cache_write` and `cache_write_lifetimes`. `cache_write_lifetimes` maps a cache lifetime to its cache-write rate, for example `{"12h": 5.0}`. An override wins over the other price sources. |
| `genai_prices_auto_update` | `true` lets genai-prices fetch its newest price data from GitHub once an hour. The model catalogue then lists a new OpenAI model without an app release. The default is `true`. |
| `openrouter_anthropic_first_party` | `true` sends each OpenRouter call of an `anthropic/*` model to the first-party Anthropic API only (OpenRouter provider routing: order `["anthropic"]`, `allow_fallbacks` `false`). OpenRouter then uses no other upstream provider, such as Amazon Bedrock or Google Vertex. When the Anthropic API is not available, the call fails. `false` lets OpenRouter select the upstream. A change applies from the next turn of each agent, without a restart. A turn in progress keeps the old routing. Other models and the OpenAI provider get no routing. The default is `true`. |
| `cache_lifetime_overrides` | Entries of the **lifetime table**, keyed by `"<provider>:<model>"`. The table says which prompt cache lifetimes a model supports, and what a cache write costs for each lifetime. The meter reads it for the price of a cache write. Each value is `{"form": ..., "lifetimes": {<lifetime>: <write multiplier>}, "default": <lifetime> or null, "default_needs_markers": true or false}`. A lifetime is `in_memory`, `5m`, `30m`, `1h`, `12h` or `24h`. The form must suit the provider, and each lifetime and the default must suit the form. An entry adds a model or replaces a built-in entry. An entry with no lifetimes removes the lifetimes of a model. |
| `allowed_models` | The models that agents may use (TASK-109): a list of at most 200 patterns of `"<provider>/<model>"`, for example `"*"` (each model, the default), `"openai/*"` or `"openrouter/anthropic/claude-*"`. A pattern with no `/` must start with `*`, for example `"*claude*"`: `"claude-*"` can never match, because each model starts with its provider. A save changes an empty list to `["*"]` (TASK-231.5). `*` matches any text, also `/`; `?` matches one character; the match is case sensitive. The list has no price limits: the installation daily budget limits cost. A model call that the app charges to an agent with a model out of the list fails before it reaches the provider. `null` allows each model (the default `["*"]`). The default allows the free variants of OpenRouter (model IDs that end in `:free`). Their providers can log the prompts or train on them, so the operator can narrow the list to keep home data from them. |
| `pin_notify` | Who gets a notice of a new pin (TASK-158, see "Pin notice settings"). Only the operator changes it. The default is `{"users": [], "services": []}`: no notice. |
| `record_retention` | Harness setting (TASK-66.16). The retention of the audit and chat rows of agents (see "Retention of agent rows"). An object with 4 fields; each field can be `null` for its default. `audit_read_days` (1 to 3,660, default 14) and `audit_reads_per_agent` (1,000 to 100,000,000, default 100,000): the permitted reads in the audit log. `chat_days` (2 to 3,660, default 400) and `chats_per_agent` (100 to 10,000,000, default 20,000): the messages and the invocations. Only the operator changes it, so that an agent cannot shorten its own audit trail. A change applies at the next prune. |
| `trace_limits` | Harness setting of the machine harness (TASK-210.18). The limits of the stored traces of machine agents (see "Turns and traces"). An object with 7 fields; each field can be `null` for its default. `retention_days` (1 to 90, default 7): a span goes this many days after its start. `spans_per_request` (100 to 100,000, default 5,000), `spans_per_hour` (1,000 to 10,000,000, default 50,000) and `spans_per_day` (1,000 to 100,000,000, default 200,000): the app drops and counts the spans of an agent past them. `mib_per_hour` (16 to 1,000,000, default 256): the trace data that the app writes for one agent in one hour; the app drops and counts the spans past it. `agent_mib` (16 to 1,000,000, default 256) and `install_mib` (16 to 1,000,000, default 2,048): the stored data of one agent and of all agents; the oldest traces go first. Each limit only stops a runaway. Only the operator changes it. A change applies to the next request, and to the stored traces at the next hourly prune. |
| `egress_refused_networks` | Harness setting of the machine harness (TASK-210.40). More networks that the egress proxy refuses for each machine agent, after the DNS answer and also for a listed name (design-machine section 10.2). A list of IPv4 and IPv6 networks in CIDR form, at most 1000. An address with no prefix length is one address (`/32` or `/128`). A save writes the canonical form of each network, for example `2001:db8::/48`. A network with host bits set, a text that is no network and a network twice fail with `settings_invalid`. An IP literal in the egress list of an agent still opens its one address. The default is `[]`. Only the operator changes it, so that an agent cannot open a network of the home. A change applies to the next request, and the proxy closes each open connection to an address in a refused network. |
| `egress_standard_hosts` | Harness setting of the machine harness (TASK-321). The standard list: the hosts that each machine agent with `machine.egress_standard` can reach (design-machine section 10.1). A list of at most 200 entries in the form of `machine.egress`, names only: an IP address fails with `settings_invalid`. A save writes the one form of each entry and removes a repeated entry. An empty list is permitted. `null` takes the built-in list of the app (package managers and code hosts), which the defaults show. A later version of the app can change it. Only the operator changes the setting. A change applies to the next request, closes each open connection to a removed host and writes `permissions.json` again. It makes no version and no wake. A stored value with a wrong type or a bad entry counts as an empty list for each reader, and the app logs it. |
| `default_image` | Harness setting of the machine harness (TASK-264.2). The address of the image of a new machine agent when the person names no other one: an `https` URL with at most 500 characters. An origin of the option `machine.image_origins` can use `http` too. Another form fails with `settings_invalid`. `null` takes the built-in address. The code of the image runs as root in the new machine, so only the operator changes it. A change applies only to new agents. |
| `stall_threshold_ms` | General setting (TASK-231.1). The stall threshold of the stall watch in ms, 500 to 60,000, default 500. A pause of the event loop above it is a stall: the app log gets its stack (see "Diagnostics"). The app applies a change at once. Only the operator changes it, so that an agent cannot hide the stalls that it causes. |
| `true_last_reported` | General setting (TASK-303). `true`: the states show the true `last_reported` of HA, also after a report with the same value (see "HA state times"). The default is `false`. The app applies a change at once. After a change to `false`, a time that moved stands still until the entity changes. Only the operator changes it, because the programs of all agents can depend on the times. |
| `database_warning_mb` | General setting (TASK-219). The used size of the database in MiB above which HA shows the repair issue `database_size`, 0 to 10,000,000. 0 turns the warning off. The default is 4,096. Only the operator changes it. See "Read the database size" and `docs/link.md`, "Database size". |
| `model_labels` | General setting (TASK-223). The operator label of each model: an object keyed by `<provider>:<model>` (the provider `openai`, `openrouter` or `anthropic`), at most 500 entries. Each label has `tier` (`light`, `standard` or `heavy`, or `null`) and `note` (1 to 200 characters, or `null`); one of them at least. The **tier** is the weight class of the model in the judgement of the operator. A twin (the same model through another provider) does not share the label. The catalogue returns `tier` and `note` for each model. The default is `{}`. `model_label_suggestions` of the settings object gives suggestions, not stored values. Only the operator changes it, so that an agent cannot rate the models that it chooses from. A change applies at the next listing or turn. |
| `library_skills_default` | Harness setting. The skills of a new machine agent (TASK-210.30): a list of at most 50 names of shared skills, each once. A change applies only to new agents. A name that the app does not have, or a name twice, fails with `settings_invalid`. Only the operator changes it. The default is `[]`. |

A change takes effect for the next call. It needs no restart.

Only the operator changes the settings: no agent has a route or a tool for
them. The settings service also refuses a change by an agent actor for the
names in `OPERATOR_ONLY_SETTINGS` (`settings/model.py`).

### Change settings

`PATCH api/settings` with an object that names some settings changes only
those settings. The object uses stored names: the plain name of a general
setting, the scoped name of a harness setting. A setting with the value
`null` returns to its default. The response is the settings object.

```json
{"machine.daily_budget_usd": 3, "price_overrides": null}
```

A plain name of a harness setting, or a scoped name that the descriptor
of the harness does not list, is an unknown setting.

Errors: 400 `invalid_json`, 400 `invalid_body` (the body is not an
object), 422 `settings_invalid` (`details` lists the errors in the format
of `definition_invalid`; an unknown setting is an error too).

`defaults` holds the default of each setting. A setting is **modified**
when its stored value is not `null` and differs from its default.

To reset one setting or some settings, send `null` for each of them with
`PATCH api/settings`, or use "Reset settings".

### Reset settings

`POST api/settings/reset`

Body (each field is optional):

```json
{"settings": ["machine.daily_budget_usd"], "api_keys": false,
 "preview": false}
```

- `settings` lists the settings to reset. Without it, the app resets every
  setting.
- `api_keys: true` also deletes the API keys that the settings hold. The
  default is `false`: the keys stay. The app never deletes a key from the
  environment or the app options.
- `"preview": true` saves nothing and returns
  `{"preview": true, "changes": [{"name": ..., "old": <stored value>,
  "new": null, "default": <default>}], "api_keys": ["openai"]}`.
  `api_keys` lists the providers whose key the reset deletes.

Without `preview`, the app makes one settings change and returns the
settings object. The settings history records it.

Errors: 400 `invalid_body` (an unknown field or setting name, or a flag
that is not `true` or `false`).

### Settings history

The app records each settings change: a change, a reset, a restore, and
each change of an API key. A history entry holds the stored values before
and after the change. It never holds the value of an API key: it holds
only whether the settings held a key for each provider.

`GET api/settings/history?limit=50&before=<entry ID>` returns the newest
entries first. `limit` is 1 to 200. `before` returns older entries only.

```json
{"entries": [{
  "id": 7,
  "changed_at": "<time>",
  "actor": {"kind": "person", "id": null},
  "action": "reset",
  "names": ["machine.daily_budget_usd"],
  "before": {"machine.daily_budget_usd": 3.0, "...": null},
  "after": {"machine.daily_budget_usd": null, "...": null},
  "keys_before": {"openai": true, "openrouter": false},
  "keys_after": {"openai": true, "openrouter": false},
  "restored_from": null
}]}
```

- `actor.kind` is `person` (a request through the management API) or `app`.
  An old entry can have `agent`. `actor.id` is `null` for a person: the app
  knows no user. An old entry can hold an HA user ID.
- `action` is `change`, `reset`, `restore`, `key_set` or `key_delete`.
- `names` lists the changed settings. A key change names
  `api_key.<provider>`.

`POST api/settings/history/{entry_id}/restore` with `{"to": "before"}` or
`{"to": "after"}` (the default) returns the settings to the state before
or after that entry. `before` undoes the change. The restore is a new
settings change with `action` `restore` and `restored_from` set. A restore
never changes an API key. It returns the settings object.

The body can also name `base_id`, the ID of the newest history entry that
the client read. If a newer entry exists, the app changes nothing and
answers 409 `settings_conflict`, with `current_id` in `details`.

Errors: 400 `invalid_body`, 404 `history_not_found`, 409
`settings_conflict`.

### Pin notice settings

```json
{"users": ["<HA user ID>"], "services": ["notify.mobile_app_<device>"]}
```

The app sends one HA notification for each new pin of an agent (see
"Pins"). When the message names people (`to`), only the `users` among them get it,
and the `services` get nothing. A user whose phone or tablet took the notice through Web Push gets no
normal one. A computer does not replace it (`design.md`, "Web Push notices"). `users` holds HA user IDs (32 hexadecimal characters), each at
most once. The app sends to the mobile app phones of the person of each
user (see "Phones of a user"). `services` holds
notify services, each at most once. The app stores them without
`notify.`. Each list has at most 50 entries. The notification has no
actions.

The notification holds the agent name and the **pin title**. The title is
text of the agent model. It is the only text of the model in a
notification of the app. The app cuts
the title to 120 characters and puts it on one line. It replaces each
secret value (an API key, the link secret) with `[redacted]`, also in the
`titles` of the HA sensor. A failed send does not stop the pin. The app
logs it. At most 10 notices go out for each agent in one hour (see
"Pins").

The migration of TASK-158 set `pin_notify` one time from the stored
`approvals` setting of that release: `users` got each phone approver with
no `notify_services` entry, and `services` got each service of the
`notify_services` entries. TASK-159 removed the `approvals` setting. A
backup table of the migration keeps its last value.

#### Phones of a user

The app finds the phones of a user through the HA `person` entity whose
user is that user, then its device trackers of the mobile app. The app
sends to a service only if the service exists and exactly one mobile app
device has its name. Otherwise it logs the problem and does not send.

Limit: a user can link any device tracker to a person. A notice can
therefore reach the phone of another person. A notice has no actions, so
that phone cannot act on it.

### API keys

- `PUT api/settings/keys/{provider}` with `{"key": "<API key>"}` stores
  the key of `openai`, `openrouter` or `anthropic`. A key has 8 to 512 printable ASCII
  characters with no spaces. The response is the settings object.
- `DELETE api/settings/keys/{provider}` deletes the stored key. The app
  then uses the environment or the option key, if there is one. The
  response is the settings object.

Errors: 400 `invalid_body` (the body is not `{"key": ...}`), 404
`not_found` (an unknown provider), 422 `invalid_key`.

## GitHub connection

TASK-66.11.1, design-code-first section 21. The app pushes each repository
of a machine agent with a remote (definition field `machine.repos`) to
GitHub. It
uses a private **GitHub App**: an integration that GitHub owns, not a user
account. The operator makes the App with the **manifest flow**: the browser
posts a description of the App (the manifest) to GitHub, the operator
confirms, and GitHub sends the browser back with a one-time code. The app
exchanges the code for the App ID, the client ID and the private key.

The App has one permission, repository contents (read and write), and no
webhook. For each push the app makes an installation token (valid for one
hour) and gives it to git as the password of the user `x-access-token`.

No route, error text, log line or change event holds the App ID, the
client ID, the private key, the installation ID or a token. The app keeps
them in `github-app.json` in the data folder, mode 0600. The export of the
data folder leaves the file out.

The **connection state** (the body of `GET api/github` and of several
routes below):

| Field | Meaning |
|---|---|
| `connected` | `true` when the app holds an App. |
| `slug` | The URL name of the App, or `null`. |
| `owner` | The GitHub account or organization that owns the App, or `null`. |
| `installed` | `true` when the App is installed (the app holds an installation). |
| `manage_url` | The install page of the App: `https://github.com/apps/<slug>/installations/new`. There the operator picks the repositories. `null` with no App. |
| `app_url` | The public page of the App, or `null`. |

Routes:

- `GET api/github` gives the connection state.
- `POST api/github/connect` with `{"return_url": "<address>",
  "organization": "<name>" | null}` starts the flow. The response is
  `{"action": "<URL>", "manifest": "<JSON text>"}`. The UI posts a form
  with the field `manifest` to `action` in the top window. `action` is
  `https://github.com/settings/apps/new?state=<state>`, or
  `https://github.com/organizations/<organization>/settings/apps/new?state=<state>`.
  The manifest sets `public: false`, `default_permissions: {"contents":
  "write"}`, `hook_attributes: {"url": <return_url>, "active": false}`,
  `redirect_url`, `setup_url` and `url` to `return_url`, `setup_on_update:
  false` and a name `hagent-<6 hex>`.
  - `return_url` is the address that GitHub sends the browser back to. It
    must be an `http` or `https` address with no query, no fragment and no
    user, on the origin of the request (the `Origin` header). It
    is the UI origin and its base path.
  - Errors: 403 `origin_required` (no `Origin` header), 403
    `foreign_return_url`, 400 `invalid_return_url`, 400
    `invalid_organization`, 409 `already_connected`.
- `POST api/github/created` with `{"code": "<code>", "state": "<state>"}`
  takes the return of the manifest flow. The app uses up the state, then
  exchanges the code at `POST https://api.github.com/app-manifests/{code}/conversions`.
  It stores the App ID, the slug, the client ID, the owner and the private
  key. It does not store the client secret or the webhook secret. The
  response is `{"install_url": "<URL>", "github": <connection state>}`:
  the install page of the App with a new state.
  - A wrong, used or expired state gives 400 `bad_state`, with no call to
    GitHub and no stored change. A state lives for one hour and works one
    time, also when the step then fails.
  - 400 `invalid_code`: `code` is not a text. 400 `bad_code`: the code has
    characters other than letters, digits, `_` and `-`. The app sends no
    call to GitHub for these two errors.
  - A failed exchange stores nothing: 502 `github_unreachable`,
    `github_refused`, `github_bad_answer` or `github_permissions` (the App
    has a permission other than contents and metadata).
  - 409 `connection_changed`: a disconnect, or another return of the
    manifest flow, stored or removed the credentials during the exchange.
    The app stores nothing. The operator starts again.
- `POST api/github/install` starts a new install step (for example after
  the operator removed the installation on GitHub). The response is
  `{"install_url": "<URL>"}`. Error: 409 `not_connected`.
- `POST api/github/installed` with `{"installation_id": "<number>",
  "state": "<state>" | null}` takes the return of the install step (the
  setup URL of the App). GitHub does not document that the install page
  passes `state` on to the setup URL. So a missing state takes the newest
  open install step, and a given state must match. Then the app reads
  `GET https://api.github.com/app/installations/{installation_id}` with a
  JWT of the App: the installation must belong to the App (`app_id`) and
  have no other permission. Only a successful check uses up the install
  step. A failed check leaves it open, so a forged `installation_id` does
  not end the step of the operator. The response is the connection state.
  - Errors: 400 `bad_state`, 400 `invalid_installation` (not a positive
    number), 400 `foreign_installation`, 400 `github_permissions`, 409
    `not_connected`, 409 `connection_changed` (a disconnect or another
    install return during the check), 502 `bad_key` (the stored private
    key cannot sign the JWT), 502 for a failed call to GitHub
    (`github_unreachable`, `github_refused`, `github_bad_answer`). Each
    error stores nothing.
- `DELETE api/github` removes the stored credentials and ends each open
  step. The App stays on GitHub: the operator deletes it there. The
  response is the connection state.

Each change of the connection sends the change event `github` `updated`.

## UI files

`GET {tail}`: each path that does not start with `api/` is a UI path.

- The files below `assets/` have a hash of the content in the name. A browser
  can keep them. Each other file has `Cache-Control: no-cache`, so the browser
  asks for it again. This includes `index.html`, `sw.js` (the service worker)
  and `manifest.webmanifest` (TASK-267.3).
- With the login on, each file needs a session. So the link to the manifest has
  `crossorigin="use-credentials"`.

- A file of the UI build: the app sends the file.
- A path with a file extension and no file: 404 `not_found`.
- Any other path: `index.html`, so that a deep link opens its screen.

The app adds `<base href="/">` to `index.html`. The UI router reads its
base path from this element, and the UI resolves its relative API URLs
against it.

### Ingress options

The `ingress` section of the app options (`options.json`) sets who can open
the UI. The name is from the removed HA app install; the keys did not
change.

| Key | Default | Content |
|---|---|---|
| `allowed_addresses` | `[]` | The addresses and CIDR networks that can connect. With an empty list, the app refuses every request and logs a warning at start. For local development, use `["127.0.0.1", "::1"]`. |
| `trusted_proxies` | `[]` | The addresses and CIDR networks of the HTTP proxies in front of the app. See below. |
| `ui_dir` | `""` | The directory of the UI build. An empty value selects `components/web/dist` in the source checkout. |
| `ui_origins` | `[]` | The origins (`scheme://host[:port]`) at which the operator opens the UI, for the Origin check. `link.host` with the app port and with no port, and loopback names, are always allowed. Add an origin when you open the UI by another name or port, for example `["http://hagent.lan"]`. |

A **trusted proxy** can give the address of the client in `X-Forwarded-For`
(TASK-293.13). `allowed_addresses`, the sandbox origins and the log then use the address
of the client, so `allowed_addresses` lists the clients and not the proxy.

- The client is the last address of the list that is no trusted proxy. The start of the
  list proves nothing, because a client can send the header too.
- A list with no valid address at this place gets 403 `forbidden`. With no header, the
  proxy itself is the client.
- For a connection from each other address, the header has no effect. With an empty
  `trusted_proxies`, the app reads no forwarded header at all. It never reads `Forwarded`,
  `X-Real-IP`, `X-Forwarded-Proto` or `X-Forwarded-Host`.
- A network with each address, such as `0.0.0.0/0`, stops the start.

### Login options

The `login` section of the app options turns the login on (TASK-267.1).

| Key | Default | Content |
|---|---|---|
| `ha_url` | `""` | The origin of HA in the browser of a person, for example `https://ha.example`. It can differ from `HAGENT_HA_URL`. An empty value turns the login off. |

With `ha_url`, `ingress.ui_origins` must have at least one `https` origin. Else
the app does not start. A person can sign in only at such an origin.

### Provider timeout options

The `providers` section of the app options has this key for the streamed model
calls of a machine (TASK-76). In a **streamed request**, the provider sends the
reply in chunks as it makes them.

| Key | Default | Content |
|---|---|---|
| `chat_read_timeout_seconds` | `120` | The longest wait for the next chunk of a chat request, in seconds. A stream with no chunk for this time fails with a timeout. The connect timeout is 10 s. A value above the request limit is cut to that limit, and the app logs a warning at start. |

The **request limit** is fixed at 900 s (TASK-82.1 removed the option
`chat_request_timeout_seconds`). It is the read timeout of an unstreamed model
call of a machine. An old stored value of the removed option still loads, so
that an upgrade does not fail.

A failed call with no usage costs an estimate when the provider can have
read it: a read timeout or a cancel, before or after
the first chunk, a transport error after the send, or an error event
inside an open stream (TASK-169, TASK-175). The estimate is the input of
the reservation at the uncached input rate, plus the streamed output
estimate, at most the reservation (`cost_source` `estimated`). The same
rule applies to an unstreamed request, with no output part. An HTTP error
before the stream opens, or a connection that never sent the request,
costs nothing. A request that the provider
refuses (an HTTP 4xx status except 408, a spent quota or a rate limit)
costs nothing (`cost_source` `refused`). An error event inside an open
stream is not a refusal. A failed stream with usage costs
that usage.

The other keys are in `ProvidersConfig`
(`components/hagentd/src/hagent_app/providers/config.py`).

## Pins

An agent **pins** a chat message when it needs a response from the
operator (TASK-158): a fact or a decision that only the operator has.
Nothing waits. The agent goes on with its work. The operator replies to
the pinned message in the chat, replies and unpins it, or unpins it.

Terms:

- **Chat message of the agent**: a message that the agent posted. Its
  **message ID** is `post-<32 hex>`. An old message can have the ID
  `turn-<turn ID>`.
- **Pin**: a mark on one chat message of the agent, with a short title.
  The pin is **open** until the operator or the agent unpins it. A
  message has at most one open pin.
- **Reply**: a chat message of the operator that answers a pin.

A machine agent pins a message through its channel ("Chat of a machine
agent"). An agent has at most 20 open pins and can add 120 in one hour. Each new pin sends one notice
(see "Pin notice settings") and a `pins` change event. A runaway guard
limits the notices: at most 10 for each agent in one hour. Above the limit,
the app logs the pin and sends no notice. The pin itself works.

### Pin object

```json
{"id": "<32 hex>", "agent_id": "...", "message_id": "post-<32 hex>",
 "title": "Room order", "pinned_at": "...", "open": true,
 "critical": false, "kind": "question", "state": "open",
 "question": {"choices": [{"id": "yes", "label": "Yes"}], "expires_at": null},
 "unpinned_at": null, "unpinned_by": null,
 "message": {"text": "...", "at": "...", "turn_id": 13},
 "reply_count": 1,
 "replies": [{"invocation_id": "<32 hex>", "user_id": null,
              "user_name": null, "text": "...", "at": "..."}]}
```

- `title` and `message` are text of the agent. `message` is `null` when
  the message is not there any more.
- `critical` is true when a machine agent sent the message with
  `notify: "critical"` and its definition has `machine.notify_critical`.
- `kind` says what the pin asks (TASK-210.26): `question` or `request` (a
  harness request) for a machine agent, else `notice`. `state` is the state of
  the question or the request, and null for a notice. `question` is null for the
  other kinds.
- `unpinned_by` is `agent` or `operator`. An old pin can hold an HA user ID.
- `user_id` and `user_name` of a reply name the person (see "The person of a
  record"). An old reply can hold an HA user ID with no name.
- `replies` holds the newest 20 replies in a list, and each reply in a
  reply or unpin result.

### List open pins

`GET api/pins` returns `{"pins": [...]}`: the open pins of all agents
that exist, newest first. Each pin also has `agent_name`.

`GET api/agents/{id}/pins` returns `{"agent_id", "pins"}`: the pins of
one agent, newest first. The query `state` is `open` (the default)
or `all`. `limit` is 1 to 200 (default 50).

### Reply to a pin

`POST api/agents/{id}/pins/{pin_id}/reply` with
`{"text": "...", "unpin": false}`. `text` is 1 to 8000 characters.
`unpin` is optional.

The app sends the text as a chat message of the operator (see "Chat"),
with `reply_to`: the pin ID, the message ID, the title and the quote. Then
the app stores the reply, and with
`unpin: true` it unpins the pin. The answer is 202 with
`{"invocation_id", "pin"}`.

- A pin of another agent, or a missing pin, gets 404 `pin_not_found`.
- A refused chat message (for example the agent is off) stores nothing:
  no reply and no unpin.
- A reply to a pin that is not open is allowed.

### Unpin a pin

`POST api/agents/{id}/pins/{pin_id}/unpin` unpins the pin and returns the
pin object. An unpin of a pin that is not open changes nothing and
returns 200.

## Integration link

The HA integration connects to the app over a WebSocket, the **integration
link**. `docs/link.md` describes the link protocol. The management UI does
not use the link.

`GET api/link/ws` opens the link. It is the only path that the address
guard does not check (the exact path, not its subpaths), because HA Core connects from its own address. The
request must carry `Authorization: Bearer <secret>`. Without the right
secret, the app answers 401 `unauthorized` and does not open the WebSocket.

### Set-up information

`GET api/integration` returns what the integration set-up needs. The
address guard checks this route like every other route, so only an allowed
address can read the secret. The operator enters the values in the set-up of
the integration in HA.

```json
{"host": "<app host name>", "port": 8099, "path": "/api/link/ws",
 "secret": "<shared secret>", "protocol": 1, "revision": 2,
 "connections": 1}
```

- `host`: the option `link.host`, else the host name of the container.
- `secret`: the shared secret. The app creates it on the first start and
  keeps it in the file `link_secret` in the data directory (mode 0600).
- `protocol` and `revision`: the link protocol version and its revision
  (`docs/link.md`).
- `connections`: the number of open link connections.

`GET api/integration/state` returns only `{"connections": 1, "config_files": "on", "last_reported": "off"}`, without the secret.
Settings > System shows it. `config_files` says if hagent can use the config files of HA
(TASK-300): `on`, `off` (the option of HA is off), `unknown` (the integration did not say
it yet), `no_link` or `old_integration`. `last_reported` says which `last_reported` the
agents get (TASK-303). `on` is the true one. Each other value says why the times are as
before: `off` (the setting is off), `refresh_off` (`states.report_refresh_seconds` is 0),
`no_link` or `old_integration`.

### A new secret

`POST api/integration/secret` makes a new link secret (TASK-293.15). It takes no
body. The app writes the secret to its file, closes each link connection, also one
that still starts, and refuses the old secret. It ends each socket in 5 seconds, also when the client does not
answer. The response is the same object as of
`GET api/integration`, with the new secret. The address guard, the Origin check
and the login check this route like every other route.

The integration then asks for the new secret in HA (`docs/link.md`, "Behaviour of
the integration"). An older integration does not ask: the user adds the integration
again with the same host and port and the new secret. Until a user enters it, HA has no link: the entities are
unavailable and the actions fail.

- 500 `secret_not_saved`: the app cannot write the file. The old secret stays, and
  the connections stay open.
- 503 `not_ready`: the app is not ready.

### Link options

The `link` section of the app options has these keys:

| Key | Default | Content |
|---|---|---|
| `host` | `""` | The host name or address at which HA reaches the app. An empty value selects the host name of the container. |
| `refresh_seconds` | `300` | The interval of the full agent refresh on the link (cost today and budget state). |
| `agent_update_seconds` | `10` | The shortest interval between two reads of the run durations of one agent for the agent snapshot (`docs/link.md`, revision 10). Status changes still send the snapshot at once. 0 reads the durations for each snapshot. |

The keys `discovery` and `supervisor_url` of the removed HA app install have
no effect. An `options.json` with them still loads.

## Inspect

The inspect routes are read-only (design section 7.2, "Inspect"). They
read the records that the runtime writes: invocations, the tool audit log,
provider calls and triggers. "Turns and traces" gives the turns of a
machine agent.

Terms:

- **Invocation**: one request to an agent, from any source (design section
  9). The router writes one record for each invocation.
- **Trace**: the full record of one invocation: the request, each audited
  tool call, each provider call, the result and the cost.
- **Scope decision**: `allowed` or `denied`. The executor writes an audit
  row for each denied call and each change to HA. A tool call without an
  audit row passed the scope check, so its decision is `allowed`.
- **Effective scope**: the HA scope of an agent, resolved to entity IDs
  with the current HA registries and states.

Rules for all inspect routes:

- No route returns an API key, the link secret or an old approval action
  ID. The app replaces each approval action ID and approval tag of an old
  record with
  `[redacted]`. It also replaces each stored API key and the link secret
  with `[redacted]` in every response, also inside error text and tool
  results.
- `limit` is 1 to 500. The default is 100.
- `agent_id` is optional where this section does not put it in the path.
  It must be 32 hexadecimal characters.
- A query parameter that is not valid gives 400 `invalid_query`.
- Before the app is ready, each route gives 503 `not_ready`.
- Money fields end in `_usd` and hold US dollars as JSON numbers.

### List invocations

`GET api/inspect/invocations?agent_id=&source=&path=&status=&q=&since=&before=&dry_run=&limit=`

Returns the newest invocations first, and `now`: the time of the app
before the query, in UTC. A client that asks for newer invocations later
uses `now` as `since`, so that the client clock never counts:

```json
{"now": "2026-11-21T10:00:00.123456+00:00",
 "invocations": [{"id": "<32 hex>", "agent_id": "<32 hex>",
  "source": "invoke", "source_key": "invoke", "conversation_id": null,
  "dry_run": false, "created_at": "...", "started_at": "...",
  "finished_at": "...", "status": "ok", "path": "machine",
  "fallback_reason": null, "error_code": null, "request_id": null,
  "agent_version": 3, "rule_id": null, "rule_version": null, "rule_detail": null,
  "pipeline_version": null, "coalesced_into": null,
  "turn_id": null, "result_preview": "21.5",
  "cost_usd": 0.0021, "input_tokens": 900, "uncached_input_tokens": 300,
  "cache_read_tokens": 600, "cache_write_tokens": 0, "output_tokens": 40,
  "reasoning_tokens": 12}]}
```

| Parameter | Content |
|---|---|
| `source` | The source of the invocation, for example `invoke`, `schedule` or `assist`. |
| `path` | `machine` or `fallback`. Old invocations of the removed harnesses have `rule`, `agent_turn`, `code` or `conversation`. |
| `status` | `queued`, `running`, `ok`, `fallback`, `error`, `cancelled` or `coalesced`. |
| `q` | The history search. A text match that ignores case, on the request, the result and the error of the invocation. At most 200 characters. |
| `since` | An ISO time with a time zone, in the years 1970 to 9000. Only invocations created at or after it. With `before`, it gives a date range. |
| `before` | An ISO time. Only invocations created before it. Use the `created_at` of the last item to load the next page. The app converts a time with another offset to UTC first. |
| `dry_run` | `true` adds test invocations. The default is `false`. |

`result_preview` is the first line of the result, or of the error when
the invocation has no result. A text result shows as plain text, other
results as JSON text. The preview has at most 160 characters. The app
reads the first 2000 characters after the leading white space, replaces
each whole secret, and then drops the end of a cut text that can hold a
part of a secret. It is `null` when the
invocation has no result and no error, for example while it runs.

`request_id` is the provider request ID of the provider error that ended
the invocation (TASK-91). A **provider request ID** is the value of the
response header `x-request-id` that OpenAI and OpenRouter send. The
support of the provider finds a request by it. It is `null` when the
invocation did not end with a provider error, or when the response had no
such header. The provider calls of every invocation have their own `request_id` (see
"Read an invocation trace").

`coalesced_into` is the ID of the head of a part (see "Event and schedule
data"): the invocation that answered a `coalesced` part, or the cancelled
head of a `cancelled` part. It is `null` for every other invocation.

`cost_usd` is the cost that the router recorded when the invocation ended.
The trace sums the provider calls, which can include later background
cost.

The token fields are the sums of the provider calls of the invocation:

- **Uncached input** is the input tokens without the cache-read and
  cache-write tokens. The sum clamps each call at 0.
- `input_tokens` includes the cache-read and cache-write tokens.
- `output_tokens` includes `reasoning_tokens`. **Reasoning tokens** are
  the output tokens that the model used to reason. The provider bills them
  as output.
- An invocation without provider calls has 0 in each token field.

#### Run durations in HA

The integration link sends the duration of the last run of each agent, with
the mean and the 95th percentile of the last 100 (TASK-153, `docs/link.md`,
"Run durations"). It reads the same rows as this route: the duration is
`finished_at` minus `started_at`. HA shows it as the sensor "Last run
duration" of the agent device.

### Invocation summary

`GET api/inspect/invocations/summary?agent_id=&since=&until=&bucket=&dry_run=`

Returns the invocation counts, the cost and the tokens in a time range, by
bucket. A **bucket** is one hour or one local day of the range.

```json
{"since": "2026-11-20T10:00:00+00:00", "until": "2026-11-21T10:00:00+00:00",
 "bucket": "hour",
 "total": {"count": 40, "cost_usd": 0.42,
           "by_path": {"rule": 0, "agent_turn": 0, "fallback": 1,
                       "code": 0, "conversation": 0, "machine": 38,
                       "none": 1},
           "by_source": {"invoke": 12, "schedule": 28},
           "by_status": {"ok": 38, "fallback": 1, "running": 1},
           "input_tokens": 50000, "uncached_input_tokens": 20000,
           "cache_read_tokens": 30000, "cache_write_tokens": 0,
           "output_tokens": 2000, "reasoning_tokens": 500},
 "buckets": [{"start": "2026-11-20T10:00:00+00:00",
              "end": "2026-11-20T11:00:00+00:00",
              "...": "the total fields"}]}
```

| Parameter | Content |
|---|---|
| `since` | An ISO time with a time zone. The start of the range. The default is `until` minus 24 hours (`hour`) or minus 30 days (`day`). |
| `until` | An ISO time with a time zone. The end of the range (not included). The default is now. |
| `bucket` | `hour` (the default) or `day`. |
| `dry_run` | `true` adds test invocations. The default is `false`. |

- The local time zone of the app aligns the buckets: an hour bucket starts
  at a full local hour, a day bucket at local midnight. A day has 23 or 25
  hours when the clock changes. The app reads the zone from `TZ`, else it
  uses the current offset of the system clock.
- `buckets` lists every bucket of the range in time order, also the
  buckets without invocations. The app cuts the first and the last bucket
  to the range. `start` and `end` have the local offset. Use them as
  `since` and `before` of "List invocations" to list the invocations of
  one bucket.
- `by_path` counts each path. `none` counts the invocations without a
  path, for example the invocations that run, that the router refused, or
  that merged into another invocation (`coalesced`).
  `by_source` and `by_status` hold only the values that occur.
- `cost_usd` and the token fields have the same meaning as in "List
  invocations".
- The range is at most 31 days for `hour` and at most 366 days for `day`.
- `since` and `until` are in the years 1970 to 9000.
- The retention (setting `machine.record_retention`, TASK-214) deletes old
  invocation rows. The cap (`chats_per_agent`) can delete rows
  that are older than 8 days. So the counts of a range older than 8 days
  can become smaller. The cap keeps each invocation that a provider call
  names, so `cost_usd` and the token fields do not change.

Error: 400 `invalid_query` for a time without a time zone or outside
the years 1970 to 9000, a `since` that is not before `until`, or a range
that is too long.

### Read an invocation trace

`GET api/inspect/invocations/{invocation_id}`

`invocation_id` is 32 hex characters. Another form, or an ID with no data,
gives 404 `invocation_not_found`.

```json
{"invocation": {"...": "the list fields", "request": {}, "result": 21.5,
                "error": null},
 "coalesced": {"count": 0, "invocation_ids": []},
 "inbox_items": [{"...": "the inbox items of the invocation"}],
 "audit": [<audit entry>],
 "provider_calls": [{"id": 1, "started_at": "...", "finished_at": "...",
   "call_type": "chat", "purpose": "machine", "provider": "openai",
   "model": "...", "status": "ok", "error": null, "request_id": null,
   "upstream": null, "web_searches": 0,
   "stream": {"streamed": true, "events": 52, "first_event_s": 1.2,
              "last_event_s": 4.8, "silent_s": 0.1,
              "parts": {"thinking": 1, "text": 1}, "bytes": 610,
              "estimated_output_tokens": 153},
   "input_tokens": 900,
   "uncached_input_tokens": 300, "cache_read_tokens": 600,
   "cache_write_tokens": 0, "output_tokens": 40, "reasoning_tokens": 12,
   "cache_hit_ratio": 0.667, "cache_lifetime": "12h",
   "cache_lifetime_sent": true, "reasoning_effort": "low",
   "reasoning_effort_sent": true,
   "rates": {"input": 2.0, "cache_read": 0.5, "cache_write": 2.0,
             "output": 8.0},
   "costs": {"input": 0.0006, "cache_read": 0.0003, "cache_write": 0.0,
             "output": 0.00032},
   "cost_usd": 0.00122, "cost_source": "price_table",
   "computed_cost_usd": 0.00122, "provider_cost_usd": null, "drift": null,
   "price_source": "override", "price_version": null,
   "reserved_usd": 0.01}],
 "cost": {"total_usd": 0.00122, "input_tokens": 900,
          "uncached_input_tokens": 300, "cache_read_tokens": 600,
          "cache_write_tokens": 0, "output_tokens": 40,
          "reasoning_tokens": 12, "cache_hit_ratio": 0.667,
          "costs": {"input": 0.0006, "cache_read": 0.0003,
                    "cache_write": 0.0, "output": 0.00032},
          "unpriced_calls": 0}}
```

- `coalesced` gives the parts that merged into this invocation (task-57):
  `{"count": <all parts>, "invocation_ids": [...]}`. `invocation_ids` holds
  the first 50, in order. `count` is 0 for most invocations.
- `inbox_items` lists the inbox items of an invocation of a machine agent
  (see "Inbox items"). `audit` lists every audit row of the invocation.
- `invocation` also has the columns of the removed harnesses, for example
  `rule_id`, `rule_detail`, `handler_chain`, `pipeline_version` and
  `turn_id`. Only an old invocation has values in them.
- `provider_calls` lists every provider call of the invocation. Each call
  has the same fields.
- `purpose` says why the app made the call: `machine` for a call of a
  machine agent. Old calls have the purposes of the removed harnesses, for
  example `turn`, `code_turn` or `embedding`. It is `null` for calls from
  before this field.
- `cache_hit_ratio` is the cache-read tokens as a share of the input
  tokens. It is `null` when the call has no input tokens.
- `cache_lifetime` is the prompt cache lifetime of the call (see the
  setting `cache_lifetime_overrides`). `cache_lifetime_sent` is `true` when the request named it,
  and `false` when the call used the provider default of the lifetime
  table. A default with `default_needs_markers` counts only for a request
  with cache markers. `cache_lifetime` is `null` when the lifetime is not
  known, when the call did not cache, and for calls from before this
  field.
- `request_id` is the provider request ID of a failed call (see "List
  invocations"). It is `null` for a call that did not fail, for a
  response without the header, and for calls from before this field. A
  call that failed inside an open stream has the ID of the stream.
- `upstream` is the upstream provider that served an OpenRouter call
  (TASK-198). OpenRouter names it in the `provider` field of its response.
  The value is a display name, for example `Anthropic` or `Amazon
  Bedrock`, not a routing slug. It is `null` for calls to other providers,
  for calls without a response, and for calls from before this field.
- `web_searches` counts the web searches that the model provider made in the call
  (TASK-293.5). Their fee is in `cost_usd` and in `computed_cost_usd`, and not in
  `costs`. For an OpenRouter call with a search, `drift` is `null`: the app does not know
  the fee of the search engine.
- `stream` is the stream statistics of the call (TASK-110). It is `null`
  for calls outside the chat model and for calls from before this field.
  `{"streamed": false}` marks an unstreamed call. For a streamed call, also a failed one:
  - `events` is the count of the server-sent events with a `data:` line
    (TASK-210.4). 0 means that the stream never gave output.
  - `first_event_s` and `last_event_s` are the seconds from the call start
    to the first and the last event, or `null`.
  - `silent_s` is the seconds from the last event (or from the call start)
    to the end of the call.
  - `parts` counts the parts of the response by part kind.
  - `bytes` is the UTF-8 size of the text, the thinking text and the tool
    call arguments. It excludes signatures and encrypted reasoning.
  - `estimated_output_tokens` is `bytes / 4`. It is a lower limit: hidden
    reasoning sends no text.
  - `estimate` is set only when `cost_source` is `estimated` (TASK-169):
    `{"input_tokens", "output_tokens"}`, the token counts that the meter
    priced. `input_tokens` is the input of the reservation.
    `output_tokens` is `estimated_output_tokens`.
- `reasoning_effort` gives the requested effort of an old call. The UI labels it
  "Requested effort". It is `null` for each new call.
  `reasoning_effort_sent` is true when the request carried the effort.
  A model without reasoning gets no effort.
- The `cache_write` rate is the rate for the cache lifetime of the call:
  the rate for that lifetime in a price override, else (for a lifetime
  that the request named) the input rate times the write multiplier of the
  lifetime table, else the cache-write rate of the price table.
- `rates` holds the price table rates of the call, in USD per million
  tokens, for each token type. `input` is the rate of uncached input. A
  cache rate is the input rate when the price has no cache rate. When the
  price has tiers, the rates are those of the tier that applied. The meter
  stores the rates when the call ends, so a later price change does not
  change them.
- `costs` holds the tokens of each type times its rate, in USD.
- `rates` and `costs` are `null` when the meter knew no price for the
  call.
- `cost_usd` is the cost that counts against the budgets. `cost_source`
  says where it comes from:
  - `provider`: the provider reported the cost (OpenRouter).
    `provider_cost_usd` holds it. `costs` and `computed_cost_usd` still
    show the price table cost, and `drift` is (provider - computed) /
    computed.
  - `price_table`: the meter computed the cost from the price table.
  - `reserved`: no price was known, so the reserved amount
    (`reserved_usd`) counts.
  - `estimated` (TASK-169, TASK-175): the call ran, but the provider
    reported no usage, for example a stream that a cancel, a timeout or a
    cut connection ended, a request that a cancel or a timeout ended, an
    error event inside an open stream, a 2xx response that does not
    parse, or a stream with no usage event. The cost is an estimate, not the bill: the input tokens of the
    reservation at the uncached input rate, plus the streamed output
    estimate (`stream.estimate`), at most `reserved_usd`. The token fields
    stay 0: they hold reported usage only.
  - `refused` (TASK-169): the provider refused the request before it
    processed it, so the cost is 0. A refusal is a spent quota or spend
    limit, a rate limit, a rejected request (for example HTTP 400, 401,
    403 or 404) or another HTTP 4xx status, but not HTTP 408. An error
    event inside an open stream is not a refusal: the provider read the
    input. Such a call records `estimated` (TASK-175).
  - `none`: no usage is known and the reservation did not count, for
    example a call that failed with an HTTP error, or a connection that
    never sent the request.

  The meter writes `cost_usd` and `cost_source` once, when the call ends.
  Calls from before TASK-169 keep their values: a failed call of that time
  can show `reserved` with the full reservation as its cost. The budget
  totals and the cost routes sum the stored `cost_usd`.
- `price_source` is the price table entry that the meter used:
  `override`, `openrouter` or `genai-prices:<provider>`. `price_version`
  is the version of that entry, or `null`.
- `cost.costs` sums `costs` over the calls with a price.
  `cost.unpriced_calls` counts the calls without one.

Errors:

- 404 `invocation_not_found`.

### Retention of agent rows

TASK-66.16. A background task of the app deletes old rows one time each
hour, and 5 minutes after the start. Each batch deletes at most 1,000 rows
in one short transaction. The task waits 50 ms between two batches, so a
tool call or an audit write waits for at most one batch. The setting
`record_retention` gives the limits:

| Rows | The rows go when |
|---|---|
| Denied calls and their daily summaries | older than 30 days |
| Permitted reads in the audit log | older than `audit_read_days`, or past the newest `audit_reads_per_agent` rows of the agent |
| Invocations that ended | older than `chat_days`, or past the newest `chats_per_agent` rows of the agent |
| Messages of the agent, and the ended operator messages and answers of its inbox | older than `chat_days`, or past the newest `chats_per_agent` rows of each of the two kinds |
| Closed pins and their replies | closed for more than `chat_days`. A pin protects its post from the age and count rules until the pin expires. All pins go with a deleted agent. |
| Decided harness requests | the message of the card is deleted |
| Each row above | the agent is deleted. An invocation that a provider call names stays until `chat_days` |

A **permitted read** is an audit row of a call that the scope check
allowed, that changes no HA state and writes nothing. The rule never deletes
an audit row of an HA change, a running invocation, or a
pinned message. The provider calls stay, so the cost totals stay. The cap
never deletes an invocation that a provider call names, and no row that is
newer than 8 days.

The byte limit of 256 MiB for agent posts also applies to recent posts.
Each post counts for at least 1 KiB. Open pins, requests, questions and
drafts stay. The app counts existing posts in batches after an update.

### Audit log

`GET api/inspect/audit?agent_id=&decision=&tool=&before=&limit=&view=`

Returns `{"entries": [<audit entry>]}`, newest first. The full audit log
holds each change to HA, each denied call and each call of a machine through
its channel (origin `machine`, also a read). Old rows can have the level
`manage` or the origin `code`. `decision=allowed` lists the permitted rows, and
`decision=denied` the denied calls only. `before` is an audit row ID: only
older rows. The retention rule deletes old permitted reads and denials (see
"Retention of agent rows"). The other rows stay.

`view` is `all` (the default), `changes` or `actions`. `view=changes` is the "Changes
to HA" view of the UI: it leaves out each permitted call of a tool that
does not change HA, and each permitted call with the level `read`, for
example a call on the read path of `ha.call_service`. Denied calls stay in this view. The tools that change HA
are `ha.call_service`, `ha.admin_change` and `output.set`.

`view=actions` is the "Other HA actions" list of the Outputs tab
(TASK-111, TASK-125). It lists only the **HA actions**: the calls that
changed HA or would change it. A row is an HA action when both of these
are true:

- Its tool writes to HA: `ha.call_service` or `ha.admin_change`. The
  Outputs tab shows the value writes of `output.set` for each output, so
  this view leaves them out.
- It is not a read. A read is a permitted call with the level `read`, or
  an `ha.call_service` call with `return_response` that is on the read
  path or names a data-only service (`weather.get_forecasts`,
  `calendar.get_events`, `todo.get_items`, `schedule.get_schedule`). A
  denied row keeps the level of the tool, so the request decides for it.

The view holds permitted rows (live, shadow and dry run) and denied rows.
Use `decision=allowed` for the actions that ran or would run, and
`decision=denied` for the refused attempts. Each entry of this view also
has `shadow`: `true` for an old would-be write of the removed code harness.

```json
{"id": 12, "created_at": "...", "finished_at": "...",
 "agent_id": "<32 hex>", "agent_version": 3, "invocation_id": "<32 hex>",
 "tool": "ha.admin_change", "level": "admin", "request": {},
 "decision": "allowed", "reason_code": null, "reason": null,
 "status": "ok", "error": null, "context_id": "...",
 "previous": {"...": "the item before the change"}, "previous_note": null,
 "origin": null}
```

- `status` is `pending`, `ok`, `error`, `denied` or `dry_run`.
- After 1,000 denials of one agent in a UTC day, one `audit.denied` row
  holds the additional count in `request.count`. Its reason code is
  `daily_summary`. It has no invocation or trace.
- The app keeps requests up to 4 KiB for reads and denials and 256 KiB
  for permitted changes. Above that limit it keeps the full size
  (`request_bytes`) and the SHA-256 digest (`sha256`) of the sorted ASCII
  JSON. It keeps short scalar fields (up to 255 characters), the first 20
  IDs per target list and the total (`target_count`) as space permits.
- `origin` is `machine` for an HA call from a machine through its channel.
  A history read for a visible chat panel has origin `panel` and tool
  `panel.get_history` or `panel.get_statistics`. An old row can have
  `code` or `null`.
- `previous` is the previous version of the item of an `admin` change.
  `previous_note` says why `previous` is empty, if it is.

### Permissions of an agent

`GET api/inspect/agents/{id}/permissions?limit=`

Returns the effective scope of the current definition and the newest
denied calls of the agent (`limit`, default 100):

```json
{"agent_id": "<32 hex>", "version": 3, "registry_stale": false,
 "registry_state": "current",
 "ha": {"level": "control", "services": {"any": true, "allow": []},
        "read": {"all": false, "entities": ["light.<room>"],
                 "domains": ["weather"]},
        "control": {"all": false, "entities": ["light.<room>"],
                    "domains": []}},
 "tools": [{"name": "ha.call_service", "group": "ha"}],
 "denied": [<audit entry>]}
```

- `entities` lists the permitted entity IDs, including the known entities
  of a permitted domain. With exceptions, the app returns the resulting
  list and leaves `domains` empty, even for a fully permitted domain.
  A scope with `all` and exceptions returns `all: false` here.
- `level` is `admin`, `control` (a control target), `read` (only read
  targets) or `none`. It is a summary of `tools.ha` (TASK-248).
- `services` is `tools.ha.services`.
- `all` is true for unrestricted access, including `admin`. Then `entities` and `domains` are empty.
- The read scope includes the control scope and the inputs.
- `registry_stale` is true when the app uses the last known HA registries.
  When the scope needs registries that the app never loaded, `ha` has
  `unavailable` with a reason, and no `read` or `control`.
- `registry_state` is `current`, `changing`, `disconnected`, `loading`,
  `failed` or `refused` ("Diagnostics" gives the meaning). While it is
  `changing`, `entities` leaves out the entities in doubt.

Error: 404 `agent_not_found`.

### Triggers

`GET api/inspect/triggers?agent_id=`

TASK-160. The route `api/inspect/schedules` is gone (404).

```json
{"items": [{"id": "<item ID>", "agent_id": "<32 hex>",
   "declared_id": null, "type": "time", "deliver": "conversation",
   "instructions": "Check the hall.",
   "spec": {"type": "time", "cron": "0 4 * * *", "deliver": "conversation"},
   "enabled": true, "run_at": null, "next_due_at": "...",
   "created_at": "...", "updated_at": "...",
   "last_run": {"due_at": "...", "at": "...", "status": "submitted",
                "missed_count": 1, "invocation_id": "<32 hex>",
                "result_status": "ok", "result_code": null},
   "last_event": null}],
 "runs": [], "events": []}
```

- `type` is `time` or `event`. `deliver` is `code` or `conversation`.
  `spec.review` is `true` for a time trigger with the review mark.
  `instructions` is `null` when the trigger has none. `declared_id` is the
  ID that the agent gave, else `null`.
- `next_due_at` is the next run of an enabled time trigger, else `null`.
- `last_run` is for a time trigger, `last_event` for an event trigger.
- When HA refuses the event type of a trigger, `last_event` has the outcome
  `denied` and a `detail` that starts with `ha_refused:`. The trigger stays
  enabled and gets no events. The app tries again at each connect to HA.
- When the scope of the agent does not permit an event, the outcome is
  `denied` too. The `detail` is then the code of the scope check, for example
  `out_of_scope`. `registry_unavailable` means that the app could not check
  the scope, because it did not know the HA registries. `registry_changing`
  means that HA changed the registry entry of the entity again and again. In
  both cases the app kept the change and tried for 300 s first.
- `runs` and `events` list the newest 50 trigger runs and events (design
  section 12). A run of a conversation delivery has the source `review`.
  Runs of the minimum wake-up from before TASK-160 have no `item_id`.

### Use of an agent today

TASK-162. `GET api/agents/{id}/usage/today` returns the daily budgets that
apply to one agent and the provider calls of the agent today. The chat
shows them next to the message box.

```json
{"agent_id": "<32 hex>", "day": "2026-12-05",
 "resets_at": "2026-12-06T00:00:00+00:00",
 "agent": {"spent_usd": 26.7, "reserved_usd": 0.0, "budget_usd": 50.0},
 "harness": {"kind": "code", "spent_usd": 53.21, "reserved_usd": 0.12,
             "budget_usd": 120.0},
 "usage": {"model_calls": 962, "input_tokens": 83200000,
           "cache_read_tokens": 74000000, "output_tokens": 154000,
           "reasoning_tokens": 31000}}
```

- `day` is the **budget day**: the local day of HA. `resets_at` is the
  start of the next budget day.
- `agent` is the budget of the agent: the spend of the agent, the reservations of the calls that run now, and the
  daily budget (`budget.daily_usd` of the definition, else the default of
  the settings of its harness). `harness` is the budget of the harness of
  the agent (TASK-208.4): the spend of all agents of the harness. These
  are the numbers that the budget check uses.
- `usage` sums the provider calls of the agent on the same day:
  `model_calls` counts the calls, and the token fields are as in "Cost".
  `cache_read_tokens` is the part of `input_tokens` that came from the
  prompt cache.
- An unknown or deleted agent gives 404 `agent_not_found`.

### Spend of an agent this week

TASK-210.23. `GET api/agents/{id}/usage/week` returns the spend of the last 7
budget days of one agent and the sources of the spend of today. The `/budget`
panel of a machine agent shows them.

```json
{"agent_id": "<32 hex>", "day": "2026-12-11",
 "days": [{"day": "2026-12-05", "calls": 12, "cost_usd": 0.012},
          {"day": "2026-12-11", "calls": 12, "cost_usd": 0.0049}],
 "sources": [
   {"kind": "model", "name": "openai/gpt-5-mini", "calls": 6,
    "cost_usd": 0.0041},
   {"kind": "home_assistant", "name": null, "calls": 14, "cost_usd": 0.0}]}
```

- `days` always has 7 entries, the oldest first (the example shows 2). A day
  with no call has the cost 0. `day` is today.
- The days count the calls that the budget of the agent counts: the calls of
  the agent, by budget day. The cost of today
  is `agent.spent_usd` of "Use of an agent today". It has no reservations.
- The sources add up to the cost of today. Each provider call is in one
  source: `model` (one entry for each model that the agent called) or `embeddings`
  (old embedding calls).
- `home_assistant` counts the HA calls of the agent itself since the start of
  the budget day, also the refused calls. An HA call costs nothing.
- A source with no call has no entry.
- The cost report ("Cost") counts the same calls, so both agree.
- An unknown or deleted agent gives 404 `agent_not_found`.

### Budgets of all agents today

TASK-182. `GET api/usage/today` returns the daily budget of each agent and of
each harness. The agent list shows a budget bar for each agent from
this one request.

```json
{"day": "2026-12-05", "resets_at": "2026-12-06T00:00:00+00:00",
 "harnesses": {"machine": {"spent_usd": 53.21, "reserved_usd": 0.12,
                           "budget_usd": 120.0}},
 "agents": [{"agent_id": "<32 hex>", "kind": "machine", "spent_usd": 26.7,
             "reserved_usd": 0.0, "budget_usd": 50.0}],
 "credit": {"balance_usd": 42.5, "total_usd": 100.0, "used_usd": 57.5,
            "checked_at": "2026-12-05T11:45:00+00:00",
            "threshold_usd": 5.0, "low": false, "error": null}}
```

- `agents` has one entry for each agent that is not deleted.
- Each entry has the same numbers as `agent` in "Use of an agent today":
  the spend of the agent, the reservations
  of the calls that run now, and the daily budget.
- `harnesses` holds the budget of each harness, by kind. A
  call of no agent counts in the harness that pays for it (TASK-231.6). Each agent entry has the `kind` of its
  harness.
- `day` and `resets_at` are as in "Use of an agent today".
- The route gives no calls and no tokens. Use the route of one agent for
  them.
- `credit` (TASK-186) is the credit balance of the OpenRouter account:
  `total_usd` (`total_credits` of OpenRouter) minus `used_usd`
  (`total_usage`). It is `null` when no OpenRouter key is set. The app
  reads the balance every 15 minutes, and soon after an OpenRouter model
  call fails with HTTP 402, or the OpenRouter key changes. OpenAI and
  Anthropic have no balance endpoint: their keys and their failed calls
  start no read and give no warning (TASK-195). The balance fields and `checked_at` are `null` before the
  first good read. A failed read keeps the last good read and sets `error`
  to the error class and the HTTP status. `low` is true while the balance
  is below `threshold_usd` (the setting `low_credit_threshold_usd`). HA
  then shows a repair issue.

### Provider spend by day

TASK-293.12. `GET api/usage/providers?days=` compares two numbers for each
budget day of the last `days` days (1 to 366, default 7), for all agents
together. The **provider spend** is the amount that the provider reports for
its account. The **recorded spend** is the cost of the calls that the app
recorded.

```json
{"since": "2026-12-01", "threshold_usd": 1.0,
 "providers": [
   {"provider": "openai", "compared": false,
    "days": [{"day": "2026-12-07", "provider_usd": null,
              "recorded_usd": 0.5, "since": null, "until": null,
              "differs": false}]},
   {"provider": "openrouter", "compared": true,
    "days": [{"day": "2026-12-07", "provider_usd": 3.0,
              "recorded_usd": 1.5,
              "since": "2026-12-07T00:00:01+00:00",
              "until": "2026-12-07T14:15:03+00:00", "differs": true}]}]}
```

- `providers` has each provider with a spend in this time. `compared` is
  true only for OpenRouter. OpenAI and Anthropic have no endpoint for the
  spend: the UI shows "not compared".
- `provider_usd` is the change of `total_usage` of the OpenRouter credits
  between `since` and `until`, the times of two reads. The app reads it every
  15 minutes and at the start of each budget day.
- `recorded_usd` is the cost of the calls that the app recorded in the same
  time. A call counts when it ends. So this number can differ from the cost of
  the day in "Cost", which uses the start of a call.
- `provider_usd`, `since` and `until` are `null` while a day has only one read
  or none, and for a provider that is not compared. `recorded_usd` is then the
  cost of the whole day.
- If the app was off at midnight, the time from the last read counts for the
  new day. After another key or a lower total, the app starts new totals on
  both sides: the time before this read counts on no side.
- `differs` is true when `provider_usd` is above `recorded_usd` by more than
  `threshold_usd` (the setting `spend_difference_usd`). For today or
  yesterday, HA then shows a repair issue.
- Another program that uses the same OpenRouter account is in `provider_usd`,
  but not in `recorded_usd`.
- A bad `days` gives HTTP 400.

### Cost

`GET api/inspect/cost?days=&agent_id=`

Returns the provider cost of the last `days` days (1 to 366, default 30),
by local day of HA, with today included:

```json
{"since": "2026-10-17",
 "total": {"calls": 40, "cost_usd": 0.42, "embedding_cost_usd": 0.0,
           "input_tokens": 50000, "uncached_input_tokens": 20000,
           "cache_read_tokens": 30000, "cache_write_tokens": 0,
           "output_tokens": 2000, "reasoning_tokens": 500},
 "by_agent": [{"agent_id": "<32 hex>", "...": "the total fields"}],
 "by_kind": [{"kind": "machine", "...": "the total fields"}],
 "by_day": [{"day": "2026-11-15", "...": "the total fields"}],
 "by_path": [{"path": "machine", "...": "the total fields"}],
 "by_type": [{"call_type": "chat", "...": "the total fields"}],
 "by_purpose": [{"purpose": "machine", "...": "the total fields"}],
 "by_day_agent": [{"day": "2026-11-15", "agent_id": "<32 hex>",
                   "...": "the total fields"}]}
```

- `by_agent` has `agent_id` `null` for cost that belongs to no agent.
- `by_kind` groups the cost by agent type. Cost that belongs to no agent
  counts for the type that paid (TASK-231.6). `kind` is `null` for such a
  call from before this rule.
- `path` is the path of the linked invocation (see "List invocations"). A
  call without an invocation has `embedding` or `other`. An invocation that
  did not finish has `none`.
- `call_type` is `chat`, or `decision` for a decision call of a machine agent
  (design-machine section 5.1). Old calls can have `embedding`.
  `embedding_cost_usd` is the cost of the old embedding calls.
- `purpose` has the values of `purpose` in the trace. `null` groups the
  calls from before that field.
- `by_day_agent` gives the totals of each agent on each day.
- The token fields have the same meaning as in the invocation list. The
  Cost view shows `reasoning_tokens` next to `output_tokens` in each
  table.

## Diagnostics

The diagnostics routes help the operator to find a stall of the app or the
cause of memory or database growth. They are for the operator only. No agent
tool reaches them. Terms:

- **Event loop**: the asyncio loop of the app process. It runs every
  request, every agent turn and every HA call of the app.
- **Stall**: a time in which the event loop runs no callback, because one
  call blocks it.
- **Heartbeat**: a small callback that the app runs on the event loop every
  0.25 s. **Lag** is how much later than due a heartbeat ran.
- **Watch thread**: a thread of the app that checks the heartbeat. The next
  heartbeat is due 0.25 s after the last one. When it is overdue by more
  than the stall threshold, the watch thread logs the stack of the event
  loop thread (TASK-231.1: before, the watch measured from the last
  heartbeat, so a pause of the threshold less 0.25 s counted).
- **Stall threshold**: the general setting `stall_threshold_ms` (TASK-231.1,
  "Settings object"): 500 to 60,000 ms, default 500 ms. The app reads it
  at the start and after each change. Only the operator can change it.
- **Pulse** (TASK-231.1): the largest lag of the heartbeats in one second,
  in ms. The change-event WebSocket sends one pulse each second ("Change
  events").
- **RSS**, **PSS**, **swap** and **cgroup**: see "Read the memory report".
- **tracemalloc**: the Python module that records the source line of each
  Python allocation.

The app log holds each stall. Each record starts with `loop stall`:

- `loop stall: the event loop ran no callback for 2.3 s (threshold 0.5 s);
  loop thread stack, innermost last:` and the stack. The last lines of
  the stack name the blocking call.
- `loop stall: the event loop runs again after a stall of 13.6 s`.
- The log limit (TASK-231.1): the app writes at most one stall record in
  60 s. A stall in that time gets no record. When the 60 s end, the app
  writes one summary record: `loop stall: 3 more stalls in 60 s had no
  record (the log limit is one stall record each 60 s); the longest was
  2.0 s; GET api/diagnostics lists the stalls`. The API and the System
  health page show each stall.
- When a call holds the GIL (the global interpreter lock of CPython), the
  watch thread cannot run either. The same occurs when the kernel does not
  run the app process: a swap-in, the CPU limit of the cgroup, or a pause
  of the container. The stall record then says that the watch thread woke
  late: "a call held the GIL, or the process did not run (swap, CPU
  limit)". Its stack is from after the block. The `memory_pressure` and
  `cpu` figures of the memory report tell the causes apart. For a held
  GIL, the app also arms the Python `faulthandler`: when the watch thread
  does not run for 10 s, `faulthandler` writes the stack of each thread to
  the log, with the header `Timeout (0:00:10)!`.

### Read the loop figures

`GET api/diagnostics` returns the loop figures and the state of
tracemalloc. It reads no file and is cheap:

```json
{
  "now": "2026-12-06T18:00:00+00:00",
  "loop": {
    "running": true,
    "started_at": "2026-12-06T12:00:00+00:00",
    "stall_seconds": 0.5,
    "stall_ms": 500,
    "beat_seconds": 0.25,
    "window_seconds": 300.0,
    "max_lag_seconds": 13.61,
    "recent_max_lag_seconds": 0.012,
    "recent_mean_lag_seconds": 0.0011,
    "last_beat_seconds_ago": 0.1,
    "stalled": false,
    "stall_count": 1,
    "stalls": [
      {"started_at": "2026-12-06T17:35:00+00:00", "seconds": 13.61,
       "starved": false,
       "stack": ["  File \".../app.py\", line 10, in run\n    ...\n"]}
    ]
  },
  "tracemalloc": {"enabled": false, "frames": null, "since": null,
                  "traced_bytes": null, "traced_peak_bytes": null,
                  "overhead_bytes": null},
  "database": {"file_bytes": 2516582400, "wal_bytes": 12582912,
               "used_bytes": 1887436800, "free_bytes": 629145600,
               "page_size": 4096, "large": false, "warning_mb": 4096},
  "radio": {"settings": {"bluetooth": {"enabled": false,
                                       "interval_seconds": 5.0,
                                       "max_records": 1000,
                                       "budget_ms": 20.0}},
            "counts": {"messages": 120, "records": 84000, "invalid": 0,
                       "dropped": 0, "buffered": 700,
                       "path": "/data/radio/radio.sqlite",
                       "error": null,
                       "retention": {"raw_window_minutes": 720.0,
                                     "long_window_days": 10.0,
                                     "disk_cap_mb": 6144,
                                     "memory_cap_mb": 64,
                                     "gone_after_seconds": 300.0,
                                     "flush_seconds": 1.0},
                       "store": {"written": 83300, "writes": 119,
                                 "aggregate_writes": 2,
                                 "last_aggregate_rows": 5400,
                                 "recovered": 0,
                                 "write_errors": 0, "last_write_ms": 18.2,
                                 "max_write_ms": 41.0,
                                 "records_per_second": 700.0,
                                 "deleted_raw": 0, "deleted_minutes": 0,
                                 "deleted_devices": 0,
                                 "deleted_payloads": 0,
                                 "cap_deletes": 0, "last_cap_at": null,
                                 "file_bytes": 6291456,
                                 "wal_bytes": 4120032,
                                 "used_bytes": 6213632,
                                 "oldest_raw_at": 1797000000.0,
                                 "oldest_minute_at": 1797000000.0,
                                 "devices": 640, "present": 590,
                                 "session_started_at": 1797000000.0}}},
  "ha_registry": {"state": "changing", "in_doubt": 2, "entities": 3100,
                  "loads": 14, "last_load_seconds": 0.42}
}
```

- `ha_registry` is the copy of the HA registries (TASK-277), or `null`
  before the tools run. `state` is one of these:
  - `current`: the copy shows each change.
  - `changing`: HA changed `in_doubt` entries, and a load is on its way. Only
    the calls that depend on these entries fail. This is no HA outage.
  - `disconnected`: the app has no connection to HA.
  - `loading`: the app is connected and makes the first load.
  - `failed`: the last load failed. The app tries again.
  - `refused`: HA refused the subscription to the registry events.

  In the last four states, each call that needs the registries fails.
  `loads` counts the loads that worked since the start of the app.

- `stall_seconds` and `stall_ms` are the stall threshold (the setting
  `stall_threshold_ms`).
- `max_lag_seconds` is the largest lag since the start of the app.
- `recent_max_lag_seconds` and `recent_mean_lag_seconds` cover the last
  `window_seconds`.
- `stalled` is `true` while a stall goes on.
- `stalls` holds the last 20 stalls, newest first. `seconds` is `null`
  while the stall goes on. `starved` is `true` when the watch thread woke
  late: a call held the GIL, or the process did not run (swap, CPU
  limit). The stack is then from after the block. When the loop ran before
  the late watch thread, the stall has no stack, only a note. `stack`
  holds at most 40 frames, innermost last.
- `tracemalloc` is the state of the allocation trace (see "Change the
  diagnostics").
- `database` is the size of the database (TASK-219, see "Read the database
  size"). The route reads it again on each call.
- `radio` is the state of the radio tap (TASK-254.1, `docs/link.md`
  "Radio tap") and of the radio store (TASK-254.2, design section 6).
  `radio` is `null` when the app runs without the link.
  - `settings` is the object that the app sends to the integration.
  - `counts` is `null` when the app has no radio store. Else it holds the
    counts of the run of the app: the `radio_records` messages, the valid
    `records`, the `invalid` records, the records that the store `dropped`
    (a full write buffer, a failed write or a closed store) and the
    records that wait in the buffer (`buffered`). `path` is the store
    file. `error` is the reason when the store could not open, else
    `null`. `retention` holds the store settings (the `radio` section of
    the options).
  - `store` comes from the writer thread after each write. The route runs
    no query. `records_per_second` is the write rate over the last
    2 minutes. `aggregate_writes` counts the writes of the minute rows
    (once a minute), `last_aggregate_rows` the minute rows of the last one,
    and `recovered` the raw records whose minute rows the start built
    again after a crash. `used_bytes` is the file less its free pages: the disk cap
    applies to it. `file_bytes` and `wal_bytes` are the sizes of the file
    and of its WAL file. `deleted_*` count the rows that retention deleted,
    and `cap_deletes` the rows that the disk cap deleted (`last_cap_at`:
    the last time). `oldest_raw_at` and `oldest_minute_at` are the times of
    the oldest raw record and of the oldest minute row (Unix seconds).
    `devices` counts the stored addresses, `present` the addresses that
    the store heard in the last `gone_after_seconds`.

### Read the database size

TASK-219. The app keeps its data in one SQLite database file. The
`database` object of `GET api/diagnostics` holds:

- `file_bytes`: the size of the database file, or `null` when unknown.
- `wal_bytes`: the size of the WAL file (`<file>-wal`). SQLite writes each
  change to it first, and copies it into the file at a checkpoint.
- `free_bytes`: the pages of the file that hold no data. A delete frees
  pages. The file keeps its size: SQLite uses the free pages again for
  new rows.
- `used_bytes`: `file_bytes` less `free_bytes`.
- `large` and `warning_mb`: `large` is true while `used_bytes` is above the
  setting `database_warning_mb` (in MiB). HA then shows the repair issue
  `database_size` (`docs/link.md`, "Database size"). `warning_mb` 0 turns
  the warning off.

The app also reads the size every 15 minutes, and sends a change of
`large` to HA. The read takes three values from the file header and two
`stat` calls. It reads no table.

### Read the memory report

`GET api/diagnostics/memory?top=20` returns the memory of each process of
the app container, their sums, the figures of the container cgroup and,
when tracemalloc runs, the largest Python allocation sites of the app
process. `top` (1 to 50, default 20) is the length of each allocation
list. The app reads `/proc` in a thread, so the report does not block the
event loop. Terms:

- **RSS** (resident set size): the memory of a process that is in RAM.
  Shared pages count in each process that shares them.
- **PSS** (proportional set size): RSS with each shared page divided by
  the number of processes that share it. The PSS of all processes adds up
  to the real use. The kernel shows PSS only to a process with ptrace
  access, so PSS is `null` for a process that the app cannot read.
- **Swap**: the memory of a process that the kernel moved to swap.
- **cgroup**: the kernel group of the container. Its figures split the
  memory of the whole container into anonymous memory (heap and stacks)
  and file cache (file pages, which the kernel can drop).
- **Pressure** (PSI, pressure stall information): the share of time in
  which tasks of the cgroup waited for memory, for example for a swap-in.
- **Throttle**: a time in which the CPU limit of the cgroup stopped its
  tasks.

```json
{
  "now": "2026-12-06T18:00:00+00:00",
  "processes": [
    {"pid": 120, "ppid": 1, "name": "python3", "role": "app",
     "uid": 0, "rss_bytes": 409600000,
     "rss_anon_bytes": 380000000, "rss_file_bytes": 29600000,
     "swap_bytes": 10240000, "pss_bytes": 399360000,
     "swap_pss_bytes": 10240000}
  ],
  "totals": {
    "all": {"processes": 9, "rss_bytes": 560000000, "swap_bytes": 12000000,
            "pss_bytes": 520000000, "pss_complete": false},
    "roles": {"app": {"processes": 1, "rss_bytes": 409600000,
                      "swap_bytes": 10240000, "pss_bytes": 399360000,
                      "pss_complete": true}}
  },
  "cgroup": {
    "available": true, "version": 2,
    "current_bytes": 1073741824, "peak_bytes": 1400000000,
    "max_bytes": null, "swap_bytes": 268435456, "swap_max_bytes": null,
    "anon_bytes": 734003200, "file_bytes": 314572800,
    "kernel_bytes": 20971520, "shmem_bytes": 1048576,
    "slab_bytes": 10485760, "sock_bytes": 4096,
    "memory_pressure": {
      "some": {"avg10": 1.5, "avg60": 0.4, "avg300": 0.1,
               "total_usec": 123456},
      "full": {"avg10": 0.75, "avg60": 0.2, "avg300": 0.05,
               "total_usec": 65432}},
    "cpu": {"usage_usec": 900000, "nr_periods": 40, "nr_throttled": 3,
            "throttled_usec": 2500000},
    "stat": {"anon": 734003200, "file": 314572800}
  },
  "heap": {"available": true, "heap_bytes": 180000000,
           "in_use_bytes": 65000000, "free_bytes": 110000000,
           "mapped_bytes": 6000000},
  "allocations": {"enabled": false, "frames": null, "since": null,
                  "traced_bytes": null, "traced_peak_bytes": null,
                  "overhead_bytes": null}
}
```

- `processes` is sorted by `rss_bytes`, largest first. `name` is the
  process name of the kernel (at most 15 characters). The report never
  gives the command line.
- `role` is one of these:
  - `app`: the app process.
  - `child`: another process below the app, for example `git`.
  - `other`: any other process of the container, for example the s6
    supervisor.
- A field is `null` when the kernel does not give it.
- `totals.all` and each entry of `totals.roles` add up their processes. `pss_complete` is `false` when
  the PSS of one or more of the processes is not known: `pss_bytes` is
  then too low.
- `cgroup` reads cgroup v2 (`memory.stat`, `memory.current`,
  `memory.peak`, `memory.max`, `memory.swap.current`,
  `memory.swap.max`). `stat` holds each number of `memory.stat`. A `max`
  value of the kernel is `null`. On cgroup v1, `version` is `1` and the
  summary comes from `total_rss`, `total_cache`, `total_shmem` and
  `total_swap`. When the app finds no readable file, `cgroup` is
  `{"available": false, "reason": "..."}`.
- `memory_pressure` comes from `memory.pressure` (cgroup v2). `some` is
  the time in which at least one task waited for memory, `full` the time
  in which all tasks waited. `avg10`, `avg60` and `avg300` are the share
  in percent over the last 10, 60 and 300 seconds. `total_usec` is the
  sum in microseconds. It is `null` when the file is not readable, and on
  cgroup v1.
- `cpu` comes from `cpu.stat` (cgroup v2). `nr_throttled` and
  `throttled_usec` count the periods and the time in which the CPU limit
  stopped the cgroup. It is `null` when the file is not readable, and on
  cgroup v1.
- To find the cause of a `starved` stall, read the report after the
  stall and compare it with an earlier report. When `throttled_usec`, or
  the `total_usec` of `memory_pressure`, grew by about the stall length,
  the process did not run. Else a call held the GIL.
- `heap` gives the figures of the C library heap of the app process
  (glibc `mallinfo2`). glibc serves each allocation of Python and of the C
  extensions that is larger than 512 bytes. `heap_bytes` is the size of
  the heaps, `in_use_bytes` the memory in live blocks, `free_bytes` the
  free memory that glibc keeps in its free lists, and `mapped_bytes` the
  large blocks that glibc maps on their own. `free_bytes` does not
  show the free memory that stays in the RSS. To find it, compare `rss_anon_bytes` of the app process with
  `in_use_bytes` plus `mapped_bytes`. When the RSS grows and
  `in_use_bytes` stays flat, the growth is free memory, not live objects. Without glibc, `heap` is `{"available": false}`.
- `allocations` is the state of tracemalloc. While it runs, it also has
  `largest` and `growth`:

```json
{
  "enabled": true, "frames": 1, "since": "2026-12-06T17:00:00+00:00",
  "traced_bytes": 52000000, "traced_peak_bytes": 60000000,
  "overhead_bytes": 9000000,
  "largest": [{"where": "hagent_app/ha/state_cache.py:120",
               "size_bytes": 8000000, "count": 40000, "stack": null}],
  "growth": [{"where": "hagent_app/ha/state_cache.py:120",
              "size_bytes": 8000000, "size_diff_bytes": 3000000,
              "count_diff": 15000, "stack": null}]
}
```

- `largest` lists the source lines that hold the most traced memory now.
- `growth` lists the source lines whose memory grew most since the
  previous report. Before the first report, the trace start is the
  baseline. `since` gives the time of the baseline. After each report,
  the app keeps the size and the count of each source line as the next
  baseline, not the snapshot. A cache that fills once grows in one report
  only. A leak grows in each report. Use it to find a leak.
- `where` is the innermost frame. `stack` lists every frame when
  `frames` is more than 1, else it is `null`.
- tracemalloc sees only Python allocations after its start. It does not
  see memory that C libraries allocate on their own, or other processes.
- A report with tracemalloc on takes a snapshot of all traces. The
  snapshot holds the GIL, so it can stall the event loop for a second or
  more. The stall watch then logs that stall. The snapshot also needs
  memory for a copy of the traces for the time of the report.

### Change the diagnostics

`PATCH api/diagnostics` turns tracemalloc on or off. The change stays
until the app stops: a restart turns tracemalloc off. The stall threshold
is the setting `stall_threshold_ms`: change it with `PATCH api/settings`.
The body holds one or more of these keys:

| Key | Value |
| --- | --- |
| `stall_seconds` | The old form of the stall threshold (before TASK-231.1), 0.5 to 60 seconds. The app stores it as the setting `stall_threshold_ms` (the value times 1000, as the operator: the history entry has the person of the request). Use `PATCH api/settings` instead. |
| `tracemalloc` | `true` starts the trace and takes the baseline for `growth`. While the trace runs, `true` changes nothing. `false` stops it and drops the traces. The app stops only a trace that it started: a trace of another user (for example `PYTHONTRACEMALLOC`) stays on. |
| `tracemalloc_frames` | The frames of each trace, 1 to 25. Only with `tracemalloc` `true`. Without it, a running trace keeps its frame count, and a new trace has 1 frame. More frames cost more memory. A different value starts the trace again and drops the traces. |

The response is the body of `GET api/diagnostics`. An unknown key, a
value out of range, or `tracemalloc_frames` without `tracemalloc` `true`
gives 400 `invalid_body`.

tracemalloc costs memory (about 30 to 60 bytes for each live Python
object) and CPU time (each allocation is slower). Turn it on for the time
of an analysis only.

### Read the storage report

`GET api/diagnostics/storage` reads the main app database on request.
A worker opens a read-only SQLite snapshot. Concurrent requests share
one scan. The response has these fields.

- `now` gives the snapshot time in UTC.
- `tables` gives one entry per table, including the SQLite schema. Each
  entry has a `name` and `used_bytes`. This size includes all pages of the
  table and its indexes. It excludes free pages and the write-ahead log.
  Measured sizes come first, largest first. A null size means the scan
  could not count all the pages of this table.
- `by_agent` is true for tables with an `agent_id` column and for
  `room_messages`. The `agents` array gives up to five agents in order of
  decreasing `bytes`, then by `agent_id`. Each entry gives the agent
  `name` or null if unknown. `agent_source` gives the method.
  - `counter` uses the chat and room allowances. These counters charge at
    least 1 KiB per post. Room messages count toward the agent that created
    the room. Rooms a person created do not count. Until the counters
    include old messages after an upgrade, the affected list is null.
  - `sample` gives an estimate. For `machine_inbox`, whose row IDs have large gaps, the
    worker adds the bytes of all rows. For each other table, the worker probes up to 48 row IDs across
    the table and scales the bytes of the sampled values to the ID range.
    Gaps count as zero. The estimate excludes indexes and page overhead.
    It can miss agents or large records. The page labels it “about”.
  - For other tables, `agent_source` and `agents` are null.
- `partial` is true if a size or an applicable agent list is unavailable.
  Missing lists are null. An empty list means no agent data. One page
  count can take up to 200 ms. The scan allows 1.7 seconds in all.
  The route returns the available figures within two seconds or gives
  503 `unavailable` if the worker cannot return a result in time.
- `retention` gives the last completed run of each scheduled cleanup
  of the main database. The radio store has its own cleanup.
  The keys are `agent_retention`, `record_retention`, `files`, `traces`,
  `scheduler` and `versions`. Each value is null until the
  first run after the update. Then it holds `finished_at` in UTC and
  `deleted`, a map of counts by table or kind of item. The counts cover
  direct deletions, including orphan files and snapshots. A missing count
  means zero. Each new run replaces the previous result, even if it
  deleted nothing. The results survive a restart.

## Change events

`GET api/events` opens a WebSocket. The app sends one JSON object for each
change event. The app ignores messages from the client.

The first message is the **ready message**:

```json
{"topic": "events", "action": "ready", "id": "",
 "data": {"pulses": [12, 9, null, 640], "stall_ms": 500}}
```

`data` holds the pulse of each of the last 120 seconds, oldest first
(TASK-231.1, "Diagnostics"), and the stall threshold in ms. `null` is a
second with no heartbeat: the stall watch did not run, or a stall went on.
The first heartbeat after a stall holds its length. An app with no stall
watch sends `data` `{}`.

Each later message has this form:

```json
{"topic": "agents", "action": "updated", "id": "<agent ID>",
 "data": {"version": 2, "enabled": true}}
```

| Topic | Action | Data |
|---|---|---|
| `agents` | `created` | `version`, `enabled` |
| `agents` | `updated` | `version`, `enabled`. The app sends it for an edit, a restore and a change to `enabled`. |
| `agents` | `deleted` | none |
| `settings` | `updated` | none. `id` is `settings`. The app sends it after each change of the settings or of an API key. |
| `maintenance` | `updated` | none. `id` is `maintenance`. The app sends it after each change of a planned stop or of the maintenance mode, also when an agent is ready (TASK-288). |
| `programs` | `updated` | none. `id` is `programs`. The access of a connected program changed. |
| `github` | `updated` | none. `id` is `github`. The app sends it after each change of the GitHub connection (TASK-66.11.1). |
| `invocations` | `activity` | `running`: the number of invocations of the agent that run now. The app sends it when an invocation starts or ends. `id` is the agent ID. |
| `invocations` | `finished` | `agent_id`, `status`, `path`. The app sends it when an invocation ends. `id` is the invocation ID. |
| `outputs` | `created`, `updated`, `deleted`, `value`, `device_created`, `device_updated`, `device_deleted` | `key`. The app sends it after each change of a managed output or device: its spec, or the value of an output (`value`). A confirmation sends none. `id` is the agent ID. |
| `inputs` | `created`, `updated`, `deleted`, `value` | `key`. The app sends it after each change of a managed input: its spec, or its value (`value`). `id` is the agent ID. |
| `pins` | `pinned`, `unpinned`, `replied` | none. The app sends it when an agent pins or unpins a chat message, and when the operator replies to a pin or unpins it (TASK-158). `id` is the agent ID. |
| `rooms` | `created`, `deleted`, `updated`, `members`, `message`, `reaction`, `activity`, `read` | `message_id` for `message` and `reaction`, `agent_id` for `activity`, else none. The app sends it when a room is new, when its name or its pause changes, when an agent joins or leaves, when `hears` or `can_hear` of a member changes, for each new message, when a reaction comes or goes, when `activity` of a member can have changed, and when a person moves a read mark. `quiet` changes only with a `message`. `id` is the room ID. A change of the state of a mention sends no `rooms` event: use `invocations` `finished`, and `machine_chat` `acked`, `ended`, `failed`, `removed` and `stopped`. The first one is not sufficient: an invocation can end while its item still waits in the inbox. The delete of an agent also ends its memberships: use `agents` `deleted`. |
| `skills` | `created`, `updated`, `deleted` | none. `id` is the skill ID. |
| `machine_chat` | the part that changed, for example `state`, `options` or `traced` | `agent_id`. The app sends it after a change of the chat, the inbox, the state or the traces of a machine agent. `id` is the agent ID. |
| `machine_text` | `grew` | `message_id`, `after`, `rev`, `from`, `text`. The new part of a text that an agent writes now. It changes the text with the revision `after` to the one with the revision `rev`: from the place `from` on, the text is `text`. `from` counts UTF-16 units, as a browser does. A draft in the chat has its revision in `live`. When you do not have the revision `after`, load the chat again. It is the one event with content, and it holds no secret that the app knows. The app skips it for a client that reads slowly. `id` is the agent ID. |
| `chats` | `read` | none. The app sends it when a reader read more of a chat (TASK-267.3). It does not name the reader. `id` is the agent ID. |
| `tools` | `scope_grown` | `version`, `added_read`, `added_control`: lists of entity IDs. The app sends it when an HA registry change makes the scope of an agent grow. `id` is the agent ID. |
| `pulse` | `tick` | `ms`: the pulse since the last pulse message (the largest lag of the heartbeats after it, or the time that the next heartbeat is overdue). It looks back at most 2 s. `stall_ms`: the stall threshold. The app sends it each second while a WebSocket is open (TASK-231.1). It is no change event: no in-process listener gets it, and the UI loads no data for it. `id` is empty. |

Rules for the UI:

- An event says only what changed. Load the record again through the API.
  `machine_text` is the exception.
- After a reconnect, load all data again. The app does not repeat the events
  that the UI missed.
- After the first ready message, read once more the data that you read before
  it. A change between such a read and the ready message sends no event that
  you can receive.
- Give up a WebSocket that does not open in 15 seconds, also in a hidden tab,
  and try again. A browser opens the WebSockets to one address one at a time, so
  a socket that hangs blocks the other tabs (TASK-273).
- If a client reads too slowly, the app closes its connection. The client
  then reconnects. A full queue skips a pulse and does not close the
  connection.
- The **status pill** of the UI (TASK-231.1) takes its state from the
  pulses of the last 40 s: **Stalled** when a pulse is above `stall_ms`,
  **Slow** when a pulse is above 150 ms, else **Healthy**. With no pulse
  for 3 s on an open socket, the pill shows Stalled and the time since the
  last pulse. With no open socket it shows Connecting or Offline. The
  System health page uses the same rules for the last 120 s.

A new topic goes into this table.
