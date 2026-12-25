---
id: TASK-254.4
title: 'Machine channel: live radio stream'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-18 15:33'
updated_date: '2026-12-25 21:09'
labels:
  - radio
  - app
  - machine
dependencies:
  - TASK-254.2
parent_task_id: TASK-254
ordinal: 377000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A machine agent reads a live stream of radio records through the machine channel, so it can track RSSI and estimate distance itself. The channel gets `/radio/...` paths: the reads of the radio tool group, and a stream (SSE) of new records. The stream takes filters: addresses, resolved identities, scanners, areas, and a minimum interval per scanner-device pair. The radio scope of the definition applies, as the HA scope applies to `/ha/api/...`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The stream sends each new record that matches its filters, in time order, within 2 seconds of its arrival at the app
- [x] #2 A slow reader does not grow app memory: the stream has a bounded buffer, drops the oldest records when it is full, and tells the reader how many it dropped
- [x] #3 An agent without the radio scope gets the error of the channel error model and no data
- [x] #4 A reconnect with the last record time resumes from the store, inside the raw window
- [x] #5 docs/design-machine.md describes the paths, the filters and the limits
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Base: branch radio-stream on radio-tools 8bcdad87 (TASK-254.3 build), because tools.radio exists only there. Rebase onto the fixed radio-tools before Part 2.
Part 1:
1. New module machine/radio_stream.py: a hub that subscribes once to the store (records and events), builds the record views once for each write, and fans out to the open streams. Routes GET /radio/stream and GET /radio/events, registered in channel.py.
2. Scope: tools.radio of the current definition, checked at connect (403 scope_denied) and again on each definition change (converge) and at each heartbeat. After the first byte: event error in the hagent shape, then close.
3. Filters: address, identity, scanner, area (repeated keys or comma lists), min_interval per scanner-device pair (LRU cap). Events: kind, identity, address, first, reason.
4. Buffer: bounded per stream and per agent; drop the oldest and send event dropped with the count.
5. Resume (records): Last-Event-ID or after (seq) or since (time). Subscribe first, read records_after in pages up to the oldest buffered seq, dedupe on seq, then live. missed when the resume point is outside the raw window. One catch-up per agent at a time.
6. Events: no store resume (the store keeps no events); a present snapshot at connect.
7. Limits in design-machine section 6: streams per agent, heartbeat, buffers. Close open streams fast at channel close.
8. Runner: stdlib SSE client with reconnect (Last-Event-ID) and back-off; hand-written client module hagent.radio_stream over a stream hook of the runner transport.
9. Docs: design-machine 5.13 and section 6; changes/TASK-254.4.md. Tests: scope refusal with a store double that raises, filters, drop, resume without hole or duplicate, missed, scope loss mid-stream, close.
Part 2 (after the radio-tools fix): runner triggers radio_events in agent.toml fed by /radio/events, quiet-period debounce; tests burst=one fire, no scope=no fire.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Part 1 built (base radio-tools 8bcdad87): machine/radio_stream.py (hub, GET /radio/stream and GET /radio/events), scope at connect, on converge and at each heartbeat; buffers per stream and per agent with dropped counts; resume by Last-Event-ID, after or since with no hole (re-reads what the buffer dropped during the resume); missed outside the raw window; events: no store resume, present first. Runner client hagent_runner/radio.py (reconnect with the last seq, back-off 1 to 60 s); client module hagent.radio_stream (hand-written). Docs: design-machine 5.13 and section 6 rows; changes/TASK-254.4.md. Tests: app/tests/test_radio_stream.py (21), test_radio_stream_runner.py (3), machine-agent/tests/test_radio_client.py (8). No store change.

Rebased onto radio-tools 5334850e (conflicts: channel index test names, runner transport table, wheel lock; resolved, lock regenerated). Part 2: runner agent.toml triggers with radio_events (spec.py checks mirror scheduler/specs.py), RadioTriggers in triggers.py (filters, quiet-period debounce, floor 60 s unfiltered, max wait max(10 x debounce, 60 s)), child feeds them from GET /radio/events (keep_on_refusal; a refusal drops pending events). Tests machine-agent/tests/test_radio_triggers.py (18): burst gives one fire, steady stream fires at max wait, floor, child burst = one job, no scope = no fire, refusal drops pending. Docs: design-machine 5.12, 20.3; changes fragment.

Review fixes: Last-Event-ID wins over after and since (a since stream can reconnect); over the agent bound the fullest stream drops (no starvation of the trigger feed); SSE answers carry Hagent-Request; the runner trigger feed logs dropped. Tests added: reconnect with since (app and runner), slow stream does not starve, request header, a real RadioStore (record within 2 s of add, resume by time). App touched and structure tests 176 passed; machine-agent tests 113 passed.

Fix round 1 (review-254.4): commits 5f6b577c (app) and f13ef936 (runner, client, docs).
- B-1: the scope check runs at most one heartbeat after the last check, also while data flows and during a resume. The connect checks again after the stream registers.
- B-2: the scanner filter takes any case.
- B-3: the runner client connects again after a cut chunked answer. The child starts the radio feed again after an error, with back-off.
- I-1: reason filters the gone kinds only; first filters device_new only.
- I-2: a radio trigger keeps 10 pending events, counts the others and has one timer.
- I-3: a refusal during a resume read sends nothing of that page and no live event.
- M-1 to M-6: fixed or documented. M-2 adds the thin store read RadioStore.last_seq().
- Each B and I fix has a test that failed before the fix. No new tool, route or code tool name.

Second review (2026-12-19): no blocker, no important finding. Two minor follow-ups: m-1 a resume seq above the store top (a new store file) skips the records of the first read; the missed event states last_seq, so the gap is visible. m-2 an idle client stream kept by code past its invocation holds one of the 4 app stream slots until the child restarts. Full check on main with TASK-254.2 to 254.4 merged: passed (app 8380, machine-agent 372, integration 158+21, frontend 1188).

2026-12-25 backlog review at 6339f742. Criterion 1: the_stream_of_a_real_store and the filter tests. Criterion 2: a_slow_reader_drops_the_oldest_and_gets_the_count. Criterion 3: a_stream_without_the_radio_scope_never_reaches_the_store. Criterion 4: the resume tests (all in test_radio_stream.py). Criterion 5: design-machine.md section 5.13. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The channel streams radio records and events with filters, bounds and a resume. test_radio_stream.py proves the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
