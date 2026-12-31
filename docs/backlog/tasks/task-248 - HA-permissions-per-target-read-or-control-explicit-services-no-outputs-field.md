---
id: TASK-248
title: >-
  HA permissions: per-target read or control, explicit services, no outputs
  field
status: Done
assignee:
  - '@claude'
created_date: '2026-12-13 20:44'
updated_date: '2026-12-31 02:57'
labels:
  - security
  - machine
  - code-first
  - frontend
dependencies: []
priority: high
type: feature
ordinal: 362000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-13. Today tools.ha has one level (none, read, control, admin) for one scope, the definition field outputs grants control on single entities around the level, and an empty services list means any ordinary service. So a request for control of 4 entities raises control over the whole scope (for example all entities), the field outputs is a side door with a confusing name (managed outputs are something else), and the first approved service silently removes all others. New model: tools.ha.read and tools.ha.control, each a scope (all, entities, devices, areas, floors, labels, domains); control implies read; services is {any: true} or {any: false, allow: [...]}, where any never covers indirect services (script.turn_on, automation.trigger and the like); admin is a separate flag. A service call needs an allowed service and targets in control (in read for response-only services). The field outputs goes: its entities become control.entities. inputs stays (it feeds the rules stage) and stays readable. Sub-agents: child read within parent read plus control, child control within parent control, child services within parent services. Old definitions convert on load with identical behaviour (read: level read scope; control: level control scope; outputs into control.entities; empty services list into any true); new saves use the new form; agent.toml [core] of code agents follows. Harness requests (ha_scope) map read, control and services directly and drop level. Design references: docs/design.md (tools, scope), app/src/hagent_app/tools/scope.py, docs/design-machine.md section 5.10, frontend/src/harnesses/machine/haAccess.ts.
<!-- SECTION:DESCRIPTION:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-25 backlog review at 6339f742. TASK-248.2, TASK-248.3 and TASK-248.4 are Done. TASK-248.1 is open.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
All subtasks are done.
<!-- SECTION:FINAL_SUMMARY:END -->
