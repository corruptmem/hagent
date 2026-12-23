# Draft upstream issue: StepPersistence step cost grows with the step count

Status: draft, not filed. The operator investigates it before anyone files it
on the pydantic-ai-harness repository. TASK-97 found it.

## Title

StepPersistence + FileStepStore: the cost of each step grows with the step
count (quadratic run time)

## Versions

pydantic-ai-harness 0.77.0, pydantic-ai 2.77.0, Python 3.14.

## Summary

With `StepPersistence`, the time of each agent step grows linearly with the
number of earlier steps. So a run of N steps costs O(N^2) in total. The cost
is CPU and disk. The model gets no extra tokens: the adapters send only the
newest instructions.

## Reproduction

The script is `step_persistence_repro.py` in this folder. It runs one agent
turn with a `FunctionModel` that calls a no-op tool N times. The agent has
16 kB of instructions. Each store keeps one snapshot for each run
(`max_snapshots_per_run=1`). Run it from the repository root:

```sh
uv run --directory components/hagentd python ../../docs/upstream/step_persistence_repro.py 300 file
```

The second argument selects the store: `none`, `memory`, `file` or `sqlite`.

## Measurements

Mean time of one step, in milliseconds, on a 6-core development machine:

| Store | Steps 0-49 | Steps 100-149 | Steps 250-299 |
| --- | --- | --- | --- |
| No StepPersistence | 2.5 | 5.3 | 10.3 |
| `InMemoryStepStore` | 4.3 | 13.3 | 27.4 |
| `FileStepStore` | 14.7 | 46.2 | 101.1 |
| `SqliteStepStore` | 15.1 | 39.0 | 79.1 |

Without StepPersistence, the cost of a step also grows (pydantic-ai core).
StepPersistence multiplies that growth by about 3 (memory store) to 10 (file
store). `SqliteStepStore` stores each message once, but it is only about
20 % faster than `FileStepStore` at step 300. So most of the cost is not the
write of the file.

## Causes

1. `StepPersistence._save_snapshot` deep-copies the full history two times
   for each save: once in `_persist_snapshot` for the store, and once for
   `_last_snapshot_messages` (the `after_run` comparison). These copies run
   on the event loop thread. One copy, or a cheaper comparison key (for
   example the length and the identity of the last message), would do.
2. `FileStepStore._sync_append_event` calls `_sync_list_events` (a full read
   and parse of `events.jsonl`) for each event with an `idempotency_key`.
   `StepPersistence` sets a key on each event. A set of keys for each run,
   loaded once and updated on append, makes the check O(1).
3. `_sync_get_tool_effect` and `_sync_list_unresolved_tool_effects` parse
   the full `tool_effects.jsonl` for each call.
4. `_sync_save_snapshot`: `_snapshot_key_saved` reads and parses each
   retained snapshot file when the key is not in the key log. For a new key
   that is always the case. `_sync_prune_snapshots` parses each retained
   file again to read its `state`. With a snapshot of several MB, these two
   parses dominate the save.
5. Each `ModelRequest` holds the full instructions. Core shares one string in
   memory, but the snapshot JSON has one copy for each request. In our runs
   that is 85 % of the snapshot.

## Suggested direction

An append-only snapshot format: store only the new messages of each step,
plus a full snapshot from time to time. Items 1 to 4 also help on their own.

## Effect in hagent

A live code turn has about 30 model requests. At that length, the overhead is
about 15 to 20 ms for each step, so less than 1 second for each turn. A model
request takes seconds. So the effect on live turns is small today. It grows
with long turns.
