---
id: TASK-82
title: 'Fewer code agent settings, more agent control'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-01 00:24'
updated_date: '2026-12-09 03:21'
labels:
  - code-first
  - settings
dependencies:
  - TASK-80
priority: high
ordinal: 121000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-01: remove as many code agent settings as possible, and move the rest that describe how the agent works to the agent (agent.toml). Pipeline agents keep their settings until they are retired. Operator keeps: name, kind, mode, operator instructions, daily budget, HA level and scope, service allowlist, tool groups, knowledge stores, approval rules, peers, output and chain guardrails, rollback, workspace quota, OPERATOR.md, core.toml. Agent controls (agent.toml): chat model, summary model, cache lifetime, concurrency, on-failure result, scheduling, tool-result handling. Removed for code agents: guardrails.models allowlist, budget.max_tool_calls, budget.max_tokens, the turn stop limits (TASK-80), every capabilities flag (all capabilities always on), worker.* limits as settings (keep safe fixed internal limits for host protection). commit_reminder_hours becomes one installation-wide setting. Installation: code_agents setting removed (always on), providers.chat_request_timeout_seconds removed (streaming read timeout stays), repo_git_warning_mb default raised far above normal use.
<!-- SECTION:DESCRIPTION:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: In Progress: TASK-82.3 and 82.4 are done; TASK-82.1 and 82.2 are open.
<!-- SECTION:NOTES:END -->
