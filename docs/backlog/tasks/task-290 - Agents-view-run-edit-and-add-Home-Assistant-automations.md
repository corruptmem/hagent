---
id: TASK-290
title: 'Agents view, run, edit and add Home Assistant automations'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 02:30'
labels:
  - machine
dependencies: []
priority: high
type: feature
ordinal: 469000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator asked on 2026-12-30 that agents can view, run, edit and add automations of Home Assistant. Today an agent can only call automation services that the operator names, and it cannot read or change the content of an automation. Home Assistant runs an automation with full rights, so an agent that writes one can reach each entity. The permission must say this, and a change must be visible and reversible.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator can give an agent these rights apart: view automations, run and switch them on or off, propose changes, and change without a question; an agent has none of them by default, and the last one shows a clear warning
- [ ] #2 An agent with the right to view gets the list of the automations and the content of one, also the last runs when Home Assistant gives them
- [ ] #3 An agent with the right to run can start an automation and switch it on or off; a call without the right never reaches Home Assistant
- [ ] #4 With the right to propose, a new or changed automation waits for a person, who sees the difference in the chat and approves or declines it; nothing reaches Home Assistant before the approval
- [ ] #5 The app checks the content with Home Assistant before it asks a person, refuses a change when the automation changed in the meantime, and keeps the version before each change, which a person can restore
- [ ] #6 An automation that Home Assistant cannot edit, for example one from a package, gives a clear error
- [ ] #7 hagent-cli has the commands, the instructions of the default agent and the documents describe them, and a playground test does the whole round with a real Home Assistant
<!-- AC:END -->
