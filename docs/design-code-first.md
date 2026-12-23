# hagent design: agent repositories, client library and push

Status: this document describes the repository format of an agent, the
contract of its entry function, the client library `hagent` and the push of a
repository to GitHub.

The first version of this document (ADR 2026-11-28 "Make agents code-first")
described the code harness: a worker and conversation turns inside the app.
TASK-255.4 removed that harness (ADR 2026-12-18 "Run machine agents only").
The **runner** now runs such a repository in the machine of the agent
(`design-machine.md` section 20). The section numbers did not change, because
the code names them. The git history before TASK-255 has the removed
sections.

| Removed section | Subject |
|---|---|
| 3, 4 | The requirements and the overview of the code harness |
| 7.2, 7.3, 8 | Protected files and the Python environments of the app |
| 9.2 to 9.5 | The worker, reload points, limits and test runs |
| 10.1, 10.2, 10.4 | The pipes between the app and a worker |
| 11 (except 11.7), 12 to 20, 22 to 24 | Conversation turns, errors, commits, search, skills, shadow mode and the move from the pipeline harness |

## 1. Purpose

An agent can keep its logic as ordinary Python code in a git repository. A
program runs the code for each invocation, without a large language model
(LLM). An LLM runs only to write and to fix the code. Normal software practice
then applies to agent logic: files, tests, commits, diffs and history.

## 2. Terms

| Term | Meaning |
|---|---|
| Agent repository | The git repository of the code of an agent. Its **working tree** is the folder of files that the agent edits. |
| Runner | The program `hagent_runner` in the machine. It reads `agent.toml` and calls the entry function (`design-machine.md` section 20). |
| Entry function | The Python function that the runner calls for each invocation. Its default name is `agent:handle`. |
| Invocation | One call of the entry function, with one typed `Invocation` value as input. |
| Result | The typed value that the entry function returns. |
| Client library | The Python package `hagent` that the code imports to call tools (section 10). |
| Channel | The HTTP interface between a machine and the app (`design-machine.md` section 5). |
| Mirror | The copy of a repository of a machine that the app keeps and pushes (`design-machine.md` section 21). |

## 5. Agent repository

The repository is in the machine. The agent owns it and runs git itself. The
runner reads these paths:

```
agent.toml                declarations (section 6)
src/agent/__init__.py     the entry function `handle()`
state/                    state of the entry function (section 9.6)
```

Each other file is the choice of the agent, for example `AGENTS.md`, `tests/`
and `pyproject.toml`. A repository from the code harness can hold `.hagent/`,
`knowledge/`, `requests/` and `env/`. The runner does not read them.

`design-machine.md` section 20.8 gives the steps to put a repository into a
machine.

## 6. `agent.toml`: the agent declarations

`agent.toml` belongs to the agent. It declares the entry function, the
triggers and the managed outputs. The runner reads the file at the start of
the repository process (`machine-agent/src/hagent_runner/spec.py`).

```toml
entry = "agent:handle"          # module:function in src/
invocation = "typed"            # typed hagent.Invocation; default "dict"

[[triggers]]
id = "rooms"
type = "event"
entities = ["sensor.room_a_temperature", "sensor.room_b_temperature"]
debounce_seconds = 30

[[triggers]]
id = "tick"
type = "time"
every_seconds = 300             # or cron = "..."
data = { purpose = "control step" }

[outputs.flow_target]
platform = "sensor"
name = "Flow target"
unit = "°C"
device_class = "temperature"
device = "boiler"               # optional: a managed device (TASK-137)

[devices.boiler]
name = "Boiler control"
suggested_area = "utility"
```

- `entry` names the entry function. The default is `agent:handle`.
- `invocation` is `typed` or `dict` (section 9.1).
- **Triggers.** A trigger has an `id` and a `type`. A time trigger has exactly
  one of `cron`, `every_seconds` and `at`. An event trigger has exactly one of
  `entities` (exact entity IDs), `event_type` and `radio_events`. `data` goes
  to the entry function unchanged, and `instructions` holds at most 4,000
  characters. `design-machine.md` section 20.3 gives the rules of each type.
- **Old names.** `[[schedules]]` and `[[subscriptions]]` of files before
  TASK-160 read as triggers with the same IDs. An event trigger whose ID is
  also the ID of a schedule gets the suffix `_event`.
- **Outputs and devices.** An output uses the managed output spec
  (`docs/design.md` section 11). The key and the platform stay fixed. The
  guardrails of the core apply: `guardrails.max_outputs`,
  `guardrails.output_keys` and `guardrails.output_platforms`.
