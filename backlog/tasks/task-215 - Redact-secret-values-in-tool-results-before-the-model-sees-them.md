---
id: TASK-215
title: Redact secret values in tool results before the model sees them
status: To Do
assignee: []
created_date: '2026-12-09 04:04'
labels:
  - security
  - code-agents
dependencies:
  - TASK-176
priority: low
ordinal: 275000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From TASK-176 open question 1 (lead decision 2026-12-09): a secret that crosses the 8,000-character cut that the model gets leaves a fragment in the snapshot, because only full forms are replaced. Redact tool results (the same secret set: link secret, HA token, API keys) before ToolOutputLimits, so the model, the spill store and the brain files never hold a secret or a fragment. Check the effect on the prompt cache (a stable replacement keeps the prefix stable).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A secret in a tool result never reaches the model, the spill store or a brain file, also across the cut (test)
- [ ] #2 The prompt cache prefix stays stable across turns (test)
<!-- AC:END -->
