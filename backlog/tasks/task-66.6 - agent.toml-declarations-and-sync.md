---
id: TASK-66.6
title: agent.toml declarations and sync
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 18:40'
labels:
  - code-first
dependencies:
  - TASK-66.4
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 83000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Validate `agent.toml` at each reload point and sync subscriptions, schedules, managed outputs, the wake schedule, hidden LLM tools and index excludes (design section 6). Reuse the current spec models and limits.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 A valid change creates, changes and deletes exactly the differing subscriptions, schedules and outputs, with the change lines in the `agent_toml_applied` event (history entries: TASK-66.8)
- [x] #3 An invalid file changes nothing, keeps the last valid version and records an error with the validation messages
- [x] #4 Declarations past the core limits (counts, intervals, outputs allowlist) are refused
- [x] #5 A test with a hostile symlink and a hard link in the tree proves that the app reads no file outside the tree (design section 5.4) (agent.toml parser); validation errors never echo file content from outside the tree
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Parser (code/declarations.py): strict Pydantic model of agent.toml. Read only from the run-tree copy (5.4 rules already applied); a refused or missing agent.toml is invalid (reason only, never content). 64 KiB cap, no NaN/inf, no TOML datetimes, error texts without input. Fields: entry, invocation (dict|typed, default dict), [wake].cron, [[subscriptions]] (id, kind state|event, entities exact IDs, event_type, debounce_seconds, include_own_writes), [[schedules]] (id, cron or every_seconds, note, data), [outputs.<key>] (OutputSpec), [tools].llm_hidden, [index].exclude. Map to the current spec models (StateSubscriptionSpec, EventSubscriptionSpec, CronScheduleSpec, new IntervalScheduleSpec, OutputSpec).
2. Core checks shared with the self tools: pull the scope and limit checks out of _subscription_spec / _check_schedule into functions on (definition, env). Check the whole target set before any write: unique ids, scope (check_read, admin-only event types, DENIED_EVENT_TYPES), max_schedules, min interval, debounce floor, max_outputs, outputs allowlist (new optional guardrails.output_keys and guardrails.output_platforms, default no limit), fixed key/platform, llm_hidden names inside the core tool set, wake interval >= MIN_WAKE_UP_INTERVAL.
3. Interval schedules: spec type interval (every_seconds) in the shared spec and in the scheduler trigger, catch-up and describe. Only agent.toml can make one; self.create still refuses it (test).
4. Sync: diff against the agent's DB items by declared id (new column scheduler_items.declared_id; outputs by key). Apply deletes, then updates, then creates. A no-op reload writes nothing (test). Persist the last valid version in a new table code_declarations (migration 1430 with an upgrade test). Record repo events agent_toml_applied (with the change lines in update-entry form) and agent_toml_invalid (validation messages, fingerprint, dedup by file hash).
5. History: code agents have no epoch yet (turns come in TASK-66.8). The items live in the same stores that the epoch diff reads, so the first turn writes the update entry. The sync records the same lines in the repo event now. Flag for the reviewer.
6. Runtime: parse in _start after the run-tree copy; start the worker with the entry and invocation form of the valid file, else of the last valid version; apply the sync after the worker is ready. A failed import changes nothing. Declared ids reach the invocation (data.schedule.id, data.subscription.id). The scheduler binds to the code component late in app.py.
7. Typed invocation: hagent.Invocation becomes a discriminated union on kind (EventInvocation, ScheduleInvocation, CallInvocation, PeerInvocation, TestInvocation) with parse_invocation(); bootstrap passes it with invocation = "typed"; the dict form stays the default. Template opts in.
8. Warning event library_shadowed when the run tree holds src/hagent/ or src/hagent.py.
9. Flag off: no read, no item, no event (test). Hostile symlink/hard link test with a marker. Docs: design-code-first 6/9.1/9.2, api.md (agent.toml, events, interval type, guardrails fields). mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.5 review (N3): the bootstrap puts `/code/src` first on `sys.path`. A file `src/hagent/__init__.py` in the agent tree then shadows the client library: `import hagent` loads the file of the tree. This harms only the agent itself. The channel module stays in `sys.modules`, and the app is the boundary. Consider a warning in the manifest check (or in the build check) when the tree holds a top-level `hagent` package or module.

From the TASK-66.5 review (N4/N5): the entry function still receives a plain dict. Give it the typed hagent.Invocation (design 9.1: a discriminated union on kind) when this task reads the entry from agent.toml, and keep the dict form working for code written before the change, or migrate it.

Built (commits da3b038, 2341287, 064690f, 7491450 and the follow-up):
- code/agent_toml.py: strict parser of agent.toml. It reads only the run-tree copy (5.4 rules applied by copy_tree). Caps: 64 KiB, UTF-8, no NaN/inf (parse_float), no TOML dates/times, messages built with include_input=False. Maps to the self-tool spec models: StateSubscriptionSpec/EventSubscriptionSpec, CronScheduleSpec, the new IntervalScheduleSpec, OutputSpec. entities holds exact IDs; a pattern fails with a clear message (design 6 example fixed).
- code/declarations.py: DeclarationSync. prepare() reads and checks the file against the core with the same checks as the self tools (SPEC_CHECKS subscription and output, SchedulerComponent.check_schedule), plus total count vs scheduling.max_schedules, max_outputs, outputs allowlist, fixed platform, wake gap >= MIN_WAKE_UP_INTERVAL, llm_hidden inside executor.tools_for(definition). apply() diffs against the current stores (not against the stored toml): deletes, then changes, then creates. No-op reload writes nothing.
- runtime._start: _plan() after the run-tree copy; worker starts with plan.entry/plan.invocation; _apply() only after worker.start() succeeded. Covers every _start caller (invoke path, reload, prestart, life).
- Migration 1430: scheduler_items.declared_id (+ unique partial index) and code_declarations (last valid version). The scheduler puts the declared ID in data.schedule.id / data.subscription.id and the item ID in item_id.
- guardrails.output_keys / output_platforms (default empty = no limit). OutputsComponent.create enforces them for both paths (not_allowed). Frontend form controls, help text and fixture updated.
- Typed invocation: hagent.Invocation is a discriminated union (Event/Schedule/Call/Peer/TestInvocation) with parse_invocation(). agent.toml invocation = "typed" makes the bootstrap import hagent.types and pass the typed value; default stays dict. The template opts in (its entry imports hagent only under TYPE_CHECKING). Wheel hash in the template lock updated.
- library_shadowed event for src/hagent/ or src/hagent.* (66.5 N3).
- Events: agent_toml_applied (change lines), agent_toml_invalid (fingerprint agent_toml:invalid, dedup by hash+messages), agent_toml_apply_failed, library_shadowed.

