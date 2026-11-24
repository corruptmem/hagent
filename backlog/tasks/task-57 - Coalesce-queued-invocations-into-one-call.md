---
id: TASK-57
title: Coalesce queued invocations into one call
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 20:25'
updated_date: '2026-11-24 21:08'
labels:
  - feature
  - backend
dependencies: []
priority: high
type: feature
ordinal: 66000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent that subscribes to noisy entities gets far more events than it can answer. In queued mode each event waits for its own turn. The queue fills (queue_full errors), events are dropped, and every turn costs a model call. A live agent received 63 events in 30 minutes, lost 29 of them to a full queue, and answered the rest one by one with stale data.

When a queued invocation starts, the router should take every other waiting invocation of the same agent that can be merged, and run them as ONE invocation: the state changes of all merged events in order (the latest state per entity is what matters), and the schedules that fired. The merged invocations end without a model call and point to the invocation that answered them. Rules and pipeline handlers see the merged input, so one rule run or one turn answers the whole burst. A merge must never drop information that a human or a different source needs (chat, comfort-like requests, peer messages, reviews, approvals) and must never cross agents.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 In queued mode, when a waiting invocation starts, all other waiting invocations of the same agent with a mergeable source (event and schedule by default) merge into it; the merged input lists every change in order and marks the latest state per entity, and names the schedules that fired
- [x] #2 Invocations from non-mergeable sources (chat, assist, invoke, review, peer, follow-ups, approvals) are never merged and keep their order relative to the merged invocation
- [x] #3 Each merged-away invocation ends with its own status (for example coalesced) and the ID of the invocation that answered it, with no model call and no cost; the inspect API and the UI show the link
- [x] #4 A burst that used to overflow the queue no longer produces queue_full errors for mergeable sources: a new mergeable invocation that arrives while one is already waiting merges into the waiting one instead of taking a new slot
- [x] #5 Rules, pipeline handlers and agent turns receive the merged input in a documented shape; a rule that matched a single event still matches a merged burst of the same kind, or the change is documented with a migration path for existing rules
- [x] #6 The definition can turn merging off per agent and choose the mergeable sources; docs/api.md and docs/design.md describe the behaviour; tests cover merging, ordering, non-mergeable sources, the queue limit, cost attribution and the rule input shape
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1360_invocation_coalesced.sql: rebuild invocations (CHECK constraint) with status 'coalesced' and a new column coalesced_into; copy every column and rowid; recreate the five indexes. Test it on a 1350 database.
2. Definition: concurrency.coalesce (bool, default true) and concurrency.coalesce_sources (list of 'event'/'schedule', default both). Other sources are refused.
3. router/coalesce.py: a pure function that merges a request into a waiting request. Shape: keep the source and the keys of the first request; concatenate changes/events in order with subscription_id; count is the sum; latest: true on the last change per entity and a top-level latest map; subscriptions list; schedules list; coalesced block (count, invocation_ids, sources, omitted). Cap of merged changes keeps every latest entry.
4. Router: only mode queued, agent lane, no follow-ups, no conversation. On arrival, merge into the first waiting mergeable job (synchronously in memory, before the queue limit check), then write the coalesced row and the new request. On start (_pump), merge other waiting mergeable jobs into the head (recovery and setting changes); persist at the start of _run and repoint earlier coalesced rows. Coalesced rows: status coalesced, coalesced_into, no cost, no result listeners.
5. Consumers: InvocationStatus, InvocationResult.coalesced_into, manage tool filter, inspect status filter and list columns, link last row, chat status mapping.
6. Frontend: types, Invocations list status and link, trace link, DefinitionForm checkbox + picker, help texts, defaults fixture.
7. Docs: api.md (definition rows, status, coalesced_into, event/schedule data shape with merge and rule migration path), design.md 9.6.
8. Tests: merge burst, order with non-mergeable, queue_size limit, off switch, source choice, peer/review/follow-up never merged, recovery, cost, rule input shape, migration.

