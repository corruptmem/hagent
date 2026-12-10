---
id: TASK-231.4
title: 'Settings redesign: sidebar, per-field save and the General pages'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-10 04:34'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-231
ordinal: 317000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild Settings with a sidebar of categories. General has Appearance (first), Providers, Pricing, Notifications and System. Each field that saves itself has its own Save and a 'Revert to default' button; a card without such fields has one Save; there are no 'Default: …' lines. Notifications has 'Notification targets': search to add people and notify services; system users are not offered. System has Memory (labels 'Reserved memory (MiB)' and 'Memory pressure limit (%)', no intro line), Database and Troubleshooting; the settings history is removed. The prompt cache page and the output limit fields leave the UI and stay config-file settings. The design is the board 'Settings – General' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The sidebar shows the categories in the design order; each page has a stable URL
- [ ] #2 Per-field Save and Revert to default work for each field that saves itself (test)
- [ ] #3 Notification targets add and remove people and notify services; system users are not offered (test)
- [ ] #4 The prompt cache page, output limits and settings history are gone from the UI; their config settings still work (test)
<!-- AC:END -->
