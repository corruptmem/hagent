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
3. Optional: on the Settings page, select who gets a notice when an agent
   pins a question for you (**Pin notices**). The app sends the notice to
   the phones of each selected HA user: the phones that the HA Companion
   app registered, and that the `person` entity of the HA user tracks. See
   "Pin notices".
4. Install the hagent integration. HA then shows "hagent app found" under
   Settings > Devices & services. Select **Configure** to connect HA to the
   app.

## Pin notices

A **pin** is a chat message of an agent that waits for you. The app sends
a pin notice through the HA service `notify.mobile_app_<device name>` of
each phone of a selected user. The notice has no buttons. Open the chat
of the agent to reply. HA names
this service after the device name that the Companion app registered.

When two phones have the same device name (for example an old phone that
is still in HA), HA sends the service to one of them only. The app cannot
see which one, so it sends nothing to that service. Do one of these:

- Remove the Mobile App entry of the old phone in Settings > Devices &
  services.
- Give one phone a new device name in the Companion app settings. A new
  name on the device page of HA does not change the service name.

When a notice does not reach a phone, the app log names the problem.
hagent has no approvals since TASK-159. An old repair issue
"hagent approval notifications do not reach an approver" clears when the
app connects to HA.

## Low credit warning

The **credit balance** is the amount that the OpenRouter account of the
app can still spend. When an OpenRouter key is set, the app reads the
balance every 15 minutes. Below the threshold, HA shows the repair issue
"The OpenRouter credit balance of hagent is low". The issue clears after a
top-up, at the next read. Set the threshold on the Settings page, in the
Budgets section (**Low credit warning**). The default is 5 USD. The value
0 turns the warning off. Only the operator changes the threshold. An agent
cannot change it.

OpenRouter can refuse a model call with HTTP 402 while other calls of the
app still run and hold credit. The app then waits and tries the call
again, up to 8 attempts. Any other HTTP 402 fails the call at once.

## Options

The Settings page is the preferred place for each value. A value on the
Settings page replaces the option. The options are defaults only.

| Option | Meaning |
|---|---|
| `log_level` | The level of the app log. |
| `providers.openai_api_key` | Optional. An OpenAI API key. |
| `providers.openrouter_api_key` | Optional. An OpenRouter API key. |
| `providers.anthropic_api_key` | Optional. An Anthropic API key, for Claude chat models through the Anthropic API. |
| `providers.agent_daily_budget_usd` | Optional. The daily cost limit of an agent with no own budget. The app default is 0.50 USD. |
| `providers.installation_daily_budget_usd` | Optional. The default of the daily budget of each harness, and of the calls that belong to no agent. The settings screen can set each budget on its own. The app default is 5.00 USD. |
| `providers.chat_read_timeout_seconds` | Optional. The longest wait for the next chunk of a streamed chat request, in seconds. The default is 120. |
| `providers.genai_prices_auto_update` | Fetch new model prices and models from GitHub each hour. On by default. The model catalogue then lists a new OpenAI model without an app release. |
| `link.discovery` | Send the link address to the Supervisor, so that HA offers the integration set-up. |
| `link.host` | Optional. The host name that the integration connects to. The default is the host name of the app container (`local-hagent` for a local app). |
| `states.report_refresh_seconds` | Optional. How often the app reads `last_reported` of every entity again from HA, in seconds. The default is 300 (5 minutes). 0 turns the refresh off. Any other value must be at least 10. |

## Stalls and memory

The app checks its event loop all the time. The **event loop** runs every
request, agent turn and HA call of the app. A **stall** is a time in which
the event loop runs nothing, because one call blocks it. During a stall,
the web UI does not answer, and the HA calls of code agents wait.

When the event loop runs nothing for 2 seconds, the app log gets one
warning with the stack of the blocked call. When the loop runs again, the
log gets one more warning with the length of the stall. Each record starts
with `loop stall`. To find them, run this command on the HA host:

```sh
ha apps logs local_hagent | grep -A 90 "loop stall"
```

