---
id: TASK-66.7
title: Shadow mode for code agents
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 19:34'
labels:
  - code-first
dependencies:
  - TASK-66.5
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 84000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
With `mode = "shadow"` in the core, every write from a code agent is a recorded dry run through the existing `authorize` step (design section 16): HA writes become would-be writes, output values are stored but not published, peer messages are recorded, shared store writes are refused. Reads and LLM calls run for real.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 In shadow mode no HA service call, output publish or peer message leaves the app; a test checks each write tool
- [x] #3 Would-be writes and shadow output values are stored with time, invocation ID and arguments, and the API lists them
- [x] #4 Scope and approval checks still refuse an out-of-scope write in shadow mode
- [x] #5 Shadow output values and would-be writes exist only in hagent (invocation records and the comparison data); no shadow entity appears in HA
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Core field mode (live | shadow, default live) on AgentDefinition; shadow only for kind code (definition_invalid otherwise). core.toml renders it. docs/api.md definition table.
2. ToolContext.shadow. Tool.shadow_action (record | run | refuse, default record) and Tool.shadow_entries (one entry per target). Knowledge write/delete: run on a private store that the agent owns, else refuse with shadow_read_only. Reads, llm.* and the read path of ha.call_service run for real (not writes).
3. Executor: for origin code, the approval_required refusal moves before the dry-run and shadow branches. In shadow a write call that records: audit row with status dry_run, then shadow rows, then a success value with shadow: true. No run. No recorder: fail closed (shadow_unavailable).
4. Table code_shadow_writes (migration 1440, upgrade test): agent_id, invocation_id, created_at, kind (ha_write | output | peer_message | write), tool, target, entities, arguments, value, audit_id. ShadowLog in code/shadow.py; ToolEnv.shadow protocol in tools/stores.py.
5. Runtime: mode from the definition into invocation data, the record and CodeCalls. In shadow, Result.outputs are checked, stored in the record and as shadow rows (tool result), and set_outputs is not called.
6. Link snapshot: a code agent in shadow mode sends an empty output list, so no output entity exists in HA. The output rows stay in hagent for the checks.
7. API: GET /api/agents/{agent_id}/shadow/writes (since, until, kind, invocation_id, limit). docs/api.md and design-code-first 16.
8. Tests: AC1 flag off and pipeline unchanged; AC2 parametrised over every write tool of CODE_TOOL_NAMES (fails for a write tool without a shadow test); AC3 rows and API; AC4 scope and approval refusals in shadow; AC5 link snapshot and Result.outputs. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commits 6451fd3, ab8d5c0, e41dfe1, af48e59):
- Core field mode (live | shadow, default live). shadow only for kind code (definition_invalid otherwise). core.toml renders it; an existing code agent gets one operator commit with mode = "live" at its next sync. Front end: type, help text, a Mode select (off for pipeline agents), defaults fixture.
- ToolContext.shadow; CodeCalls(shadow=...) from the definition. Tool.shadow_action (record | run | refuse, default record) and Tool.shadow_entries (one entry per target). Overrides: output.set (one entry per key), peer.send (keeps the text, which the audit request leaves out), ha.admin_change (target = command type), knowledge.write/delete (run on a private store that the agent owns, else refuse), self.ask_model/self.decide and so llm.ask/llm.decide (run: they are writes only so that a dry run skips their cost).
- Executor: for origin code (or shadow) the approval_required refusal now comes before the dry-run branch; a pipeline test invocation keeps its old order (test). A recorded shadow write gets an audit row with status dry_run (existing CHECK value, no audit migration), then rows in code_shadow_writes, and returns {shadow: true, request}. No recorder or a failed record: shadow_unavailable, nothing runs.
- Migration 1440: table code_shadow_writes (agent_id, invocation_id, created_at, kind, tool, target, entities, arguments, value, audit_id). Arguments above 64 KiB keep their size only. tools/shadow.py: ShadowLog (the ShadowRecorder of ToolEnv.shadow) and the list query. KnowledgeStore.private_owner is new.
- Runtime: invocation data and record mode come from the definition. In shadow, Result.outputs are checked as before, kept in the record, stored as rows (tool result), and set_outputs is not called.
- Link: a shadow agent sends outputs [] in its snapshot, so no output entity exists in HA; the integration removes the entities of a live agent that changes to shadow. The output rows stay in hagent for the checks.
- API: GET api/agents/{id}/shadow/writes (since, until, kind, invocation_id, before, limit), docs/api.md 'Shadow mode'. design-code-first 16 and design.md 8 updated.
Decisions for review:
- A call response of a call invocation goes back to the caller as in live mode (the caller named the shadow agent). Status sensors and the last result of the agent device still update: they are not shadow entities.
- The route works with code_agents off (read only; there are no rows unless the flag was on).
- The 'Changes to HA' view shows shadow rows with status dry_run, as it shows dry-run rows of test invocations today.
- No retention for code_shadow_writes yet; TASK-66.16 covers retention of code audit rows and should cover this table too.
- Shadow rows stay when an agent is deleted, as code_invocations do.
Tests: app/tests/test_code_shadow.py (AC2 parametrised over each write tool of CODE_TOOL_NAMES, with a coverage test that fails for a new write tool without a case, and a live control per case; AC4 over the CODE_CASES of test_code_calls in shadow mode and three approval rules; AC3 rows and the API; AC5 result outputs; AC1 pipeline write, pipeline dry run, definition rule, router with the flag off), test_link.py (snapshot), test_knowledge_stores.py (real private_owner), test_migration_1440.py.

