---
id: TASK-125
title: 'Outputs tab: show shadow values and drop the meaningless fresh badge'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 08:29'
updated_date: '2026-12-02 09:30'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 168000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator report 2026-12-02 (Climate Fusion, shadow mode): guest_room_fusion_status shows 'fresh' with no value although its last write was at 00:28:22, eight hours earlier. Two bugs in TASK-111: (1) for a shadow agent the row shows the HA value (value, null) instead of the last shadow write (last_shadow.value); (2) freshness has no time limit and only required outputs can be stale, so every non-empty output that is not required is 'fresh' whatever its age (change-only writers leave old timestamps).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A shadow agent's row shows last_shadow.value with a shadow marker and its time; a live agent's row shows the live value
- [x] #2 Required outputs keep fresh/stale (each required-kind invocation must write or confirm them); outputs that are not required show no fresh/stale badge, only their age ('unchanged for 8 h, last written 00:28:22') and 'unavailable' when the value is empty
- [x] #3 The API and its docs state the rule; tests for a shadow row, a required stale row and an old non-required row; works at 360 px
- [x] #4 The 'Other HA actions' list shows only calls that changed or would change HA (ha.call_service writes, not response-only reads; other HA-writing tools; live or shadow, shadow marked; not output.set); one tested rule in the audit 'actions' view query
- [x] #5 Denied or refused HA write attempts show in a separate collapsed 'Refused' group with the reason; tests for git, read, denied and shadow calls
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. overview.py: freshness 'fresh'/'stale' only for a required output; null for a non-required output with a value; empty value ('' or null) is 'unavailable'. Add changed_at: the start of the current value in the current mode (history.unchanged_since).
2. Frontend Outputs: in shadow mode show last_shadow only (no fallback to the HA value), a shadow marker and its time; non-required rows show age text ('unchanged for 8 h, last written 00:28:22') in place of a badge.
3. Lead addition: one tested SQL rule in inspection/queries.py for an HA action (HA-writing tool except output.set, not a response-only read); the actions view lists permitted ones (shadow rows marked via code_shadow_writes), decision=denied gives the refused ones. OtherActions shows actions, and a collapsed 'Refused' group with the reason.
4. docs/api.md, changes/TASK-125.md, tests (shadow row, required stale, old non-required row, git/read/denied/shadow actions), npm run check, 360 px check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: overview gives mode, last (current-mode write, no fallback to the other mode) and changed_at (history.unchanged_since for shadow, value_at for live). Freshness: null for a non-required output; '' counts as empty (unavailable). Audit view actions uses queries.HaActions: HA-writing tools without output.set, not a read (permitted level read, or ha.call_service return_response on the read path or a READ_ALLOWLIST service); rows get shadow from code_shadow_writes. UI: Outputs shows last, a state chip only for required outputs, else the age text; Other HA actions uses decision=allowed and a closed Refused group (decision=denied) with the reason. Tests: test_output_history (shadow row, required stale, old non-required row, actions: git, reads, denied, shadow, dry run); Outputs.test.tsx. npm run check passes. Harness screenshots at 360 and 1440 px: no overflow. TASK-126 changes the required freshness to a time rule next.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Outputs tab: a shadow agent shows its last shadow write with its time; optional outputs show only their age; Other HA actions lists only real or would-be HA writes, refused attempts in a collapsed group, by one tested rule in the audit query. Review: approve, should-fix applied. Full check 4301 + 532 passed. Released in 0.5.24.
<!-- SECTION:FINAL_SUMMARY:END -->
