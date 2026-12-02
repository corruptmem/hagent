---
name: hagent-testing
description: The test workflow of hagent for your entry function. Load it before you change the entry function or the code that it calls. It gives the order unit tests, hagent invoke, commit, then a check of the real invocations in the logs, and what each step proves.
---

# Test a change of the entry function

A change is done when a test shows that it works. Do these steps in this
order. Each one is cheap. Do not skip `hagent invoke`: a unit test does not
run your entry function the way that the app runs it.

## 1. Unit tests

Put the tests in `tests/`. Run them with `run_command`:

```bash
python -m pytest -q
```

- Mock the client library (`hagent.ha`, `hagent.llm` and the others) with
  `monkeypatch`. Without a mock, a test reads real HA states and makes
  real model calls that cost budget.
- Test the decision logic with fixed inputs: the inputs that the
  invocation data gives, and the edge cases (an unknown state, a missing
  entity, an old timestamp).

## 2. `hagent invoke`: the entry function as the app runs it

```bash
hagent invoke --kind event --data '{"entity_id": "sensor.room_a_temperature"}'
hagent invoke --invocation-id <ID>      # run a recorded invocation again
```

- It runs a copy of your working tree, committed or not, in a new
  worker, with the real invocation form and the result check. It reads
  the entry function from `agent.toml` of the copy, and applies nothing.
  `hagent invoke --help` gives the kinds and the options.
- Each write is a dry run, and model calls return a dry-run reply. So it
  is always safe.
- The output holds the status, the checked result, the would-be writes,
  the tool calls, stdout and stderr. Read the would-be writes: they are
  what the code would do in HA.
- Replay a recorded invocation (`--invocation-id`) to test a fix against
  the input that failed. `hagent logs invocations` gives the IDs.

## 3. Commit

`git__commit` is a reload point: the app starts a new worker with the
code of the working tree, and applies the declarations of `agent.toml`. A
declaration that is not valid shows in the next turn prompt.

## 4. Check the real invocations

After the next real invocations, read what the code did:

```bash
hagent logs invocations --limit 5
hagent logs read --invocation-id <ID>
hagent logs errors
```

The same data is in the tools `logs__invocations`, `logs__read` and
`logs__errors`. In shadow mode, the calls show each would-be write. Compare
them with what the code must do. When they are wrong, fix the code and go
back to step 1.

## Shadow mode is the test environment

In shadow mode the HA writes and the output values of the agent do not
reach HA: the app records them. Reads and model calls run for real. So a
shadow agent can run its new code on real data. Ship the change, then
check the real invocations. Do not wait for a separate test environment:
there is none, and you do not need one.

## Live mode

In live mode a commit puts the new code in charge of the home at the next
invocation. Run the unit tests and `hagent invoke` (with a recorded
invocation when you have one) before each commit. Read the would-be
writes. A `hagent` write is real only with `--live` (or `HAGENT_LIVE=1`):
use it only for a write that you need in HA, never as an experiment.

See `hagent-cli` for the options of the `hagent` program, and
`hagent-outputs-and-shadow` for the outputs and the change to live mode.
