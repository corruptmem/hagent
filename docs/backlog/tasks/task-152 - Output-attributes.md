---
id: TASK-152
title: Output attributes
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 15:58'
updated_date: '2026-12-04 16:26'
labels:
  - app
  - integration
  - outputs
dependencies: []
priority: medium
ordinal: 195000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent output is a plain sensor or binary_sensor value. Agents that want to qualify a value (status, uncertainty, source, last input time) create extra entities for it, which clutters HA (Climate Fusion had 60 such entities). Let an agent attach a small set of attributes to an output value, written together with the value, so HA shows them as state attributes of the one entity.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 output.set accepts optional attributes per key: a flat JSON object, bounded (count, key format, value types string/number/bool/null, total size), validated in both modes
- [x] #2 The integration exposes them as extra state attributes of the output entity; a value write without attributes keeps or clears them by a documented rule
- [x] #3 Output history and the Outputs tab show the attributes; the hagent client and docs describe them
- [x] #4 Link protocol revision bumped compatibly (old integration ignores attributes, old app sends none)
- [x] #5 Tests cover validation, the link, the integration entity attributes and history
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. outputs/spec.py: attribute bounds and check_attributes (max 16 names, name [a-z][a-z0-9_]{0,31}, scalar values, text <=255 chars, 2 KiB JSON in total, reserved HA names refused).
2. Migration (timestamp): nullable column attributes on managed_outputs and output_writes. Old releases ignore it.
3. store/component/history: attributes are part of the value. A write without attributes clears them. A change of value or attributes is a change; same value and same attributes is a confirmation. History rows keep the attributes.
4. output.set: optional attributes {key: {name: value}}; each key must also be in values. Shadow recorded calls carry the attributes. Code result outputs stay value-only (they clear attributes).
5. Link revision 9: output field attributes (object). The link size check counts the attributes at their actual size; a write with attributes past the bound fails.
6. Integration: HagentOutputEntity.extra_state_attributes from the snapshot, filtered defensively; old app sends none.
7. Frontend Outputs tab: show the attributes of the current value and of history writes.
8. Docs (api.md, link.md, design), client regen, template lock, changes/TASK-152.md, tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-152.
- Rule: the attributes are part of the value. A write without attributes clears them. The same value with other attributes is a change (rate bound, new value_at and context_id, snapshot). The value compares by Python equality (as before TASK-152), so 21.0 -> 21 is a confirmation. The attributes compare as canonical JSON, so {"a": 1} -> {"a": true} is a change.
- Bounds (outputs/spec.py check_attributes): 16 names, [a-z][a-z0-9_]{0,31}, text <=255 chars / finite number / bool / null, <=2048 bytes JSON in the link encoding. Reserved HA names refused in the app and dropped again in the integration (HA lets extra_state_attributes override options, state_class and others).
- Migration 20261204160223_output_attributes: nullable attributes column on managed_outputs and output_writes. Old releases name their columns, so no revert file.
- Link revision 9: output field attributes. Integration HagentOutputEntity.extra_state_attributes filters it; missing field = none. The link value room stays 1600 bytes per output. The spec size check counts the current attributes at their actual size. set_values checks the link size with the new attributes and refuses with outputs_too_large; a write without attributes never fails on size. 500 plain outputs (guardrails.max_outputs bound) still fit.
- Recorded writes (record_own) carry attributes in the shadow row arguments and in the shadow history; last_outputs returns (value, attributes).
- Result outputs and rule writes carry no attributes, so they clear them (documented in api.md and design-code-first.md, test test_values_without_attributes_clear_them).
- Frontend: one short attribute line under the value in the table, card and history (Attributes.tsx).
- Client and template lock regenerated.
Tests: app touched tests 840 passed; integration tests 94 + tests_ha2611 20 passed; typecheck-integration and mypy clean; frontend outputs vitest 13 passed.

Follow-up: reworded the output.set text so the generated client docstring keeps '[outputs] of agent.toml' on one line (test_code_declarations); added a frontend test for history attributes. Extra touched tests run: migration_1440, settings_reset, code_required_outputs, code_turn_tools, rules, peers, turns, code_declarations: all pass. Prompt identity and history entries use allowlists, so attributes do not reach agent-visible text.

Review fixes: same_write compares the value by equality (int/float regression); VALUE_ROOM_BYTES back to 1600 with a write-time attribute size check. Tests: 21.0 then 21 confirmation (live and recorded), 1 -> true attribute change (recorded), attributes past the link bound fail at write, 500 plain outputs create and update. Touched tests (output_attributes, code_shadow, outputs, link, code_declarations): 353 passed.

Lead: review should-fix 1 (value comparison) and 2 (link size room) fixed exactly as proposed, with tests; merged.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
output.set takes optional per-key attributes (bounded, reserved HA names refused), stored with the value, sent in link revision 9 and shown as entity attributes and in the Outputs tab; values compare as before, attributes as JSON; attribute size checked at write time. Verified by test_output_attributes, integration and frontend tests, a review and the fix tests.
<!-- SECTION:FINAL_SUMMARY:END -->
