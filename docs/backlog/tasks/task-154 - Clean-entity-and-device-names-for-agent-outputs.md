---
id: TASK-154
title: Clean entity and device names for agent outputs
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 17:42'
updated_date: '2026-12-04 18:02'
labels:
  - integration
  - outputs
dependencies: []
priority: high
ordinal: 197000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agent output entity IDs come out like sensor.utility_room_utility_room_climate_fusion_utility_room_absolute_humidity: HA adds the area, the device name repeats the room ('Utility Room Climate Fusion'), and the output name repeats it again ('Utility Room Absolute Humidity'). Agents follow the old habit of putting the room in every name. HA's current convention: the area is shown and used for entity IDs, so a device name should not start with its area, and an entity name should not repeat the device name. Make hagent produce clean names regardless of how an agent words them, and give agents the convention.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The integration strips a leading area name from a managed device's name (e.g. device 'Utility Room Climate Fusion' in area Utility Room shows as 'Climate Fusion'), and a leading device name or area name from an output's entity name (e.g. 'Utility Room Absolute Humidity' -> 'Absolute Humidity'), case-insensitive, whole words, never leaving an empty name
- [x] #2 New entities get IDs like sensor.utility_room_climate_fusion_absolute_humidity
- [x] #3 Existing hagent output entities whose entity_id still equals the old auto-generated ID are renamed once to the clean ID (history follows the rename in HA); entities the user renamed are left alone; the change is logged
- [x] #4 The outputs and managed-devices skill/docs tell agents the convention: device name without the room, output name without room or device
- [x] #5 Tests in the integration (name cleaning, the one-time rename, user-renamed entities kept) and docs
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. runtime.py: add clean_name(name, prefixes) (case-insensitive, whole words, repeated, never empty). Add managed_device_name (strip the area of the device: its HA area, else the suggested area) and output_name (strip the area, the raw/clean/user device name). Use them in _sync_devices and in HagentOutputEntity.name/device_info.
2. HA 2026.10/11 builds the entity ID from area + device + entity name (entity_registry._async_generate_entity_id, parts AREA, PARENT_DEVICE, DEVICE, ENTITY). The clean names give sensor.<area>_<device>_<output>.
3. One-time rename in the runtime after _sync_devices: for each registered output entity without the registry option hagent.names_cleaned, compare entity_id with the old auto ID (slug of area + raw device name + raw output name). If equal, regenerate with HA's async_regenerate_entity_id (object_id_base = clean name) and rename via async_update_entity; log it. Set the option in all cases.
4. Tests: tests/ (pytest-hacc, end-to-end entity IDs) and tests_ha2611 (runtime, rename, user rename kept, run once). Update existing expectations.
5. Skill text in app/src/hagent_app/code/skills, docs/api.md, docs/link.md if it describes names, changes/TASK-154.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented clean_name, managed_device_name and output_name in runtime.py; HagentOutputEntity.name and device_info use them. HA 2026.10.4 and 2026.11.1 build an entity ID from area + (parent device for child devices only) + device + entity name; the area counts only when HA assigned it, so only an HA-assigned area is stripped from a device name. A suggested area that HA lacks stays in the device name, and the output name then loses it. One-time rename: _clean_output_ids runs after the dispatcher signal (a registry options update writes the state of a live entity at once, eager, and that write took the place of the write with the app context). It compares entity_id with slug(area + raw device + raw output); on a match it renames to async_get_available_entity_id(area + device (name_by_user or clean) + clean output); always sets option hagent.names_cleaned. Tests: tests/test_names.py (old IDs made by HA itself with cleaning off, rename, user ID kept, once only), tests_ha2611/test_devices.py (same against 2026.11.1). Docs: hagent-outputs skill, docs/link.md, docs/api.md, changes/TASK-154.md. Integration tests 108 + 21 pass; typecheck-integration clean.

Follow-up: whole-word match now needs a space or a separator after the prefix ("Bedroom's lamp" stays). Added a restart test (entry unload, restored placeholder at the old ID, set-up again): the rename works and HA removes the placeholder (entity_registry cleanup of restored states on a rename, in 2026.10 and 2026.11). The app does not rewrite references to a renamed entity (tools/registry.py only reloads its registry snapshot on entity_registry_updated), so agent configs, automations and dashboards that name an old output ID need a manual update. Integration tests 111 + 21 pass; typecheck-integration clean.

Lead: review should-fixes (WARNING rename log, keep old ID when the clean ID is taken, two skill sentences) fixed with a test. Live check before deploy: no automation, dashboard, config entry or agent references a hagent output entity ID.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The integration strips a leading area name from managed device names and a leading area/device name from output entity names; existing auto-generated IDs are renamed once (user renames and taken clean IDs kept, each logged at WARNING); the skill teaches the convention. Verified by integration tests on HA 2026.10/2026.11 that reproduce the live IDs, and a review.
<!-- SECTION:FINAL_SUMMARY:END -->
