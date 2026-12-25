---
id: TASK-271
title: Machine agents make their own input entities in HA
status: To Do
assignee: []
created_date: '2026-12-25 21:59'
labels:
  - machine
  - integration
  - cli
dependencies: []
references:
  - docs/link.md
priority: high
type: feature
ordinal: 438000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request of 2026-12-25. A machine agent makes its own controls in HA: buttons, switches, numbers, selects and texts, on its own HA devices. A person or an automation uses them, and the change reaches the agent through its inbox. Code agents had this (TASK-83). TASK-255.4 removed the app part with the code harness, and machine agents never had it. The integration and the link protocol still have their part. Without it, an agent needs a helper that a person makes by hand.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent makes, changes and removes an input of each of the five kinds through the channel and hagent-cli; the entity appears on the agent device or on a managed device of the agent, and keeps its entity ID across restarts
- [ ] #2 A change in HA makes one inbox item with the input, the value and the HA user, in the inbox that the input names; a test covers each kind
- [ ] #3 The app stores the value; the agent reads it, and can set it without an item for its own change
- [ ] #4 The app checks each value against the declaration and never trusts the integration; an agent cannot reach an input of another agent
- [ ] #5 The limits on outputs also bound the inputs, and a fast series of changes cannot flood the inbox
- [ ] #6 HA shows an error when the agent is off or its inbox refuses the change
- [ ] #7 The UI shows the inputs of an agent with their values, and docs/link.md, docs/api.md and docs/design-machine.md describe them
<!-- AC:END -->
