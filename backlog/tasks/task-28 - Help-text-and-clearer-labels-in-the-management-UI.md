---
id: TASK-28
title: Help text and clearer labels in the management UI
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:08'
updated_date: '2026-11-22 00:59'
labels:
  - frontend
dependencies:
  - TASK-25
references:
  - frontend/src/components/DefinitionForm.tsx
  - frontend/src/components/fields.tsx
  - frontend/src/components/KnowledgeEditor.tsx
  - frontend/src/screens
documentation:
  - docs/design.md
priority: medium
type: feature
ordinal: 28000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI uses many terms from the design without explanation, for example "Inject main file", "Self tools", "Memory tools", "HA access level", "Read scope", "Control scope", "Concurrency", "Debounce", "Automatic recall", "Fallback", "Decision model", "Trial agreement" and "Path". Most form fields have no help text. A person who has not read the design cannot tell what a setting does or what to enter.

This task adds help text to every screen and every setting, and replaces labels that are jargon with plain labels. The task changes text and the components that show it. It does not change features or the management API.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Every field in the agent definition form, the knowledge store settings and the settings screen has a short help text that says what the setting does, what happens when it is on or off, and its default
- [x] #2 Fields that take JSON, a cron expression, an entity list or a scope show an example of a valid value
- [x] #3 Each screen and each tab has a one- or two-sentence introduction that says what the screen shows and what a person can do on it
- [x] #4 Labels that are design jargon change to plain labels (for example "Inject main file" becomes "Include MAIN.md in every turn"); the definition field names in the API do not change
- [x] #5 Table columns and status values with special meaning (for example path, outcome, fallback, scope decision, trial agreement) have an explanation that a person can open in place
- [x] #6 The help text matches the behaviour in docs/design.md and docs/api.md; it uses ASD-STE100 style and contains no personal names, entity IDs or home details
- [x] #7 All help text comes from one place in the frontend code, so that it is easy to review and change
- [x] #8 Help text works with the keyboard and with a screen reader, and at phone width
- [x] #9 A test fails if a field in the agent definition form or the settings screen has no help text
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add one help text module (frontend/src/help/): field labels, help texts and examples for the definition form, the settings screen and the store settings; screen and tab introductions; explanations of table columns and status values.
2. Add an Explain component (a toggletip: a button with aria-expanded and a status region). It opens in place, closes on Escape or outside click, and stays inside the viewport at phone width.
3. Add an Intro component that reads the introduction of a screen or tab from the module. Inspect screens use other text in the agent view.
4. Move all existing help text into the module. Change jargon labels to plain labels. Give Select option labels. Do not change API field names.
5. Link each control to its help text with aria-describedby.
6. Completeness tests: each leaf of the definition defaults fixture and each setting name has help text, and the rendered control has it as its accessible description. Add a settings-names fixture that a Python test keeps equal to SettingsPatch, so that a new setting fails the test.
7. Check the text against docs/design.md, docs/api.md and the code. ASD-STE100 style.
8. Headless screenshots of the agent form and the settings at 390 and 1280 px.
9. Merge impl2, run mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- frontend/src/help.ts holds all help text: DEFINITION_FIELDS, SETTINGS_FIELDS, STORE_FIELDS, TEST_FIELDS (label, help, example), DEFINITION_OPTIONS (select option texts), INTROS (screen and tab introductions, with agent-view text for the inspect tabs) and TERMS (column and status explanations).
- Components: Explain and ExplainedHeader (toggletip: button 'About <term>', aria-expanded, status region, Escape and outside press close it, fixed position so TableWrap does not cut it), Intro, HelpText. helpProps.tsx has helpId, helpContent and fieldProps.
- Each form control names its help text with aria-describedby. ModelField controls have names such as 'Chat model: provider', not raw paths.
- Plain labels, for example 'Include MAIN.md in every turn', 'Home Assistant access', 'Allowed entities', 'Result when the agent cannot run', 'Automatic search before a turn'. API field names and data-path values did not change.
- New fixture frontend/src/test/fixtures/settings-names.json. app/tests/test_frontend_fixture.py keeps it equal to SettingsPatch.
- src/help.test.tsx: each defaults.json leaf and each setting name has an entry; each control has the help text and 'Default:' as its accessible description; each input, select and textarea in the definition form and the settings names a non-empty help element; no concrete entity IDs in the text. Checked by hand: a new definition field and a new setting in the fixtures make three tests fail with the missing path in the message.

