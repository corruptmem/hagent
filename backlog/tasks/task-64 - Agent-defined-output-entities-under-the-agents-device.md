---
id: TASK-64
title: Agent-defined output entities under the agent's device
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-26 01:36'
updated_date: '2026-11-26 02:28'
labels:
  - app
  - integration
  - link
dependencies: []
ordinal: 75000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
User request (2026-11-26): agents should be able to define their own output entities, which the hagent integration creates under the HA device of that agent, instead of the user creating input_number / input_text helpers by hand. First use: the Occupancy agent, with one entity for the room and one for the zone of each person and pet (today a single 'Room / Zone' text).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent creates, updates and deletes its own output entities with self tools (kind output: key, name, platform sensor or binary_sensor, unit, device_class, state_class, options for an enum sensor, icon). They appear under the agent's device through the link, with stable unique IDs; changes publish update entries like schedules
- [x] #2 The agent sets their values with one tool (output.set, several values per call); its own managed outputs are always in scope; no other agent or service can write them; other agents can read them as normal HA entities
- [x] #3 Rules and handlers can write managed outputs in writes, with the same validation; backtests and shadow runs never write them
- [x] #4 Values persist in the app and are restored after an app or HA restart; an entity shows unavailable while the link is down
- [x] #5 Guardrails: a definition limit on the number of managed outputs (default 100), name and key validation, and the scope check; tests prove an out-of-scope or foreign write never reaches HA
- [x] #6 Link protocol version bump with backwards compatibility; integration tests for create, update, delete and restore; docs (link.md, design, api, ADR)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1380_managed_outputs.sql: table managed_outputs (generated item ID, agent ID, key, spec as JSON, value, value_at, last_confirmed, context ID, times; unique agent+key).
2. New package app/src/hagent_app/outputs: strict OutputSpec (key, name, platform sensor|binary_sensor, unit, device_class, state_class, options, icon), value checks, store, OutputsComponent (state store for the kind output, set_values, user delete, cleanup on agent delete, change events on topic outputs), API GET/DELETE api/agents/{id}/outputs.
3. self tools: kind output in self.list/create/update/delete (platform and key are fixed after create; sub-agents refused; limit guardrails.max_outputs, default 100). New tool output.set (group self): several values per call, keys resolve against the invocation agent only; dry run stops it.
4. Rules: WriteSpec gets an output form (output + value template). Live stage, static check and dry-run evaluator (backtests, shadow) all use output.set authorize; only the live stage runs it.
5. Prompt: kind output in the state list, so definition changes create update entries; values stay out.
6. Link: keep protocol 1 (old integrations close on another number), add hello.revision 2 and the agent snapshot field outputs (complete list with values). Each value write carries an app-made HA context ID; the own-write tracker knows it, so the owning agent does not wake itself.
7. Integration: dynamic sensor/binary_sensor entities under the agent device, unique ID {agent}_output_{key}, RestoreSensor/RestoreEntity, unavailable while the link is down, removal of outputs not in the list; tests in tests/ and both type checks.
8. Frontend: managed outputs table with delete on the Pipeline screen; guardrail field and help text.
9. Docs: ADR, link.md, link-messages.json, design.md, api.md; scratchpad skill skills/hagent-outputs/SKILL.md.
10. Merge impl2, mise run check, notes, final summary.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead note (TASK-65 prep): store last_confirmed next to each value; set it on each write and on an unchanged value (no HA state change, no link push). The spec is stored as JSON, so new optional fields need no migration. The spec model stays strict (unknown keys fail): TASK-65 adds its optional fields to the model. Freshness and checks are not part of TASK-64.

