---
id: TASK-83
title: Agents declare their own input entities
status: Done
assignee:
  - '@claude'
created_date: '2026-12-01 00:25'
updated_date: '2026-12-01 09:46'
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
- [x] #1 An input declared in agent.toml appears in HA on the agent's device after the next reload point, and disappears when the declaration is removed
- [x] #2 A button press, a select or number change, a text change and a switch toggle each start one invocation with the input ID, the value and the user ID; a test covers each kind
- [x] #3 The guardrails on outputs (count, key patterns, platforms) also bound inputs, and a test proves a declaration over the limit is refused with an error turn
- [x] #4 Input entities keep their entity IDs across app restarts and agent reloads
- [x] #5 docs/link.md, docs/api.md and the design describe the declarations and the invocation payload
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. app: hagent_app/inputs (InputSpec union on platform button/select/number/text/switch, value check, table code_input_values, InputsComponent: link form, set value, values for invocation data, change event topic inputs).
2. agent_toml: [inputs.<key>] section (added last); Declarations.inputs; declarations.py checks count (outputs + inputs <= guardrails.max_outputs), allowlist (keys, platforms) and link size; apply diff lines, value reset/delete, change event.
3. Guardrails.output_platforms accepts the input platforms.
4. Router source input, invocation kind input; invocation data gets inputs (current values) everywhere it is built; client InputInvocation.
5. Link revision 4: snapshot field inputs (also for shadow agents; [] for agents with none; left out on read failure); command input (app checks key and value, stores, submits, answers at once). Documented exception to the admin rule.
6. Integration: button/select/number/text platforms and input switches; unique ID <agent>_input_<key>; removal of gone and stale input entities; context user ID to the link.
7. Tests app + integration (each kind), docs (link.md, api.md, design-code-first), CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in commit b3c69a5 on branch task-83. mise run check passes.

Design decisions:
- Specs: the inputs come from [inputs] in agent.toml. The last valid declarations (code_declarations) hold the specs. The new table code_input_values (migration 1495) holds only the values, the time, the user ID and the context ID.
- Migration number: 1495, not 1490. TASK-66.9 uses 1490. Check for a collision again at merge time.
- Guardrails: guardrails.max_outputs counts outputs and inputs together. output_keys and output_platforms also bound inputs (output_platforms now accepts button, select, number, text and switch). The link size of the inputs has a bound (MAX_OUTPUTS_BYTES). A refused declaration starts an error turn.
- Admin rule exception: any HA user who may use an input entity can change it. The integration sends the user ID. The app checks the value again and never trusts the integration. link.md and the design document this.
- Link revision 4: the snapshot field inputs and the command input. An integration of an older revision ignores the field.
- Invocation: kind input, data.input = {id, platform, value, user_id, context_id, at}. The router drops a data.input from any other source, so an invoke cannot forge it. Each invocation carries data.inputs (the current values; buttons have no value).
- Text inputs take no pattern: HA Core would run the pattern of untrusted agent code.
- Entity IDs stay fixed: unique ID <agent>_input_<key>. The integration removes the entity of a removed declaration. It keeps the entities when a snapshot has no inputs field.
- test_invocation.py passes no inputs (data.inputs is {} there). code.test_invoke and python.run pass the current values.
- The client wheel hash in envs/template/uv.lock changed because the client types changed.

Review fixes (review of b3c69a5..365e941):
- Merged impl2 into task-83. The CHANGELOG keeps one Unreleased section. Migration 1495 stays: the runner applies each missing version below the highest.
- S1: the input entity raises HomeAssistantError when the router refuses the invocation at once (status error or cancelled, for example agent_off or queue_full). Tests in tests/ and tests_ha2611/. docs/link.md, command input, step 4, says what HA shows.
- S2: TextSpec.initial passes SafeText. Test: a control or format character in initial fails the file.
- S3: tests_ha2611/test_inputs.py calls each input kind directly against HA Core 2026.11.1: properties, the sent value and context, and both refusal paths.
- N1: check_value catches OverflowError (invalid_value). Link test with 10**400.
- N2: the app refuses a platform change of an input key (fixed_field), as it does for outputs. Test.
- N3: docs/link.md says that HA Core writes the button state before the command, so a refused press still changes it.
- N4: a new input entity seeds value_at from its first snapshot. After an HA restart, the first state has no old context. Test.
- N6: the disabled-agent link test also deletes the agent and asserts that code_input_values has no row.
- N12: the CHANGELOG says that the app owns data.input for each source.
- mypy on the HA Core 2026.11.1 environment, run by typecheck-integration, also checks the new tests_ha2611 test.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. Agents declare inputs (button, select, number, text, switch) in agent.toml [inputs]; the integration creates them on the agent device (link revision 4); a press or change starts an input invocation. Bounded by the output guardrails; refused presses raise an HA error. Non-admin users may use inputs.
<!-- SECTION:FINAL_SUMMARY:END -->
