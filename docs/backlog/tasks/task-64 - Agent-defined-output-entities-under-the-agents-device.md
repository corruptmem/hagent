---
id: TASK-64
title: Agent-defined output entities under the agent's device
status: Done
assignee:
  - '@claude'
created_date: '2026-11-26 01:36'
updated_date: '2026-11-26 04:08'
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

11. Review round: fix M1, M2, L1 to L4 and N1 to N3 with tests; drop the HA restore of output entities (L2, replaces the restore in step 7); fix the wall-clock dependency of the upgrade review test; answer the scheduler question in the notes.

12. Re-review round (review64b): R1 a rate_limited rule write ends the invocation as error rate_limited, with no next handler and no fallback, and counts in the rule statistics; R2 a create/update bound on the link size of the outputs, a snapshot flag outputs_withheld that makes the output entities unavailable and shows on the status sensor, one log line for each change of state; R3 count only committed writes and forget idle agents; R4 note; R5 update returns the row from the transaction; R6 measure only the outputs list and encode each agent once in the hello fit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead note (TASK-65 prep): store last_confirmed next to each value; set it on each write and on an unchanged value (no HA state change, no link push). The spec is stored as JSON, so new optional fields need no migration. The spec model stays strict (unknown keys fail): TASK-65 adds its optional fields to the model. Freshness and checks are not part of TASK-64.

Implementation (branch task-64, migration 1380, link protocol 1 revision 2):
- App: new package outputs/ (spec, store, OutputsComponent with the routes GET and DELETE api/agents/{id}/outputs). Kind output in self.list/create/update/delete. New tool output.set (group self, changes_ha, audited, dry run stops it). Rule writes {output, value} go through output.set; the static check, the backtest and the shadow run use its authorize step. Guardrail guardrails.max_outputs (default 100, at most 500). Agent delete deletes the outputs.
- Link: protocol stays 1, because the shipped integration closes the link on any other number. hello gets revision 2, and each agent snapshot gets the complete outputs list with values. An output change sends the agent snapshot again. A confirmation sends nothing.
- Own writes: output.set makes a ULID context ID and gives it to the scheduler call observer; the integration writes the state with that context.
- Integration: sensor and binary_sensor entities under the agent device, unique ID <agent>_output_<key>, unavailable while the link is down, removal when an output leaves the list (also after a reconnect). A snapshot without outputs changes no output entity. After a hello of revision 2, the integration keeps the last output list of the agent. No HA restore (review round, L2).
- UI: managed outputs table with delete on the Pipeline screen; max_outputs field with help text; output.set as an approval ref.
- Docs: ADR docs/decisions/2026-11-26-let-agents-define-their-own-output-entities.md, link.md, link-messages.json, design.md (sections 7, 7.1, 8, 11, 13.1), api.md, app/README.md. Scratchpad skill skills/hagent-outputs/SKILL.md (outside the repo).
Decisions (conservative): key and platform are fixed after create; outputs have no on/off state (self.set_enabled returns not_supported); sub-agents and agents with concurrency parallel cannot create outputs (checked at create only); has_outputs and the on_timeout default still count only definition outputs; output.set is audited as a change; approval refs output, output.* and output.set map to the self group; the spec model stays strict (TASK-65 adds optional fields to it).
Limits: a value that the link delivers after an outage longer than the own-write TTL (60 s) arrives as external; the value reset on a spec change is not tracked as an own write. The new tool and the changed self tool descriptions change the tool definitions, so each agent with self starts one new epoch at its first turn after the deploy.
Fixed in the review round: test_handlers.py::test_reviews_after_the_upgrade_follow_the_convention failed about 1 run in 4 under load (wall-clock dependency, see below). Pre-existing, not caused here: a standalone import of hagent_app.skills.store hits a circular import also on c27c012.
Validation (review round, after git merge impl2): mise run check passed (ruff, mypy app 309 files, integration mypy 15 files, integration tests 50 + 10, frontend 397 tests, app 2618 passed, 5 skipped).

