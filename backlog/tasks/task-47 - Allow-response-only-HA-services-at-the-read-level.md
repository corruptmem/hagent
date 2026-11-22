---
id: TASK-47
title: Allow response-only HA services at the read level
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 20:36'
updated_date: '2026-11-22 20:38'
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
- [ ] #1 At ha level read (and control), ha.call_service permits a service only if HA's service metadata declares its response as required (response-only), the call sets return_response, every target entity resolves inside the agent's read scope, and the existing field, target and template checks pass; any other service at read level is still refused
- [ ] #2 Services with optional responses, services with no response, indirect services and services with no target entity are refused at read level; HA metadata missing or stale refuses (no guessing)
- [ ] #3 The rule context item action_response uses the same check, so a rule can fetch a forecast at read level
- [ ] #4 Tests with a fake HA prove that an out-of-scope target or a non-response-only service at read level never reaches HA, and that weather.get_forecasts on an in-scope weather entity does
- [ ] #5 docs/design.md (scopes) and docs/api.md (HA scope, tools) describe the rule; the ha.call_service tool description mentions it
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
