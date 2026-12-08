---
id: TASK-92
title: Bound change and package request intake per agent
status: To Do
assignee: []
created_date: '2026-12-01 10:07'
updated_date: '2026-12-08 16:55'
labels:
  - code-first
  - safety
dependencies: []
priority: medium
ordinal: 135000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-ups from the TASK-66.9 reviews. N2: the intake stores each changed request file up to 256 KiB, also when invalid, and nothing limits the rows of one agent; each valid package request starts uv lock and a build with no rate limit. R1: a request an agent commits right after app start can be caught by the restart recovery scan (reject a running request or finish it twice). R2: _decide does not check that it changed the row, so a notice is sent once only when there is one caller. Further notes R3-R5 are in the re-review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A per-agent limit on stored request rows (or stored text of invalid rows) and a rate limit on package builds, with clear errors to the agent
- [ ] #2 The restart recovery runs before the intake connects, or skips requests started after app start
- [ ] #3 _decide changes a row only from the expected status and sends the decision and notice only when it did
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: archived. TASK-159 removed change requests and package requests, so the intake that this task bounds no longer exists.
<!-- SECTION:NOTES:END -->
