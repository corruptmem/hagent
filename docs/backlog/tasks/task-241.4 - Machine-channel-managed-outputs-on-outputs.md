---
id: TASK-241.4
title: 'Machine channel: managed outputs on /outputs'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-12 18:40'
updated_date: '2026-12-25 21:08'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 353000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
docs/design-machine.md section 5.3 describes /outputs (declare outputs and devices, publish values, with the output rules of design section 11). The channel does not have it: LATER_PATHS in app/src/hagent_app/machine/channel.py refuses /outputs with not_supported (TASK-210.4). The code-agent runner (TASK-241.1) and every machine agent that publishes values need it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Tests cover each route, each refusal and that a machine agent cannot change an output of another agent
- [x] #2 LATER_PATHS no longer lists /outputs; section 5.3 matches the code
- [x] #3 The channel serves every request of design-machine.md section 5.3, with the rules of the outputs store: own outputs only, guardrails.max_outputs, the value rate limit, the 1 MiB bound and managed devices
- [x] #4 A value that a machine agent publishes shows on its HA entity through the link
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add machine/output_routes.py on top of OutputsComponent (the store of the self tools and output.set), not a copy.
2. Wire it: ChannelServices.outputs, MachineComponent.outputs, app.py binds the component. Empty LATER_PATHS.
3. Map the store codes to the codes of design-machine 4.2 and 5.3. Add outputs_too_large (413) and device_in_use (409) to the channel status table.
4. Route texts for GET /self. Tests for each route, each refusal and the scope between agents.
5. Update design-machine 5.3 and 4.2. Check the calls of the runner against the routes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built /outputs on the machine channel (app/src/hagent_app/machine/output_routes.py). The routes call OutputsComponent: create, update, delete, set_values, link_outputs, link_devices. So max_outputs, the outputs allowlist, the 120-in-60 s bound, the 1 MiB link bound and device_in_use come from the same code as for a code agent.
PUT normalises the body with OutputSpec or DeviceSpec before the store compares it. A PUT with the same spec changes nothing and publishes no event. A parallel create (key_in_use) becomes an update.
Code mapping: unknown_output, not_owner -> not_found; invalid_value, invalid_spec, fixed_field, unknown_device -> bad_request; limit_reached, not_allowed -> scope_denied; rate_limited (retry_after 60), outputs_too_large (413), device_in_use (409) keep their codes. Section 5.3 lists them.
value_at in the POST answer is the time of the write, also for a confirmation. The runner uses it as the at of output.set.
Design fix: the device spec is name, suggested_area, model (DeviceSpec, agent.toml, runner), not name, area. Section 5.3 now says so. The runner needed no change.
LATER_PATHS is empty. test_machine_channel tests the 501 mechanism with a patched prefix.
Open: design-machine section 13 names an output write record with a trace ID and span ID. The output history has no trace columns. Not in this task.
Tests: app/tests/test_machine_outputs.py (19 tests). Touched tests, structure tests, ruff, ruff format and strict mypy on the changed files pass.

Review fix: limit_reached and not_allowed now map to bad_request, not scope_denied. Section 5.3 keeps the codes of the output tools. The message names the limit.
Added test_link.py::test_a_machine_agent_value_reaches_the_snapshot: a PUT and a POST on the channel of a machine agent give a link snapshot with the value. The link has no harness gate on outputs.
Added value tests: a list, an object, a long text, NaN, inf and a text for a number store nothing.
The default agent instructions may now name /outputs: test_machine_channel_index no longer refuses it.
Own writes: the machine path has no own-write tracker. The route makes an HA context ID for each write, but no tracker knows it. A machine agent that subscribes to its own output entity sees its own write as a state change.

Review fixes 2 (M1, L1, N1):
M1: POST /outputs/<key>/value and POST /outputs/values answer with context_id, the HA context ID of the write. The runner adds it to the own writes of the repository that wrote it (Transport.own, one set per child). A second repository in the same machine sees the change as external. _record of the testing switch returns the context ID of its record write; after a refused write it returns a random ID. Sections 5.3, 20.3, 20.5, 20.6 and 20.10 say so.
L1: added POST /outputs/values ({values, attributes}). It maps to one set_values call: one bad value, an unknown key or rate_limited stores nothing. The runner uses it for output.set and for the outputs of a result. The one-key route stays (the testing record uses it).
L2: kept bad_request for limit_reached and not_allowed.
N1: StoreError has an optional retry_after. The rate check sets the real wait. The route gives it in whole seconds (at least 1), or 60 when the store gives none.
Tests: test_machine_outputs.py (context_id, many values, bad many-values bodies, rate bound, real retry_after, scope), test_runner.py (one write for output.set, key mapping, own write per repository, record context ID), test_machine_runner.py.

2026-12-25 backlog review at 6339f742. Criteria 1 and 3: test_machine_outputs.py. Criterion 2: LATER_PATHS is empty and section 5.3 describes the routes. Criterion 4: a_value_reaches_the_link, the output tests of the integration, and the live check of 2026-12-18 in TASK-253. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The channel serves /outputs with the rules of the outputs store. Tests on both sides of the link prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
