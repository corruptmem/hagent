---
id: TASK-66.8.2
title: Conversation runner for code agents
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 19:37'
updated_date: '2026-11-28 21:52'
labels:
  - code-first
dependencies:
  - TASK-66.8.1
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: high
type: feature
ordinal: 96000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run a conversation turn of a code agent with a Pydantic AI Agent and the harness capabilities (design-code-first 11.2, 11.3, 19): the instructions in the order preamble, OPERATOR.md, AGENTS.md (RepoContext), skills (Skills), state and wake reasons; StepPersistence on a SQLite store in the app database (the harness has no SQLite store); ConversationSearch; compaction; caching; DetectLoops; SystemReminders; RepairToolArguments. The runner binds to the turn-starter protocol of TASK-66.8.1. Read the TASK-66.8 implementation notes (N2 crash note, agent.toml history entries).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With code_agents off, no behaviour changes, and a test proves it
- [x] #2 The turn instructions hold OPERATOR.md before AGENTS.md, and the preamble states that OPERATOR.md wins on a conflict
- [x] #3 The preamble tells the agent to commit durable files in state/ and to git-ignore high-churn files
- [x] #4 The change lines of each agent_toml_applied event (TASK-66.6) reach the history of the code agent as update entries, and a test proves it
- [x] #5 Tests use Pydantic AI test or function models and need no provider API
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Scope: the runner, the instructions, the history, the harness context capabilities and the core tools through the executor. FileSystem, Shell, git.*, logs.*, python.run, code.test_invoke and code.reload stay in TASK-66.8.3 and TASK-66.8.4. The runner has a seam for them: a workspace factory for each agent, and extra capabilities and toolsets.
2. code/tree_workspace.py: a read-only Pydantic AI workspace backend over the working tree at the virtual root /repo. It reads with the rules of design-code-first 5.4 (repos/tree.py, any mode): no symlink, regular files only, one link, a size limit. Each write fails with WorkspaceReadOnlyError. A foreign WorkspaceRef gets None.
3. code/conversation.py: ConversationRunner, the TurnStarter of the waker. Instructions: the fixed preamble (contract, layout, protected files, requests, OPERATOR.md wins, commit durable state/ files, git-ignore high-churn files, fix the cause, commit when done), then OPERATOR.md from the definition (never from the tree), then AGENTS.md (RepoContext, AGENTS.md only, no walk-up, no inventory tool), then the skill catalogue (Skills on .agents/skills). The user prompt holds the dynamic parts: state (mode, commit, dirty files), the agent.toml update entries since the last turn, and the wake reasons. Agent-controlled text is marked as data.
4. History: StepPersistence on SqliteStepStore(database=<app database path>), a new instance per turn with run_id from the turn ID, conversation_id derived on the server from the agent ID. The next turn continues from the latest complete snapshot of the conversation. ConversationSearch(scope=conversation). Compaction (TieredCompaction, ClearToolResults), ToolOutputLimits (truncate), Caching, WarnOnCacheBusts, DetectLoops, SystemReminders (commit when done), RepairToolArguments.
5. Tools: CODE_TOOL_NAMES that the definition turns on, minus llm_hidden of the last valid agent.toml, through ToolExecutor.execute with scope, approval, budget and audit. Shadow mode fails closed: the current definition is read for each call.
6. Turn end: CodeRuntime.reload(agent, turn_end, start_if_idle=True) and TurnOutcome.reloaded. Budget errors, provider errors and limits end the turn with ok False. The guard of the turn covers the model tools.
7. agent.toml updates: a cursor (the last repo event ID in the metadata of the run) so that each agent_toml_applied event shows once, and a failed turn does not consume it.
8. Bind waker.starter in CodeComponent. With code_agents off: no turn, no model call, no step store tables.
9. Tests with FunctionModel/TestModel: instruction order, preamble rules, history across turns, crash recovery, agent.toml updates (shown once, again after a failed turn), conversation search isolation between agents, symlinked AGENTS.md and skill refused, out-of-scope tool call never reaches HA, shadow writes recorded for each reachable write tool, budget stop, reload at turn end, flag off. docs: design-code-first as-built note. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commits 1b08633, b97fad1, 1109757):

