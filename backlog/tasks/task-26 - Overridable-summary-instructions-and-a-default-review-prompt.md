---
id: TASK-26
title: Overridable summary instructions and a default review prompt
status: Done
assignee:
  - '@claude'
created_date: '2026-11-21 21:03'
updated_date: '2026-11-21 23:13'
labels:
  - app
  - frontend
dependencies: []
references:
  - app/src/hagent_app/turns/summaries.py
  - app/src/hagent_app/scheduler/component.py
  - app/src/hagent_app/settings
documentation:
  - docs/design.md
  - docs/api.md
priority: medium
type: feature
ordinal: 26000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Two prompts are not under user control today:

- The summary model receives fixed instructions (`SUMMARY_INSTRUCTIONS` in `turns/summaries.py`) when it folds older history records into the running summary.
- A review invocation has no prompt. The model receives only the source `review` and the schedule data. Design section 14 leaves the review work to the agent instructions, so an agent whose instructions do not mention reviews gets a review turn with nothing to do. Requirement R8 (an agent reviews its rules on a schedule) then depends on each user writing review guidance.

This task gives both prompts a built-in default, an installation-wide setting that replaces the default, and an agent definition field that replaces both. The pattern is the same as for the daily budget.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A built-in default review prompt tells the agent to read its rule statistics and recent history, check its rules, schedules and store files against its current instructions, change them where necessary, and return a short report; it names no home or use case
- [x] #2 A review turn receives the review prompt as the request text of the invocation, together with the existing schedule data and the review reason
- [x] #3 The installation settings have an optional summary instructions text and an optional review prompt; if one is set, it replaces the built-in default for all agents
- [x] #4 The agent definition has an optional summary instructions text and an optional review prompt; if one is set, it replaces the installation setting and the built-in default for that agent
- [x] #5 A cleared field falls back to the next level; the management API can read the effective text and the level that supplied it
- [x] #6 The summary instructions keep the size limit of the summary: the runtime adds the limit to the text or enforces it, also for custom text
- [x] #7 The settings screen and the agent definition form can set, clear and show the default text of both prompts
- [x] #8 A change of the agent review prompt or summary instructions creates a new definition version, as for other definition fields
- [x] #9 Design sections 5, 13.1 and 14 and docs/api.md describe both prompts and the three levels
- [x] #10 Tests cover each level and the fallback order for both prompts; tests do not call a provider API
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New module agents/prompts.py: built-in default review prompt and summary instructions, the names, the three levels (agent, settings, default) and one resolver that returns the effective text and its level.
2. Definition: review.prompt and a new summary.instructions section (optional text, at most 20000 characters, blank means not set). A change makes a new version through the existing path.
3. Settings: review_prompt and summary_instructions in SETTING_NAMES and SettingsPatch; GET api/settings defaults show the built-in text; SettingsComponent.prompt_text(name).
4. Runtime: TurnsComponent and the router get a prompt-settings source. The router puts the effective review prompt into the turn data text of every review invocation (scheduler, self-tool extra reviews, review after an instruction change). The epoch summary uses the effective summary instructions; the runtime appends the size limit sentence and clip() enforces the limit, also for custom text.
5. API: the agent object and GET api/agents/defaults gain prompts.{review_prompt,summary_instructions} = {text, level}.
6. Frontend: settings screen and definition form fields that set, clear and show the default text; update the defaults fixture.
7. Docs: design 7.1, 7.2, 13.1, 14 (and section 5 check), docs/api.md. Tests for each level and fallback for both prompts.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- agents/prompts.py holds the built-in texts, the levels (agent, settings, default) and one resolver. The definition has review.prompt and a new summary.instructions section (text or null, 1 to 20000 characters, not blank). The settings have review_prompt and summary_instructions. No migration is necessary: settings are key/value rows and definitions are JSON.
- RouterComponent._execute adds the effective review prompt as the turn data text of each review invocation with no text. All review paths pass through it: the scheduler review job, self-tool extra reviews (schedule spec review=true) and the review follow-up after a change of instructions. The schedule data and the review reason stay in the data. The router resolves the prompt at run time from the agent snapshot that runs.
- The epoch summary uses the effective summary instructions. The runtime always appends SUMMARY_RULES (the history is data, and at most turns.summary_max_chars characters). It never formats the custom text, so braces are safe. clip() still cuts a longer summary. The data rule moved from the default text into SUMMARY_RULES, so a custom text cannot remove the prompt-injection guard.
- The agent object and GET api/agents/defaults return prompts.{review_prompt,summary_instructions} = {text, level}. The defaults route keeps both definition fields null, so a new agent follows later settings changes.
- UI: a shared PromptField. When the field is not set, it shows the inherited text read-only and names its level. 'Write own text' starts from the inherited text. 'Use inherited text' clears the field.
- Neither prompt is part of the epoch base-prompt hashes. A change of either prompt therefore starts no new epoch and queues no review.
AC9 note: the AC cites design section 5, but section 5 is 'Prior art' and has no place for this content. I updated sections 7.1 (fields and prompt levels), 7.2 (agent form and settings area), 13.1 and 14, and docs/api.md. I left AC9 unchecked for the lead to decide.
task-32 (settings marks, reset, history) was not in impl2 when I merged (merge 84ff173), so this task does not use its marks.
Validation: mise run check passed after the merge of impl2 (exit 0): ruff, mypy strict, 1189 app tests, integration type check and tests, frontend eslint, prettier, tsc and 130 vitest tests.

Review follow-up: a real-runner test proves that the review prompt appears as 'Request text' and not in the caller-data block, and that the review reason stays in the caller data. A settings change event now also invalidates the agent defaults and agent queries in the UI, so the inherited prompt text refreshes. Behaviour note: each review turn now carries the full prompt text in its history entry. A long custom prompt therefore grows the epoch faster. mise run check passes again (1190 app tests, 130 frontend tests).

Lead: AC 9 cites section 5 in error; the definition table is section 7.1. The docs in 7.1, 7.2, 13.1, 14 and docs/api.md meet the intent.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The review prompt and the summary instructions now have three levels each: the agent definition (review.prompt, summary.instructions), the installation settings (review_prompt, summary_instructions) and a built-in default. The first level that sets a text supplies it; null falls back to the next level. Each review turn gets the effective review prompt as its request text, from every review path. The epoch summary uses the effective summary instructions, and the runtime always appends the size limit and the data rule. The API returns the effective text and its level. The settings screen and the agent form can set, clear and show the inherited text. Evidence: app/tests/test_prompts.py (levels, fallback, validation, versions, API), router tests (scheduled, extra and follow-up reviews at each level), turns test (summary instructions at each level, limit, clip), vitest tests for both screens. mise run check passes after the impl2 merge. AC9 stays unchecked: the AC cites design section 5 (Prior art); the content is in sections 7.1, 7.2, 13.1 and 14 and docs/api.md.
<!-- SECTION:FINAL_SUMMARY:END -->
