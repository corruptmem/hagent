---
id: TASK-66.19
title: Pydantic AI 2.77 and the full capability set for code turns
status: To Do
assignee: []
created_date: '2026-11-29 13:38'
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
The code conversation turn (app/src/hagent_app/code/conversation.py) uses pydantic-ai-slim 2.68 and pydantic-ai-harness 0.68. Upgrade to 2.77 / 0.77 (note renames, for example memory FileStore -> FileMemoryStore and filesystem -> file_system, and the private import of bubblewrap_sandbox._seccomp in the sandbox). Then add to code turns, configured from core.toml where the operator must choose: Thinking (replace the own reasoning_effort settings where the capability fits), AnnounceWorkingDirectory, ReportStaleFiles, CurrentTime (house time zone), Goal (completion check for unattended turns), ReportToolErrors, HandleDeferredToolCalls (approval flow of TASK-66.8.5), Planning, SmartSearch (compare with TASK-66.10), ToolSearch or ToolBridge (fixed tool list for the cache), UseThreadExecutor, provider-native compaction as a tier where the provider supports it, Memory (per TASK-66.18), Advisor (a stronger model, under the budget), BackgroundTools (long test runs), FileUnderstanding, WebSearch and WebFetch (off by default; operator opt-in, provider-native), SubAgents and DynamicWorkflow (operator opt-in; shared guardrails and budget), IPython code mode (decide against python.run; explain), TrajectoryJudge and RefineOutput (optional, off by default). Every tool that a capability adds goes through the tool executor (scope, approval, shadow, audit), with a scope test.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 pydantic-ai-slim and pydantic-ai-harness are at 2.77 / 0.77 and mise run check passes
- [ ] #2 Each listed capability is on, opt-in, or rejected with a reason in docs/design-code-first.md
- [ ] #3 Each tool a new capability adds passes the scope check, and a test proves an out-of-scope call never reaches HA or a store
<!-- AC:END -->
