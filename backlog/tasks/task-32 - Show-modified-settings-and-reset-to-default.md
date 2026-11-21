---
id: TASK-32
title: Show modified settings and reset to default
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:24'
updated_date: '2026-11-21 23:17'
labels:
  - frontend
  - app
dependencies: []
references:
  - frontend/src/screens/Settings.tsx
  - frontend/src/components/DefinitionForm.tsx
  - docs/api.md
priority: medium
type: feature
ordinal: 35000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person cannot see which settings differ from their defaults, and cannot return a setting or an agent to its default in one action.

This task marks every setting that differs from its default, and adds reset actions: one setting, a section, all installation settings, and an agent definition back to its built-in default (for the admin agent) or to the defaults of a new agent (`GET api/agents/defaults`).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Every field on the settings screen and in the agent definition form shows a visual mark when its value differs from its default, and the help text shows the default value
- [x] #2 Each marked field has a reset action that sets the default value; each section has a reset action for all its fields
- [x] #3 The settings screen has a "Reset all settings" action; it does not delete API keys unless the person also selects that option
- [x] #4 An agent has a "Reset to default" action: the admin agent returns to its built-in default definition; another agent returns to the defaults of a new agent but keeps its name, its private store and its rules unless the person selects otherwise
- [x] #5 Every reset asks for confirmation, shows what will change, and creates a normal new version (agents) or settings change (installation), so that the person can undo it with a version restore
- [x] #6 The management API returns the default of each installation setting and can reset one setting, many settings or an agent; docs/api.md describes it
- [x] #7 The marks and reset actions work with the keyboard and at phone width
- [x] #8 Tests cover the modified marks, each reset level, the API key option, the admin agent reset and the undo through a version restore; tests do not need a live HA
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end settings: return the approvals option section as the approvals default. Add POST api/settings/reset (named settings or all, optional api_keys that deletes only keys stored in the settings, preview flag that returns before and after). One-setting and many-setting reset also work through PATCH with null.
2. Back end agents: migration 1002 adds agents.builtin_definition (nullable). create_agent takes an optional built-in definition (task-31.3 uses it). agent_json exposes builtin: true/false and the default definition for the marks. POST api/agents/{id}/reset with keep options and preview: target = built-in definition, else the new-agent defaults with the settings budget; keep name, shared knowledge attachments by default; the private store stays attached. Saves a normal edit version (base_version check), so a version restore undoes it.
3. Settings history (if the lead confirms): snapshot table in the same 1002 migration, list and restore routes.
4. Front end: generic modified mark in Field through a defaults context (mark, Default: text in help, keyboard reset button), FormSection with a section reset. Move the settings screen onto Field. Reset all dialog with the API key option. Agent Reset to default dialog with diff preview and keep options.
5. Tests: Python API tests for each reset level, API key option, built-in agent reset, undo by version restore. Vitest for marks, section reset, reset all, agent reset, keyboard.
6. Docs: docs/api.md routes, frontend/README.md on how a new field gets the mark. Merge impl2, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Back end done. Settings: POST api/settings/reset (named or all settings, api_keys option, preview), app_settings_history (migration 1002) with GET api/settings/history and POST api/settings/history/{entry_id}/restore. Every settings and key change records the actor and time; no row holds a key value; a restore never changes keys. The approvals default is now the approvals option section.
Agents: agents.builtin_definition (migration 1002) holds a built-in definition. store.create_agent(..., builtin=...) and store.set_builtin_definition() set it. task-31.3 (admin agent) uses this mechanism. GET api/agents/{id}/defaults and POST api/agents/{id}/reset (keep name/knowledge, preview, base_version). A reset saves a normal edit version, so a version restore undoes it. Rules turn-off is a UI option through the rule state route (lead decision).

Frontend: generic mark in Field and Checkbox through DefaultsProvider (components/defaults.tsx, defaultsContext.ts); FormSection replaces fieldset and gives the section reset. Each reset opens a dialog that lists each change. frontend/README.md section 'Defaults and reset' explains how a new field gets the mark. After the impl2 merge, the new models.review field (task-30 era) got the mark with no extra code.
Decisions: (1) Agent reset keeps budget.daily_usd null, so the agent follows the settings default budget; GET api/agents/defaults still fills in the value for a new agent. (2) Reset all keeps API keys and the embedding model unless the person selects each option. (3) The approvals section lost its 'Use the app option' button: the section reset does the same and goes through the history. (4) The rules option runs in the UI after the reset (POST rule state off per active rule); it is not atomic with the reset.
Evidence: mise run check passes after git merge impl2 (ruff, mypy, 1184 pytest, integration tests, 147 vitest). New tests: app/tests/test_settings_reset.py (11), app/tests/test_agents_reset.py (8), frontend defaults.test.tsx (6), AgentReset.test.tsx (4), SettingsReset.test.tsx (9). Phone width: Playwright at 375 px against a local app with no HA: document scrollWidth 375 on the settings screen and the agent editor; the field reset opened with focus plus Enter; screenshots of the marks and the three dialogs looked correct. A first run found that a long JSON default text made the agent page 537 px wide; fixed with overflow-wrap and a shorter default text for lists of objects.
Proposed follow-up (not created): an atomic server-side 'turn off rules' option for the agent reset, if the lead wants it.

Review follow-up: SettingsService holds one asyncio.Lock across update, key changes, reset and restore, so concurrent changes keep each other and each history row is exact (test_concurrent_changes_keep_each_other). API keys: GET api/settings returns keys.<provider>.default_source; a key set in the settings shows the mark and 'Default: <source>'; Remove key asks for confirmation. Reset all says that Undo does not turn the embedding model on again.
Second impl2 merge (task-22, 26, 27, 30): the task-26 prompt fields get the marks and resets. Agent form: review.prompt and summary.instructions default to null in the agent defaults, so a set text is modified; they have their own 'Prompts' section, and the scheduling section now covers review.enabled and review.cron only. Settings: review_prompt and summary_instructions are modified when the stored value is not null (also when it equals the built-in text); a reset returns them to the built-in text. mise run check passes after the merge (1210 pytest, 153 vitest, integration tests). Correction: the phone-width overflow on the agent page came from this task's long default text, not from impl2; it is fixed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added modified marks and reset actions for installation settings and agent definitions.
Back end: settings defaults now include the approvals option section; POST api/settings/reset resets named or all settings, deletes API keys only with api_keys, and has a preview. Migration 1002 adds app_settings_history (every settings and key change, actor and time, no key values) with GET api/settings/history and POST api/settings/history/{entry_id}/restore, and agents.builtin_definition. GET api/agents/{id}/defaults and POST api/agents/{id}/reset (keep name and knowledge, preview, base_version) save a normal edit version, so a version restore undoes a reset. task-31.3 sets the admin agent's built-in definition through store.create_agent(builtin=...) or store.set_builtin_definition().
Front end: Field, Checkbox and FormSection show the mark, the default in the help text, and field and section resets inside a DefaultsProvider. Every reset asks for confirmation and lists the changes. Settings has Reset all (API key and embedding options) and a history with Undo. The agent editor has Reset to default with keep options and a rules turn-off option.
Verified with mise run check after merging impl2 (1184 pytest, 147 vitest, integration tests) and Playwright at 375 px (no sideways scroll, keyboard reset).
<!-- SECTION:FINAL_SUMMARY:END -->