- code/conversation.py: ConversationRunner, the TurnStarter of the waker. CodeComponent binds it at start; app.py gives it the metered chat models with retries and the cost of today.
- Instructions: PREAMBLE, then OPERATOR.md from definition.operator_instructions (never from the tree), then the skill catalogue (Skills on .agents/skills), then AGENTS.md (RepoContext: AGENTS.md only, no walk-up, no inventory tool). Pydantic AI renders the deferred-capability catalogue in front of the RepoContext block; a capability id does not change this. AC2 needs only OPERATOR.md before AGENTS.md.
- User prompt: the update entries since the last turn, the state (mode, commit, dirty files, invocations and failures of 24 h, cost of today) and the wake reasons. Agent-controlled text goes in a hagent_data frame (pydantic_ai.framing.register_tag and wrap).
- History: StepPersistence on the harness SqliteStepStore (it exists in 0.68; the task text says it does not) on the app database file, with its own short-lived connections. Its tables do not collide with app tables (test). One run per turn: run_id code-<agent>-<turn>, conversation code:<agent>. The next turn continues from the newest complete snapshot. The run metadata keeps the event cursor.
- Capabilities: TreeWorkspace, StepPersistence, ConversationSearch(scope=conversation), RepoContext, Skills, TieredCompaction (ClearToolResults, then SummarizingCompaction with the summary model), ToolOutputLimits (truncate at 8000), Caching, WarnOnCacheBusts, DetectLoops, SystemReminders (commit reminder), RepairToolArguments. New harness extras: repair-tool-arguments, skills.
- code/tree_workspace.py: read-only workspace at /repo with the 5.4 rules (no symlink, regular file, one link, same device, at most 1 MiB). A refused entry is absent.
- Tools: CODE_TOOL_NAMES that the definition turns on, minus llm_hidden of the last valid agent.toml, through ToolExecutor.execute. The current definition is read before each call (shadow fails closed). A call of another name fails with unknown_tool and an audit row.
- Turn end: CodeRuntime.reload(agent, turn_end, start_if_idle=True) when the turn ended ok or made a tool call. reloaded is true for the outcomes reloaded and failed.
- Tests: test_code_conversation.py (139). mise run check passes: app 3324 passed and 9 skipped, integration 57 and 10, frontend 397, lint and mypy clean. No root run in the app image: the runner adds no root-only path (the tree reads use repos/tree.py as before).

Decisions for the review:
- A turn that failed before any tool call (provider outage, used-up budget) makes no reload, so an outage cannot count as a failed fix attempt.
- The conversation is no code origin: a call that needs approval goes to the approval gate, and the turn waits for it (source code_turn).
- The meter purpose is code_turn, and provider_calls.invocation_id holds the run ID, not the ID of an invocation row. Tool audit rows have the same ID.
- The update entries include agent_toml_apply_failed events with their partial changes and the error.
- A failed model run leaves a complete snapshot with an unanswered prompt. The next turn continues from it (test); the update of that prompt shows once.
- An oversized AGENTS.md is absent from the instructions, with no note to the agent.
- GET wakes reports runner true only with code_agents on (docs/api.md).

Notes for later tasks:
- search_conversation_history and load_capability do not go through the tool executor. Their scope: the conversation id is derived on the server from the agent ID, and the scope conversation refuses another run_id (test); the skills come only from the tree of the agent through the read-only workspace.
- Each ok turn reloads, and a reload of a turn of another reason lifts each block for one more attempt (TASK-66.8.1). A daily schedule turn or a chat message thus lifts blocks with no code change, and the HA repair issue can flap.
- The step store has no retention, and the rows of a deleted agent stay. ConversationSearch lists every run of the store on each call. TASK-66.16 or a follow-up should add retention.
- Pending change requests are not in the state yet (TASK-66.9). The N2 crash note, the git argument allowlist and the 5.4 checks before a commit stay for TASK-66.8.4. FileSystem and Shell plug in through ConversationParts.workspace and extras (TASK-66.8.3).

