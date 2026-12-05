---
id: TASK-160
title: >-
  Triggers: one model for time and event wake-ups, with instructions and
  delivery
status: To Do
assignee: []
created_date: '2026-12-05 12:08'
labels:
  - scheduler
  - code
dependencies: []
ordinal: 203000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision (2026-12-05). Schedules and subscriptions become one concept: a trigger. A trigger has a type (time or event), optional instructions and a delivery setting. Time triggers cover cron, interval and one-off timers. Event triggers cover HA state changes and HA events, with debounce. The instructions text travels with the invocation. Delivery decides where the invocation goes: to the code (handle() of a code agent, the handler pipeline of a pipeline agent) or to the conversation (an LLM turn, with the instructions in the wake message). The special minimum wake-up is removed: the core wake_up interval, the [wake] section of agent.toml and the 24 h default wake. A conversation wake is now an ordinary time trigger with delivery conversation and its own instructions. The agent owns its triggers. The operator limits stay: minimum interval, maximum count, debounce and the scope check.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 agent.toml declares [[triggers]] with type time (cron, every_seconds or a one-off time) or event (state entities or an HA event type, debounce); old [[schedules]], [[subscriptions]] and [wake] are migrated so that each live agent keeps the same wake-ups
- [ ] #2 A trigger can carry instructions; a code delivery receives them on the invocation and a conversation delivery puts them in the turn's wake message
- [ ] #3 A trigger has delivery code or conversation; a conversation delivery starts an LLM turn without running handle(), a code delivery runs handle() (or the pipeline handlers) as schedules and subscriptions do today
- [ ] #4 The minimum wake-up is removed: the core wake_up setting, the [wake] section, the 24 h default wake and their special-case code paths; existing values migrate to time triggers with delivery conversation
- [ ] #5 The self scheduling tools, the API routes, the UI and the HA-facing names use triggers; the scheduling limits (minimum interval, maximum count, debounce, scope check) apply to all triggers and the scope tests still hold
- [ ] #6 docs/design.md, docs/design-code-first.md, docs/api.md, the ADRs, the skill texts and the client are updated
<!-- AC:END -->