Later commit 471f0fb: migration 1440 test also proves that a save of a definition without mode adds no version and that a comparison shows no change; docs/api.md says so.
Note for review: the link sends a 'result' message for each non-dry-run invocation (all sources), and the integration fires the HA result event when nobody waits for it. A shadow code agent therefore still makes that event, as a live one does. It holds the router result (the response), never output values or would-be writes, so AC5 holds. Changing it would change the link for all agents; not done.
Checks: mise run check passed (lint, mypy, 3131 passed and 9 skipped, integration 51 + 10, frontend 397). The 9 skips: root-only tests (test_code_repos.py:910, test_code_runtime.py:1196, test_sandbox.py 951/970/992/1010), HAGENT_TEMPLATE_ENV (test_code_calls.py:841, test_code_runtime.py:1278) and the ext4-only quota test (test_sandbox.py:859).

Root run in image local/hagent:task-66.5 (docker run --init, seccomp and AppArmor unconfined, git archive of 471f0fb, uv sync --frozen, UID 0): test_code_shadow, test_code_runtime, test_code_repos, test_code_calls, test_migration_1440 and test_link, 413 passed, 2 skipped (HAGENT_TEMPLATE_ENV). The root-only tests test_code_runtime.py:1196 and test_code_repos.py:910 passed. No sudo, no AppArmor profile.

Fix round after the independent review (accept with fixes):
- S1: ToolContext.shadow is now a property: force_shadow or the definition mode. Each tool context of a shadow agent is a shadow context, also one made without the flag and without the code origin. Test: test_a_context_without_the_flag_records_for_a_shadow_agent. TASK-66.8 notes: its tests must cover shadow mode for the conversation tools.
- S2: invariant tests. test_each_tool_that_changes_ha_writes (all tools), and test_the_code_reads_are_listed (the non-write code tools equal CODE_READS).
- S3 and N1: the executor asks Tool.shadow_action for each call of a write tool in shadow mode, also on the read path. CallService.shadow_action returns run only for a READ_ALLOWLIST service that HA declares response-only, with return_response, on the read or control path. Everything else records. Tests: test_a_service_that_only_the_definition_permits_records, test_an_allowlisted_data_only_call_runs_for_real (read and control), test_a_control_call_without_return_response_records.
- N2: CodeCalls.shadow_now reads the current definition before each call; the runtime checks the start or the current definition before it sets the outputs of a result. A missing agent or a failed read counts as shadow. A switch to shadow takes effect at the next call; once shadow, the rest of the invocation stays shadow. Tests: test_a_switch_to_shadow_takes_effect_at_the_next_call, test_a_mode_that_the_app_cannot_read_is_shadow, test_a_switch_to_shadow_during_an_invocation_sets_no_output. Design 16 and docs/api.md state the rule.
- N3 and N4: warnings in the Mode help text, design-code-first 16 and docs/api.md (output entities leave the HA registry on a live-to-shadow switch; status sensors and the HA result event stay).
- N7: test_the_app_registers_the_list_route (full app routes) and test_the_list_route_answers_through_the_router (503 not_ready, then rows). The global middleware answers 503 for every path before the start, so the route test uses an HttpServer with the code routes only.
- N8: integration test test_an_empty_output_list_removes_every_output_entity.
- Cost: one agent read from the database for each tool call of a live code agent (shadow_now).
- mise run check: passed (app 3147 passed, 9 skipped; integration 52 and 10 passed; frontend 397 passed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Shadow mode for code agents, behind the code_agents flag. With mode = shadow in the core, the executor (reading the mode from the definition, not from the caller) records every write as a dry run through authorize: ha.call_service and ha.admin_change become would-be writes, outputs are stored but never published (no shadow entities in HA), peer messages are recorded, shared store writes are refused; reads, the agent's own private store and llm.ask/llm.decide run for real. Only response-only READ_ALLOWLIST services with return_response run. Each tool declares its shadow behaviour with record as the default; invariant tests force every code tool to be classified. Scope and approval checks still refuse. A mode switch mid-invocation fails closed. Rows in code_shadow_writes (migration 1440) hold time, invocation, target, arguments and value for comparison with a live agent; GET api/agents/{id}/shadow/writes lists them; a record failure fails the call. Verified: mise run check (3147 app, 62 integration, 397 frontend tests), the root run in the image, and an independent review (no leaks; 3 should-fix for fail-closed construction, all fixed).
<!-- SECTION:FINAL_SUMMARY:END -->
