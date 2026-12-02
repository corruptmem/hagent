---
id: TASK-125
title: 'Outputs tab: show shadow values and drop the meaningless fresh badge'
status: To Do
assignee: []
created_date: '2026-12-02 08:29'
updated_date: '2026-12-02 08:30'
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
- [ ] #1 A shadow agent's row shows last_shadow.value with a shadow marker and its time; a live agent's row shows the live value
- [ ] #2 Required outputs keep fresh/stale (each required-kind invocation must write or confirm them); outputs that are not required show no fresh/stale badge, only their age ('unchanged for 8 h, last written 00:28:22') and 'unavailable' when the value is empty
- [ ] #3 The API and its docs state the rule; tests for a shadow row, a required stale row and an old non-required row; works at 360 px
- [ ] #4 'Other HA actions' lists only calls that changed or would change HA (live or shadow, marked), not reads, non-HA tools or output.set; refused HA writes go in a separate collapsed group with the reason; the rule lives in the API query and is tested
<!-- AC:END -->
