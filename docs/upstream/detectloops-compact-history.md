# Draft upstream issue: DetectLoops breaks Agent.compact_history

Status: draft, not filed. The operator decides whether to file it on the
pydantic-ai-harness repository. TASK-99 found it.

## Title

DetectLoops: a streamed `Agent.compact_history` run fails with a
`BaseExceptionGroup` that wraps `_Compacted`

## Versions

pydantic-ai-harness 0.77.0, pydantic-ai 2.77.0, Python 3.14.

## Summary

`Agent.compact_history` is a run that compacts the history and ends before
its first model request. Pydantic AI ends that run with its internal
control-flow exception `_Compacted`. The exception goes through each
`wrap_model_request` hook. The stream watch of `DetectLoops`
(`_watch_stream`) runs the request in a task group. The task group wraps
`_Compacted` in a `BaseExceptionGroup`. Pydantic AI does not recognise the
group, so `compact_history` raises it, and nothing is compacted.

The failure needs a streamed run (for example a run with an
`event_stream_handler`). A run that does not stream compacts as expected.

## Reproduction

The script is `detectloops_compact_history_repro.py` in this folder. It
uses a `FunctionModel` that compacts on demand (profile
`supports_compaction_on_demand`), `NativeCompaction`, and an event stream
handler. Run it from the repository root:

```sh
uv run --directory components/hagentd python ../../docs/upstream/detectloops_compact_history_repro.py without
uv run --directory components/hagentd python ../../docs/upstream/detectloops_compact_history_repro.py with
```

Results:

- `without` (no `DetectLoops`): prints `compactions: 1`.
- `with` (`DetectLoops()` added): fails with this chain:

```text
BaseExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)
  detect_loops/_capability.py, in wrap_model_request
  detect_loops/_capability.py, in _watch_stream
  pydantic_ai/_agent_graph.py, in _prepare_and_compact_attempt
    raise _Compacted
pydantic_ai._agent_graph._Compacted
```

## Expected

`compact_history` compacts the history with `DetectLoops` present, as it
does without it. A compaction-only run sends no model response, so the
loop checks have nothing to check.

## Possible fix

In `_watch_stream`, let a control-flow exception of the request leave the
task group unwrapped: catch the group and re-raise its single
`BaseException` when it is not a detector error. Or skip the stream watch
when the request ends before a stream opens.

## Workaround in hagent

The agent of a cache expiry compaction (TASK-99,
`app/src/hagent_app/code/conversation.py`, `_loop_checks`) leaves out both
`DetectLoops` instances. `DetectLoops` changes no request, so the
compaction request still matches the turn request and reads its prompt
cache. Remove the workaround when a fixed release is in the lock file.