AC evidence:
#1 app/tests/test_outputs.py (create, update, fixed_field, delete), integration/tests/test_outputs.py::test_outputs_appear_under_the_agent_device and test_outputs_update_with_the_app_context_and_go_away (unique ID <agent>_output_<key>), app/tests/test_turns.py::test_output_changes_go_into_the_history_as_update_entries.
#2 test_output_set_stores_changed_and_confirmed_values, test_output_set_never_writes_the_output_of_another_agent, test_tool_executor.py output.set cases (unknown_output for a foreign key, no store call, no change event), test_manage_item_tools_cannot_touch_managed_outputs; the entity has no HA service.
#3 test_an_active_rule_writes_a_managed_output, test_a_rule_cannot_name_an_unknown_output, test_a_rule_write_that_needs_approval_fails, test_a_backtest_checks_output_writes_and_stores_nothing, test_a_shadow_rule_never_writes_a_managed_output, test_a_dry_run_of_output_set_stores_nothing.
#4 The app store meets it: values in managed_outputs (migration 1380), and each snapshot reads them from the database (test_link.py output tests). The integration has no HA restore any more (review L2). Integration test_outputs_take_the_app_value_after_an_ha_restart, test_a_snapshot_without_outputs_keeps_the_last_values and test_outputs_are_unavailable_while_the_link_is_down.
#5 test_the_definition_limit_and_the_key_checks, test_a_bad_spec_fails (also Cc/Cf characters, unknown device classes, options over 4096 bytes), test_the_spec_kinds_and_their_values (large ints), test_value_changes_have_a_rate_bound_for_each_agent, test_output_set_reports_the_rate_bound, out-of-scope cases in test_tool_executor.py.
#6 test_link.py::test_hello_keeps_protocol_1_and_adds_revision_2, test_a_failed_output_read_leaves_the_outputs_field_out, test_a_too_large_snapshot_goes_without_its_outputs, test_a_too_large_hello_leaves_out_the_outputs_of_the_largest_agents; integration test_an_app_of_revision_1_keeps_the_output_entities; integration create, update, delete and restore tests; docs updated. Note for review: the bump is the revision (1 to 2), not the protocol number, because an old integration closes the link on another protocol number.

Review round (findings in the reviewer scratchpad, 2 medium, 4 low, 3 nit):
- M1: on an output read failure, the snapshot has no outputs field (None means no field). The integration of revision 2 keeps the last output list, so the entities keep their values and stay available.
- M2: options at most 4096 bytes (UTF-8) for each output. The link sends an agent snapshot over 1 MiB without outputs, and leaves out outputs of the largest agents while a hello is over 16 MiB. It logs an error in each case. Options still go in every snapshot: the integration needs the complete list, and a spec-change-only form needs a cache on both sides and a link change. The bounds make that unnecessary now.
- L1: a number has at most 255 characters; an int past the float range is invalid_value, not an internal error.
- L2: no HA restore for output entities. Before its first value, an output is unknown.
- L3: documented in the ADR (Limits): a reconnect, a name/unit/icon change and a value reset arrive as external changes.
- L4: each agent changes at most 120 values in 60 s (output.set and rule writes together). A write past the bound fails with rate_limited and stores nothing. A confirmation does not count. The bound is in memory, per app process, and resets on restart. The bound counts a change before the transaction commits, so a failed write uses up quota (acceptable).
- N1: name, unit and options refuse Unicode classes Cc and Cf (unicodedata check, not a regex).
- N2: device_class must be in the HA Core 2026.10 list of the platform. A unit/device_class pair that HA does not expect still only gives an HA warning (documented in api.md).
- N3: an update with the same spec writes nothing and publishes no event.
- Flaky test: the fake scheduler clock ran behind the real clock, so APScheduler fired an overdue wake-up job by itself, in parallel with the manual fire. The test now pauses APScheduler, waits until the agent is idle, and finds the wake-up by its due time. 24 of 24 runs passed with 8 in parallel.
- Production question (can the scheduler arm the same past wake-up date again and again?): no. _wake_trigger arms max(last fallback + interval, now). _fire_wake, _on_result and _missed_at_runtime set the last fallback to now before they arm again, and _fire_wake does it before the submit, so a review that does not end does not matter. Only EVENT_JOB_MISSED has a listener (scheduler/component.py:424); a max-instances skip arms nothing. _submit returns after router.submit and does not wait for the end. The loop in the test came from a fixed fake clock behind the real clock: each re-arm gave the same past date.
- Skill text (scratchpad skills/hagent-outputs/SKILL.md) updated: options size, Cc/Cf, device classes, rate bound, external changes.
- Possible follow-up: a rule write that fails with rate_limited is a rule failure, so the pipeline goes on to the next handler or the fallback. A rule on a fast sensor past the bound can therefore start agent turns. Coalescing and budgets limit them, but a rule could treat rate_limited as a stop.

