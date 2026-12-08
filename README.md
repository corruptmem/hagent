# hagent

hagent is an agent manager for Home Assistant (HA). It runs persistent,
user-defined agents as an HA app. HA automations call the agents. Each agent
keeps its own memory and history, uses tools with scoped permissions, and can
write rules that answer repeated calls at low cost.

Status: first package for local installation. See [the design](docs/design.md).

## Installation

hagent has two parts:

- **App**: the container that runs the agents and the web UI. The HA
  Supervisor builds it from the folder `hagent/` and the sources.
- **Integration**: the HA custom integration in
  `integration/custom_components/hagent`. It connects HA to the app.

Requirements: HA OS or HA Supervised on amd64 (x86-64). The app image
targets amd64 only.

The steps below install the app under the HA Supervisor (the app install).
To run the app on a separate Linux VM (the standalone install), read
[deploy/standalone/README.md](deploy/standalone/README.md).

### 1. Install the integration

1. Copy the folder `integration/custom_components/hagent` to
   `/config/custom_components/hagent` on the HA host. Use the Samba share,
   the SSH app or the File editor app.
2. Restart HA (Settings > System > Restart).

### 2. Install the app

The Supervisor builds a local app from a folder in its local apps folder. The
build context is that folder only, so the folder must hold the sources too.
`scripts/package-app.sh` creates it.

1. On your computer, run `scripts/package-app.sh`. The script writes the
   folder `build/app/hagent`.
2. Copy `build/app/hagent` into the local apps folder of the HA host, as
   the folder `hagent`. On HA OS 2026.11, the SSH app shows the local apps
   folder as `/local_apps` (`/local_apps/hagent`). Older versions and the
   Samba share show it as `addons` (`/addons/hagent`). The Dockerfile sets
   the executable bits again, so a copy over Samba is safe.
3. In HA, open Settings > Apps > App store. Open the menu (three dots) and
   select **Check for updates**. The section "Local apps" shows hagent.
4. Open hagent and select **Install**. The Supervisor builds the image.
   This takes some minutes.
5. Select **Start**. Turn on **Show in sidebar** if you want a side bar
   entry.

To update the app, run the script again, replace the `hagent` folder, raise
`version` in `hagent/config.yaml`, and select **Update** (or **Rebuild**).

### 3. First configuration

1. Open the web UI of the app (**Open web UI** or the side bar entry).
2. On the Settings page, enter an API key for OpenAI or OpenRouter. The
   app stores the key in its database. Do not put keys in a file in the
   repository.
3. Optional: on the Settings page, select the HA users that get a notice
   when an agent pins a question (**Pin notices**).
4. Optional: on the Settings page, select an embedding model for vector
   search in knowledge stores.
5. Connect the integration. When the app starts, it sends its address and
   its link secret to the Supervisor (discovery). HA then shows
   "hagent app found" under Settings > Devices & services. Select
   **Configure**, then **Submit**.

If HA shows no discovery, add the integration by hand: Settings > Devices
& services > Add integration > hagent. Enter:

- Host: `local-hagent` (the host name of a local app).
- Port: `8099`.
- Secret: the `secret` value of `api/integration`. Open the web UI, open
  the frame in a new browser tab, and add `api/integration` to the end of
  its address.

The app options (Configuration tab) hold defaults only. `hagent/DOCS.md`
lists them.

### Code sandbox and its privileges

Agents with the `sandbox` tool group run bash and Python code in a sandbox.
A sandbox is a set of Linux namespaces with its own file system view. bwrap
(bubblewrap) makes one for each run, inside the app container. The sandbox
has no network and sees only the workspace of its agent and a read-only
tree with bash, Python, pandas, numpy and scipy. Each workspace runs as its
own Linux user. Design section 19.1 (`docs/design.md`) describes it.

The app asks for no extra Supervisor privileges. `hagent/config.yaml` has
no `privileged`, `full_access` or `apparmor: false` key. The app ships its
own AppArmor profile, `hagent/apparmor.txt`. AppArmor is a Linux security
module that limits what a process can do. The profile keeps the Docker
default rules for the app. It lets only `/usr/bin/bwrap` create a user
namespace and mount file systems inside it. With the profile, the security
rating of the app goes from 7 to 8.

The sandbox needs a kernel that allows unprivileged user namespaces. HA OS
2026.11 allows them. At start, the app runs one test command in the
sandbox. The Settings page shows the result. If the sandbox does not work,
the page and the error of `sandbox.run` say why. Other parts of the app
work without the sandbox.

### Backups

HA backups include the data folder of the app (`/data`). It holds the
SQLite database `hagent.db`, the scheduler job store and the link secret.

The app uses `backup: cold`. The Supervisor stops the app, copies `/data`
and starts the app again. The reason: SQLite in WAL mode (write-ahead log)
keeps recent writes in `hagent.db-wal`. A hot backup copies the database
file and the WAL file while the app writes, at different times. The copy
can then be inconsistent. Two other options were rejected:

- `backup_exclude` for `*-wal` and `*-shm` loses the writes that are only
  in the WAL file.
- A `backup_pre` checkpoint does not stop new writes between the
  checkpoint and the copy.

The cost of a cold backup: agents do not run while the backup runs. A
timer that falls due in that time runs after the restart if it is late by
less than `scheduler.missed_run_grace_seconds` (600 seconds).

### Verification checklist

The smoke test (`spikes/task-21/smoke.sh`) runs the image with a fake HA
and no Supervisor. It cannot check the items below. Check them on a real
HA OS installation after the first install.

1. **The app starts.** The Log tab of the app shows
   `hagent installation <ID> started` and `connected to HA <version>`.
2. **Supervisor proxy and HA restart (task-6, AC #1).** Restart HA
   (Settings > System > Restart). The app does not restart. The Log tab
   shows a second `connected to HA` line some seconds after HA is up. The
   web UI shows HA entities again.
3. **The user list (`config/auth/list` with `SUPERVISOR_TOKEN`).** On the
   Settings page, open the user picker of the pin notices. It lists the HA
   users. Or open
   `api/ha/users` (as for `api/integration` above): `source` must be
   `auth`. If `source` is `person`, HA refused the command for the
   Supervisor token. The picker then shows only users linked to a person.
4. **The app user (`auth/current_user`).** The Log tab shows the line
   `the app acts as HA user <ID>`. Then let a test agent change a test
   helper (`input_boolean.<test>`). In Developer tools > Template, read
   `{{ states.input_boolean.<test>.context.user_id }}`. It must be the
   same ID as in the log line.
5. **Pin notices.** Select a user under Pin notices. Let a code agent pin
   a question. The phone of that user gets the notice.
6. **The integration (AC #2).** After the configuration step, the
   integration shows the binary sensor "App link" as on, and one device
   for each agent. Restart the app. The link connects again in less than
   one minute.
7. **Backups (AC #4).** Create a partial backup that holds only the
   hagent app. The app stops during the backup and starts again. Download
   the backup. The archive of the app holds `data/hagent.db`. To test a
   restore, change an agent, restore the backup, and check that the old
   agent version is back.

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
mise run frontend-build   # build the management UI into frontend/dist
```

Work is tracked with [Backlog.md](https://github.com/MrLesk/Backlog.md) in
`backlog/`. Run `backlog board` to see it.
