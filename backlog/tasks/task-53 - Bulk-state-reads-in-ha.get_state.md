---
id: TASK-53
title: Bulk state reads in ha.get_state
status: To Do
assignee: []
created_date: '2026-11-24 10:37'
labels:
  - feature
dependencies: []
priority: high
ordinal: 62000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents read many entities per turn; ha.get_state takes one entity, so a review spent 100 of its 196 tool calls on single reads. Let ha.get_state take a list of entity IDs (bounded, for example up to 50) and return all states in one result, with the same per-entity scope check (any out-of-scope ID refuses the whole call, or is reported per entity — choose and document).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 ha.get_state accepts entity_id as a string or a list (max 50); each ID is scope-checked; the result lists every state; tool description updated
- [ ] #2 Out-of-scope test: a list with one out-of-scope ID never reaches HA for that ID (and the chosen behaviour for the rest is tested)
- [ ] #3 Rule context and docs (api.md tools table) updated; mise run check passes
<!-- AC:END -->
