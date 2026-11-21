---
id: TASK-26
title: Overridable summary instructions and a default review prompt
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:03'
updated_date: '2026-11-21 22:52'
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
- [ ] #1 A built-in default review prompt tells the agent to read its rule statistics and recent history, check its rules, schedules and store files against its current instructions, change them where necessary, and return a short report; it names no home or use case
- [ ] #2 A review turn receives the review prompt as the request text of the invocation, together with the existing schedule data and the review reason
- [ ] #3 The installation settings have an optional summary instructions text and an optional review prompt; if one is set, it replaces the built-in default for all agents
- [ ] #4 The agent definition has an optional summary instructions text and an optional review prompt; if one is set, it replaces the installation setting and the built-in default for that agent
- [ ] #5 A cleared field falls back to the next level; the management API can read the effective text and the level that supplied it
- [ ] #6 The summary instructions keep the size limit of the summary: the runtime adds the limit to the text or enforces it, also for custom text
- [ ] #7 The settings screen and the agent definition form can set, clear and show the default text of both prompts
- [ ] #8 A change of the agent review prompt or summary instructions creates a new definition version, as for other definition fields
- [ ] #9 Design sections 5, 13.1 and 14 and docs/api.md describe both prompts and the three levels
- [ ] #10 Tests cover each level and the fallback order for both prompts; tests do not call a provider API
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
