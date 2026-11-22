---
id: TASK-47
title: Allow response-only HA services at the read level
status: To Do
assignee: []
created_date: '2026-11-22 20:36'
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
