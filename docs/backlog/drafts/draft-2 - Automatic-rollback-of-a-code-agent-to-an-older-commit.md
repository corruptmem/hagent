---
id: DRAFT-2
title: Automatic rollback of a code agent to an older commit
status: Draft
assignee: []
created_date: '2026-11-28 04:40'
labels:
  - code-first
dependencies:
  - TASK-66.8
documentation:
  - docs/design-code-first.md
priority: low
type: feature
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Later work (design requirement C13), outside the code-first epic: when a code agent writes a bad change and cannot fix it within its fix attempts, the app restores the working tree to the last commit that ran without the failure, and tells the agent. Design the trigger and the "last good commit" rule first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A design section and an ADR describe the trigger, the last good commit and the notice to the agent before any code
<!-- AC:END -->
