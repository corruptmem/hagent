---
name: hagent-cli
description: Reference of the hagent command-line program and the client library in run_command - the subcommands, the dry-run default, --live, shadow mode, the channel, the limits and the common workflows. Load it before you call a tool from a command or a script. For the test workflow of the entry function, load hagent-testing.
---

# The hagent command-line program

`run_command` runs a command in a new sandbox process on a copy of your
working tree. Each command has a **channel** to the app that lives for
that command only. The `hagent` program and the client library `hagent`
use the channel to call your tools. The sandbox still has no network.

The app runs each call as a call from your code:

- The scope check of the tool applies. An out-of-scope call fails, and HA
  never gets it.
- The audit log records each call, also a read.
- A call that needs approval fails at once with `approval_required`. A
  command cannot wait for a person.
- LLM and decision calls count toward your daily budget.

## Safety defaults

- **Writes are dry runs.** Without `--live`, the app checks and records a
  write and does not make it. The reply says `dry_run` or `shadow`, and
  `hagent` prints a note on stderr.
- **`--live` makes a write real.** Use it only when you want the change in
  HA, a store, an output or a peer. The normal checks still apply.
- **Shadow mode stays.** When your agent is in shadow mode, `--live` does
  not leave it. The app records the write and does not make it.
- **`hagent invoke` is always a test.** Each write of your code is a dry
  run, and LLM calls do not run.

## Find the commands

```bash
hagent --help                 # every subcommand, one line each
hagent ha call --help         # arguments, defaults, live rule, example
hagent ha state --entity-id sensor.room_a_temperature --json
```

`--json` prints the reply of the app as JSON. Without it, `hagent` prints
a short text form. The exit code is 0 for success, 1 for an error of the
call (stderr names the error code), and 2 for a usage error.

Option values: a text option takes the text. Other options take JSON, for
example `5`, `true` or `'{"entity_id": "light.room_a"}'`. An array option
can repeat. `--args '<JSON object>'` gives all arguments at once.

## Common workflows

Test the entry function after a change (`hagent-testing` gives the full
workflow):

```bash
hagent invoke --kind event --data '{"entity_id": "sensor.room_a_temperature"}'
hagent invoke --invocation-id <ID>     # run a recorded invocation again
```

Find a failure and its cause:

```bash
hagent logs errors
hagent logs invocations --status failed --limit 5
hagent logs read --invocation-id <ID>
```

Look at HA:

```bash
hagent ha find --query kitchen --domain light
hagent ha state --entity-id light.room_a --entity-id sensor.room_a_temperature
hagent ha history --entity-ids sensor.room_a_temperature --start 2026-11-30T00:00:00+00:00
```

Make one real change, after a dry run:

```bash
hagent ha call --domain light --service turn_on --target '{"entity_id": "light.room_a"}'
hagent ha call --domain light --service turn_on --target '{"entity_id": "light.room_a"}' --live
```

## The client library in commands

Python code in a command (`python script.py`, `python -c`, `pytest`) can
import the client library. Its calls use the same channel and the same
rules:

```bash
python - <<'EOF'
from hagent import ha
print(ha.get_state(entity_id="sensor.room_a_temperature"))
EOF
```

- A write is a dry run. Set `HAGENT_LIVE=1` for the process to make writes
  real: `HAGENT_LIVE=1 python script.py`. Shadow mode still stays.
- `pytest` now reaches the app. A test that calls the library reads real
  HA states and can make LLM calls that cost budget. Mock the library in
  unit tests (for example with `monkeypatch`) when you do not want that.
- A process that the shell starts keeps the channel. A child process that
  Python starts with `subprocess` loses it, because `subprocess` closes
  inherited descriptors. Pass the descriptor on:
  `subprocess.run([...], pass_fds=[int(os.environ["HAGENT_CHANNEL_FD"])])`.
  Without it, the call fails with `no_channel` and names this fix.

## Limits

- One command can make at most `worker.tool_calls` calls, and at most
  `worker.model_calls` LLM and decision calls.
- Each `hagent` run starts Python: about 0.3 s for each call. A command
  has a wall time (60 s by default, `limits.wall_seconds`). So a shell loop
  of 300 `hagent` calls does not finish in time. For many calls, use the
  client library in one Python process: one start, one stream.
- You can chain `hagent` calls freely: pipes, `&&`, `$( … )`, background
  jobs and `xargs -P`. The app serves 8 processes of a command at the same
  time. Other processes wait for a free place, and the client tries again
  when the app is busy. A long-lived Python process keeps its place for its
  whole life, so do not keep more than 8 of them (for example `pytest -n`
  with more than 8 workers) when each one calls the app.
- The command and `hagent invoke` count toward the sandbox runs of the
  turn (`runs_per_turn`).
- The channel closes when the command ends. A background process that
  stays after the command cannot call the app.

## When `hagent` is missing

The program comes with the client library of your environment. The app
updates the client library at its start, with no approval, and the next
turn prompt shows a `client_updated` entry. When `hagent` is still
missing, ask the operator once with `operator__ask`.
