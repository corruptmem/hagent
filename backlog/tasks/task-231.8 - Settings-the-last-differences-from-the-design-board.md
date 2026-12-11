---
id: TASK-231.8
title: 'Settings: the last differences from the design board'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-11 21:01'
updated_date: '2026-12-11 23:49'
labels:
  - frontend
  - settings
dependencies: []
parent_task_id: TASK-231
ordinal: 339000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part A) found small gaps between Settings.dc.html and the app. Each card header of the board has a '?' button; the app has none on Credit warning, Models, Repository, Database and Troubleshooting. The Prices table of Pricing shows read-first text rows on the board; the app shows input boxes in each row. Added chips of allowed and decision models have an indigo tint on the board. A set provider key shows its save time ('Saved 3 days ago'); the API returns no save time today. The allowed-models input says 'Add a model or pattern, then Enter'.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each card of the Settings pages has the '?' button of the board, except Memory (recorded decision)
- [x] #2 Prices rows show as text and open in place for edit, as the job models table does (test)
- [x] #3 Added model chips have the indigo tint of the board; built-in chips stay grey with the lock
- [x] #4 A set key shows the time of its save; the API returns it and docs/api.md says so (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add short help texts for Credit warning, Models, Repository and Troubleshooting to SETTINGS_SECTIONS in help.ts. Pass them and the existing Database intro to SettingCard. Memory stays without help.
2. Prices: show each stored row as text (mono numbers, 'By lifetime' as '5m 18.75 · 1h 30.00') with an edit and a remove icon. An edit opens the row in place as inputs. A new row opens in edit mode. The card Save of the board stays.
3. ModelSet: give the removable chips a modifier class with the primary tint. Built-in chips stay grey with the lock. The allowed-models placeholder gets ', then Enter'.
4. App: SettingsService keeps the updated_at of each api_key row (the existing column; no migration touches key rows, so the time is the real save time). settings_view returns keys.<provider>.saved_at, null unless the source is settings. docs/api.md defines it. UI shows 'Saved <relative time>'.
5. Tests: help buttons, read-first price rows, saved_at in the app and the UI. Run touched tests, ruff, mypy, npm run check at the end.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built in commit 40c1d890.
- Help: SETTINGS_SECTIONS has new intros for Credit warning, Models, Repository and Troubleshooting. The Database card now shows its existing intro. Memory has no help, as decided.
- Prices: a stored row shows text (mono numbers, '5m 18.75 · 1h 30'). The edit icon opens the row in place as inputs; the check icon closes it. A new row opens in edit mode. The board keeps one card Save, so the card Save stays. Remove stays on each row.
- Chips: removable chips have the class set-chip-added (primary tint). Built-in chips stay grey with the lock. The allowed-models placeholder is 'Add a model or pattern, then Enter'.
- Key save time: app_settings.updated_at of an api_key row is already the save time. No migration writes key rows, so the column is correct for old keys too. SettingsService keeps it in memory (load, set, delete, reset). GET api/settings returns keys.<provider>.saved_at, null unless the source is settings. So keys saved before this change also show their real time; the lead expected no time for them. docs/api.md defines the field.
- Tests: app/tests/test_settings.py (saved_at on PUT, restart, new save, delete, environment key). Settings.test.tsx (save time, read-first price rows, help buttons on the five cards).
- Shots: briefs/build-231.8-9-shots/settings-*.

2026-12-11 lead: merged into main (local, not pushed). Accepted the builder's choice: old keys show the real save time from app_settings.updated_at (no migration writes api_key rows).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Settings match the board: '?' buttons on the remaining cards, read-first price rows that edit in place, tinted added model chips, and the save time of each key (saved_at from app_settings.updated_at). Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
