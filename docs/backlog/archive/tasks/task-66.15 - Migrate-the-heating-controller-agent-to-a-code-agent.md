---
id: TASK-66.15
title: Migrate the heating controller agent to a code agent
status: To Do
assignee: []
created_date: '2026-11-28 04:40'
updated_date: '2026-12-08 16:56'
labels:
  - code-first
dependencies:
  - TASK-66.11
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: task
ordinal: 92000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Port the live heating controller pipeline agent to a new code agent and switch over (design section 20): instructions to AGENTS.md, model files and fitted parameters, managed and alert outputs, the control of other devices, the safety limits and the comfort-model logic with tests; run it in shadow mode beside the old agent; compare; switch the old agent off and the new one live; repoint the HA consumers of the old outputs. Keep home details out of the public repository.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The new agent runs in shadow mode for at least 7 days and the operator accepts the comparison
- [ ] #2 Every HA consumer of the old outputs points at the new entities after the switch
- [ ] #3 The old agent stays off, not deleted, for 14 days after the switch
- [ ] #4 No personal names, entity IDs or home details enter this repository
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: archived. The heating controller runs live as a code agent, and no pipeline agent is left on the installation. The switch happened outside this task, so its criteria were not tracked here.
<!-- SECTION:NOTES:END -->
