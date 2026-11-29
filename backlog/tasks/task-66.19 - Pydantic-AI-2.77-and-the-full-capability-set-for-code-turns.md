---
id: TASK-66.19
title: Pydantic AI 2.77 and the full capability set for code turns
status: To Do
assignee: []
created_date: '2026-11-29 13:38'
updated_date: '2026-11-29 13:41'
labels:
  - code-first
dependencies:
  - TASK-66.18
parent_task_id: TASK-66
priority: high
ordinal: 105000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The code conversation turn (app/src/hagent_app/code/conversation.py) uses pydantic-ai-slim 2.68 and pydantic-ai-harness 0.68. Upgrade to 2.77 / 0.77 (note renames, for example memory FileStore -> FileMemoryStore and filesystem -> file_system, and the private import of bubblewrap_sandbox._seccomp in the sandbox).

Operator decision 2026-11-29: every capability is ON by default. The operator can opt out of each one in core.toml. Prefer the built-in capability over own code wherever they overlap.

Capabilities: Thinking (replaces the own reasoning_effort settings), AnnounceWorkingDirectory, ReportStaleFiles, CurrentTime (house time zone), Goal, ReportToolErrors, HandleDeferredToolCalls, Planning, SmartSearch (replaces the own index of TASK-66.10 if it covers it), ToolSearch or ToolBridge, UseThreadExecutor, provider-native compaction where the provider supports it, Memory (per TASK-66.18), Advisor, BackgroundTools, FileUnderstanding, WebSearch, WebFetch, SubAgents, DynamicWorkflow, IPython code mode (replaces python.run; remove python.run if code mode covers it), TrajectoryJudge, RefineOutput.

Safety: capabilities that only change the prompt or the model call (Thinking, Planning, Goal, CurrentTime, reminders and so on) need no extra check. Capabilities that call the agent's existing tools on another path (IPython code mode, SubAgents, DynamicWorkflow, BackgroundTools, ToolSearch/ToolBridge, HandleDeferredToolCalls) must reach HA and the stores only through the tool executor, so that scope, shadow mode, budget and audit still apply (the AGENTS.md safety rule). One test per such path proves that an HA write from it is recorded as a shadow write, not sent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 pydantic-ai-slim and pydantic-ai-harness are at 2.77 / 0.77 and mise run check passes
- [ ] #2 Each listed capability is on by default, the operator can turn each off in core.toml, and a test proves the opt-out
- [ ] #3 Each capability that calls the agent's tools on another path reaches HA only through the tool executor, and a test per path proves that a shadow agent's HA write from it is recorded and not sent
- [ ] #4 Where a built-in capability covers own code (python.run, the own reasoning settings, TASK-66.10), the built-in replaces it
<!-- AC:END -->