Implementation (branch task-64, migration 1380, link protocol 1 revision 2):
- App: new package outputs/ (spec, store, OutputsComponent with the routes GET and DELETE api/agents/{id}/outputs). Kind output in self.list/create/update/delete. New tool output.set (group self, changes_ha, audited, dry run stops it). Rule writes {output, value} go through output.set; the static check, the backtest and the shadow run use its authorize step. Guardrail guardrails.max_outputs (default 100, at most 500). Agent delete deletes the outputs.
- Link: protocol stays 1, because the shipped integration closes the link on any other number. hello gets revision 2, and each agent snapshot gets the complete outputs list with values. An output change sends the agent snapshot again. A confirmation sends nothing.
- Own writes: output.set makes a ULID context ID and gives it to the scheduler call observer; the integration writes the state with that context.
- Integration: sensor and binary_sensor entities under the agent device, unique ID <agent>_output_<key>, RestoreSensor/RestoreEntity, unavailable while the link is down, removal when an output leaves the list (also after a reconnect). A snapshot without outputs (revision 1 app) changes no output entity.
- UI: managed outputs table with delete on the Pipeline screen; max_outputs field with help text; output.set as an approval ref.
- Docs: ADR docs/decisions/2026-11-26-let-agents-define-their-own-output-entities.md, link.md, link-messages.json, design.md (sections 7, 7.1, 8, 11, 13.1), api.md, app/README.md. Scratchpad skill skills/hagent-outputs/SKILL.md (outside the repo).
Decisions (conservative): key and platform are fixed after create; outputs have no on/off state (self.set_enabled returns not_supported); sub-agents and agents with concurrency parallel cannot create outputs (checked at create only); has_outputs and the on_timeout default still count only definition outputs; output.set is audited as a change; approval refs output, output.* and output.set map to the self group; the spec model stays strict (TASK-65 adds optional fields to it).
Limits: a value that the link delivers after an outage longer than the own-write TTL (60 s) arrives as external; the value reset on a spec change is not tracked as an own write. The new tool and the changed self tool descriptions change the tool definitions, so each agent with self starts one new epoch at its first turn after the deploy.
Pre-existing, not caused here: test_handlers.py::test_reviews_after_the_upgrade_follow_the_convention fails about 1 run in 6 also on a clean impl2 copy (timing). A standalone import of hagent_app.skills.store hits a circular import also on c27c012.
Validation: mise run check passed (ruff, mypy app 309 files, integration mypy HA 2026.11.1, integration tests 49 + 10, frontend 397 tests, app 2602 passed).

AC evidence:
#1 app/tests/test_outputs.py (create, update, fixed_field, delete), integration/tests/test_outputs.py::test_outputs_appear_under_the_agent_device and test_outputs_update_with_the_app_context_and_go_away (unique ID <agent>_output_<key>), app/tests/test_turns.py::test_output_changes_go_into_the_history_as_update_entries.
#2 test_output_set_stores_changed_and_confirmed_values, test_output_set_never_writes_the_output_of_another_agent, test_tool_executor.py output.set cases (unknown_output for a foreign key, no store call, no change event), test_manage_item_tools_cannot_touch_managed_outputs; the entity has no HA service.
#3 test_an_active_rule_writes_a_managed_output, test_a_rule_cannot_name_an_unknown_output, test_a_rule_write_that_needs_approval_fails, test_a_backtest_checks_output_writes_and_stores_nothing, test_a_shadow_rule_never_writes_a_managed_output, test_a_dry_run_of_output_set_stores_nothing.
#4 values in managed_outputs (migration 1380), snapshot read from the database (test_link.py output tests); integration test_outputs_restore_their_last_state_after_an_ha_restart and test_outputs_are_unavailable_while_the_link_is_down.
#5 test_the_definition_limit_and_the_key_checks, test_a_bad_spec_fails, out-of-scope cases in test_tool_executor.py.
#6 test_link.py::test_hello_keeps_protocol_1_and_adds_revision_2 and test_an_app_of_revision_1_keeps_the_output_entities; integration create, update, delete and restore tests; docs updated. Note for review: the bump is the revision (1 to 2), not the protocol number, because an old integration closes the link on another protocol number.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Agents now define their own HA output entities (managed outputs) with the self tools (kind output) and set them with output.set or rule writes {output, value}. The app stores spec, value, value_at and last_confirmed (migration 1380), enforces guardrails.max_outputs (default 100) and resolves every key for the invocation agent only. The link keeps protocol 1 and adds revision 2: each agent snapshot carries the complete output list with values and an app-made HA context ID. The integration creates read-only sensor and binary_sensor entities under the agent device with RestoreSensor/RestoreEntity, unavailable while the link is down. The Pipeline screen lists outputs and deletes one. ADR, link.md, design.md, api.md and a scratchpad skill describe it. Verified with mise run check (app 2602 passed, integration 49 + 10, frontend 397, both type checks).
<!-- SECTION:FINAL_SUMMARY:END -->
