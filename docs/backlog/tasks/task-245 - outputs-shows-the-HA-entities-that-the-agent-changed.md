---
id: TASK-245
title: /outputs shows the HA entities that the agent changed
status: Done
assignee:
  - '@claude'
created_date: '2026-12-13 20:17'
updated_date: '2026-12-25 21:08'
labels:
  - machine
  - frontend
dependencies: []
priority: medium
type: feature
ordinal: 359000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The /outputs panel shows the managed outputs of the agent and the entities of the definition field outputs (state only). It does not show the HA entities that the agent changes with service calls, nor when or how. The operator wants one place that shows everything the agent writes. Every HA-changing call already has an audit row (tools/executor.py, AuditLog) with the service, the target and the result, for each harness including the machine channel. A code-agent runner in testing mode records each service call into the output <prefix>service_calls instead of sending it; the panel must show those as 'would change'.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The /outputs panel has a section of the HA entities that the agent changed in a window (for example 7 days), from the audit rows: entity, name, last service, last time, result, and the current state
- [x] #2 A press on an entity opens its write history (service, data summary, time, result, context ID), with paging
- [x] #3 Calls recorded by the testing switch of the runner show in the same section, marked 'would change', with their history
- [x] #4 The section shows only the calls of this agent, and a test proves that another agent's calls never appear
- [x] #5 The route is documented in docs/api.md; frontend and backend tests cover the section
- [x] #6 Each device, the entities without a device, and the entities the agent changed are separate sections, each collapsed by default
- [x] #7 A press on an entity opens its history inline below that row; numeric values show the graph only (no full list of writes); other values show the last 10 changes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: new module outputs/changed.py. It reads the tool_audit rows of one agent: allowed calls of ha.call_service and ha.admin_change, level not read, code_read 0. It groups the rows by target (entity ID, or the target as given). It marks a dry_run row as would_change.
2. Parse the testing output of the runner from output_writes. Detect a record output by attribute shape (domain, service, seq). Skip other values and count them.
3. Routes: GET api/agents/{id}/outputs/changed (days, limit, offset, truncated flag) and GET api/agents/{id}/outputs/changed/{target}/history (kind changed or would_change, before, limit).
4. Migration: a partial index on tool_audit for the change rows of an agent.
5. Front end: shared ChangedEntities section with inline history. Mount it in the machine /outputs panel and in the code-agent Outputs screen. Current state and name come from the HA catalogue in the front end.
6. Operator scope (lead message 2026-12-13): the machine /outputs panel collapses each device section, the entities without a device and the changed entities by default. A press on an entity opens its history inline below the row. The inline history shows a graph for numeric values, else a timeline of the last 10 changes.
7. Docs: docs/api.md, design note of the outputs panel, changes/TASK-245.md. Tests for isolation, grouping, window, paging, parser and the front end.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build 2026-12-13 (branch outputs-writes):
- Back end: outputs/changed.py reads the change rows of one agent: permitted ha.call_service and ha.admin_change calls that are not reads (the HaActions rule). output.set is not in the list. A dry_run row counts only when code_shadow_writes holds its audit ID; it shows as would change. A test dry run does not count. A pending row shows as pending.
- Targets: the scope check already writes resolved entity IDs into the target, so the list groups by them. The admin path keeps the target as given (area:, device:, floor:, label:). No target: the data entity_id, else service:<domain>.<service>. An admin command without entity_id: command:<type>.
- Testing switch: the app does not know the output prefix or testing_output. It finds a record output by the attributes of its newest write (domain, service, seq). The parser takes a cut target from the state and counts unknown shapes in skipped.
- Routes: GET api/agents/{id}/outputs/changed (days 1-90, default 7; limit; offset; truncated past 20000 rows) and .../changed/{target}/history (source audit or testing, before, limit). The two sources page by their own row IDs. The routes return no state; the UI joins the HA catalogue.
- Migration 20261213202306_tool_audit_ha_change: a partial index of the change rows. A test checks that the list query uses it.
- outputs/changed.py names the change tools and the read services literally, because an import of the tools or inspection package from outputs makes an import cycle. Tests check both sets against HA_ACTION_TOOLS and READ_ALLOWLIST.
- Front end: ChangedEntities card, shared by the machine /outputs panel and the code-agent Outputs tab. Operator scope from the lead: each card of the machine panel is collapsed at first (native details and summary); a press opens the history inline below the row; one row open at a time; a numeric output shows the chart only, another output the last 10 changes.
- Not done: the code-agent Outputs tab keeps its own layout and history panel; only the card is added there. record_history can miss a match when two record outputs exist and the first fills the page (rare: one record output for each repository).

Review fixes 2026-12-13:
- The history route is now GET api/agents/{id}/outputs/changed/calls?target=. A target can hold / (an admin command type) and :, so a path part failed for command targets. A test sends each kind of target with the browser encoding.
- A record write whose data the runner cut now shows 'data too long; the runner cut it', never the cut JSON text.
- The inline timeline of an output with only confirmations in its newest 100 writes shows a note, not an empty list.
- The code-agent Outputs tab now shows the same change rows twice: in 'Other HA actions' and in 'Entities the agent changed'. The lead decides if one goes.

Review fixes (findings 1-8 of the review report):
- History: one statement reads the change rows in the order of the partial index (created_at, then id), at most MAX_SCAN rows for one page. SQLite sorts nothing. The probe is the quoted JSON string, so light.l3 does not match light.l30. A test counts the SQLite VM steps: 2000 near-match rows cost the same as 100.
- Record time: the attribute at counts only when datetime.fromisoformat reads it and it is not after written_at; it is stored in UTC. Else written_at. The list sorts and windows by this time. The UI shows 'unknown time' for a bad time.
- Record writes: the list pages through all writes of each record output in steps of history.MAX_PAGE, up to MAX_SCAN. truncated is correct. docs/api.md matches.
- Secrets: summaries, errors and last_error pass scheduler.redact. data_summary leaves out keys that name a secret (code, pin, password, token, secret, key and similar parts). The redact import waits for the first call, because the scheduler package imports the tools package.
- UI: an empty history page with next_before shows a note and 'Load older calls'. The list reads only while its section is open, has its own query key (changedEntities) with staleTime 60 s and a 60 s refresh while open, and pages by next_offset (100 for each page, 'Show more entities').
- Targets over 255 characters are left out and count in skipped.
- The code-agent Outputs tab keeps 'Other HA actions' and the new card. The operator decides later.
Known limit (finding 9): record_history can miss calls of a second record output above next_before when the first output fills the page. Each repository has one record output, so no change.

Correction to the notes above:
- The list reads 500 targets for each page, not 100. The UI has no 60 s refresh while open: the list and the histories refetch when a section opens again after 60 s (staleTime).
- Finding 9 is gone. record_history now reads the newest limit + 1 matches of each record output below before, and then merges them. So no call above next_before is lost. A test pages through two record outputs with interleaved writes.

2026-12-25 backlog review at 6339f742. Criteria 1, 2, 4 and 5: test_outputs_changed.py and api.md. Criterion 3: record_writes_would_change. Criteria 6 and 7: machineOutputs.test.tsx. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /outputs panel lists the HA entities that the agent changed, with their history. App and panel tests prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
