---
id: TASK-230
title: >-
  Skill installer: find skills in the library and in public GitHub repositories,
  and install them
status: To Do
assignee: []
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 13:16'
labels:
  - app
  - frontend
dependencies: []
ordinal: 310000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design adds a skill finder: search the hagent skill library and public GitHub skill repositories, or paste a GitHub URL, then Install. An installed skill has a name, a source badge, a description, and an 'On for new agents' switch for each agent type. The app fetches a skill once, stores it, and never runs it on the host. Code › Skills in Settings, the machine /skills panel and the New machine agent page use it. The design is the board 'Settings – Code › Skills' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Search returns skills of the library and of public GitHub repositories; a pasted GitHub URL finds the skill in it (test with a fake GitHub)
- [ ] #2 Install stores the skill files in the app with a size cap; nothing in the skill runs on the host (test)
- [ ] #3 Settings › Code › Skills shows the finder above the installed skills, with the 'On for new agents' switch
- [ ] #4 docs/api.md lists the new routes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-11 lead: one independent security review: no blocker, 4 important and 14 minor findings. A fix round runs. Decision on M8: a private skill can hold any text, also a copy of an installed skill; the decision record must say this.
<!-- SECTION:NOTES:END -->
