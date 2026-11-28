---
id: TASK-67
title: Refuse non-finite numbers at the tool executor entry
status: To Do
assignee: []
created_date: '2026-11-28 17:48'
labels:
  - code-first
  - safety
dependencies: []
priority: medium
ordinal: 94000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Model tool arguments on the turn path go through pydantic_core.from_json, which keeps NaN and Infinity. The executor runs the call with them, while the audit row (after TASK-66.5) records null, so the row differs from the call that ran. Some stores (rules, router request data, skills) and json_response routes can still write NaN. Fix it with one rule at the entry: the executor refuses a call whose arguments hold a non-finite number, for each origin. Found by the TASK-66.5 re-review (S1-a); the defect is older than TASK-66.5.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The tool executor refuses a call whose arguments hold NaN, Infinity or -Infinity with invalid_args, for each origin (turn, code, rule), and writes one audit row for the refusal
- [ ] #2 A test proves that a model tool call with NaN reaches neither HA nor a store
- [ ] #3 Rule specs, router request data and skill files cannot store a non-finite number; a test covers each
- [ ] #4 No API response holds the tokens NaN or Infinity; a test covers the routes that return agent-supplied JSON
<!-- AC:END -->
