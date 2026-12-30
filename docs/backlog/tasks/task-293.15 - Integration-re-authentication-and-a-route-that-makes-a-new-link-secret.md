---
id: TASK-293.15
title: 'Integration: re-authentication, and a route that makes a new link secret'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 20:33'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 532000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: an operator who changed the link secret or restored with `--new-identity`.

Today: `components/integration/custom_components/hagent/link.py` tries again each 60 s for ever. The only signs are the error text on the connectivity sensor and one log line. `config_flow.py` has no re-authentication step. The app side has no way to make a new secret but to delete the file `link_secret` and restart (`link/secret.py`).

Size: small.

Source: code review of 2026-12-30, feature S15. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A refused secret starts the re-authentication flow of HA, and the step takes the new secret.
- [x] #2 A route of the app makes a new secret and closes the open link connections.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "integ"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Settings > System has the button 'New secret…'. A new secret closes each link at once, and Home Assistant asks for it with its normal repair step. The repair writes only an unchanged entry. Another installation at the address changes nothing in Home Assistant: the person removes the entry and adds hagent again. Three reviews by a model of another company. The new step was not tried by hand in a real Home Assistant. On main in ae41ec74.
<!-- SECTION:FINAL_SUMMARY:END -->
