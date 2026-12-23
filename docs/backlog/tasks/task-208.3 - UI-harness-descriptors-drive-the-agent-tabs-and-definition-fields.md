---
id: TASK-208.3
title: 'UI: harness descriptors drive the agent tabs and definition fields'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 03:15'
labels:
  - harness
  - frontend
dependencies:
  - TASK-208.1
documentation:
  - docs/decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md
parent_task_id: TASK-208
type: task
ordinal: 254000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add an API route that lists the harness descriptors (kind, label, definition fields, tabs, capabilities). The frontend builds the agent screens, the New agent flow and the definition editor from them. Today the frontend checks the kind in about 21 places in 14 files. Read frontend/README.md first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The frontend has no kind checks outside the components of one harness
- [x] #2 The code and pipeline agent screens look and work as before (frontend tests unchanged)
- [x] #3 docs/api.md documents the descriptor route
- [x] #4 The New agent button is a split button: the main part creates an agent of the default harness (a descriptor field sets it), and a dropdown lists the other harnesses. Each harness has its own creation screen (/agents/new/<kind>) in its own folder. A frontend test with a fake harness descriptor shows a new entry and a new screen with no change to the shared components.
- [x] #5 GET api/harnesses reports available and unavailable_reason for each harness from a prerequisite check at app start; the router refuses each invocation of an agent of an unavailable harness (harness_unavailable). The New agent dropdown shows an unavailable harness disabled with its reason, and the main button falls back to the next available harness in the order of new_agent_order. The agent list and the agent screen show an agent of an unavailable harness as unavailable with the reason. A frontend test with a fake unavailable harness and a back-end route test cover it.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: HarnessDescriptor gets definition_fields (the harness fields it accepts: operator_instructions, library_skills, models.jobs for code; models.summary for pipeline), hidden_fields (common fields the harness does not read, for the UI), tabs, commands and new_agent_default. The checks in agents/definition.py, agents/service.py and turns/summaries.py read definition_fields instead of the features operator_instructions, library_skills and job_models. shadow_mode stays a feature: it is a value of mode, not a field.
2. Route GET api/harnesses: the descriptors with the definition JSON schema of each kind (kind as const). Document it in docs/api.md. Python test keeps the fixture frontend/src/test/fixtures/harnesses.json equal to the route.
3. Frontend: harnesses query (loaded at start), fake route in fakeApi.ts, a harness registry (src/harnesses/<kind>/) for the components of one harness. Replace each kind check with descriptor data (features, tabs, commands, definition fields, title).
4. New agent split button and /agents/new/<kind> with one creation component per harness folder; /agents/new opens the default harness.
5. Test that fails on a kind check outside src/harnesses/ (TypeScript parser). Fake-harness frontend test.
6. Docs (README, design 6.3), changelog fragment, optional error rewording, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 208.1 review: replace the four definition-field features (operator_instructions, shadow_mode, library_skills, job_models) with a definition_fields set on the descriptor; serve the definition JSON schema with the descriptors (the kind enum is computed once at import); reword definition errors that name 'code agents' (agents/definition.py, agents/store.py).

Done on branch harness-ui (4 commits). Back end: descriptor has definition_fields, hidden_fields, tabs, commands, new_agent_default and a prerequisite check; the features operator_instructions, library_skills and job_models are gone (shadow_mode stays: it is a value of mode). GET api/harnesses serves the descriptors with a schema per kind and the availability; the router refuses agents of an unavailable harness. Frontend: src/harnesses/ (descriptors, registry, per-harness creation screens, split button); src/kindChecks.test.ts fails on a kind check outside src/harnesses/. Test inputs changed (expectations unchanged): views.test.ts and ChatComposer.test.tsx pass a fixture descriptor, DefinitionView.test.tsx builds its field lists from the fixture, prefetch.test.ts stores the descriptors first and drops one 'as never'. Four back-end match strings changed for the reworded definition errors. Waiting for review.

Fix round after review (2026-12-09): merged main (TASK-208.2). new_agent_order replaces new_agent_default (code 1, pipeline 2, machine 0 later); the default and the fallback take the available harness with the lowest order, and the menu follows the order. A prerequisite check that raises marks only its harness unavailable. Availability comes only from the prerequisite check (design 6.3, api.md). AC #5 text now says the router refuses, not that no runtime binds. Kind-check guard no longer exempts the shared files in src/harnesses/. A failed descriptors request shows its error on the agent screens. New pipeline creation test. Header pill says Unavailable. Neutral goal and plan text (two test expectations changed: Plan.test.tsx, GoalTab.test.tsx). Agent of an unavailable harness keeps its tabs and the note.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
GET api/harnesses lists the harness descriptors (kind, title, definition fields, tabs, features, schema, availability, new_agent_order). The frontend builds the agent screens, the New agent split button (default by new_agent_order, unavailable harnesses disabled with their reason) and one creation screen per harness (/agents/new/<kind>) from them; a kindChecks test blocks kind checks outside src/harnesses/<kind>/. Review fixes done. Full check: 5152 passed.
<!-- SECTION:FINAL_SUMMARY:END -->