Decisions for the reviewer:
1. History update entries (AC2): code agents have no epoch before TASK-66.8, so HistoryStore.add_update cannot write. The items live in scheduler_items and managed_outputs, which BaseParts reads, so the first turn writes the update entry. The sync records the same change lines in agent_toml_applied now. Please confirm this reading of AC2.
2. every_seconds is a new spec type interval, only for agent.toml. self.create still refuses it (test).
3. agent.toml owns every scheduler item and output of a code agent: the first sync deletes items without a declared ID.
4. When the core check cannot run (scheduler/tools not bound, HA registry or states not ready), the plan "waits": last valid entry, no apply, no event. The next reload point retries.
5. A wrong invocation form (typed without the client library) is an import failure (import_failed), as any import error.

Checks: mise run check passed (2970 passed, 9 skipped; frontend 397 passed; integration 51 + 10 passed). Root run in image local/hagent:task-66.5 (docker run --init, seccomp and AppArmor unconfined, git archive of HEAD, uv sync --frozen): declarations, agent_toml, runtime, library, component, repos and migration 1430 tests, 167 passed, 1 skipped (HAGENT_TEMPLATE_ENV). No sudo, no AppArmor profile.

Correction of reviewer note 1 (AC2): the history part of AC2 is not met in this task. PromptBuilder._items reads the items only with tools.self on, and EpochManager.prepare with no epoch starts a first epoch that stores the state as its base and writes no update entry. So the change lines go only into the agent_toml_applied event now. TASK-66.8 must write them into the history as update entries (handoff for the lead). design-code-first 6 now says so. Also: commit da3b038 adds test_migration_1430.py, which imports modules of 064690f, so the tests fail at da3b038 alone; the branch head is green.

Fix round of the review (commit 614d706):
- B1: the parser refuses a file that nests arrays or tables deeper than 32 levels (MAX_DEPTH). It counts brackets and braces outside strings and comments before tomllib, checks the parsed value with a loop for dotted keys and table headers, and catches RecursionError. CodeRuntime._plan turns an unexpected error of prepare into an invalid plan with a generic message (DeclarationSync.failed_plan; no detail of the error in the event) and guards record. prestart logs the failure of one agent and goes on. Tests: 1000 levels for array, inline table, schedule data, dotted key and table header; a reload with deep schedule data keeps the last valid entry and records agent_toml_invalid; a broken prepare gives the generic message; two prestart tests with two agents (a deep file, and a reload that raises).
- S1: design-code-first 9.1 and api.md state that Invocation is a union: code must call hagent.parse_invocation(...) or set invocation = "typed". Dropped frozen=True of the client models (no need found). Template lock hash updated.
- S2: Message clips loc to 200 and msg to 300 characters; the errors of one event hold at most 20 messages and 4000 characters. Test with a 5000-character output key.
- S3: AC2 restated through the CLI. TASK-66.8 AC #14 added for the history entries.
- S4/N2: Tool.code_description; output.set in the client library now says "Declare outputs in [outputs] of agent.toml". self.create refuses subscription, schedule and output for code agents with declared_in_agent_toml (test for each kind; nothing written). Docs updated.
- N1: the waiting path uses the entry and invocation form of the file when no last valid version exists (test). No retry on HA ready: prestart already waits for HA RUNNING, and no simple ready hook of the registry exists.
- N5: duplicate entity IDs and kind event with state_changed fail in the form check with clear messages (tests).
Checks: mise run check passed (2988 passed, 9 skipped; frontend 397; integration 51 + 10).

Follow-up commit: test of the 4000-character cap of the errors of one agent_toml_invalid event (20 long output keys; the last entry is the "more messages are not shown" marker).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code agents declare their subscriptions, schedules (including the new interval type), managed outputs, wake schedule, hidden LLM tools, index excludes, entry function and invocation form in agent.toml, behind the code_agents flag. At each worker start the app reads the file from the read-only run tree (no links), checks its form (nesting at most 32 levels, clipped and capped messages), checks it against the core with the same checks as the self tools, and after the new worker imports, syncs exactly the differences (delete, change, create) against the live stores. An invalid or failing file changes nothing and keeps the last valid version; one agent's failure never stops the start of others. agent.toml owns a code agent's items: self.create refuses them with declared_in_agent_toml, and the output.set text points to agent.toml. The typed hagent.Invocation (a union on kind) is opt-in with invocation = typed; parse_invocation gives it from the dict. New core allowlists output_keys and output_platforms default to no change. Migration 1430. Verified: mise run check (2988 app, 61 integration, 397 frontend tests), the root run in the image, and an independent review (1 blocking: deep nesting, fixed with tests). History entries for agent.toml changes move to TASK-66.8 (AC #14 there).
<!-- SECTION:FINAL_SUMMARY:END -->