- **Parts with no effect.** The runner does not run a trigger with
  `deliver = "conversation"` or `[wake]`. It has no equivalent of `[inputs]`:
  it prints a note, and `inputs` of each invocation is empty. It ignores
  `[tools]`, `[index]`, `[runtime]` and `[core]`. A file with these parts
  stays valid (`design-machine.md` section 20.9).

## 7. Operator settings

### 7.1 What the operator owns and what the agent owns

| Setting | Owner | Where |
|---|---|---|
| Budget, HA scope, radio access, peers | Operator | The definition (`docs/design.md` section 7.1) |
| Outputs allowlist: the maximum number of outputs, and optional allowed key patterns and platforms | Operator | The definition (`guardrails`) |
| Concurrency and on-failure result | Operator | The definition |
| Remote URL, push on or off, and the permission to push to a public repository | Operator | The definition (`machine.repos`) |
| Testing switch and output prefix of a repository | Operator or agent | `runner.toml` in the machine (`design-machine.md` section 20.7) |
| Entry function, triggers and output definitions | Agent | `agent.toml` |
| Code, tests, state and dependencies | Agent | The repository |

The rule: a setting that limits cost, reach or risk belongs to the operator. A
setting that says how the agent does its work inside those limits belongs to
the agent. No file of a repository can change an operator setting.

## 9. Invocation

### 9.1 Contract

`invocation = "typed"` in `agent.toml` gives the entry function the typed
`Invocation` of this section. Without the line, the function gets the
invocation as a plain JSON object. `hagent.parse_invocation` then gives the
typed value.

```python
from hagent import Invocation, Result


def handle(invocation: Invocation) -> Result:
    match invocation.kind:
        case "schedule":
            ...
        case "event":
            ...
    return Result(outputs={"flow_target": 41.5})
```

The entry function can be `def` or `async def`. `Invocation` is a
Pydantic discriminated union on `kind` (`EventInvocation`,
`ScheduleInvocation`, `CallInvocation`, `PeerInvocation`,
`InputInvocation`, `OperatorInvocation`, `TestInvocation`):

| Kind | Source | Data |
|---|---|---|
| `event` | An event trigger. | The trigger ID and the merged changes, in the shape of the coalesced event data (`docs/api.md`, "Event and schedule data"). |
| `schedule` | A time trigger. | The trigger ID, the due time, the missed count and the schedule data. Merged fires as today. |
| `call` | `hagent.invoke`, the AI Task entity, through the inbox of the agent. | The caller data, the inputs, and the expected result type or JSON schema. |
| `peer` | A peer message (`docs/design.md` section 7.7). | The sender, the message and the depth. |
| `input` | A declared input of the removed code harness. The runner never makes this kind. | The input ID, the value and the time. |
| `operator` | A decision of an operator request (TASK-159 removed it). No program makes this kind. | |
| `test` | A test run of the removed code harness. The runner never makes this kind. | One of the kinds above. |

Each invocation also has `id`, `agent_id`, `now` (time zone aware, in the HA
time zone), `mode` (always `live` in the runner), `commit` (the SHA of the
working tree, with a dirty flag) and `inputs` (always empty in the runner).

`Result` has these fields. Each is optional:

| Field | Meaning |
|---|---|
| `outputs` | Values for managed outputs, by key. The runner sets them after the function returns. |
| `response` | The answer to a `call`: text, or a value for the expected schema. |
| `attention` | A short text, at most 2000 characters. The runner posts it as a chat message of the agent. The function uses it when it sees something that needs the operator. |
| `log` | Short structured notes for the journal of the runner. |

A **valid result** passes all of these checks:

- The return value is a `Result`, or a mapping that validates as one.
  `None` counts as an empty result.
- Each output key is declared in `agent.toml`, and each value is valid
  for its spec.
- A `call` with an expected result type has a `response` of that type.
- The size limits hold: 1 MiB for the whole result, 255 characters for
  an output value (the HA limit).
- No number is NaN or infinite. Such numbers are not JSON.

### 9.6 Files that the code writes

The entry function keeps its state in `state/` in the working tree, for
example fitted model parameters. The working folder of the process is the
working tree, so the relative path works. The rules:

- The function writes files atomically: it writes a temporary file, then
  renames it. The client library offers `hagent.files.write_atomic`.
- The agent commits durable results, for example a new parameter set. It adds
  files that change at each invocation to `.gitignore`.

## 10. Client library and channel

The library finds its transport in the module `_hagent_channel`. The runner
puts it there (`design-machine.md` section 20.5). The app handles each call
like each other call of the machine: the agent ID comes from the socket of the
machine, never from the arguments, and the scope check runs before a call
reaches HA (`docs/design.md` section 8).

