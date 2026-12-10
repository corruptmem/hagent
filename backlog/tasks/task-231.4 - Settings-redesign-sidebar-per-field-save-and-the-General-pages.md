---
id: TASK-231.4
title: 'Settings redesign: sidebar, per-field save and the General pages'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-10 04:39'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Split frontend/src/screens/Settings.tsx into frontend/src/screens/settings/: the shell with the sidebar, the page registry, shared form parts, one file for each page.
2. Routes: /settings/<scope>/<page>. /settings opens General > Appearance. The old /settings?tab=<scope> opens the first page of the scope. Update the links of the chat and of System health.
3. Sidebar from the scopes of the API: General, then each agent type. The current sections of each agent type move unchanged to pages (Budget, Models, Knowledge, Prompts, Workspaces, Sandbox, Retention), so that TASK-231.5 can rebuild each page in place. Phone: a page selector.
4. Field parts: SettingCard, and SettingField with its own Save and Revert to default. No 'Default:' line on the screen.
5. General pages: Appearance, Providers (keys, credit warning), Pricing (prices, model labels), Notifications (notification targets), System (Memory, Database, Troubleshooting).
6. App: GET api/ha/users marks the users that a person entity links. A new read-only route lists the notify services. The UI offers only linked people and services.
7. Remove from the UI: prompt cache table, overrides and routing, output limits, budget of calls of no agent, settings history. The API and the options stay. A test proves that the option values still apply.
8. Tests, help texts, README, docs/api.md, CHANGELOG fragment, screenshots, report.
<!-- SECTION:PLAN:END -->
