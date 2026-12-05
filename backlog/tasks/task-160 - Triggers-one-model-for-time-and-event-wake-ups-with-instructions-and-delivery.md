---
id: TASK-160
title: >-
  Triggers: one model for time and event wake-ups, with instructions and
  delivery
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-05 12:08'
updated_date: '2026-12-05 14:03'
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
- [x] #1 agent.toml declares [[triggers]] with type time (cron, every_seconds or a one-off time) or event (state entities or an HA event type, debounce); old [[schedules]], [[subscriptions]] and [wake] are migrated so that each live agent keeps the same wake-ups
- [x] #2 A trigger can carry instructions; a code delivery receives them on the invocation and a conversation delivery puts them in the turn's wake message
- [x] #3 A trigger has delivery code or conversation; a conversation delivery starts an LLM turn without running handle(), a code delivery runs handle() (or the pipeline handlers) as schedules and subscriptions do today
- [x] #4 The minimum wake-up is removed: the core wake_up setting, the [wake] section, the 24 h default wake and their special-case code paths; existing values migrate to time triggers with delivery conversation
- [x] #5 The self scheduling tools, the API routes, the UI and the HA-facing names use triggers; the scheduling limits (minimum interval, maximum count, debounce, scope check) apply to all triggers and the scope tests still hold
- [x] #6 docs/design.md, docs/design-code-first.md, docs/api.md, the ADRs, the skill texts and the client are updated
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. One TriggerSpec (store_tools) for self tools and agent.toml.
2. agent.toml [[triggers]] parser + sync; old [[schedules]]/[[subscriptions]]/[wake] read as alias with a note, same declared IDs (a subscription that shares an ID with a schedule gets _event).
3. Scheduler: one item kind trigger; deliver code keeps sources schedule/event plus a trigger block; deliver conversation goes to the waker (code agent, reason trigger) or the review/fallback path (pipeline agent, source review, reason trigger).
4. Waker/wakes: trigger reason map replaces schedule reason, DEFAULT_WAKE and wake_cron; cache expiry uses the next conversation trigger.
5. Remove core wake_up: an excluded field plus an after-validator drop it on load; the wake-up note has two levels (settings, default), trigger instructions take the agent level.
6. DB migration 20261205122555_triggers with backup tables and a revert file: scheduler_items to trigger specs, wake_up to wakeup-<agent> conversation triggers, manage_changes accepts trigger.
7. agent.toml rewrite at each repo sync (repos/trigger_rewrite.py); new repos get the wake trigger.
8. Tools (renamed errors), API, docs/api.md, client, frontend Triggers tab, integration strings, skills, docs, superseding ADR, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Behaviour changes for review: a migrated review:true schedule delivers to the conversation and now skips the handlers; the handed-over protected review schedules deliver to the code. A wake-up interval counts from the app start and each fire, not from the last fallback invocation. The sub-agent wake-up bound is gone. A migrated wakeup- trigger counts toward max_schedules. A code agent gets no wakeup- DB item: the agent.toml alias/rewrite gives the 24 h wake trigger.
UI: the Triggers tab is read-only; turn off and delete exist only in the self and manage tools (no UI action existed before either).
Validation: app touched tests pass (scheduler, migrations, agent.toml, declarations, wakes, conversation, tool executor scope cases, inspect, manage, turns, builtin, api doc, fixtures; 509 + 214 + 155 in the last runs); ruff and strict mypy clean; frontend npm run check 579 tests pass; integration tests 114 + 21 pass.

Review fixes (advisor): (1) a pre-160 code agent file with no old names kept no wake: the signal is now the wake_up table in [core] (every earlier core sync wrote it; the TASK-160 core sync removes it), so the wake trigger is added once and not again after the agent deletes it; the pre-160 stored form counts by key presence. (2) review:true items now get the old wake_up.note as instructions; notes are cut to 4,000 characters. (3) Router: a further fire of a conversation trigger joins its waiting review (one turn per trigger in the queue). (4) Missed-run test covers both sides of the grace period. Validation after the fixes: 789 passed, 1 skipped (agent.toml, declarations, repos, migrations, handlers, router, scheduler, wakes, reviews, tool executor, inspect); ruff and mypy clean.

Review fixes (S1-S4, N2, late conversation fire, fuller trigger block):
- S1: the rewrite returns the file unchanged when a value has no TOML form (a date). The sync goes on.
- S2: only a file before TASK-160 ([core.wake_up] and no triggers key) gets the default wake. The stored-row heuristic stays in _stored_triggers.
- N2: event_id picks the first free of x_event, x_event_2 ... in the alias, the stored-row reader and the migration (SQL up to _event_9, then _event_<item ID>).
- S3: a conversation delivery of an event trigger waits for the minimum interval. Its changes stay in the trigger buffer (newest max_changes_per_delivery, count keeps all); one deferred run row per hold; each delivered fire records a run row. The event rows record the real status.
- S4: a joined pipeline fire merges changes and counts into the waiting review (merge_trigger, shared with Wake.add_trigger). Memory only.
- An overdue conversation trigger fires once at start, whatever the delay. Code delivery keeps the 10-minute grace.
- The trigger block carries cron/every_seconds/at or entity_ids/event_type/debounce_seconds, and data. TriggerRef mirrors it; template lock updated.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Triggers replace schedules, subscriptions, the core minimum wake-up and the code-agent [wake]. A trigger has type time|event, optional instructions (max 4,000 chars), deliver code|conversation and data. Code delivery keeps the sources schedule/event and old data blocks and adds data.trigger (client: invocation.trigger, invocation.instructions). Conversation delivery is a fallback review (source review, reason trigger) for pipeline agents and a 'trigger' wake for code agents. Migration 20261205122555_triggers (backup tables, revert file) converts items, turns each live wake_up into wakeup-<agent> conversation triggers, and carries the old note into review:true items. agent.toml reads old names, rewrites the file at repo sync, and keeps the default 24 h wake once for earlier-release files. Tools, routes (api/inspect/triggers), the Triggers tab, integration strings, skills, design, API docs, README, a superseding ADR and changes/TASK-160.md are updated. Verified with the touched app tests (789 passed in the final run, plus earlier runs of the other touched files), ruff and strict mypy, frontend npm run check (579 tests) and the integration tests (114 + 21). Left In Progress for the lead to merge and close.
<!-- SECTION:FINAL_SUMMARY:END -->
