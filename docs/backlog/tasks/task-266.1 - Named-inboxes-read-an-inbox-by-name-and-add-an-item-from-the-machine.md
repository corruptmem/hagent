---
id: TASK-266.1
title: 'Named inboxes: read an inbox by name, and add an item from the machine'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-24 00:06'
updated_date: '2026-12-24 00:57'
labels: []
dependencies: []
references:
  - docs/design-machine.md
  - docs/hagent-cli.md
parent_task_id: TASK-266
priority: medium
type: feature
ordinal: 417000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The channel reads an inbox by name, and a program in the machine can add an item with `hagent-cli inbox add`. The item has its own kind, because its text comes from code of the agent and not from the operator. A sender can give an item a key. A second add with the same key makes no second item, so code can safely repeat an add after a crash. Example: the key is the ID of the item that the code handles.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A read with an inbox name gives only the items of that inbox, and a read with no name gives only the items of `default`
- [x] #2 Each inbox has its own order and its own limit of waiting items: a full inbox does not block another inbox
- [x] #3 Leases, retries, ack and expiry work the same in each inbox
- [x] #4 The first add to a name or the first read of a name needs no earlier create call, and a bad name gets a clear error
- [x] #5 `hagent-cli inbox add` adds an item to a named inbox of its own agent only, and `hagent-cli inbox read` takes an inbox name
- [x] #6 A repeated add with the same key gives the first item and makes no second item, also after the ack of the first item
- [x] #7 Items stay separate by default, and the sender can ask for a merge with a waiting item
- [x] #8 A limit stops a script that adds items without end, and the operator sees it
- [x] #9 Existing items move to `default` in the migration
- [x] #10 docs/design-machine.md and docs/hagent-cli.md describe the change
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration: inbox name and repeat key on each item, inbox on the drop count, new index.
2. Key all queries, limits, long polls, signals and reader times by agent and inbox.
3. `GET /inbox?inbox=` and `POST /inbox/items` with a repeat key, a merge option and runaway limits.
4. hagent-cli: `inbox read --inbox` and `inbox add`, with the generated reference.
5. Tests against the real channel, then the design document and the change fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions: the events of the machine never block an item of the operator or the app, so one inbox can hold more than 1000 items. An item with a key takes no merge. Items of an inbox other than `default` do not appear in the chat. Long polls: 4 for each inbox, and 64 together for all inboxes other than `default`.
Open: ended events stay 30 days, so a loop can fill the disk. TASK-266.3 gets a bound for this.
Not tested: a live machine, and the migration of a copy of the live database.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Items have an inbox name. `GET /inbox?inbox=` reads one inbox, and `POST /inbox/items` or `hagent-cli inbox add` adds an item, with a repeat key or a merge. Limits, long polls, signals and reader times belong to one agent and inbox. Verified with tests/test_machine_named_inboxes.py, a test of the real hagent-cli against the real channel, and the full check (4520 app tests, all parts pass).
<!-- SECTION:FINAL_SUMMARY:END -->
