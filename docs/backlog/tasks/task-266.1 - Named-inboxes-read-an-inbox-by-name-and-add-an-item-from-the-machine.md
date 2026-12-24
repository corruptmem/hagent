---
id: TASK-266.1
title: 'Named inboxes: read an inbox by name, and add an item from the machine'
status: To Do
assignee:
  - '@claude'
created_date: '2026-12-24 00:06'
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
- [ ] #1 A read with an inbox name gives only the items of that inbox, and a read with no name gives only the items of `default`
- [ ] #2 Each inbox has its own order and its own limit of waiting items: a full inbox does not block another inbox
- [ ] #3 Leases, retries, ack and expiry work the same in each inbox
- [ ] #4 The first add to a name or the first read of a name needs no earlier create call, and a bad name gets a clear error
- [ ] #5 `hagent-cli inbox add` adds an item to a named inbox of its own agent only, and `hagent-cli inbox read` takes an inbox name
- [ ] #6 A repeated add with the same key gives the first item and makes no second item, also after the ack of the first item
- [ ] #7 Items stay separate by default, and the sender can ask for a merge with a waiting item
- [ ] #8 A limit stops a script that adds items without end, and the operator sees it
- [ ] #9 Existing items move to `default` in the migration
- [ ] #10 docs/design-machine.md and docs/hagent-cli.md describe the change
<!-- AC:END -->
