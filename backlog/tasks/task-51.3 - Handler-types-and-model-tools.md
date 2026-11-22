---
id: TASK-51.3
title: Handler types and model tools
status: To Do
assignee: []
created_date: '2026-11-22 23:42'
labels:
  - feature
dependencies:
  - TASK-51.1
parent_task_id: TASK-51
priority: high
ordinal: 57000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Add handler types beyond rules: a model-call handler (own model from the allowlist, instructions, skills, tools within the agent scope) and a decision-model handler; a sub-agent handler comes with the sub-agent task. Tools for the fallback: change the pipeline (add, reorder, edit, set state), ask an allowed model a question, call a decision model, load a skill. All handlers go through draft, backtest, shadow and active with agreement records. Handler model calls use the agent budget and appear in the trace.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Model-call and decision-model handlers with answer/decline semantics, budget accounting and trace entries
- [ ] #2 Tools: pipeline change, ask model, decide, with scope and allowlist checks; out-of-scope tests prove nothing reaches HA, a store or a disallowed model
- [ ] #3 Backtest and shadow work for every handler type
- [ ] #4 docs updated; mise run check passes
<!-- AC:END -->
