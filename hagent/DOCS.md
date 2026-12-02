# hagent

hagent runs persistent AI agents next to Home Assistant (HA). HA automations
call the agents. The hagent integration connects HA to the app.

The installation steps and a verification checklist are in the README of
the project: <https://github.com/corruptmem/hagent#installation>.

## Terms

- **Settings page**: the Settings screen in the hagent web UI. Open the web
  UI from the app page or from the side bar.
- **Option**: a value on the Configuration tab of the app. The Supervisor
  writes the options to `/data/options.json`.

## First configuration

1. Start the app. Open the web UI.
2. On the Settings page, enter an API key for OpenAI or OpenRouter.
3. On the Settings page, select the approvers. An approver is an HA user
   who can accept or reject a tool call that needs approval.
4. Install the hagent integration. HA then shows "hagent app found" under
   Settings > Devices & services. Select **Configure** to connect HA to the
   app.

## Options

The Settings page is the preferred place for each value. A value on the
Settings page replaces the option. The options are defaults only.

| Option | Meaning |
|---|---|
| `log_level` | The level of the app log. |
| `providers.openai_api_key` | Optional. An OpenAI API key. |
| `providers.openrouter_api_key` | Optional. An OpenRouter API key. |
| `providers.agent_daily_budget_usd` | Optional. The daily cost limit of an agent with no own budget. The app default is 0.50 USD. |
| `providers.installation_daily_budget_usd` | Optional. The daily cost limit of all agents together. The app default is 5.00 USD. |
| `providers.chat_read_timeout_seconds` | Optional. The longest wait for the next chunk of a streamed chat request, in seconds. The default is 120. |
| `providers.chat_request_timeout_seconds` | Optional. The longest time for one chat request, retries included, in seconds. The default is 900 (15 minutes). |
| `providers.genai_prices_auto_update` | Fetch new model prices from GitHub each day. Off by default. |
| `link.discovery` | Send the link address to the Supervisor, so that HA offers the integration set-up. |
| `link.host` | Optional. The host name that the integration connects to. The default is the host name of the app container (`local-hagent` for a local app). |
| `states.report_refresh_seconds` | Optional. How often the app reads `last_reported` of every entity again from HA, in seconds. The default is 300 (5 minutes). 0 turns the refresh off. Any other value must be at least 10. |

## Code sandbox

Agents with the `sandbox` tool group run bash and Python code in an
isolated sandbox. Turn the group on in the agent definition, with the
`workspace` group. The sandbox:

- has no network: no HA, no Supervisor and no internet;
- sees only the workspace of its agent (read and write) and a read-only
  tree with bash, coreutils, Python, pandas, numpy and scipy;
- cannot see `/data`, other workspaces, the app files or the app
  environment;
- runs as a separate Linux user for each workspace, with no capabilities.

Limits apply to each run: CPU time per process, wall time, memory per
process, processes, memory per run, output, and runs per agent turn. The
Settings page sets them, and an agent definition can only lower them. The
app lowers the process count until memory per process times processes fits
in the memory per run. Choose the memory per run for the memory of your
host. Sandbox code runs at the lowest CPU priority.

Files that the code writes count towards the workspace quota, with their
disk blocks. A run that passes the quota keeps its files, and new runs and
writes fail until the agent deletes files (`workspace.clear` deletes all).
A run does not start, and a running one stops, when the data folder has
less free space than the "least free disk space" setting (default
1024 MiB).

Each workspace runs as its own Linux user, from UID 200001 to 299999 (the
start-up check uses 200000). Do not use these user IDs for other processes
on the host.

The app ships an AppArmor profile (`apparmor.txt`). It lets only the
sandbox program (bwrap) create a user namespace. The app needs no extra
privileges. At start, the app checks that the sandbox works. The Settings
page shows the result and the reason of a failure.

## Data and backups

The app keeps all data in `/data`: the SQLite database `hagent.db`, the
scheduler job store `scheduler.sqlite` and the link secret `link_secret`.
HA backups include `/data`.

### Backup and restore

The app uses a hot backup: the app and its agents run on during a backup.
A copy of a SQLite file that changes during the copy can be inconsistent.
So the backup holds a snapshot of each database instead of the live file.
A snapshot is a consistent copy that the SQLite online backup API makes.

A backup has three steps:

1. The Supervisor runs `backup_pre` in the app container. The command
   pauses each git write of the agent repositories and waits until no git
   write runs. Then it makes the snapshots `hagent.db.snapshot` and
   `scheduler.sqlite.snapshot` in `/data/backup`.
2. The Supervisor copies `/data`. It leaves out the live database files,
   their WAL, shared-memory and journal files, and the workspaces.
3. The Supervisor runs `backup_post`. The command removes the snapshots and
   resumes the git writes.

During the backup, a turn that commits to its repository waits for the
end of the backup. Reads of the repository and database writes go on. If
`backup_post` does not run, the app ends the pause by itself after 30
minutes and removes the snapshots. If the pause cannot start in 150
seconds, `backup_pre` fails, and the Supervisor fails the backup of the
app. The app then resumes at once.

A clean stop of the app links each closed database file as its snapshot.
So a backup of a stopped app also holds each database.

To restore, use the normal HA restore of the app. At its first start after
the restore, the app finds the snapshots and no database files. It moves
each snapshot into the place of its database file and logs
`restored hagent.db from its backup snapshot`. The restore needs no other
step. A backup of an older version (a cold backup) holds the database files
and no snapshot: the app uses the files as they are.

### Stop

The app stops in a few seconds after SIGTERM. A turn of a code agent that
runs at the stop ends as interrupted, and the next start resumes it. The
Supervisor waits 40 seconds (`timeout`) before it kills the app.
