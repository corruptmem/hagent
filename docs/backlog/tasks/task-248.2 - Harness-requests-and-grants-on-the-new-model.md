---
id: TASK-248.2
title: Harness requests and grants on the new model
status: Done
assignee:
  - '@claude'
created_date: '2026-12-13 20:44'
updated_date: '2026-12-25 21:08'
labels:
  - machine
dependencies: []
parent_task_id: TASK-248
ordinal: 364000
---

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 ha_scope requests carry read, control and services and no level; the grant adds exactly the approved targets and services
- [x] #2 The request card names what changes (for example Control: 4 entities; Services: input_number.set_value) and no longer warns about a level rise
- [x] #3 Partial approval, expiry and undo work on the new model, with tests
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Request shape: ha = {read, control, services {any, allow}}, no level. POST accepts the old client body (level read or control is dropped, a services list becomes allow).
2. Old stored rows (ha, decision.granted, decision.not_granted) convert on load to the new shape. The conversion drops level and never derives control or any from it.
3. Grant adds exactly the approved targets and services: control targets to tools.ha.control, read targets to tools.ha.read, allow names to allow, any only when granted. No implicit any, no narrowing, no level rise. A read domain next to control is allowed.
4. A service is held only when its exact name is in allow (an exact name lifts the no-target rule). any is held when any is on.
5. Grant JSON: read_add, control_add, services_add, services_any {from, to}, changes (card text lines). Old fields go.
6. Partial approval: subset in the new shape; the refusal check compares before and after.
7. Undo: move the entries of an old level rise back to read; keep the control part when its removal opens read-path services (F4) instead of conflict; the check of the result stays.
8. P4 and F8: assess; document if no safe fix.
9. Client library and tool docstring send the new shape. docs/api.md, design-machine 5.10, changes fragment, tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build 2026-12-13 (commits 1474582d, a0939e9d on ha-requests):
- Request ha is {read, control, services {any, allow}}. No level. An old body (level read or control, a services list) still works: the app checks the level and drops it. Old stored rows (ha, decision.granted, decision.not_granted, undos) come back in the new shape (grants.normal_json). The old level never gives control or any.
- Grant adds exactly the approved parts. No implicit any, no narrowing, no level rise. A read domain next to control has a place (check_read_domains is gone).
- Decision for the lead: at the first control target, any goes off unless the operator approves it. An old read agent has any on after the TASK-248.1 conversion, with no effect; a control grant must not make it count without approval. The card says so.
- A service name is held only when allow has the exact name (an exact name permits a call with no target). any is held only next to a control target.
- Grant JSON: base_version, read_add, control_add, services_add, services_any {from, to}, changes (card lines). Old fields are gone. The shape is in docs/api.md and in briefs/248.2-api-shape.md for TASK-248.3.
- Undo: an old level rise moves the targets back to read (move parts). F4: when the loss of the last control target opens the read path, the undo keeps the control parts with the reason, if another part still goes back; else conflict.
- P4 stays as documented: a fix needs a runtime clamp of the child services; the conversion cannot know the parent. The refusal is safe.
- F8 (on_timeout, has_outputs): not in the request path; left as behaviour change 8.
- Merge order: the frontend card (TASK-248.3) reads the old grant fields. Ship 248.2 and 248.3 together.

Review fix 2026-12-13 (b2641478):
- The refusal check of a subset now counts the control path and the read path of the domain of the service apart (grants._opens_service). My first version compared 'permitted for some entity' before and after; a wildcard (lock.*) or the read path (weather.get_forecasts on a new weather entity) then let a refused service pass. Both are tests now.
- Behaviour change for the lead: a first control grant without any closes the data-only services of the read path (for example weather.get_forecasts) unless allow names them. The card line 'Read data services: ...' says so. A route test proves the 403.
- Merge order: the card iterates ha.services as a list, and request_json returns each row in the new shape. With this branch alone, each request card fails, also decided ones. Ship with TASK-248.3.

Review 248.23 fixes (branch ha-all):
- M2: a route test stores an old-form V-1/V pair (level rise), runs the undo and shows 403 with no HA call for lock.unlock and lock.lock on the moved-back target. Pure tests cover move.all: the full move, and the case that keeps control.all with no service (not wider than V).
- L1: the card says 'Read: the N inputs become readable too' at a first HA access. The count holds input entities and input devices.
- L5: the card lists each new indirect service name on its own uncut line ('Indirect services: ... (each can run with no target)').
- N2: at a first control with an approved latent any, the line is 'Any service: on (now counts for the new control targets ...)'. A new control target with no listed service of its domain gets 'No service on <targets>'.
- L2: open_twin() compares grants.normal_json of the stored text. The new-request check and the reopen check of an undo both use it.
- L3: the chat tool and the module helper request_ha_scope take any_service.
- L4 (accepted): normal_json drops level, so the history of an old decision shows no level. An old partial approval that only lowered the level shows no 'Not granted' part, and an old level-rise grant shows its targets as Read. Display only: the undo reads the raw level and the versions.

2026-12-25 backlog review at 6339f742. Criterion 1: test_machine_grants.py and test_machine_requests.py. Criterion 2: the_card_says_which_services_new_control_gets and requestCard.test.tsx. Criterion 3: test_machine_undo_plan.py, test_machine_request_undo.py and a_request_expires_after_7_days. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Requests and grants use read, control and services with no level. Tests prove the grant, the card, the partial approval and the undo.
<!-- SECTION:FINAL_SUMMARY:END -->
