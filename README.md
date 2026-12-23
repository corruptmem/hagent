# hagent

hagent is an agent manager for Home Assistant (HA). It runs persistent,
user-defined agents on a Linux host next to HA. HA automations call the
agents. Each agent runs in its own **machine**, a system container with its
own files, programs and memory. The app gives the agent access to HA with
scoped permissions, a chat with the operator and a daily budget.

See [the design](docs/design.md).

## Installation

hagent has two parts:

- **App**: the container that manages the agents and serves the web UI. It
  runs on a Linux host or VM, for example Debian 13, on amd64 (x86-64).
- **Integration**: the HA custom integration in
  `components/integration/custom_components/hagent`. It connects HA to the app.

The app does not run as an HA app under the Supervisor. The last version with
that package is 0.6.0.

### 1. Install the app

Follow [deploy/standalone/README.md](deploy/standalone/README.md). The guide
makes the HA user and its token, builds the image and starts the app. Then
follow [deploy/machine/README.md](deploy/machine/README.md): it sets up Incus,
the manager of the machines.

### 2. Install the integration

1. Copy the folder `components/integration/custom_components/hagent` to
   `/config/custom_components/hagent` on the HA host. Use the Samba share,
   the SSH app or the File editor app.
2. Restart HA (Settings > System > Restart).
3. Open Settings > Devices & services > Add integration > hagent. Enter the
   host, the port and the secret. Section 6 of the install guide gives the
   values.

### 3. First configuration

1. Open the web UI of the app, for example `http://<host>:8099`.
2. On the Settings page, enter an API key for OpenAI, OpenRouter or
   Anthropic. The app stores the key in its database. Do not put keys in a
   file in the repository.
3. Optional: on the Settings page, select the HA users that get a notice
   when an agent pins a question (**Pin notices**).

### Check the installation

1. The app log shows `hagent installation <ID> started` and
   `connected to HA <version>`.
2. Restart HA. The app does not restart. The log shows a second
   `connected to HA` line some seconds after HA is up.
3. The integration shows the binary sensor "App link" as on, and one device
   for each agent. Restart the app. The link connects again in less than one
   minute.

### Backups

An HA backup does not hold the data of the app. Section 10 of the
[install guide](deploy/standalone/README.md) describes the VM backup and the
export.

## Who can call an agent

An agent can have more rights in HA than the person who calls it. Thus
only these callers can run an agent through the integration (the
`hagent.invoke` action, the AI Task entity and the Assist conversation
entity):

- automations, and scripts that no user starts,
- other calls without an HA user, for example from a voice satellite,
- HA admin users.

A call by an HA user who is not an admin fails with `Unauthorized`. A
script that such a user starts also fails. See
[the link protocol](docs/link.md#who-can-call-an-agent).

## Development

Requirements: [mise](https://mise.jdx.dev/).

```bash
mise install      # uv, Node, npm, Backlog.md, pre-commit
mise run setup    # sync Python and front-end dependencies, install git hooks
mise run check    # lint, type check, test (Python and front end)
mise run frontend-build   # build the management UI into components/web/dist
```

Work is tracked with [Backlog.md](https://github.com/MrLesk/Backlog.md) in
`docs/backlog/`. Run `backlog board` to see it.