Facts checked in the code before I wrote the text:
- tools.knowledge off: prompt.py _stores returns nothing, so no store descriptions, index or MAIN.md. Recall then also finds nothing (it uses knowledge.search).
- Outputs: ha.call_service is available at every level when outputs exist, also at none (ha_tools.py). Same domain only, no indirect services, no parallel mode.
- MAIN.md goes into the base prompt at the start of each epoch. Later edits arrive as update entries.
- tools.memory off removes only the memory tools. The epoch history stays in the prompt.
- tools.self off does not stop active rules or schedules.
- review.enabled off stops only the scheduled review. The review after a change of instructions still runs (epochs.py has no check).
- Review cron uses the scheduler time zone (option, else local zone).
- Retrieval assist covers the sources assist and chat.

Differences between the docs and the code (not changed in this task):
- docs/api.md calls scheduling.debounce_seconds 'the default for each subscription'. The scheduler uses it as a minimum (max of the subscription value and the definition value). The help text follows the code.
- Design section 13.3 says automatic recall searches all collections of the agent. The code searches only the attached stores (knowledge.search). The help text follows the code.
- Pre-existing: the default of a model field shows as raw JSON ({"provider":...}) in the help text.

Open: task-31.2 (manage change tools and the approval text for manage.update_agent) is not in impl2 yet. git log task-28..impl2 is empty. When it lands, merge impl2; help.test.tsx then flags each new field without help text.

Evidence: mise run check passes (frontend 180 tests, app 1363, integration 43 + 10). Headless Chrome screenshots of the agent form, the settings and an open explanation at 390 and 1280 px, with a fake API. scrollWidth equals the viewport width in each case.

Review follow-up and merge (supersedes the 'Open' item above):
- Merged impl2 with task-31.2. Its help texts for tools.manage and approval.tools are now in src/help.ts. approval.tools says that approval for manage.update_agent (or manage.*) protects the approval list itself. The example names manage.update_agent, which the picker offers. Correction: help.test.tsx flags only new fields. It cannot check that an existing text states a fact, so a person must review such text.
- decision_models: the app adds the models to its decision model list. Nothing checks models.decision against the list, and the help now says so. genai_prices_auto_update off: the app keeps its packaged genai-prices data. The daily OpenRouter price list (refresh_openrouter_prices, on by default) and the overrides apply in both cases.
- The epoch sentence is on each field that feeds the epoch signature (prompt.py hashes(): instructions, _scopes, tool definitions, memory, store settings): tool groups, HA level, scope, services, outputs, inputs, result type, manage, and the store attachments.
- Approvers: a request from the Chat tab goes to the chat, not to the phones.
- Moved the remaining notes into NOTES in src/help.ts: chat composer and actions, the reset dialog notes, the settings undo and embedding notes, the notify placeholder and the PromptField source lines. Deliberate exclusions: error messages, the questions of confirmation dialogs, state messages (for example 'The agent is turned off'), and short input hints (placeholders such as 'Model name' or 'Search…').
- Sentence length: a scan of src/help.ts found 13 sentences over 20 words. I split the long prose sentences. The ones that remain over 20 words are lists after a colon (tools.manage, the trace introduction, the permissions introduction).
- help.test.tsx also covers the store settings and the new store form, and checks the full stop and the entity ID rule on every text group of the module.
- mise run check passes after the merge: frontend 186 tests, app 1430, integration 43 + 10.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added one help text module (frontend/src/help.ts) for the agent definition form, the settings, the knowledge store forms and the test panel, with examples for JSON, cron, entity and scope fields. Each screen and tab has an introduction; inspect tabs use other text in the agent view. Table columns and status values have toggletip explanations that open in place. Jargon labels changed to plain labels; API field names did not change. Controls name their help with aria-describedby. src/help.test.tsx fails for a definition field or a setting without help text (a new settings-names fixture is kept equal to SettingsPatch by a Python test). impl2 with task-31.2 is merged, and its manage and approval texts are in the module. Verified with mise run check and headless screenshots at 390 and 1280 px.
<!-- SECTION:FINAL_SUMMARY:END -->
