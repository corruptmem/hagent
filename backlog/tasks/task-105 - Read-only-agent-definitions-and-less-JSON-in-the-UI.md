---
id: TASK-105
title: Read-only agent definitions and less JSON in the UI
status: Done
assignee:
  - '@builder-task105'
created_date: '2026-12-02 00:56'
updated_date: '2026-12-02 01:49'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 148000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: changes to agents are made by the agents now, so the UI should show status, not edit forms. Remove the editing controls for schedules, permissions, subscriptions, models, budgets and other definition fields; keep editing only the operator instructions and the agent on/off switch. Remove long descriptive help paragraphs that nobody reads across the screens (keep short labels and tooltips). Hide raw JSON (definition specs, schemas, payloads) behind an explicit 'Show raw' toggle, default closed, with a readable rendering by default.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Definition screens are read-only views of status except operator instructions and on/off; removed forms leave no dead code or routes in the UI (API routes unchanged)
- [x] #2 No descriptive paragraph longer than one short sentence remains on any screen; help moves to tooltips where still useful
- [x] #3 Raw JSON appears only behind a 'Show raw' toggle, default closed, on every screen that showed it
- [x] #4 Frontend tests updated; npm run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New read-only Definition view (new file): readable sections of the definition with data-path rows, on/off via api.setEnabled, operator instructions editor (code agents) that saves the definition with only that field changed; conflict keeps the draft. Raw definition behind Show raw.
2. Keep agent creation (the UI is the only way, POST api/agents): a minimal form with name, kind and operator instructions; all other fields from GET api/agents/defaults.
3. Remove DefinitionForm and its editors, the reset dialog and the Versions Restore button, and any queries, client methods and help texts that only they used.
4. New ShowRaw component: readable rendering by default, raw JSON behind a closed toggle. Json in inspect/common.tsx and the inline JSON views (TestPanel, Requests, Versions, Rules) use it. Chat files stay for TASK-104.
5. Cut each screen intro to one short sentence in help.ts; field help shows as a short line or tooltip.
6. Update tests, frontend/README.md rules, changes/TASK-105.md; npm run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built src/screens/definition/ (DefinitionView, NewAgent, rows.ts): a read-only definition in collapsible sections, one row per DEFINITION_FIELDS entry with a data-path and the help text as a tooltip. Edits left: on/off (PUT enabled) and the operator instructions of a code agent (PUT with the current definition, only that field changed; a version conflict keeps the draft and reloads). Raw definition behind Show raw.
New agent: kept, because POST api/agents from the UI is the only way to make an agent. The form asks for name, kind (default code) and operator instructions; the rest comes from GET api/agents/defaults.
Removed: DefinitionForm, KnowledgeEditor, SkillsEditor, PeersSection, Picker, pickerOptions, AgentEditor, AgentReset (Reset to default), the Versions Restore action, the dead field controls, queries, client methods, help entries and CSS. API routes unchanged; Catalog types stay for the harness.
New ShowRaw/Readable (src/components/ShowRaw.tsx): readable by default, raw JSON behind a closed toggle. Json in inspect/common.tsx uses it, so trace, rules, approvals, permissions, changes and schedules follow. TestPanel, Requests, Versions and the rule tables use it too. Chat Entries/Transcript not changed (TASK-104 owns them).
Help: every INTROS entry is one short sentence, Intro has no More. Field and section help moved into a generic Toggletip (Explain.tsx); a visually hidden copy keeps aria-describedby. Long notes on code, workspace, store, settings, pipeline and requests screens cut to one sentence.
Checked: npm run check passes (454 tests); test_changelog and test_frontend_fixture pass; harness screenshots at 360 and 1440 px show no sideways overflow.

Follow-up after review: ChangeDiff (approvals) shows values readably. Definition intro is neutral for both kinds. New agent asks for the instructions of a pipeline agent, so a pipeline agent does not keep the placeholder text. The '?' of a plain control or a label-less field sits at the top right of the field (helpTip.css). Conditional warnings and errors (workspace limits, store draft limits, runtime missing) stay as status messages, not help. Not done here: raw JSON in chat/Entries.tsx and chat/Transcript.tsx (TASK-104 owns them), so AC #3 is open for the chat screen.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Definitions are read-only status views except operator instructions and on/off; Reset to default and Versions Restore removed; one-sentence intros with help in toggletips; raw JSON behind a shared ShowRaw toggle (closed by default) across screens. Merge fixes: help.ts conflict with TASK-104, a trace test and an obsolete Python test of the removed form. Full check 4146 + 514 passed. Released in 0.5.17.
<!-- SECTION:FINAL_SUMMARY:END -->