### 10.3 Library

The tool modules of the client library come from the tool registry of the
app, so each tool has a typed Python function:

```python
from hagent import ha, output

temps = ha.get_state(entity_id=["sensor.room_a_temperature"])
ha.call_service(
    domain="climate",
    service="set_temperature",
    data={"temperature": 20.5},
    target={"entity_id": "climate.room_a"},
)
output.set(values={"flow_target": 41.5})
```

- The package lives in `client/` of the repository. The app generates the
  modules `ha`, `knowledge`, `llm`, `output`, `peer`, `radio` and `self`, and a
  model of the arguments of each tool
  (`python -m hagent_app.client_library.generate`). A test fails when they do
  not match the registry.
- Each function validates the JSON types of its arguments with its
  Pydantic model before it sends them. The executor validates them again
  with the model of the tool. An argument that the caller does not give
  is not sent, so the default of the app applies.
- An error of the app raises `hagent.ToolError` with the error code.
- The functions are synchronous.
- The image of a machine holds the source of the library, and the runner adds
  it to the path of the repository (`design-machine.md` section 20.1).

**Calls with no path.** The runner sends each call to a path of the channel.
Not every function has one: `knowledge.*`, `llm.*`, `peer.*` and some options
of `ha.*` fail with `no_machine_equivalent`. `design-machine.md` section 20.5
has the full table. In the app, the five `knowledge` tools and the `operator`
functions fail with `tool_removed`. The functions stay in the library, so
that an older repository still imports.

**Left-over parts.** The program `hagent` (`cli.py`, `_commands.py`) and the
socket client (`_socket.py`) of the library talked to a worker of the code
harness. No server answers them now.

## 11. Conversation

### 11.7 Pins (TASK-158)

A **pin** marks one chat message of an agent that needs a response from the
operator. `design-machine.md` section 5.7 gives the routes and the operator
view. A question in the chat keeps its context: the operator sees it next to the
work of the agent and replies there.

- The agent pins a new message or an earlier message of its own
  (`self.pin` of the client library). Each pin has a short title, at most 120
  characters.
- Nothing waits. The tool returns the pin ID at once. The agent goes on
  with its work.
- The operator replies to the pinned message, replies and unpins it, or
  unpins it. A reply is a normal chat message with a reference to the pinned
  message.
- The agent unpins a pin itself (`self.unpin`) when it resolves the
  matter in another way.
- An agent has at most 20 open pins. This limit only stops a runaway.
- The app keeps the pins in its database, not in the repository of the agent.
- The scope is the invocation agent. A pin or a message of another agent
  is `not_found`.

Each new pin sends one HA notification to the targets of the setting
`pin_notify`, through the phone notifier of the pins (`pins/notify.py`,
`pins/phones.py`). The notification holds the agent name and the pin
title. **The title is model text.** This is a deliberate exception to the
earlier rule that a notification holds no text of the model: a notice with no title
cannot tell the operator what waits. The app cuts the title to one line
of 120 characters. The notification has no actions, so model text never
decides anything.

The link (`docs/link.md`, revision 11) gives each agent the
snapshot field `pins`. The integration shows it as the sensor "Open
pins": the count, with the titles as an attribute.

A runaway guard limits the pin notices to 10 for each agent in one hour.
The pin itself works above the limit.

## 21. Remote push

The app pushes `main` of each registered repository of a machine to GitHub.
The remote comes from the definition (`machine.repos.<name>.remote`), and the
secret is an installation token of the GitHub App of the operator. The app
makes a mirror of the repository first (`design-machine.md` section 21). The
secret never enters the machine.

**Public remote.** The repository can hold details of the home. Before the
first push, the app checks if the remote is public. A public remote gets a
push only when the operator sets `allow_public`.

**The push (TASK-66.11).**

- `RemotePusher` (`components/hagentd/src/hagent_app/repos/push.py`) pushes
  `main` of a mirror with a remote. A sync that moves `main` calls it, and an
  hourly pass calls it too. So a missed call heals within an hour. With no
  remote, it runs no git command, starts no task and writes no state.
- One push of a repository runs at a time. The push waits until the
  repository lock is free (a sync ends) and reads `main`
  under it. The network step runs without the lock.
- `Git.push` and `Git.ls_remote` are internal steps: no tool can run them.
  They name the remote by URL, so the git directory gets no remote and no
  tracking ref. They allow only the https and ssh protocols. The push has
  no force: a remote with other commits refuses it, and the error stays
  until the operator acts.