Review fix round (commit d64a688):
- S1: CappedRepoContext cuts AGENTS.md in the instructions to 32 KiB (AGENTS_MAX_BYTES, at a UTF-8 boundary, after RepoContext.before_run). The prompt has an Agent files part (after the state): a cut AGENTS.md with its size, an AGENTS.md that is not in the instructions with the reason (tree_workspace.check_file: absent, symlink, folder, not regular, other file system, hard link, above 1 MiB), and each skipped skill (Skills.load on a TreeBackend, messages in a hagent_data frame). The part shows only with a problem.
- S2: Git.code_identity: a temporary index with the tree of main plus add --all of src, agent.toml and env, then write-tree, then one object ID for each path. Untracked files count; a commit or a change of state/ does not change it; the repository index does not change. Migration 1460 adds attempt_code and failed_code to code_fingerprints. A failed attempt copies attempt_code to failed_code. A reload in a turn with no failures lifts a block only when the code identity is known and differs from failed_code. The runner skips the turn_end reload when the wake has no failures and the code identity did not change during the turn. Decision: an error turn always reloads, so that the same code fails the attempt and the fingerprint can still reach its block.
- S3: operator text in a registered hagent_operator element (wrap with source=OPERATOR.md). Preamble: only that element directly after the preamble is operator text. Tests: a forged element in AGENTS.md and in a failure case is escaped.
- S4 (lead decision): turns.max_tokens (default 2,000,000, 10,000 to 50,000,000) replaces budget.max_tokens for turns. compaction_target = min(60,000, max_tokens // 10). Definition, types.ts, help.ts, DefinitionForm, fixture and docs/api.md updated.
- N1: Updates holds the shown events, a dropped count (SQL count of events that show) and the cursor (the newest event ID read, also events with no change lines). Total size limit MAX_UPDATE_CHARS = 60,000; the newest updates win.
- N3: nested_traversal=False (no harness precedence sentence) plus a preamble rule that OPERATOR.md wins over each AGENTS.md, each skill and the prompt.
- N5: docs/api.md states that a call that changes HA, an audited call and a denial have an audit row; a read has none.
- N6: max_snapshots_per_run=3 on SqliteStepStore and InMemoryStepStore. The harness retain set always keeps the newest complete snapshot, which continue_run reads. Test: the next turn continues after a prune.
- N7: turns.max_minutes (default 30, 1 to 240) through asyncio.timeout; the error starts with limit:.
- N9: design 11.2 lists the skill catalogue before AGENTS.md; 11.3 and section 13 have the as-built notes.
- N2 (skill catalogue escaping) stays open for the harness. N4 and N8 are in the TASK-66.8 notes.
- mise run check passes (3344 app tests, 397 frontend tests, integration tests).

Follow-up (commit 1019f4f): a turn with no failure and no code change still reloads when a blocked fingerprint has failed_code other than the current code identity (else an error turn that changed the code loses the retry of another blocked fingerprint). updates_text stops at the first block that does not fit (no gap). Only the expired turn timeout gives the turns.max_minutes error. mise run check passes (3347 app tests).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Conversation runner for code agents on a Pydantic AI Agent with harness capabilities, behind the code_agents flag, bound to the waker of TASK-66.8.1. Instructions: preamble, OPERATOR.md in a registered hagent_operator element (escaped everywhere else; only that element is operator text), skills, AGENTS.md (capped at 32 KiB; nested AGENTS.md off), then state and wake reasons, with agent-controlled text in data frames and an Agent files part for cut or skipped files. History in the harness SqliteStepStore (3 snapshots per turn), ConversationSearch for the own agent, compaction tied to the new turns.max_tokens (default 2,000,000), caching, DetectLoops, commit reminders and tool-argument repair; a wall-time limit turns.max_minutes (default 30). Every executor tool keeps scope, budgets, audit and shadow mode. agent.toml change lines reach the history as update entries. Reloads at turn end only when the code changed, failures occurred, or a block on old code needs one retry, so blocks do not flap. Verified: mise run check (3347 app tests), 139 conversation tests on function models, and an independent review (4 should-fix, all fixed).
<!-- SECTION:FINAL_SUMMARY:END -->