Re-review round (review64b: 1 medium, 3 low, 3 nit):
- R1 (lead decision): a rule write to a managed output that gets rate_limited raises RateLimitedWrite. The rule stage returns final=True (also after earlier writes of the rule). The router ends the invocation with status error, error code rate_limited and no path. The next handler and the fallback do not run. The rule statistics record the error. The automatic rollback does not count the invocation, because it has no path. Test: test_a_rate_limited_rule_write_ends_the_invocation (bound 0: first write; bound 1: second of two writes; no turn, the second rule never matched).
- R2: self.create and self.update fail with outputs_too_large when the link list of the agent's outputs can pass 1 MiB. The check counts each value at 1600 bytes, so no later value write passes it. The default limit (100 outputs, 4096 bytes of options each) fits. The snapshot gets outputs_withheld: true when the app leaves out outputs for their size (snapshot or hello). The integration keeps the entities, shows them unavailable, and adds outputs_withheld to the status sensor attributes. The app logs one error when an agent goes into this state and one info line when it comes out. Tests: test_outputs_that_do_not_fit_the_link_fail_at_create, test_a_too_large_snapshot_goes_without_its_outputs, integration test_withheld_outputs_show_unavailable_and_a_status_attribute.
- R3: the rate check stays in the transaction; the count happens after the commit, on the database worker thread. Each count drops agents with no change inside the window. Test: test_a_failed_write_uses_no_quota_and_idle_agents_go.
- R4: the production answer is in the notes of the first review round (Production question: no loop; _wake_trigger arms max(last fallback + interval, now)). No new test.
- R5: update returns the row from its transaction. Test: test_an_update_with_the_same_spec_after_a_delete_is_not_found.
- R6: the snapshot measures only the outputs list (a large last result no longer hides small outputs). _fit_hello encodes each agent once and sums the sizes. Tests in test_link.py. The sender still encodes the snapshot once more (not cached).
- Docs: api.md (outputs_too_large, rate_limited rule writes), link.md (outputs_withheld), design.md, ADR. link-messages.json is an example fixture and has no schema, so it is unchanged.
- Not done: the reviewer's optional notice to the agent about rate_limited rule invocations in the next fallback _pipeline. Possible follow-up.
Validation: mise run check passed (lint, mypy app 309 files and integration 15 files, integration tests 51 + 10, frontend 397, app 2623 passed, 5 skipped).

Re-review round, after the advisor check: the hello fit now logs the real agent size. The link.md bullet names outputs_withheld. The scratchpad skill skills/hagent-outputs/SKILL.md (outside the repo) has three new lines: rule writes past the bound end the invocation, outputs_too_large, withheld outputs show unavailable. Consumers of the new error result: on_failure applies only to fallback results, so it does not apply; retry.py retries only provider HTTP errors; the scheduler marks a scheduled run with an error code as refused (scheduler/store.py finish_run). Nothing turns the agent off or retries. The agent status in HA shows error after such an invocation. mise run check passed again (app 2623 passed, 5 skipped; integration 51 + 10; frontend 397; both type checks).

Lead: two review rounds (first: 2 medium, 4 low, 3 nit; re-review: 1 medium, 2 low, 3 nit) fixed; merged (9b58516); full check (2623 app, 61 integration, 397 frontend), smoke test, and the upgrade test of migrations 1370+1380 on a copy of the live database passed. App 0.4.9 deployed 2026-11-26 04:08; integration 0.3.0 copied to /config/custom_components (old copy at /root/hagent-integration.old); HA restart pending the user's OK.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Agents now define their own HA output entities (managed outputs) with the self tools (kind output) and set them with output.set or rule writes {output, value}. The app stores spec, value, value_at and last_confirmed (migration 1380), enforces guardrails.max_outputs (default 100) and resolves every key for the invocation agent only. The link keeps protocol 1 and adds revision 2: each agent snapshot carries the complete output list with values and an app-made HA context ID. The integration creates read-only sensor and binary_sensor entities under the agent device without HA restore (the app holds the value), unavailable while the link is down. The Pipeline screen lists outputs and deletes one. ADR, link.md, design.md, api.md and a scratchpad skill describe it. First review round: no outputs field on a read failure (the integration keeps the last list), spec bounds (options 4096 bytes, Cc/Cf, HA device classes, numbers of at most 255 characters), a per-agent rate bound of 120 changes in 60 s, no event for an unchanged spec, ADR limits, and a fix for the wall-clock dependency of the upgrade review test. Second review round: a rate_limited rule write ends the invocation with error rate_limited, with no next handler, no fallback turn and no rollback count; create and update fail with outputs_too_large when the outputs cannot fit the 1 MiB link bound; outputs left out for size carry outputs_withheld, and HA shows them unavailable with a status sensor attribute; one log line for each change of that state; the rate bound counts only committed changes and forgets idle agents; update reads its row in the transaction; the link measures only the outputs list. Verified with mise run check (app 2623 passed, integration 51 + 10, frontend 397, both type checks).
<!-- SECTION:FINAL_SUMMARY:END -->
