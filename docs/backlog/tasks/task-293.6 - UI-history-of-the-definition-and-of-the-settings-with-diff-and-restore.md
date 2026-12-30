---
id: TASK-293.6
title: 'UI: history of the definition and of the settings, with diff and restore'
status: Done
assignee: []
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 23:02'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 523000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: the operator after a bad edit, or after an approved scope request of an agent, who wants to see what changed and go back.

Today: the API has `GET .../versions`, `GET .../diff` and `POST .../versions/{n}/restore` (`docs/api.md`). The web client has no restore call, and the versions query serves only the text "Saved ... version N" in `components/web/src/harnesses/machine/panels/BriefPanel.tsx`. The panel "versions" shows machine snapshots. The settings have the same gap: `GET api/settings/history` and its restore route have no caller in the UI.

Size: medium (one panel and one client call; the routes exist).

Source: code review of 2026-12-30, feature S6. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The agent screen lists the definition versions with time, cause and person.
- [x] #2 Two versions show as a diff of fields, with permissions marked.
- [x] #3 Restore asks for a confirmation that names each permission that comes back.
- [x] #4 Settings > History lists the settings changes and restores one.
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The chat panel /history lists the versions of the definition, compares two of them and restores one. The confirmation names each permission that comes back and that goes away. Settings > History does the same for the settings. A restore refuses when something changed since the person looked. On main in 74a3f102.
<!-- SECTION:FINAL_SUMMARY:END -->
