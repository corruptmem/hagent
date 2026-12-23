---
id: TASK-111
title: Outputs tab instead of the Changes to HA view
status: Done
assignee:
  - '@builder-111'
created_date: '2026-12-02 01:17'
updated_date: '2026-12-02 07:53'
labels: []
dependencies:
  - TASK-108
  - TASK-105
priority: medium
type: feature
ordinal: 154000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: the 'Changes to HA' view works poorly. Replace it with an Outputs tab for each agent: one row per declared output with its name, the HA entity, its type and unit, whether it is required (TASK-108) and for which sources, live or shadow, the most recent value and when it was written (and by which invocation), and a freshness state (fresh, stale, missing, unavailable). Clicking an output opens its history: values over time (a chart for numeric outputs, a list otherwise) with links to the invocations that wrote them, shadow writes marked. HA writes that are not declared outputs (service calls) stay visible in a separate 'Other HA actions' list in the same tab. Follow the operator UI preferences: plain, no long help text, no raw JSON by default, works on a phone.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Outputs tab lists every declared output with entity, type/unit, required flag and sources, live/shadow, latest value, written time and invocation link, and freshness state
- [x] #2 Clicking an output shows its history with a chart for numeric values and a list otherwise; each point links to its invocation; shadow writes are marked
- [x] #3 Other HA actions (service calls that are not outputs) are listed separately in the tab; the old Changes to HA view is removed or redirects
- [x] #4 The API serves the latest value and history per output efficiently (paged); tests for the API and the UI
- [x] #5 Works at 360 px; a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New table output_writes (timestamp migration): one row for each live write (change and confirmation) and each shadow write of an output, with the invocation ID. At most 2000 rows for each output; delete the rows with the output and the agent.
2. set_values takes invocation_id (output.set and the code runtime pass it). shadow.insert records output rows too.
3. API: GET api/agents/{id}/outputs gets required kinds, the latest live and shadow write and a freshness state. New GET api/agents/{id}/outputs/{key}/history (paged, before cursor). Audit filter to leave out output.set for the Other HA actions list. docs/api.md.
4. Frontend: Outputs tab in place of Changes to HA (agent route /changes redirects to /outputs). Output list, history with SVG chart for numbers and a list otherwise, invocation links, shadow marks, Other HA actions list. help.ts texts. 360 px check.
5. Tests (pytest touched files, vitest), changes/TASK-111.md, commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on task-111 (commit 9f506f3).
- Found no write history for outputs: managed_outputs kept only the current value. Added the table output_writes (migration 20261202020431). It records each live write (also a confirmation) and each shadow write with its invocation ID. It keeps at most 2000 rows for each output and mode. The migration copies the existing shadow output rows of code_shadow_writes.
- set_values takes invocation_id. output.set and the code runtime pass it. shadow.insert records output rows.
- GET api/agents/{id}/outputs adds required, last_live, last_shadow and freshness. Freshness uses no time limit: missing (no write in the current mode), unavailable (null value, or for a live agent link down or outputs withheld), stale (required, and a code invocation of a required kind started after the last write), fresh. A value from before the history counts as a live write with id 0.
- New route GET api/agents/{id}/outputs/{key}/history (before cursor, limit up to 500, mode all/live/shadow). Audit view 'actions' = changes without output.set.
- UI: Outputs tab in Activity; agent /changes redirects to /outputs; global /inspect/changes stays. History: SVG step chart for numeric outputs (from the spec), list of writes with invocation links, shadow marks and 'same value'. Other HA actions: one line each, request behind a closed toggle with ShowRaw. Invocation 'finished' events refresh the outputs of the agent.
- Checked at 360 px and 1440 px, light and dark, in the harness (no sideways overflow). Chart colours passed the palette validator in both schemes.
- Tests: app/tests/test_output_history.py (11), touched Python tests (382 passed), npm run check (524 passed).
- Open point: the app does not know the HA entity ID of an output, so the tab shows the name, the key and the platform, not the entity ID.

Second commit after review:
- The outputs list now gives entity_id: the HA entity from the registry snapshot (platform hagent and the unique ID). EntityEntry got the optional fields platform and unique_id; the scope check does not use them. null when HA has no such entity (for example in shadow mode). This replaces the open point of the first note.
- A spec change that refuses the current value now writes a history row with value null, so the tab shows unknown and unavailable.
- The Mode column shows for every code agent, not only when a shadow write exists.
- Checked: code_invocations.started_at and output_writes.written_at use the same datetime.now(UTC).isoformat() form, so the stale comparison holds.
- Trade-off: an invocation or outputs event invalidates the outputs prefix, so an open history refetches its loaded pages. The history has at most 2000 rows for each output and mode, so the cost has a bound.
- Tests: test_output_history.py 13 tests; touched Python tests passed; npm run check 524 passed.

Review S1 fixed (72114a6): the output_writes backfill copies only the shadow writes of existing outputs of agents that are not deleted, the newest 2000 per output, in id order. New test test_migration_20261202020431.py proves the bound, the filters and the order. The agent delete and the output delete (also the removal from agent.toml through declarations.py) already delete the history rows.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Outputs tab replaces Changes to HA: each declared output with entity, type/unit, required flag, live/shadow, latest value, time, invocation link and freshness; history per output (step chart for numbers, list of writes, shadow marked); other HA actions listed separately. Migration 20261202020431 adds output_writes; backfill bounded to the newest 2000 rows of existing outputs of live agents (migration test). Review: approve after S1 (fixed). Full check 4192 + 524 passed. Released in 0.5.19.
<!-- SECTION:FINAL_SUMMARY:END -->
