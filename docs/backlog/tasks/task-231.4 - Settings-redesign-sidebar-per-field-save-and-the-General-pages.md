---
id: TASK-231.4
title: 'Settings redesign: sidebar, per-field save and the General pages'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-25 21:07'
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
- [x] #1 The sidebar shows the categories in the design order; each page has a stable URL
- [x] #2 Per-field Save and Revert to default work for each field that saves itself (test)
- [x] #3 Notification targets add and remove people and notify services; system users are not offered (test)
- [x] #4 The prompt cache page, output limits and settings history are gone from the UI; their config settings still work (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Split frontend/src/screens/Settings.tsx into frontend/src/screens/settings/: the shell with the sidebar, the page registry, shared form parts, one file for each page.
2. Routes: /settings/<scope>/<page>. /settings opens General > Appearance. The old /settings?tab=<scope> opens the first page of the scope. Update the links of the chat and of System health.
3. Sidebar from the scopes of the API: General, then each agent type. The current sections of each agent type move unchanged to pages (Budget, Models, Prompts, Retention), so that TASK-231.5 can rebuild each page in place. Phone: a page selector.
4. Field parts: SettingCard, and SettingField with its own Save and Revert to default. No 'Default:' line on the screen.
5. General pages: Appearance, Providers (keys, credit warning), Pricing (prices, model labels), Notifications (notification targets), System (Memory, Database, Troubleshooting).
6. App: GET api/ha/users marks the users that a person entity links. A new read-only route lists the notify services. The UI offers only linked people and services.
7. Remove from the UI: prompt cache table, overrides and routing, output limits, budget of calls of no agent, settings history. The API and the options stay. A test proves that the option values still apply.
8. Tests, help texts, README, docs/api.md, CHANGELOG fragment, screenshots, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch ui-settings, commit cee6b922. The task stays In Progress.

Evidence:
- AC 1: Settings.test.tsx, 'settings sidebar': the order of the categories and pages, the URL of each page and the redirects of the old URLs.
- AC 2: Settings.test.tsx, 'fields that save themselves': Save and Revert to default of each of the five number fields, and the memory guard that keeps its other field.
- AC 3: Settings.test.tsx, 'notification targets'. test_ha_catalog.py: test_users_marks_the_users_of_a_person, test_notify_services_lists_only_direct_services.
- AC 4: Settings.test.tsx, 'has no field for the settings without a UI, and no save sends them'. test_settings.py: test_settings_without_ui_come_from_the_options.

Decisions:
- The category order is the order of the API and of the board: General, Pipeline, Code, Machine.
- The search offers only users that a person entity links.
- The pages of the agent types hold the old sections. TASK-231.5 rebuilds them. The embedding model is on their Knowledge page.
- Model labels are on the Pricing page. No board shows them.

Open: the schema of hagent/config.yaml does not list the settings that left the UI. On an HA app install, only the API can change them.

Fix round after the review, commit 4eedc231. The task stays In Progress.
- S1: the docs/design.md change is in the commit.
- S3: findScope is removed.
- N1, N2: Notifications shows one error when HA gives no people or no notify services. 'Unknown user' shows only when HA gave the full user list.
- N3: a row in Prices or Model labels that the card cannot save blocks Save. The reason shows beside Save.
- N4: two lifetimes fit in 'By lifetime' at 1440 px (measured in a browser). The help text uses the column name.
- N5: the URL of the Knowledge page stays when the harness descriptors do not load. The page opens after they load (test).
- npm run check passes: 734 tests.

Open: S2. The HA app schema has no option for the provider routing, the two output limits and the cache lifetime overrides. The operator decides.

2026-12-10: merged into main (7a171a43). Full check green except one flaky test from TASK-210.16 (race in the test, fixed 2d7da5f0). Open: operator decision on HA app schema lines for the config-only settings (review S2). Not deployed.

2026-12-25 backlog review at 6339f742. All criteria were checked. Settings.test.tsx, test_settings.py and test_ha_catalog.py pass. The open question about the HA app schema has no object now: TASK-255.6 removed the HA app packaging.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Settings has a sidebar, stable page addresses and a Save for each field. The tests of the settings screens and of the settings API prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
