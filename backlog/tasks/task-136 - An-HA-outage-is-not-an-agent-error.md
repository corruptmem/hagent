---
id: TASK-136
title: An HA outage is not an agent error
status: To Do
assignee: []
created_date: '2026-12-02 21:49'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 179000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-02 21:35-21:37: during an HA restart the app lost its HA connection and its state cache was not current. A code agent's handler then failed twice (fallback code_failed: the state cache refused reads because its data was not current), and the failures woke the agent with an error reason; it spent a paid turn investigating the HA restart. Fix: while HA is unreachable or the state cache is not current (and for a short grace period after reconnect), handler failures caused by that are classified as an HA outage (own code, for example ha_unavailable): they do not count toward the issues digest or repair issues, do not wake code agents with an error reason, and do not count in rollback failure rates. Prefer to defer event and schedule invocations that need HA state until HA is back (coalesced, bounded), instead of running them to fail. After the outage the agent may get one short factual note in its next turn context (outage start and end), not a wake. Applies to pipeline and code agents.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Failures during an HA outage do not wake an agent and do not count as errors or toward repair issues
- [ ] #2 Invocations that need HA state wait for HA (bounded) or end with the outage code
- [ ] #3 Tests with a simulated HA disconnect; docs and CHANGELOG fragment
<!-- AC:END -->
