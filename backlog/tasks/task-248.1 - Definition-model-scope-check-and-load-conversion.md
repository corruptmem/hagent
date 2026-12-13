---
id: TASK-248.1
title: 'Definition model, scope check and load conversion'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 20:44'
updated_date: '2026-12-13 22:08'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New definition shape: tools.ha.read and tools.ha.control scopes, services {any, allow}, admin; drop outputs.
2. convert_legacy_ha: a pure function that converts the old form on each load (stored versions, API bodies, agent.toml). Convert on load, no DB migration.
3. Scope check on the new shape; a matrix test runs a copy of the old check against the new one on converted old definitions.
4. Sub-agent bounds, grants, undo, guard, metadata, /self/scope and the other readers on the new shape.
5. Tests: out-of-scope tests, mixed scope (read all, control 4 entities) by the executor and the machine channel.
6. Docs (design 8, api, design-machine), prompt, frontend types and read side; HA edits of /permissions off until TASK-248.3.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the new tools.ha shape and convert_legacy_ha (convert on load). Reason for no DB migration: agent.toml in agent repos and the old versions need the conversion anyway; a SQL migration would be a second path with the same result. No SQL query reads the old fields.

Matrix test (400 definitions x 60 calls, seed 2481): 23878 same, 94 narrower, 28 wider. All differences need an output of a direct domain. Narrower: an old output bypassed the services list (control or read with a list). Wider: one call joins an output and a control entity (each controllable alone before), and control implies read (level none + outputs now reads the outputs and the inputs, also by the read path).

Grants: no level rise; any follows the old list rules (first control with no service gets any; a granted service at control with any and empty allow sets any false, services_narrowed). Undo refuses an old level-rise grant with conflict.

Removed the rule 'parallel only with no outputs': a stored definition must load, and the converted form cannot tell an old output from a control entity.

Left for TASK-248.2: request semantics and the level field of requests; the refusal of read-only domains at control; undo of old level-rise grants (now conflict); Grant.newly_controllable always empty; services_narrowed only by the old rule; testing repos need the summary level read (an old read agent with outputs now has level control); /self/scope level is a summary.

Left for TASK-248.3: the HA edits of /permissions are off (EDITS_OFF). The read side of the panel, the types, fixtures and help texts use the new form. OutputsPanel (TASK-245) still reads definition.outputs, which the API no longer sends: it shows no external entities until it reads tools.ha.control.entities.
<!-- SECTION:NOTES:END -->
