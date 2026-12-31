---
id: TASK-253
title: 'Output attributes: any JSON value, HA size bounds'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-18 01:07'
updated_date: '2026-12-31 02:57'
labels:
  - app
  - integration
  - outputs
dependencies: []
ordinal: 372000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-152 limits output attributes to scalar values, 16 names, 32-character names, 255-character texts and 2048 bytes. Agents want lists and objects as attribute values. Allow each JSON value (nested lists and objects) and raise the size bounds to the maximum that HA supports: the recorder stores at most 16384 bytes of attributes per state (MAX_STATE_ATTRS_BYTES), and orjson accepts 64-bit integers and a nesting depth below 255.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 output.set and POST /outputs accept each JSON value as an attribute value: text, finite number in the orjson integer range, bool, null, list and object, at any depth up to a documented bound
- [x] #2 The size bounds are the HA maximum: total attribute JSON at most 16384 bytes less a documented room for the attributes that HA sets; no per-text or count bound below that
- [x] #3 The integration keeps list and object values; link revision 17 documents the change
- [ ] #4 The Outputs tab shows list and object values as short JSON
- [x] #5 Docs (api.md, link.md, design), client regen and a changes fragment
- [x] #6 Tests cover nested values, non-finite nested floats, out-of-range ints, the depth bound, the size bound and the integration
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. spec.py: recursive JSON value check (finite floats, orjson int range, depth 240, text keys); drop count/name-length/text-length bounds; size 16384-1024 bytes compact JSON.
2. output.set: attribute values JsonValue; description; regen client and template lock.
3. Integration: keep lists/objects, drop values json_bytes cannot encode, no count cap.
4. Link revision 17 (no new field); link.md, fixture, api.md.
5. Frontend: compact JSON for lists/objects, cut long values.
6. Tests, changes fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch output-json-attributes. HA bounds checked in the integration venv: recorder MAX_STATE_ATTRS_BYTES 16384 (options not recorded), orjson ints -2^63..2^64-1, orjson depth < 255. App bound 15360 bytes (1024 reserved for friendly_name, unit, device_class, state_class, icon). machine-agent runner recorded_value keeps its own 2048-byte bound (JSON texts for data/target), so a new image still works with an older app; not changed. mise run check: all parts pass (app 8232, integration 133+21, machine-agent 335, frontend 1183), mypy clean.

Follow-up: HA reserve raised to 2048 bytes (worst case of friendly_name/unit/device_class/state_class/icon is about 1010 bytes; test checks it), so the app bound is 14336 bytes. output.set schema uses Any (no $ref). Integration encodes each value 6 levels deep to match HA messages. Machine runner recorded_value bound raised from 2048 to 14336; machine image version 10. mise run check: all pass (app 8233, integration 133+21, machine-agent 335, frontend 1183).

Merged b6a09f41, pushed. Deployed to the VM 2026-12-18 01:54 UTC (rollback image localhost/hagent:rollback-pre253, data copy /var/lib/hagent.bak-253); running app reports link revision 17 and bound 14336, link reconnected, no errors. The first build was OOM-killed (VM now has 3.7 GiB): moved 718 MB of tarballs from tmpfs /tmp to /var/tmp/from-tmp-20261218, then the build passed. Machine image 10 built in ~/image10 on the VM (fingerprint 5a5a1b4c...); not put into any machine yet. Open: live HA integration copy (needs an HA restart) so HA keeps list/object values; update of the Occupancy machine to image 10 (only changes the testing-output bound).

2026-12-18 02:05 UTC: copied the main integration into HA /config/custom_components/hagent (backup /config/hagent-integration.bak-253) and restarted HA 2026.12.2. HA now shows the nested Occupancy attributes (sensor.kitchen_occupancy_dwell anna_pct etc.). Live app local_hagent 0.6.0 started; VM link reconnected. Open: Occupancy machine to image 10 (optional).

2026-12-25 backlog review at 6339f742. Criteria 1, 2 and 6: test_output_attributes.py. Criterion 3: test_outputs.py of the integration and docs/link.md, revision 17. Criterion 5: api.md, link.md, test_client_library.py and the fragment. Criterion 4 is not true now: the Outputs tab went with the code harness (TASK-255.4), and the /outputs panel shows no attributes.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Live since link revision 17. Criterion 4 is void and unchecked: the Outputs tab went with the code harness (TASK-255.4).
<!-- SECTION:FINAL_SUMMARY:END -->
