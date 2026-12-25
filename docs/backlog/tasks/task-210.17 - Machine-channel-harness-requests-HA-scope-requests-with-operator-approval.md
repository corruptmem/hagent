---
id: TASK-210.17
title: 'Machine channel: harness requests (HA scope requests with operator approval)'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 01:38'
updated_date: '2026-12-25 21:07'
labels:
  - machine
  - security
dependencies:
  - TASK-210.15
  - TASK-210.16
parent_task_id: TASK-210
ordinal: 297000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the harness request interface of ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md as the spec (TASK-210.15) gives it. The agent requests a change of its limits, first read or service access to HA entities, with a reason. The outer shell owns the request; the chat shows it as a message with Approve and Deny; an approval changes the HA scope of the agent definition through the app (a new definition version), never through the agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The agent requests HA read or service scope with a reason; the operator sees it in the chat with Approve and Deny (test)
- [x] #2 Approve changes the scope through a new definition version and the agent gets the decision in its inbox; Deny changes nothing (test)
- [x] #3 A request outside the allowed kinds, or past a runaway limit of open requests, fails with a clear error; no request reaches HA (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration (timestamp version): table machine_requests; columns machine_messages.request_id, agent_versions.note and agent_versions.request_id. Add the table to the pipeline retention.
2. machine/grants.py: pure rules of design-machine 5.10. Parse the request, remove the parts that the scope holds, check a subset, map a request onto the current definition (grant), split granted and not_granted, write the version note.
3. machine/requests.py: the request service of the channel (create, list, read, withdraw, expire). It holds no definition writer. A new request posts an app message (role app), pins it outside the pin limit of the agent, and sends one notice with app text only.
4. machine/request_routes.py: the channel routes /requests. Add the code request_not_allowed. The agent cannot pin or unpin the card.
5. agents/store.py and service.py: a definition save that runs in one transaction with the caller (AgentService.amend), with note and request_id.
6. machine/decisions.py: approve (whole, subset, dry_run) and deny. Only the management API holds it, because it reaches the definition writer. One transaction: new version, request state, unpin, inbox item request_decision.
7. machine/chat_api.py: the management routes and the request entry of the chat.
8. UI: request card in the machine chat (Approve, Deny, note, optional subset with a dry run), open requests in the pinned bar, note in the versions view.
9. Tests: no HA call for each route, also past a limit and for an unknown kind; no definition writer in reach of the channel. Docs: design-machine, api.md, changes fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the harness requests on the branch machine-requests. The channel has /requests. The management API has the list, approve and deny routes. Only the management API holds the object that decides a request. One transaction saves the version, the request state, the unpin and the inbox item. The chat shows a card with Approve, Deny and a choice of parts. design-machine.md section 18.5 lists the points where the spec was silent. The touched tests, ruff, mypy and npm run check pass. The full mise run check and a look in a browser are open.

Fix round after the review. Merged main into the branch. A partial approval now fails with bad_request when the result gives control of a requested part that the operator refused (B1), or permits a requested service that the operator refused (B2). The grant has services_unlimited, and the card shows it for each rise to control with an empty services list. A decided card shows what the operator granted and what not (S1). The app refuses a lone surrogate in the reason or the note (N1). The card and the dry run make the outside check of the definition and show grant_problem (N2). The app refuses a request with only services at the level none (N3). base_version is required for an approval (N5). design-machine.md section 18.5 holds the answers to the three builder questions. The touched tests, ruff, mypy and npm run check pass. The full mise run check and a look in a browser are open.

Second fix round after the re-review. The app refuses a subset that leaves out a requested service, direct or indirect, when the grant has services_unlimited (R1). The app refuses a subset when a requested part that the subset gives neither for read nor for control becomes readable, and the agent could not read it before (R2). An output of an indirect domain does not count as controlled before, and newly_controllable lists it (R3). The documents and the card say that the services list does not limit the direct services of an output (R4). Each rule has tests. One test goes through the channel and proves that the refused call never reaches HA (R5). The touched tests, ruff, strict mypy and npm run check pass. The full mise run check and a look in a browser are open.

Third pass. The app also refuses a subset that leaves out a requested service when the agent is already at control with an empty services list and the subset adds control of a new part. So a refusal never gives more than the full approval gives for the new part. An output of an indirect domain no longer counts as held for control, so the request keeps it. Both rules have tests, the first one also through the channel. The touched tests, ruff and strict mypy pass.

2026-12-10: merged into main (87f02d79) after two security fix rounds and a re-review. Full check green except test_api_doc (doc used {request_id}; test fixed on main). Open text points: on a rise from none the read-access error suggests 'allow less' though no smaller approval helps; the outputs sentence on the card shows for agents with no outputs. Card not yet seen in a browser. Not deployed (needs TASK-210.19).

2026-12-25 backlog review at 6339f742. Criterion 1: the_operator_sees_the_request_in_the_chat and requestCard.test.tsx. Criterion 2: approve_makes_a_version_and_the_agent_gets_the_scope and deny_changes_nothing. Criterion 3: a_refused_request_never_reaches_ha and the_limits_of_the_requests (test_machine_requests.py). The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
An agent requests HA scope with a reason, and only the operator decides. The tests prove the card, the decision and that no request reaches HA.
<!-- SECTION:FINAL_SUMMARY:END -->
