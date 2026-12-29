---
id: TASK-260
title: >-
  Machine harness requests: let an agent request the radio permission and egress
  hosts
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-22 02:12'
updated_date: '2026-12-29 03:55'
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
- [ ] #1 A machine agent can request tools.radio through POST /requests; the operator gets an Approve/Deny/Undo card; an approval turns the group on, and an undo turns it off
- [ ] #2 A machine agent can request one or more egress hosts with the same card flow; an approval adds exactly those hosts to machine.egress
- [ ] #3 A request for a permission that the agent already holds gives conflict, as an HA scope request does; the open-request and rate limits apply to the new kinds
- [ ] #4 The default agent has a tool for the new requests, and the client library (hagent_runner) offers the same request; GET /self routes and the default-agent instructions describe them
- [ ] #5 Tests prove that a request never changes the definition before an approval, and that a denied or expired request changes nothing
- [ ] #6 docs/api.md and design-machine.md describe the new request kinds
<!-- AC:END -->
