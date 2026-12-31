---
id: TASK-248.1
title: 'Definition model, scope check and load conversion'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-13 20:44'
updated_date: '2026-12-31 02:57'
labels:
  - security
dependencies: []
parent_task_id: TASK-248
ordinal: 363000
---

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 AgentDefinition has tools.ha.read, tools.ha.control, tools.ha.services {any, allow} and tools.ha.admin; the field outputs is gone
- [x] #2 agent_scope (tools/scope.py) decides read and control per target; a test matrix proves identical decisions for converted old definitions
- [ ] #3 Each stored old definition loads and converts with identical behaviour; new saves use the new form; agent.toml [core] renders and parses the new form
- [ ] #4 The sub-agent rule uses the new scopes and services; tests prove a child never exceeds its parent
- [x] #5 Every tool that changes HA keeps its out-of-scope test: an out-of-scope call never reaches HA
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

Review fixes (review-248.1-report.md, lead decisions in fix-248.1.md). Merged main (TASK-245) first; no text conflict.

- F1, accepted: an indirect service that an old control list names exactly now also acts on each former direct output. Each such entity was controllable alone. The build report said that a wider decision never uses an indirect service. That statement was false. Design section 8 now lists the class. A fixed test holds the probe.
- F7: the matrix checks the service of each wider decision with the old rules per entity. Only the F1 class may differ. A second weighted sample (seed 2483, 60 definitions) finds 222 F1 calls. The main sample is unchanged: 23878 same, 94 narrower, 28 wider, 0 F1.
- F2: a parent with services.any permits an exact direct name of a child. A child name in READ_ALLOWLIST passes when the parent has the read path. Indirect names and wildcards keep the strict rules. Tests for P2, P3, P4 and the indirect case.
- F2, P4 stays refused: a child at level none with an output of a parent at control with a list converts to any true; the parent has any false. The refusal is safe. TASK-248.2 owns it.
- F3: OutputsPanel reads tools.ha.control.entities. The outputs field is gone from the frontend types. tsc found two more readers (a seed and a test); both are fixed.
- F4: the docs were correct. read_service_permitted: with no control target, services do not limit the read path. The scope check, the machine HA service list (_may_call) and the undo model use it. Grants already used this rule. READ_ALLOWLIST moved to agents.definition.
- F4 effect on undo: an undo that takes back the only control target, when a later grant reads weather.home, now opens the read path. The undo refuses it with conflict. Two undo tests changed to assert this.
- F6: a non-string old level gives definition_invalid (422, type legacy_ha).
- F9: an empty outputs list next to a new-form tools.ha is dropped. A non-empty list stays refused.
- F11: design-machine.md section 20.9 and step 10 describe the new fields.

Behaviour change 8 (F8): an old control agent with scope.entities and no outputs now has has_outputs true, and the default on_timeout is cancel, not continue. Only on_timeout has an effect: the integration does not read has_outputs. A timed-out invocation from HA now cancels the turn of such an agent.

Deploy notes:
- F5: after the first save in the new form, a rollback needs a restore of the database backup. The old app cannot load the new form, and the old monitor reads the new baseline format as a wrong set. It would then send a false scope-grew notification for each agent.
- F10: the monitor takes a new baseline with no report at the first check after the upgrade. Growth while the app was stopped for the upgrade is never reported. This occurs once.

Deploy note (F2, P4): before the release, check the live sub-agents for a parent at control with a services list and outputs, and a child with outputs and no services list. Such a child fails each invocation with exceeds_parent after the upgrade, until TASK-248.2.
GET /ha/api/services follows read_service_permitted (F4). The docs in design-machine.md section 5.9 now say so. The F4 undo refusal points to /permissions, but the HA edits there are off until TASK-248.3. So today the operator cannot take back such a grant in the UI.

2026-12-25 backlog review at 6339f742. Criterion 1: agents/definition.py and test_agent_definition.py. Criterion 2: test_ha_permissions_matrix.py. Criterion 5: test_tool_scope.py and test_machine_ha.py. Criterion 3: the conversion and the new form are tested, but no code of the app reads or writes agent.toml [core] since TASK-255.4. Criterion 4: agents/bounds.py still holds the rule, but no test covers it since TASK-255.3 removed the sub-agent tools.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The permission model is live. Overtaken parts, unchecked: no code reads agent.toml [core] since TASK-255.4 (criterion 3), and nothing makes an app sub-agent since TASK-255.3 (criterion 4). TASK-255.3 tracks the removal of the unused sub-agent code.
<!-- SECTION:FINAL_SUMMARY:END -->
