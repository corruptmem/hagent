---
id: TASK-57
title: Coalesce queued invocations into one call
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 20:25'
updated_date: '2026-11-24 20:31'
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
- [ ] #1 In queued mode, when a waiting invocation starts, all other waiting invocations of the same agent with a mergeable source (event and schedule by default) merge into it; the merged input lists every change in order and marks the latest state per entity, and names the schedules that fired
- [ ] #2 Invocations from non-mergeable sources (chat, assist, invoke, review, peer, follow-ups, approvals) are never merged and keep their order relative to the merged invocation
- [ ] #3 Each merged-away invocation ends with its own status (for example coalesced) and the ID of the invocation that answered it, with no model call and no cost; the inspect API and the UI show the link
- [ ] #4 A burst that used to overflow the queue no longer produces queue_full errors for mergeable sources: a new mergeable invocation that arrives while one is already waiting merges into the waiting one instead of taking a new slot
- [ ] #5 Rules, pipeline handlers and agent turns receive the merged input in a documented shape; a rule that matched a single event still matches a merged burst of the same kind, or the change is documented with a migration path for existing rules
- [ ] #6 The definition can turn merging off per agent and choose the mergeable sources; docs/api.md and docs/design.md describe the behaviour; tests cover merging, ordering, non-mergeable sources, the queue limit, cost attribution and the rule input shape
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
<!-- SECTION:PLAN:END -->