- The URL is `https://`, `ssh://` or `user@host:path`. A URL with a user
  name (HTTPS), a password or a token is refused, because git writes the
  URL into its error text (`repos/remote.py`, `check_url`).
- The secret never goes on the command line, into the URL, into the git
  configuration or into the tree. A token goes to an askpass program of
  the app through the environment of the git process. The app removes the
  secret from each error text before it keeps or logs it. The code of the SSH
  key path stays, but it has no source.
- A failure does not block a sync. The app keeps the error and tries
  again after 60 seconds, then after a delay that doubles up to one hour.
  An earlier commit waits for the retry time.
- The public check runs `git ls-remote` with no credential on the HTTPS
  form of the URL (`git@host:owner/repo` gives
  `https://host/owner/repo`), before the first push to a URL and then
  once a day. A public remote gets a push only when the operator sets
  `allow_public`. A change of the result logs a warning.
  The check has three results (TASK-66.11.1). A read that works: public.
  An HTTP 401 answer to the read with no credential: private. GitHub
  answers 401 for a private repository and for a missing one, and git
  cannot ask for a user name. The app looks for the git texts "could not
  read Username", "terminal prompts disabled" and "returned error: 401".
  Each other failure gives no result: a 403, a 404, a network failure, a
  server error, a refused protocol and a time limit. A rate limit or a
  proxy can answer 403 or 404 for a public repository, so these answers
  must not count as private (review L5 of TASK-66.11.1). With no result at the first
  check, the push fails closed: no push, the error `public_check_failed`
  and a retry with backoff, which runs the check again. A daily check
  with no result keeps the last result.
- The state is JSON in the git directory of the mirror
  (`hagent-push.json`). The repositories route shows it (`docs/api.md`,
  "Repositories of a machine").

Decisions of the operator (2026-12-13):

- **GitHub only.** The app pushes to GitHub only. The push uses HTTPS.
- **Credential: a private GitHub App.** A GitHub App is an integration that
  GitHub owns, not a user account. The app keeps the App ID, the private
  key of the App and the installation ID. For each push it makes an
  installation token (valid for one hour) from the private key. The App
  has one permission: repository contents, read and write. It has no
  webhook. The operator installs it on the agent repositories only, not on
  all repositories.
- **Setup: the App manifest flow.** The operator does not copy a key. The
  UI sends the browser to GitHub with a manifest of the App. The operator
  confirms "Create GitHub App". GitHub sends the browser back to the app
  with a code (valid for one hour). The app exchanges the code at the
  GitHub API for the App ID and the private key. Then the UI sends the
  browser to the install page of the App, and GitHub sends back the
  installation ID. A random `state` value protects each step. Only the
  browser follows the redirects, so GitHub does not need to reach the app.
- **Store.** The app keeps the App credentials in its data folder, mode
  0600. They are write-only: no route returns them and the UI never shows
  them. They never enter a sandbox, a machine or an agent repository. The
  private key and each installation token join the redaction of secret
  values (`inspect_secrets`).
- **Remote settings.** The URL, `push` and `allow_public` are fields of the
  definition, with a control in the repositories panel.
- **Host keys.** The push uses HTTPS, so no SSH host key applies.
- **A remote with other commits.** No force push and no mirror mode. The
  app shows the refused push. The operator fixes the remote by hand.
- **User name of a token.** `x-access-token`, the name that GitHub gives
  for an installation token.

**As built (TASK-66.11.1).** The GitHub App, its manifest flow and the
sources of the push.

Sources (GitHub documentation, read on 2026-12-13):

- "Registering a GitHub App from a manifest":
  https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest
- "Generating a JSON Web Token (JWT) for a GitHub App":
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app
- "Generating an installation access token for a GitHub App":
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app
- "Authenticating as a GitHub App installation" (user name
  `x-access-token`, the token as the HTTPS password):
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation
- "About the setup URL":
  https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/about-the-setup-url

The parts:

- **The package `hagent_app/github/`.** `flow.py` holds the one-time
  states, the return address and the manifest. `client.py` holds the
  three GitHub calls. `jwt.py` signs the JWT. `store.py` keeps the
  credentials. `component.py` and `api.py` hold the flow and the routes
  (`docs/api.md`, "GitHub connection").
- **The manifest.** The browser posts the form field `manifest` (a JSON
  text) to `https://github.com/settings/apps/new?state=<state>`, or to
  `/organizations/<org>/settings/apps/new` for an organization. The
  manifest sets `public: false`, `default_permissions: {contents: write}`
  (GitHub adds `metadata: read` to each App), `hook_attributes.active:
  false`, `default_events: []`, and the return address as `url`,
  `hook_attributes.url`, `redirect_url` and `setup_url`. The docs name
  `hook_attributes.url` as required, so the app sets it, with the hook
  off. App names are unique on GitHub, so the name is `hagent-<6 hex>`.
