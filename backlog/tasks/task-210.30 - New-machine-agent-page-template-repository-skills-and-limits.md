---
id: TASK-210.30
title: 'New machine agent page: template repository, skills and limits'
status: To Do
assignee: []
created_date: '2026-12-10 02:51'
updated_date: '2026-12-11 21:01'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.21
  - TASK-230
parent_task_id: TASK-210
ordinal: 312000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild the New machine agent page to the design. The base is the default machine or a template git repository (URL and branch or tag). For a repository the app shows the commit it found, the base image, the setup script, the agent entry and the ports, and takes a deploy key for a private repository. The operator attaches skills (skill installer) and sets limits: budget, memory, CPUs and disk. The brief is optional and has the 'What makes a good brief' guide. The design is the board 'New machine agent' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A machine agent from a template repository builds from that commit and runs its setup script inside the machine only (test with a local repository)
- [ ] #2 The page shows what the template contains before Create
- [ ] #3 Limits set at creation apply to the machine (test)
- [ ] #4 Attached skills show in /hagent/skills of the new machine
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Design audit 2026-12-11 (part B): also build these board elements. Description of two sentences ('An agent that builds and runs its own harness. It has full control of its own Linux machine: ...'). Field 'Brief' with placeholder and the 'What makes a good brief' guide beside the card (as the code page). 'Machine base' as two radio cards (Default machine, Template repository) with one line each. A branch picker inside the repository field. A check line under it: commit, base image, setup script, agent entry, ports. 'Customise skills' check box; off shows the default skills as chips. 'Customise limits' check box; off shows the default limits in one line. Button 'Create machine agent'.
<!-- SECTION:NOTES:END -->
