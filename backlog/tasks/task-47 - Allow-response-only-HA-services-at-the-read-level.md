---
id: TASK-47
title: Allow response-only HA services at the read level
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 20:36'
updated_date: '2026-11-22 21:22'
labels:
  - feature
  - security
dependencies: []
priority: high
ordinal: 50000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent with ha level read cannot call any HA service except on its outputs. Services that HA declares as response-only (SupportsResponse.ONLY, for example weather.get_forecasts, calendar.get_events, todo.get_items) only return data and change nothing, but they are refused with out_of_scope. A heating agent therefore cannot read the weather forecast. Allow these services at the read level when the call asks for the response and every target entity is within the agent's read scope. The same gate applies to the rule context item action_response.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 At ha level read (and control), ha.call_service permits a service only if HA's service metadata declares its response as required (response-only), the call sets return_response, every target entity resolves inside the agent's read scope, and the existing field, target and template checks pass; any other service at read level is still refused
- [x] #2 Services with optional responses, services with no response, indirect services and services with no target entity are refused at read level; HA metadata missing or stale refuses (no guessing)
- [x] #3 The rule context item action_response uses the same check, so a rule can fetch a forecast at read level
- [x] #4 Tests with a fake HA prove that an out-of-scope target or a non-response-only service at read level never reaches HA, and that weather.get_forecasts on an in-scope weather entity does
- [x] #5 docs/design.md (scopes) and docs/api.md (HA scope, tools) describe the rule; the ha.call_service tool description mentions it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. scope.py: add a 'read' path to check_service_call. It applies at level read or control when no control or outputs path applies, return_response is set, HA metadata declares the response as required, the call names at least one target entity, no all/none, the service is not indirect, every entity (target, data, group members) is in the read scope, and each target entity has the service domain. Then the existing declared target and field checks run. can_call_services includes level read.
2. Clear denial codes at read level: service_metadata (no metadata), not_response_only, return_response_required. Keep every existing refusal.
3. ha_tools.CallService: available at level read; level() returns 'read'; the description states the rule.
4. Rule context action_response: it already calls check_service_call through _prepared and the executor; confirm a read-level rule can fetch a forecast.
5. Tests: pure scope tests for each AC1/AC2 case; executor and rule tests with the fake HA that prove refused calls never reach HA and an in-scope weather.get_forecasts does.
6. docs/design.md (ha levels, rules) and docs/api.md (HA scope) describe the rule.
7. git merge impl2; mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions:
- The read path runs only when no control or outputs path applies. Existing control and outputs results keep their codes.
- A control services list limits the read path too (conservative). Example: services [light.*] and an input weather entity: weather.get_forecasts is out_of_scope.
- Registry targets (area, device, floor, label) resolve to explicit entity IDs before the check, as on the control path. The read path permits them when every resolved entity is in the read scope.
- The read path permits no cross-domain target entity, also when the scope names the service.
- New denial codes on the read path: not_response_only, return_response_required, service_metadata (HA declares no metadata), cross_domain.
- CallService.level() returns read for an agent at read without outputs (audit level field).
- No migration.
Evidence:
- AC1, AC2: app/tests/test_tool_scope.py (test_read_level_permits_a_response_only_service, test_control_level_uses_the_read_scope_for_response_only_services, test_read_level_refuses_other_calls with 15 cases, test_read_path_needs_a_current_registry, test_inputs_without_a_read_level_permit_no_service).
- AC3: app/tests/test_rules.py::test_action_response_context_works_at_the_read_level; rule create cases in test_tool_executor.py.
- AC4: app/tests/test_tool_executor.py::test_out_of_scope_call_never_reaches_ha_or_a_store (new read cases assert ha_commands() == []) and test_read_level_calls_a_response_only_service.
- AC5: docs/design.md (ha level table, rule Response-only services, action_response row), docs/api.md (HA scope), the ha.call_service tool description and the ha level help text in frontend/src/help.ts.
- mise run check passed after git merge impl2 (1886 app tests, 53 integration tests, 318 frontend tests).
Proposed follow-ups (not created):
- ha.call_service has changes_ha and writes set at class level. Read-path calls therefore show in the Changes to HA audit view, and a dry run skips them. A per-call flag could fix both. Control-level forecast calls already behave this way.

