---
id: TASK-297.5
title: 'Agent page: links of the agent in the header, and the model in the message box'
status: In Progress
assignee: []
created_date: '2026-12-31 03:12'
labels: []
dependencies: []
parent_task_id: TASK-297
priority: high
type: feature
ordinal: 553000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent can declare controls for the message box (design-machine 5.7.7), but the default agent declares none. There is no way to put a link in the header, for example to a page that the agent serves.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent can declare links for the header of its page through the channel and hagent-cli: a page of its own port, or an https address
- [ ] #2 The links show on a computer and on a phone, as plain text of the agent; an outside address shows its host before it opens
- [ ] #3 Tests prove the limits, and that a link cannot run code, leave the own ports of the agent without an https address, or look like a control of hagent
- [ ] #4 The default agent declares the chat model and the effort as controls in the message box, from the models that it may use, and a message uses the chosen ones
- [ ] #5 docs/api.md, design-machine.md and the hagent-cli reference describe it
<!-- AC:END -->
