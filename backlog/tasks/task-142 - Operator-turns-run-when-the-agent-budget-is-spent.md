---
id: TASK-142
title: Operator turns run when the agent budget is spent
status: To Do
assignee: []
created_date: '2026-12-04 12:33'
labels:
  - app
  - budget
dependencies: []
priority: high
ordinal: 185000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code agents now own their budget in agent.toml [core] (TASK-109), so the operator cannot raise a spent daily budget from the UI to talk to the agent. A spent agent budget then blocks the operator's own chat turns, and the operator cannot ask the agent to fix the budget or anything else. Operator-initiated turns (a chat message or other turn that a person starts from the UI or API) must run even when the agent's daily budget is spent. Their cost is still metered, recorded and counted toward the agent's spend. Turns that the agent or the app starts (events, timers, wakes, resumes, fix attempts, sub-agent calls) stay blocked by a spent budget as now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A chat turn that a person starts runs when the agent's daily budget is spent; each provider call in it is metered and counts toward the agent's spend and the installation spend
- [ ] #2 The installation budget still stops an operator turn (it is the operator's own global limit; the operator can raise it in settings)
- [ ] #3 Turns started by events, timers, wakes, resumes, fix attempts and the agent itself stay blocked by a spent agent budget, also when they follow an operator turn
- [ ] #4 Chat compaction that a person starts follows the same rule
- [ ] #5 The budget repair issue and the UI show that the budget is spent, and that operator turns still run; the link status stays honest
- [ ] #6 docs/design.md, docs/design-code-first.md and docs/api.md describe the rule; tests cover the operator bypass and the blocked agent-started turns
<!-- AC:END -->