Review round (H1, M1, M2, L1-L5): merge by merge key (source + subscription ID or schedule ID); keep part rows queued until the head ends; bound the merged data and the trace list; add concurrency.coalesce_max_changes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- Migration 1360 rebuilds invocations (CHECK constraint) with status coalesced and column coalesced_into. It copies every column and the rowids, and recreates the indexes. test_migration_1360.py checks it on a 1350 database.
- Definition: concurrency.coalesce (default true) and concurrency.coalesce_sources (event, schedule; no other source passes validation).
- router/coalesce.py holds the pure merge. The router hooks are in _submit (merge on arrival, before the queue limit), _pump (_absorb on start), _run (_save_absorbed first), _recover (lane settings) and stop.
- Consumers: link last row and chat timeline skip coalesced rows; inspect list has coalesced_into; the trace has coalesced (the merged IDs); the manage tool and the inspect filter accept the status. Backtests and rule context already skip the rows (status or path filter). memory.export_invocations keeps them, with their status.
- Approvals: grep of approvals/ for submit or InvocationRequest is empty. Approvals never reach the router as a source, so nothing can merge them.
Conservative choices:
- The merge is on by default. Live agents in mode queued merge events and schedules after the update.
- A merged head runs at its own place, so it can run before a non-mergeable invocation that arrived between its parts.
- If the head is cancelled, or the app stops while it runs, the merged-away invocations do not run again.
- Coalesced rows go to no result listener: HA gets no hagent_result for them, and the UI list shows them when the next event refreshes it.
- The chat timeline hides coalesced rows.
- changes and events hold at most 100 entries each. The last change of each entity, count and latest stay complete; coalesced.omitted counts the dropped entries.
Validation: mise run check passed (2446 app tests, integration 43 + 10, frontend 389).

Review fixes:
- H1: parts merge only with the same merge key: the source and caller.subscription_id (event) or caller.schedule_id (schedule). Each key holds at most one waiting invocation, so a burst on one subscription still takes one slot (AC #4). Test: test_two_subscriptions_never_merge (two subscriptions and two schedules, each rule sees its own invocation).
- M1: data.coalesced is now {count, omitted}, with no IDs. schedules keeps the newest 20. changes/events keep at most concurrency.coalesce_max_changes (new field, default 100, 10 to 1000), also with more entities than the limit. An arrival writes only its own row; the head request is written once, when the head starts. Tests: merge limit tests, test_the_definition_sets_the_change_limit, and the burst test checks that the head row is not rewritten while it waits.
- M2: part rows stay queued until the head ends. A stop while the head waits or runs leaves them queued, their callers get not_running, and the next start merges and runs them. Test: test_a_stop_while_the_head_runs_keeps_its_parts.
- L1: cancelling a head ends its parts as cancelled, with coalesced_into. Test: test_a_cancelled_head_cancels_its_parts.
- L2: if the write that ends the parts fails, the rows stay queued and the futures get not_running. Test: test_a_failed_record_of_the_parts_keeps_them_queued.
- L3: the arrival inserts the row first and merges in memory only afterwards, so a failed insert never merges. Test: test_a_failed_insert_does_not_merge.
- L4: memory.export_invocations leaves out coalesced rows and has coalesced_into. Tested in the burst test.
- L5: the help text lists coalesced. The trace returns coalesced {count, invocation_ids (first 50)}; the UI shows 'and N more'. The coalesce checkbox is off when the mode is not queued.
- A part row has no coalesced_into while it waits; the link is written when the head ends.
Validation: mise run check passed (2455 app tests, integration 43 + 10, frontend 389).
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-24 20:51
---
Proposed follow-ups (not created): 1) a live UI event when an invocation coalesces, so the list shows it at once; 2) a setting for the 100-entry limit of merged changes, if live bursts need more.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added coalesced invocations. In mode queued, invocations with the same merge key (source plus subscription ID or schedule ID) merge: a new one merges into the waiting one, and a starting one absorbs the other waiting ones. Part rows stay queued until the head ends. Then they become coalesced (no model call, no cost, coalesced_into), or cancelled if the head was cancelled; after a stop they run again on the next start. The head gets the merged data in the single shape: changes in order with latest flags, a latest map, the summed count, the schedule fires (newest 20) and coalesced {count, omitted}. changes holds at most concurrency.coalesce_max_changes entries. Migration 1360 adds the status and the column. Definition fields: concurrency.coalesce, coalesce_sources, coalesce_max_changes. The UI list and the trace show the links (the trace shows at most 50 IDs). The form has the three fields with help text. docs/api.md and docs/design.md 9.6 describe the behaviour, the shape and a rule migration path. Evidence: test_router_coalesce.py (21 tests), test_migration_1360.py, Trace.test.tsx and Invocations.test.tsx; mise run check passed.
<!-- SECTION:FINAL_SUMMARY:END -->
