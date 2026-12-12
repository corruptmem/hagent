---
id: TASK-210.42
title: 'Machine approval card: Undo of a decision'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-11 21:01'
updated_date: '2026-12-12 00:13'
labels:
  - machine
dependencies:
  - TASK-210.28
parent_task_id: TASK-210
ordinal: 342000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part B), board MachineAgentCode. A decided approval card shows its result line and an Undo button. An undo of a grant writes a new definition version that takes the scope back. An undo of a denial opens the request again if it has not expired.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Undo of a grant takes the scope back through a new definition version (test)
- [ ] #2 Undo of a denial opens the request again before its expiry, and is refused after (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: POST .../machine/requests/{id}/undo (management API only). Undo of a grant: diff of version V-1 to V (scope entities and domains, inputs.entities, services, level). Take back each part that is present in every version from V to now and that no later grant names. Check the result against the current access: never more, and no change for parts that the grant did not touch. Save with request_id null, so the definition_changed wake fires.
2. Undo of a denial: reopen before expires_at, conflict after. Reopen pins the card again and puts a request_decision item (undone) into the inbox. A grant undo after expiry takes the scope back and sets the state revoked.
3. Migration: column undos on machine_requests.
4. UI: result line with Undo on a decided card; fake API route; screenshots.
5. Tests, docs/api.md, design-machine.md (5.10, new build notes), changes fragment.
<!-- SECTION:PLAN:END -->
