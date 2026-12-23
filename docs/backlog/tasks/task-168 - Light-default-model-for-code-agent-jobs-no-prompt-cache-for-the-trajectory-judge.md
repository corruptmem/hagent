---
id: TASK-168
title: >-
  Light default model for code agent jobs; no prompt cache for the trajectory
  judge
status: Done
assignee: []
created_date: '2026-12-06 02:25'
updated_date: '2026-12-06 03:30'
labels:
  - code-agents
  - cost
dependencies: []
priority: high
ordinal: 211000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Cost analysis 29 Nov to 6 Dec: the trajectory judge spent 10.04 of 10.82 USD on cache writes and never read the cache; compaction cost 21.59 USD, mostly uncached input on the chat model. All live code agents leave models.jobs unset, so every job runs on the chat model (gpt-6.2-sol medium). The operator wants gpt-6-luna with reasoning effort low as the default for the trajectory judge, compaction, summaries and the other jobs that do not need a heavy model, and no prompt cache for the trajectory judge.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An installation setting gives the default model of each code agent job when models.jobs leaves it unset; its default is gpt-6-luna, reasoning effort low, for compaction, chat_compaction, trajectory_judge, smart_search and file_understanding. advisor and goal_verify keep the chat model by default (they judge correctness); the notes say why.
- [x] #2 An explicit models.jobs value in agent.toml still wins; allowed_models still applies, and a default that allowed_models refuses falls back to the chat model with a log line.
- [x] #3 The trajectory judge sends no prompt cache request (no cache write premium); a test proves it.
- [x] #4 The budget reservation uses the job model's price; docs/api.md, docs/design.md, the settings help and the UI that shows job models match; a changelog fragment exists.
- [x] #5 The advisor defaults to Claude Opus 5.5 (via OpenRouter, anthropic/claude-opus-5.5) with reasoning effort high; if the catalogue or allowed_models refuses it, it falls back to the chat model with a log line. The advisor tool is always visible (in the eager tool set, not behind tool search), and the instructions say when to use it: before a risky or irreversible change to HA or to the agent's own code, when stuck after two failed attempts at the same problem, and when a design choice has no clear winner.
- [x] #6 Sub-agents (delegate_task, purpose code_sub_agent) default to gpt-6-luna, reasoning effort low, when the agent names no model; the instructions add one general line: use the lightest model that can do a bounded task (search, summary, test run, data check), and the chat model or a stronger one only for design or risky changes.
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator decision 2026-12-06: run_workflow helpers share the sub_agent default (gpt-6-luna, low) and cannot pick a stronger model. Accepted for now. After deploy, watch workflow helper outcomes (failed or retried helpers, verifier rejections, re-done work) and raise a follow-up if luna is too weak there.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
New installation setting job_models with built-in defaults: gpt-6-luna low for chat_compaction, trajectory_judge, smart_search, file_understanding and sub-agents; Claude Opus 5.5 high via OpenRouter for the advisor; chat model for goal_verify. Unusable defaults fall back to the chat model with one log line. The trajectory judge sends no prompt cache request. The advisor is always visible with general guidance on when to use it; sub-agent guidance prefers the lightest model for bounded tasks. Settings screen has a Job models table; the definition view shows the resolved default. Merged after TASK-167, so the compaction job no longer affects the context limit. Watch run_workflow helpers on luna (operator decision).
<!-- SECTION:FINAL_SUMMARY:END -->
