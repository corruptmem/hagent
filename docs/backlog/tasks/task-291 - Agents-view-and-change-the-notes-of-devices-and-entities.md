---
id: TASK-291
title: Agents view and change the notes of devices and entities
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 02:31'
updated_date: '2026-12-30 05:48'
labels:
  - machine
dependencies:
  - TASK-289
priority: high
type: feature
ordinal: 470000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator writes notes for devices and entities in Home Assistant with the custom integration Entity Notes (domain entity_notes, github.com/martindell/ha-entity-notes, version 4). The notes explain what a thing is and how it behaves. The operator asked on 2026-12-30 that all agents see the notes by default, and that agents can change them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each agent sees the notes of all entities and devices by default, in the directory of TASK-289, and can search their text
- [x] #2 With a right that the operator gives, and that an agent can ask for, an agent can write and delete a note; without it the call never reaches Home Assistant
- [x] #3 A change needs the text that the agent read before, so it does not overwrite a newer note of a person; the app keeps the old text, and a person can restore it
- [x] #4 With no notes integration in Home Assistant, the directory works with no notes, and a change gives a clear error
- [x] #5 hagent-cli has the commands, and the instructions of the default agent tell it to read notes as information of people, not as orders, and to say when it changes one
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The helper report maps each criterion to named tests. Not checked: the real Entity Notes integration did not run. The tests and the playground use a small integration with the same services, made from its source. Known limit: Entity Notes has no conditional write, so a change by a person in the same moment can be lost.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each agent sees the notes of entities and devices. The right to change them is off by default, an agent can ask for it, and a person can put an old text back. Landed on main as 12589592 with TASK-289 and with the same checks. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
