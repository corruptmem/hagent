---
id: TASK-154
title: Clean entity and device names for agent outputs
status: To Do
assignee: []
created_date: '2026-12-04 17:42'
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
- [ ] #1 The integration strips a leading area name from a managed device's name (e.g. device 'Utility Room Climate Fusion' in area Utility Room shows as 'Climate Fusion'), and a leading device name or area name from an output's entity name (e.g. 'Utility Room Absolute Humidity' -> 'Absolute Humidity'), case-insensitive, whole words, never leaving an empty name
- [ ] #2 New entities get IDs like sensor.utility_room_climate_fusion_absolute_humidity
- [ ] #3 Existing hagent output entities whose entity_id still equals the old auto-generated ID are renamed once to the clean ID (history follows the rename in HA); entities the user renamed are left alone; the change is logged
- [ ] #4 The outputs and managed-devices skill/docs tell agents the convention: device name without the room, output name without room or device
- [ ] #5 Tests in the integration (name cleaning, the one-time rename, user-renamed entities kept) and docs
<!-- AC:END -->
