---
id: TASK-66.7
title: Shadow mode for code agents
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 10:45'
labels:
  - code-first
dependencies:
  - TASK-66.5
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 84000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
With `mode = "shadow"` in the core, every write from a code agent is a recorded dry run through the existing `authorize` step (design section 16): HA writes become would-be writes, output values are stored but not published, peer messages are recorded, shared store writes are refused. Reads and LLM calls run for real.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 In shadow mode no HA service call, output publish or peer message leaves the app; a test checks each write tool
- [ ] #3 Would-be writes and shadow output values are stored with time, invocation ID and arguments, and the API lists them
- [ ] #4 Scope and approval checks still refuse an out-of-scope write in shadow mode
- [ ] #5 Shadow output values and would-be writes exist only in hagent (invocation records and the comparison data); no shadow entity appears in HA
<!-- AC:END -->
