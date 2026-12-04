---
id: TASK-152
title: Output attributes
status: To Do
assignee: []
created_date: '2026-12-04 15:58'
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
- [ ] #1 output.set accepts optional attributes per key: a flat JSON object, bounded (count, key format, value types string/number/bool/null, total size), validated in both modes
- [ ] #2 The integration exposes them as extra state attributes of the output entity; a value write without attributes keeps or clears them by a documented rule
- [ ] #3 Output history and the Outputs tab show the attributes; the hagent client and docs describe them
- [ ] #4 Link protocol revision bumped compatibly (old integration ignores attributes, old app sends none)
- [ ] #5 Tests cover validation, the link, the integration entity attributes and history
<!-- AC:END -->