- **The conversion.** `POST /app-manifests/{code}/conversions` needs no
  credential other than the code (valid for one hour). The app keeps `id`,
  `slug`, `client_id`, `owner.login` and `pem`. It does not keep
  `client_secret` or `webhook_secret`. An App with a permission other
  than contents and metadata is refused, and nothing is stored.
- **One-time states.** Each step makes a random state of 256 bits. It
  lives for one hour, in memory, and works one time. The return of the
  manifest flow uses its state up before the call to GitHub, so a replay
  fails also after a failed step. The install return uses its state up
  only after a successful installation check (see the install step). An
  app restart ends each open step.
- **One writer.** One lock covers each write of the credentials (the
  manifest return and the install return) and the disconnect. A counter
  goes up at each write and each disconnect. A return reads the counter
  before its GitHub call. After the call, it stores nothing when the
  counter changed (`connection_changed`). So a disconnect during a call
  stays in effect, and two returns at the same time store one App. The
  store syncs the temporary file to disk before the rename, and the
  folder after it.
- **The install step.** The browser goes to
  `https://github.com/apps/<slug>/installations/new?state=<state>`.
  GitHub sends it back to the setup URL with `installation_id`. The docs
  do not say that GitHub passes the state on, and they warn that a person
  can forge `installation_id`. So the app accepts a missing state when an
  install step is open (a given state must match), and then reads
  `GET /app/installations/{id}` with a JWT of the App. The installation
  must belong to the App (`app_id`) and have no other permission. A
  failed check (404, another App, an extra permission) does not use up
  the open install step. So a crafted link with an `installation_id` does
  not end the install step of the operator. This is the one difference
  from the rule "each redirect step checks its state" of TASK-66.11.1 AC2.
- **The return address.** GitHub sends the browser back to the page that
  started the flow. The UI sends that address as `return_url`, and the app
  accepts it only on the origin of the request (`Origin`). The Origin guard
  admits only a UI origin. The UI reads `code` and `state` (or
  `installation_id`) from its own address, removes them from it, opens
  Settings › GitHub and posts them to the API. So the flow needs no route that
  GitHub reaches.
- **The store.** `github-app.json` in the data folder, mode 0600 (a new
  file with `O_EXCL`, then a rename). No route returns the App ID, the
  client ID, the key or the installation ID. The export of the data folder
  leaves the file out.
- **Tokens.** The JWT is RS256 (PKCS #1 v1.5, SHA-256), `iat` 60 s before
  now, `exp` 9 minutes after now, `iss` the client ID (GitHub recommends
  the client ID over the App ID). `POST
  /app/installations/{id}/access_tokens` gives a token for one hour. The
  request body narrows the token to `{"permissions": {"contents":
  "write"}}`. The body also gives
  `repositories: [<name>]`, so the token covers only that repository
  ("Create an installation access token for an app",
  https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app).
  The app checks the `permissions` of the answer and refuses a token with
  any other permission (`github_permissions`). So a permission that an
  owner adds to the App later on GitHub does not reach a push. The app
  keeps one token for each narrowing until 5 minutes before its end. The token format can
  change (GitHub started a longer format on 2026-04-27), so the app
  assumes no length and no pattern: the redaction gets each exact value.
  The `cryptography` package signs the JWT: the lock file had no JWT
  package.
- **Redaction.** `inspect_secrets` gets the private key, each line of its
  body, the current tokens and each token of the last two hours. httpx2
  logs the URL of each request, and the URL of a GitHub call holds the
  code or the installation ID, so a filter drops these log records.
  Limit: the list of tokens is in memory. After an app restart it is
  empty, but a token from before the restart stays valid for up to one
  hour. A record that holds such a token, and that the app reads after
  the restart, gets no redaction of it. The review of TASK-66.11.1 found
  no such record path: the token goes to git only through the environment
  of the git process, and the app redacts each push error text when it
  keeps it.
- **The push.** The machine harness gives the pusher the remote of each
  repository from the definition. A new or changed remote gets a push at once.
  The secret source is `GitHubComponent.push_secret_for`. A failed token call
  is a push failure with backoff (`push_secret_failed`). The Settings › GitHub
  page shows the connection and the Manage on GitHub link.
- **Only the operator sets the remote.** No channel route sets it, and a copy
  of an agent has none. Else an agent could push the data of the home to
  another repository, or confirm a public one.
