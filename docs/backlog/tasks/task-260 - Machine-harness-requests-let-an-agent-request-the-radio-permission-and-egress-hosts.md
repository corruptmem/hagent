---
id: TASK-260
title: >-
  Machine harness requests: let an agent request the radio permission and egress
  hosts
status: Done
assignee:
  - '@claude'
created_date: '2026-12-22 02:12'
updated_date: '2026-12-31 02:56'
labels:
  - machine
  - permissions
dependencies: []
priority: medium
type: feature
ordinal: 390000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today a machine agent can request only HA permissions. The only harness request kind is `ha_scope` (`app/src/hagent_app/machine/grants.py` KIND, `requests.py`). The default agent has only the tool `request_ha_scope`. The radio permission (`tools.radio`, TASK-254.3) and egress (`machine.egress`, TASK-210.28) change only in the permissions panel. An agent that needs them gets `scope_denied` on `/radio/...`, or a refused egress connection, and can only ask in free text in the chat.

Goal: make harness requests generic over the permission. An agent requests `tools.radio` or one or more egress hosts through `POST /requests`. The operator sees the same card as for an HA scope request, with Approve, Deny and Undo. An approval changes the definition as a save of the permissions panel does.

Context:
- Design: design-machine.md section 5 (harness requests), section 10 (egress), sections 5.12 and 5.13 (radio).
- Related tasks: TASK-210.17 (harness requests), TASK-248.2 (requests and grants on the new HA model), TASK-254.3 (radio scope).
- The runner (`hagent_runner`) and the client library also need the new request, so that a code-agent repository can ask for the permission of its `radio_events` triggers.
- Keep it generic: one request kind with a typed body for each permission, not one route per use case.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A machine agent can request tools.radio through POST /requests; the operator gets an Approve/Deny/Undo card; an approval turns the group on, and an undo turns it off
- [x] #2 A machine agent can request one or more egress hosts with the same card flow; an approval adds exactly those hosts to machine.egress
- [x] #3 A request for a permission that the agent already holds gives conflict, as an HA scope request does; the open-request and rate limits apply to the new kinds
- [x] #4 The default agent has a tool for the new requests, and the client library (hagent_runner) offers the same request; GET /self routes and the default-agent instructions describe them
- [x] #5 Tests prove that a request never changes the definition before an approval, and that a denied or expired request changes nothing
- [x] #6 docs/api.md and design-machine.md describe the new request kinds
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: the app, the UI and hagent-cli landed in d5c979c9, not deployed. The full check passed there. Verified with app, web and CLI tests, and in review with races, null input and misleading text. Criterion 4: the agent uses hagent-cli; its instructions are in the branch feat/task-260-permission-requests of hagent-default-template (7242fa4, base room-chat), not merged and not released. hagent_runner no longer exists (TASK-261). Before the deployment: make a fresh backup of the database. The migration builds machine_requests again, and an older release cannot read it. Not checked: a real machine, radio store or proxy connection.

2026-12-29: the template branch for this task is on main in components/default-template (TASK-281.1). A release of the image is still missing.

2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The instructions of the default agent in the images 1.2.0 and 1.2.1 have the commands request create-egress and create-radio. The client library no longer exists (TASK-261), so that part of criterion 4 is void.
<!-- SECTION:FINAL_SUMMARY:END -->
