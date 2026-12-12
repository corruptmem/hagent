---
id: TASK-234
title: 'Shorter stops of the event loop: garbage collection and the switch interval'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 20:31'
updated_date: '2026-12-12 10:04'
labels:
  - performance
dependencies: []
priority: low
ordinal: 328000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-210.35. A full garbage collection of the app stops the event loop for 70 to 123 ms when many objects are alive. It caused a delay of 129 ms in one probe with HA calls of 99,000 values. gc.freeze() after the start lowered the delay of such a row from 78 to 41 ms in a first test. The switch interval of Python (5 ms) causes a part of the delay of threads that parse: sys.setswitchinterval(0.001) lowered JSON traces from 47-57 ms to 19-32 ms. Both settings change the full app and each harness, so they need their own measurement. The probes are attached to TASK-210.35 notes by name only.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A measurement shows the longest delay, the memory and the CPU time with and without each setting, with the number of objects of a real install
- [x] #2 Each setting that the app uses has a comment with its measured reason, and the others are not in the code
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Benchmark script scripts/loop_stops.py: start the real App in one process against FakeHA (a second process), with several thousand entities, 10 agents in the store, long chat histories and run records in the database, and load during the window: state_changed events, API reads of chat and runs, HA calls with 99,000 values, JSON traces on a thread of the main interpreter.
2. Record the live objects, the GC collections (gc.callbacks), the lag of a 10 ms ticker (max and p99), RSS, peak RSS and CPU time.
3. Run four cases (none, gc.freeze, switch interval 1 ms, both) round-robin in fresh processes, at least 5 rounds, under the test lock with normal priority.
4. Keep only the settings that help clearly, in __main__, with a comment that gives the measured reason.
5. Results table in the task notes and in docs/design.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-12 builder: benchmark scripts/loop_stops.py. It starts the real App against the fake HA of the tests (own process). Load: 4,000 entities with realistic attributes, 500 devices, 24 areas, entity registry; 40 state_changed events per second; 10 agents in the store with 3,000 run records each; API reads of the run records and the agent list each 0.5 s; a code turn each 3 s that parses a chat history of 400 messages (ModelMessagesTypeAdapter) and keeps it for 12 s. Three phases of 15 s: base, ha99k (plus 2 hostile HA calls at a time with 99,000 empty lists through a ChannelServer, as the probe of TASK-210.35), otel (plus JSON traces with 8 MiB of DEL text). A 10 ms ticker gives the lag. gc.callbacks give the collections. getrusage gives the CPU time. A guard stops the process above 1.5 GiB RSS. Peak RSS was 317 to 337 MiB.

Live objects: 471,200 after the imports, 584,600 after the start, 612,900 under load. Why this matches a real install: the imports are the same code. The state cache and the registries hold 4,000 entities (several thousand in a real home). The turns hold parsed chat histories as a code turn does. Run records stay in SQLite; only the API reads bring them into Python. No live count exists (no live access in this task), so the count is built bottom-up.

Result (5 runs each, fresh process per run, cases in turn, under the test lock at normal priority; median and range):
| Case | Phase | Longest lag ms | p99 lag ms | Longest GC ms | CPU s |
|---|---|---|---|---|---|
| none | base | 130 (114-256) | 2.2 (2.2-5.4) | 119 (109-239) | 1.0 |
| none | ha99k | 173 (148-272) | 53 (46-105) | 150 (138-270) | 15.5 |
| none | otel | 89 (76-230) | 41 (38-47) | 0 (0-16) | 15.2 |
| freeze | base | 19 (14-24) | 2.2 (2.2-2.5) | 8 (5-8) | 0.9 |
| freeze | ha99k | 64 (52-86) | 40 (34-44) | 19 (18-31) | 15.4 |
| freeze | otel | 74 (59-113) | 39 (37-56) | 15 (14-28) | 15.1 |
| switch | base | 135 (123-168) | 2.3 (2.1-3.9) | 125 (119-163) | 1.0 |
| switch | ha99k | 164 (142-230) | 17 (13-19) | 164 (141-184) | 15.5 |
| switch | otel | 80 (53-146) | 20 (15-23) | 3 (0-121) | 15.3 |
| both | base | 17 (14-25) | 2.3 (2.2-3.0) | 6 (5-7) | 0.9 |
| both | ha99k | 61 (36-82) | 14 (13-15) | 28 (21-28) | 15.5 |
| both | otel | 70 (62-117) | 19 (17-22) | 11 (0-18) | 15.3 |
RSS at the end: 310 MiB (none), 294 to 295 MiB (others).

Decision: keep both settings. gc.freeze lowers the longest lag (ranges do not overlap). The switch interval of 1 ms lowers the p99 lag when a thread parses (ranges do not overlap); it does not change the longest lag. Neither changes the CPU time. The longest lag of otel (about 70 ms) comes from the parse of the trace, not from the GC.

Code: __main__.py sets sys.setswitchinterval(0.001) in main(), and freeze_start_heap runs gc.collect() and gc.freeze() after the start, when the state cache has the first HA states (or not at all after a stop signal). App.run has a new after_start hook. Each setting has a comment with its measured reason. Tests: test_main_settings.py, two run tests in test_app.py. Docs: design.md section 6.4. Fragment: changes/TASK-234.md.

2026-12-12 builder, correction and two checks after the advisor review.
Correction: reference counting still frees a frozen object. Only a frozen object that later becomes part of a garbage cycle stays until the end. The earlier text 'a frozen object never goes' was wrong. The RSS did not change beyond the spread: none ran first in each round, so its higher median is not an effect of a setting.
Calls served per phase (median, 5 runs): ha99k none 149, freeze 156, switch 138, both 155; otel none 61, freeze 59, switch 56, both 61. The ranges overlap. In ha99k and otel the app used 15 s of CPU in 15 s, so the CPU time cannot show a small cost of the switch interval.
Leak probe (scratchpad, not committed): start the app with 2,000 entities, collect and freeze, then 0, 10 or 20 HA restarts with a reload of the entity registry each; then gc.unfreeze() and gc.collect(). Found 0, 36 and 36 garbage objects. The kept garbage does not grow with each restart.
Cost of the freeze: the gc.collect() before it stops the loop once at the start, 300 to 400 ms on the development host. On slower hardware this can pass the stall threshold of the loop watch (500 ms).

2026-12-12 VM release (d25ad868): after start max lag 249 ms (the gc.collect before the freeze), 0 stalls. Lead fix: the FakeApp of test_token_safety takes the after_start hook.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
scripts/loop_stops.py measures loop lag, GC, CPU and RSS with the real App on FakeHA (4,000 entities, 10 agents with 3,000 runs, code turns with 400-message histories, 40 events/s; 585-613k live objects), in three phases (base, 99,000-value HA calls, 8 MiB traces), 5 runs per case. gc.freeze() after the start: longest lag base 130 -> 19 ms, ha99k 173 -> 64 ms. sys.setswitchinterval(0.001): p99 in ha99k 53 -> 17 ms, otel 41 -> 20 ms. Both kept in __main__.py with their measured reasons; RSS unchanged. Costs: one 300-400 ms stop at each start (gc.collect before the freeze), and a possible small throughput cost that the benchmark could not see. Table in design.md 6.4. Full check passed at d25ad868; released to the VM (max lag 249 ms at start, 0 stalls).
<!-- SECTION:FINAL_SUMMARY:END -->