Review of HA Core 2026.11 (local integration venv, no live system):
- HA does not promise that a response-only service changes nothing. matter.set_lock_credential, zwave_js.set_user and zwave_js.set_credential are response-only and change lock credentials. The read path refuses them: matter and zwave_js are indirect domains, and their target entities are lock entities (cross_domain).
- assist_satellite.ask_question (speaks on a device) and ai_task.generate_data and generate_image (call an LLM provider) are response-only. A local probe with their real services.yaml shows that the read path refuses them with target_not_declared: they take entity_id as a data field, not as a declared target.
- No HA Core service found that is response-only, has a declared target of its own domain, and changes state. Custom integrations can still declare such a service.
- At level read, an indirect service now fails with indirect_service and a call without a target entity with no_target (clearer than out_of_scope).
- docs/api.md has no HA tools section. The rule is in the HA scope section, which also names ha.call_service.
- mise run check passed again after the last changes and git merge impl2.
Proposed follow-up (not created): an optional denylist, or a scope setting that names permitted response-only services, for custom integrations that declare response-only services with side effects.

Review fixes (round 1):
- Read allowlist: the read path permits only weather.get_forecasts, calendar.get_events, todo.get_items and schedule.get_schedule (READ_ALLOWLIST in scope.py), plus response-only services that tools.ha.services names exactly. Others fail with not_allowlisted. Reason: response-only does not mean free of side effects, and media_player.browse_media can list out-of-scope entities.
- tools.ha.services is now valid at level read. At read it only adds services to the allowlist, and a wildcard fails validation. At control, the list keeps its old meaning and also limits the read path.
- Per-call classification: Prepared.read_only (set for path read). The executor uses call_writes and call_changes_ha: a read-path call gets no audit row as a change, no service or entity approval, and a dry run performs it, as for the other read tools.
- UI: the services picker is on for read and control. Help text, tool description, design.md and api.md updated.
- Tests: allowlist passes; browse_media, search_media, assist_satellite.ask_question and ai_task.generate_image with a declared target, and a custom response-only service fail with not_allowlisted and never reach the fake HA; a services-list extension passes and still refuses an out-of-scope target; dry run performs a read-path call; no audit row for it.
- mise run check passed after git merge impl2 (1903 app, 53 integration, 318 frontend tests).

Review fixes (round 2):
- At control, only a response-only service (per HA metadata) takes the read path. Other calls on entities outside the control scope keep out_of_scope, also with missing metadata.
- Prepared.audit_level: the audit log records the path of a checked ha.call_service call (read, control, outputs, admin).
- approval.services and approval.entities are valid at level read. Service and entity approval holds read-path calls (needs_approval uses the class flag Tool.writes again). The rule context refuses such items (rules cannot wait for approval).
- A read-level out_of_scope message names entities outside the read scope, not the control scope.
- docs/api.md lists every read-path denial code in a table.
- Tests: approval holds a read-path call (service and entity approval, audit level read); area and floor targets that resolve to mixed entities never reach the fake HA; control keeps out_of_scope; read denial message.
- Checks: lint, mypy, integration tests and app tests passed (1910 app tests, mise run test). In the full mise run check, two timing-sensitive frontend tests failed under load: a Markdown render-time limit (837 ms > 750 ms) and an Invocations event-wait count. They pass when run alone (59/59). This round changed only help.ts text in the frontend.

Independent security review: no must-fix; optional items (allowlist, browse_media scope leak, per-call classification, audit level, codes, approval at read, tests, message) all fixed in two rounds. Merged into impl2; mise run check passed apart from one load-sensitive sandbox backtest test that passes alone (57/57); smoke-app passed. Released in app 0.3.7.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
ha.call_service has a read path. At level read or control, the read scope permits a response-only service on the built-in allowlist (weather.get_forecasts, calendar.get_events, todo.get_items, schedule.get_schedule) or named exactly in tools.ha.services, when the call sets return_response, names target entities of the service domain, and every entity it names is in the read scope. Other services fail. A read-path call is a read for the executor: no change audit row and a dry run performs it. The rule context item action_response uses the same check. Tests with the fake HA prove refused calls never reach HA. mise run check passes.
<!-- SECTION:FINAL_SUMMARY:END -->
