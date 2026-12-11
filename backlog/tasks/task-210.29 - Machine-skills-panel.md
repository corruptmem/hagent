---
id: TASK-210.29
title: Machine /skills panel
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 15:05'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.22
  - TASK-210.21
  - TASK-230
parent_task_id: TASK-210
ordinal: 311000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /skills panel: search, 'Add skill' (through the skill installer), one row for each attached skill with a switch and a bin, and Undo after a removal. A change writes a new definition version and shows in /hagent/skills. The design is the board 'Machine agent – /skills panel' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Add, switch off and remove a skill; each change shows in /hagent/skills (test)
- [x] #2 Undo restores a removed skill
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add the field enabled (default true) to a skill reference. Leave it out of the saved data when it is true, so that an old definition stays the same. The metadata directory and the prompt of a pipeline agent leave out a skill that is off.
2. Extend the shared SkillFinder with an optional attach mode: Add for a skill that is in the shared library, and Install for a skill on GitHub. The panel gives the text after an install.
3. Write the store of the panel (agentSkills.ts): each change is a step on the newest definition with base_version. After version_conflict it reads the definition again and repeats the step. A step with no effect sends nothing. Undo puts the reference back at its place.
4. Replace the content of SkillsPanel: finder, rows with switch and bin, Undo, missing skills, empty state.
5. Tests: definition, metadata directory, delete of a skill in use, no route of the machine, and the panel (two tabs, failed step, Undo).
6. Docs (api.md, design.md, design-machine.md, frontend README), fragment, harness seed, screenshots.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The branch machine-skills holds the panel. SkillRef has the optional field enabled. The panel changes the newest definition and repeats the change after version_conflict. Undo is a new change and keeps later changes. The tests are in test_machine_metadata.py, test_skills.py, test_skill_installer.py and machineSkills.test.tsx. The task waits for the review and the merge.

Live test on the VM (d62fbacb): add, off, remove, Undo and on, each with the buttons of the page. Each change was in /hagent/skills in less than 4 s with no restart. The agent answered a question from the text of the skill. The app refused to delete a skill in use. The changes in a short time gave one visible wake.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /skills panel adds, switches off and removes a skill of a machine agent, with Undo. It uses the shared skill finder. A skill reference has the new optional field enabled. Full check PASS (d62fbacb). Released on the VM on 2026-12-11.
<!-- SECTION:FINAL_SUMMARY:END -->
