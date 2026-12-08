---
id: TASK-66.12
title: Shared skill repository
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-12-08 16:55'
labels:
  - code-first
dependencies:
  - TASK-66.8
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: feature
ordinal: 89000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Move shared skills into one shared git repository that each code agent reads read-only (design section 15), and load private and shared skills with the harness Skills capability. Pipeline agents keep reading shared skills as today.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 Each existing shared skill is exported to the shared repository with no loss
- [ ] #3 A code agent cannot write the shared repository from the sandbox or the file tools
- [ ] #4 A private skill with the name of a shared skill wins for that agent
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
TASK-115 (2026-12-02) replaces the operator-edited shared repository with a skill library that ships with the app (skills-library/), served read-only to code agents through a third harness Skills source, with a per-agent selection (definition field library_skills) and a default set (setting library_skills_default). ADR: docs/decisions/2026-12-02-ship-the-skill-library-with-the-app.md. A private skill of the same name wins (AC #4 covered by the TASK-115 turn test). The export of the old pipeline shared skills (AC #2) is not done; pipeline agents keep reading shared skills as today. The lead decides whether to close this task or keep it for the export.

2026-12-08 backlog review: archived. TASK-115 replaced the shared skill repository with the skill library that ships with the app.
<!-- SECTION:NOTES:END -->
