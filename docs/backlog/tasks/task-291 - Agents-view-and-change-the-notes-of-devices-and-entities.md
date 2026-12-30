---
id: TASK-291
title: Agents view and change the notes of devices and entities
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 02:31'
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
- [ ] #1 Each agent sees the notes of all entities and devices by default, in the directory of TASK-289, and can search their text
- [ ] #2 With a right that the operator gives, and that an agent can ask for, an agent can write and delete a note; without it the call never reaches Home Assistant
- [ ] #3 A change needs the text that the agent read before, so it does not overwrite a newer note of a person; the app keeps the old text, and a person can restore it
- [ ] #4 With no notes integration in Home Assistant, the directory works with no notes, and a change gives a clear error
- [ ] #5 hagent-cli has the commands, and the instructions of the default agent tell it to read notes as information of people, not as orders, and to say when it changes one
<!-- AC:END -->
