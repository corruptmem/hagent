# hagent design: pins and repository push

Status: this document describes the pins of an agent and the push of a
repository to GitHub.

The first version of this document (ADR 2026-11-28 "Make agents code-first")
described agents as code repositories. TASK-255.4 removed the code harness of
the app (ADR 2026-12-18 "Run machine agents only"). TASK-261.5 removed the
runner and the client library `hagent` that ran such a repository in a machine
(ADR 2026-12-23 "Keep agent programs out of this repository"). The section
numbers did not change, because the code names them. The git history before
TASK-255 and TASK-261.5 has the removed sections.

| Removed section | Subject |
|---|---|
| 1, 5, 6, 9, 10 | The repository format (`agent.toml`, `handle()`), the invocation and the client library |
| 3, 4 | The requirements and the overview of the code harness |
| 7.2, 7.3, 8 | Protected files and the Python environments of the app |
| 11 (except 11.7), 12 to 20, 22 to 24 | Conversation turns, errors, commits, search, skills, shadow mode and the move from the pipeline harness |

## 2. Terms

| Term | Meaning |
|---|---|
| Agent repository | A git repository in the machine of an agent. |
| Channel | The HTTP interface between a machine and the app (`design-machine.md` section 5). |
| Mirror | The copy of a repository of a machine that the app keeps and pushes (`design-machine.md` section 21). |

## 7. Operator settings

### 7.1 What the operator owns and what the agent owns

| Setting | Owner | Where |
|---|---|---|
| Budget, HA scope, radio access, peers | Operator | The definition (`docs/design.md` section 7.1) |
| Outputs allowlist: the maximum number of outputs, and optional allowed key patterns and platforms | Operator | The definition (`guardrails`) |
| Concurrency and on-failure result | Operator | The definition |
| Remote URL, push on or off, and the permission to push to a public repository | Operator | The definition (`machine.repos`) |
| Triggers and output definitions | Agent | The programs of the machine |
| Code, tests, state and dependencies | Agent | The machine |

The rule: a setting that limits cost, reach or risk belongs to the operator. A
setting that says how the agent does its work inside those limits belongs to
the agent. No file of a repository can change an operator setting.

## 11. Conversation

### 11.7 Pins (TASK-158)

A **pin** marks one chat message of an agent that needs a response from the
operator. `design-machine.md` section 5.7 gives the routes and the operator
view. A question in the chat keeps its context: the operator sees it next to the
work of the agent and replies there.

- The agent pins a new message or an earlier message of its own
  (`POST /messages` with `pin`, or `POST /messages/<id>/pin`). Each pin has a short title, at most 120
  characters.
- Nothing waits. The route returns the pin at once. The agent goes on
  with its work.
- The operator replies to the pinned message, replies and unpins it, or
  unpins it. A reply is a normal chat message with a reference to the pinned
  message.
- The agent unpins a pin itself (`DELETE /pins/<id>`) when it resolves the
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

The app pushes `main` of each registered repository of a machine to GitHub. This section
describes the push of the automatic copy. With the way `origin`, the agent pushes with git
through the app (`design-machine.md` section 21.11). The rules for the URL, the secret and
a public remote are the same.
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
  `https://host/owner/repo`), directly before each push and at least
  once a day. With no result, the app does not push. A public remote gets a push only when the operator sets
  `allow_public`. A change of the result logs a warning, and the UI shows a
  warning (design-machine section 21.7).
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
