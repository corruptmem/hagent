---
id: TASK-83
title: Agents declare their own input entities
status: To Do
assignee: []
created_date: '2026-12-01 00:25'
labels:
  - code-first
  - integration
dependencies: []
priority: high
ordinal: 125000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-12-01: an agent can define its own input entities in HA, for example comfort report buttons for the heating controller, instead of relying on helpers that a person makes by hand. A code agent declares inputs in agent.toml (kinds: button, select, number, text, switch; name, options or range, icon, device). The integration creates them on the agent's device, like the output entities. A press or a change starts an invocation of the agent's code with the input ID, the new value and the user who acted, and the value stays readable by the code. The outputs allowlist (max count, key patterns, platforms) also bounds inputs. Removing a declaration removes the entity. Shadow mode: inputs still work (they are the person's input, not the agent's write).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An input declared in agent.toml appears in HA on the agent's device after the next reload point, and disappears when the declaration is removed
- [ ] #2 A button press, a select or number change, a text change and a switch toggle each start one invocation with the input ID, the value and the user ID; a test covers each kind
- [ ] #3 The guardrails on outputs (count, key patterns, platforms) also bound inputs, and a test proves a declaration over the limit is refused with an error turn
- [ ] #4 Input entities keep their entity IDs across app restarts and agent reloads
- [ ] #5 docs/link.md, docs/api.md and the design describe the declarations and the invocation payload
<!-- AC:END -->
