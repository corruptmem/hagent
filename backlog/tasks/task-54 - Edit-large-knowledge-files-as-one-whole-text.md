---
id: TASK-54
title: Edit large knowledge files as one whole text
status: To Do
assignee: []
created_date: '2026-11-24 10:37'
labels:
  - feature
  - frontend
dependencies: []
priority: medium
ordinal: 63000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The knowledge explorer refuses to edit items served in parts (over 20,000 characters) and tells the user to ask an agent. Add a 'Load whole file to edit' action: the editor fetches every part, joins them, checks the join is exact (sizes, version unchanged between parts), and saves the whole text with base_version and the usual conflict handling. Replace the confusing message with a clear one. Keep the safety rule that a partial view can never be saved over the whole file.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A multi-part file can be loaded whole and edited; the save sends the complete text with base_version; a version change between part fetches aborts the load with a clear message (vitest)
- [ ] #2 Partial views stay read-only; the message explains why and offers the whole-file action
- [ ] #3 A size limit on whole-file editing with a clear message above it; help text; phone width; mise run check passes
<!-- AC:END -->