The last lines of the stack name the call that blocked the loop. When the
record says that the watch thread woke late, a call held the GIL, or the
process did not run (swap, CPU limit). The stack is then from after the
block. The memory report gives the memory pressure and the CPU throttle
of the container, which tell the two causes apart. The app also writes
the stack of each thread to the log when the stall lasts 10 seconds or
more. That dump starts with `Timeout (0:00:10)!`.

The **Diagnostics** section of the Settings page shows the largest loop
delay and the memory of the app container: the app process, the code
worker of each agent, and the split of the container memory into
anonymous memory and file cache. The management API gives the full
figures (`api/diagnostics`, `api/diagnostics/memory`). The project
document `docs/api.md` ("Diagnostics") describes them.

To find the Python code that holds memory, turn on **Trace allocations**
in the Diagnostics section. Each memory report then lists the code whose
memory grew most since the previous report. A leak grows in each report.
The trace costs memory and CPU time, so turn it off after the analysis. A
restart turns it off too.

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
process count counts threads too, and the default (48) is above normal
use: the limits catch runaway code. The memory per run bounds the private
memory (in RAM and in swap) of all processes of a run: the app stops a run
above it. The default is 2048 MiB. Choose the memory per run for the
memory of your host. For a code agent it is also the memory of the
worker. Sandbox code runs
at the lowest CPU priority. A run that hits a limit gets a note that names
the limit and its value.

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
So the backup also holds a snapshot of each database. A snapshot is a
consistent copy that the SQLite online backup API makes.

A backup has three steps:

1. The Supervisor runs `backup_pre` in the app container. The command
   pauses each git write of the agent repositories and waits until no git
   write runs. Then it writes a marker and makes the snapshots
   `hagent.db.snapshot` and `scheduler.sqlite.snapshot` in `/data/backup`.
2. The Supervisor copies `/data`. It leaves out the workspaces, the
   spill stores of the code turns (`/data/tool-output`), the Python
   environments of the code agents (`/data/envs`), the uv download cache
   (`/data/uv-cache`) and the file `/data/backup-token`. It keeps the live
   database files and the git repositories of the agents.
3. The Supervisor runs `backup_post`. The command removes the snapshots and
   the marker, and resumes the git writes. The log line `the backup took
   N s` gives the time of the backup.

During the backup, a turn that commits to its repository waits for the
end of the backup. Reads of the repository and database writes go on. If
`backup_post` does not run, the app ends the pause by itself 30 minutes
after the start of the backup. The snapshots then stay until the next
backup or start. The pause waits for the running git writes. Usually
these end in seconds. The rare squash of a brain repository can take up
to 10 minutes. If the pause cannot start in 630 seconds, `backup_pre`
fails, and the Supervisor fails the backup of the app. The app then
resumes at once.

If the app stops or restarts during a backup, it keeps its live database.
At the stop it makes the snapshots again, so they hold each write. After a
restart during a backup, the git writes stay paused until `backup_post`,
or at most 30 minutes after the start of the backup. A backup of a stopped
app holds the closed database files.

A hot backup holds each database twice: the live file and the snapshot.

To restore, use the normal HA restore of the app. At its first start after
the restore, the app finds the snapshots and no `/data/backup-token`. It
moves each snapshot into the place of its database file and logs
`restored hagent.db from its backup snapshot`. The restore needs no other
step. A backup without snapshots (a backup of a stopped app, or of an
older version) holds the database files: the app uses them as they are.

A restored app has no Python environments and no uv cache. At its first
start, the app builds the environment of each code agent again, one agent at
a time. The agents with recent invocations come first. It uses the approved environment files in the database. The builds
download the packages again, so they need network access. An invocation of
an agent whose environment is not ready waits for the build and then runs.
If a build fails (for example, the network is not ready yet), the agent has
no environment, and its invocations fail with `environment_missing`. The
next invocation after 10 minutes tries the build again. The next app start
also tries it again.

### Stop

The app stops in a few seconds after SIGTERM. A turn of a code agent that
runs at the stop ends as interrupted, and the next start resumes it. A
running turn of a legacy pipeline agent ends as failed. The Supervisor
waits 40 seconds (`timeout`) before it kills the app.
