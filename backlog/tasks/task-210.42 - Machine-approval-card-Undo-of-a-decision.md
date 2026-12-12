---
id: TASK-210.42
title: 'Machine approval card: Undo of a decision'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 21:01'
updated_date: '2026-12-12 02:17'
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
- [x] #1 Undo of a grant takes the scope back through a new definition version (test)
- [x] #2 Undo of a denial opens the request again before its expiry, and is refused after (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: POST .../machine/requests/{id}/undo (management API only). Undo of a grant: diff of version V-1 to V (scope entities and domains, inputs.entities, services, level). Take back each part that is present in every version from V to now and that no later grant names. Check the result against the current access: never more, and no change for parts that the grant did not touch. Save with request_id null, so the definition_changed wake fires.
2. Undo of a denial: reopen before expires_at, conflict after. Reopen pins the card again and puts a request_decision item (undone) into the inbox. A grant undo after expiry takes the scope back and sets the state revoked.
3. Migration: column undos on machine_requests.
4. UI: result line with Undo on a decided card; fake API route; screenshots.
5. Tests, docs/api.md, design-machine.md (5.10, new build notes), changes fragment.

Fix round (review 210.42): B1 compare service and entity pairs with the rules of check_service_call. I1 keep the parts that a later grant needs, and a guard rule in the check. m3 order later grants by decision version. m1 the undo body names the decision version. m2 rollback sentence. I2 pure tests of undo.plan, a property test, and a mutation check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the undo on branch machine-undo (commits 755ad752 and the fix after it).
- Route: POST api/agents/{id}/machine/requests/{request_id}/undo. Only the management API has it. The channel has no route.
- Undo of a grant: machine/undo.py compares version V-1 with the grant version V. It takes back each part that each later version holds and that no later grant names. A check against the resolved access keeps the level, then the services, when the result would take later access away or give more access. Else it refuses with conflict.
- The undo version has no request_id, so the agent gets a definition_changed wake. test_machine_request_undo.py proves that an out-of-scope call never reaches HA after the undo.
- Before expires_at the request opens again and the card is pinned again. After it, a grant undo still takes the scope back and the state is revoked. A denial undo after expires_at fails with conflict.
- Migration 20261212001415 rebuilds machine_requests: the state revoked and the column undos.
- Card: Undo in the result line, and a line with what the last undo took back and kept. Screenshots in the briefs folder.
- Open for the lead: no inbox item when a request opens again; when the level stays, the parts that the rise opened stay controllable.

Fix round after the review (report briefs/review-210.42-report.md). B1: the check compares each pair of a service and an entity by the rules of check_service_call, with the read path and READ_ALLOWLIST. Without a registry snapshot the undo fails with ha_unavailable. I1: each entity that a later grant names keeps its read and control access. The undo keeps the entity, domain or level part and names the grant. m1: the undo body has decision_version; 409 when the decision changed. m2: rollback sentence in changes/TASK-210.42.md. m3: later grants by decision version; a grant without a version counts as later. Tests: test_machine_undo_plan.py (pure cases and a property test against check_service_call, 120 seeds, about 2 s) and new end-to-end tests. 26 mutations, each one fails a test. The task stays In Progress.

Fix round 2 (second review, commit a163584e):
- I1: added a plan test for a later grant that names only a domain, and a direct check test with a domain-only later grant. Mutants N1+N2 and N12 now fail a test.
- I2: added a plan test for the undo of a services-only grant. It takes the service back and keeps nothing. Mutant N10 now fails.
- m1: the undo body is {"decided_at": "<decision.at>"}. Each decision writes a new at, also a denial. A stale denial card now gets 409.
- m2: a comment at _mode says that the read-path conditions only prevent false refusals.
- m4: section 5.10 says that the check uses the HA registry at the time of the undo.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Undo on the approval card. The undo of a grant writes a new definition version that takes back only the parts still from that grant. It keeps parts that a later edit or grant needs, with the reason. A check compares read and control of each entity and each (service, entity) call with the rules of check_service_call, so an undo never opens access that the current version does not give. The undo of a denial opens the request again before its expiry. A grant undo after the expiry gives the new state revoked. The body names the decision by its time, so an old card gets 409. Two security reviews; the second said merge. Released to the VM (5b5ee312). Live test on a VM agent: stale token 409; denial undo reopened the request; approve made version 81 with sensor.sun_next_dusk; undo made version 82 without it; the request was denied again after the test.
<!-- SECTION:FINAL_SUMMARY:END -->
