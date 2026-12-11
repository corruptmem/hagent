---
id: TASK-210.26
title: Machine /inbox and /pins panels
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 05:12'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.22
  - TASK-210.16
parent_task_id: TASK-210
ordinal: 307000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /inbox and /pins panels on the inbox and pins of TASK-210.16. /inbox lists the items that wait for the agent (type badge, sender, age, the text below, and a 'Bin message' button) and the previous items. /pins lists open pins as cards (kind, time, text, action, Unpin) and the previous pins. The design is the board 'Machine agent – /inbox and /pins panels' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 /inbox shows waiting and previous items; Bin message removes a waiting item before the agent reads it, and the agent never gets it (test)
- [x] #2 /pins shows open and previous pins; Unpin and the pin action work as in the chat (test)
- [x] #3 The panels update when an item arrives or the agent reads it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end, bin: Inbox.remove ends one queued item of the agent as expired, with data.ended_by 'operator', in one transaction. A leased item is refused (409 conflict), because the agent has it already. No new state, so no table rebuild.
2. Types: message, trigger and peer can go, and their invocation ends as cancelled. An invocation can go, and ends at once with the fallback result of the definition. answer, request_decision, question_expired and wake are refused (409 not_removable): the agent needs them, and the app cannot tell it again.
3. The agent never gets a removed item: not from GET /inbox or an open long poll, GET /inbox/<id>, GET /messages, an ack, a lease, a result or the files of the item. Each one is a test.
4. Route POST api/agents/{id}/machine/inbox/{item_id}/remove in the management API only. The item keeps who removed it and when. The chat line stays and says that the operator removed it.
5. GET machine/inbox takes state=waiting and state=ended. The management form adds ended_at, removable and removed.
6. Pins: previous pins from GET pins?state=all. The cards of the chat stay the action of a question and a request.
7. Panels /inbox and /pins as the board. The machine_chat and pins events reload them. No poll.
8. Tests, screenshots at 1440 and 390 px, docs/api.md, docs/design-machine.md, the fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build: the operator removes a queued item with POST machine/inbox/{item_id}/remove. A leased item is refused (conflict). An answer, a request decision, a question expiry and a wake are refused (not_removable). docs/design-machine.md section 18.9 gives the decision for each kind. The pin object has kind, state and question. Tests: test_machine_chat.py, machinePanels.test.tsx.

Review: the file route of the channel (GET /files/{id}) gave the file of a removed message to an agent that knew its ID. Closed, with a test.

Review fixes: one fact, the first lease, decides if an item exists for the agent and if the operator can remove it (Item.seen). It covers the item, its files, GET /messages, GET /pins and the span link. A text answer that closed a question cannot go. The bin asks for a second tap. The caller does not wait for the machine start. docs/design-machine.md sections 5.7.2, 5.7.6 and 18.9 give the rules.

2026-12-11 lead: one independent review (1 blocker, 7 findings) and one fix round. Merged (c6bee3d9), full check PASS, pushed, released on the VM. Test on the VM with the default agent: a message that waited (agent service stopped) was removed; after the start the agent read the chat again and did not know its text, and no file that a search of /home, /root, /var, /opt, /srv and /hagent found holds it. A message to a busy agent was leased within 1 s, so the bin refused it (409 conflict): the default agent takes its messages at once, also during a turn.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /inbox and /pins panels follow the design. The operator can remove a waiting item before the agent gets it; an item does not exist for the agent before its first lease, on each path of the channel. Tests cover the paths, the races and the UI; checked on the VM.
<!-- SECTION:FINAL_SUMMARY:END -->
