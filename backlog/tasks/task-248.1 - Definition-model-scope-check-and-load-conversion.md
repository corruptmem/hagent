---
id: TASK-248.1
title: 'Definition model, scope check and load conversion'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 20:44'
updated_date: '2026-12-13 20:45'
labels:
  - security
dependencies: []
parent_task_id: TASK-248
ordinal: 363000
---

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 AgentDefinition has tools.ha.read, tools.ha.control, tools.ha.services {any, allow} and tools.ha.admin; the field outputs is gone
- [ ] #2 agent_scope (tools/scope.py) decides read and control per target; a test matrix proves identical decisions for converted old definitions
- [ ] #3 Each stored old definition loads and converts with identical behaviour; new saves use the new form; agent.toml [core] renders and parses the new form
- [ ] #4 The sub-agent rule uses the new scopes and services; tests prove a child never exceeds its parent
- [ ] #5 Every tool that changes HA keeps its out-of-scope test: an out-of-scope call never reaches HA
<!-- AC:END -->
