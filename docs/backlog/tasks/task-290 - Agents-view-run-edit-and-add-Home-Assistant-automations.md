---
id: TASK-290
title: 'Agents view, run, edit and add Home Assistant automations'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 02:30'
updated_date: '2026-12-30 04:56'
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
- [x] #1 The operator can give an agent these rights apart: view automations, run and switch them on or off, propose changes, and change without a question; an agent has none of them by default, and the last one shows a clear warning
- [x] #2 An agent with the right to view gets the list of the automations and the content of one, also the last runs when Home Assistant gives them
- [x] #3 An agent with the right to run can start an automation and switch it on or off; a call without the right never reaches Home Assistant
- [x] #4 With the right to propose, a new or changed automation waits for a person, who sees the difference in the chat and approves or declines it; nothing reaches Home Assistant before the approval
- [x] #5 The app checks the content with Home Assistant before it asks a person, refuses a change when the automation changed in the meantime, and keeps the version before each change, which a person can restore
- [x] #6 An automation that Home Assistant cannot edit, for example one from a package, gives a clear error
- [x] #7 hagent-cli has the commands, the instructions of the default agent and the documents describe them, and a playground test does the whole round with a real Home Assistant
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The helper report maps each criterion to named tests and to a playground round with a real Home Assistant. Two reviews by a model of another company; the author fixed each required finding that was accepted. Known limit: Home Assistant has no locked write, so a change by a person in the same moment can be lost, as in its own editor.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Agents can view, run, propose and change automations with four separate rights, all off by default. A proposal waits for a person, and Undo restores the version before. Landed on main as 56e7bd49. Full check: 6999 passed, 103 skipped. The playground round passed (24 tests) before the last merge with main, not on the merged result. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
