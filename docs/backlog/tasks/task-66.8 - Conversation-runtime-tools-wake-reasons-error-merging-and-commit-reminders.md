---
id: TASK-66.8
title: 'Conversation runtime: tools, wake reasons, error merging and commit reminders'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-12-07 16:33'
labels:
  - code-first
dependencies:
  - TASK-66.6
  - TASK-66.7
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 85000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run the LLM side of a code agent (design sections 11 to 13) with Pydantic AI and harness capabilities: FileSystem and Shell on a sandbox workspace backend with protected paths read-only, RepoContext, Skills, StepPersistence with a SQLite store, ConversationSearch, compaction, caching and DetectLoops. Add the hagent tools (code.test_invoke, code.reload, git.*, logs.*, python.run). Start turns only for the wake reasons of section 11.1, merge error wakes by fingerprint, apply the rate limits and the fix-attempt limit, and add commit reminders.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 No invocation ever starts a turn directly; turns start only for the listed wake reasons
- [x] #3 A burst of 1000 failures with two fingerprints causes one turn, which shows both fingerprints with counts
- [x] #4 A dirty tree older than the reminder interval adds a `commit_reminder` wake reason, merged with other pending reasons
- [x] #5 Tests and `code.test_invoke` run in a new sandbox process in test mode and never touch the live worker
- [x] #6 The turn instructions hold `OPERATOR.md` before `AGENTS.md`, and the preamble states that `OPERATOR.md` wins on a conflict
- [x] #7 The preamble tells the agent to commit durable files in `state/` and to git-ignore high-churn files
- [x] #8 The change lines of each `agent_toml_applied` event (TASK-66.6) reach the history of the code agent as update entries, and a test proves it
- [x] #9 Issues turns follow the fixed pacing of TASK-82.4 (10 min apart, fingerprint backoff up to 2 h); repeated issues turns without a fix raise a notification-only repair issue that a quiet day clears (replaces #4 after TASK-80.2 and TASK-82.4)
- [x] #10 Changes of the operator section and guarded paths go through the guard of design 7.3: a file-tool or command change is checked, a failed check blocks the commit, and the brain folder is read-only (replaces #5 after TASK-109 and TASK-159)
- [x] #11 Attention of many invocations with the same text merges into one entry with a count and follows the issues-turn pacing (replaces #9 after TASK-82.4)
- [x] #12 The one-off worker of hagent invoke runs on its own outer UID <agent>/test; commands run in place as the worker UID with the RLIMIT_NPROC room of TASK-187 (replaces #13 after TASK-87 and TASK-187)
- [x] #13 Each new conversation tool (git.*, logs.*, code.*, the client library that replaced python.run) has a test that an out-of-scope call never reaches HA, a store or another agent's data; the search tool and its scope test belong to TASK-66.10 (replaces #8)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
TASK-66.8 is too large for one reviewable change. It splits into four ordered subtasks. Each subtask owns these acceptance criteria of TASK-66.8:

| Subtask | Content | ACs of TASK-66.8 |
|---|---|---|
| TASK-66.8.1 | Wake intake, merge, rate limits, fix-attempt block with repair issue, commit reminders, request-decision intake, turn-starter protocol | 1, 2, 3, 4, 6, 9, 10 |
| TASK-66.8.2 | Conversation runner: Pydantic AI Agent, instruction order, SQLite StepStore, harness capabilities, agent.toml history entries | 1, 11, 12, 14 |
| TASK-66.8.3 | FileSystem and Shell on a sandbox workspace backend, test runs with an own outer UID | 1, 5 (files), 7, 13 |
| TASK-66.8.4 | git.*, logs.*, python.run, code.test_invoke, code.reload, scope and shadow tests | 1, 5 (commit), 8 |

The search tool of AC8 needs the index of TASK-66.10. TASK-66.8.4 or TASK-66.10 adds it.
Close TASK-66.8 when all four subtasks are done.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.2 review (N2): a crash plus a definition change records a false restore. Sequence: the sync writes v2, the app crashes, the operator saves v3, the app starts. The next sync sees tree = v2, committed = v1, approved = v3, and records protected_file_restored with the reason changed. Low impact. Possible fix: accept a tree that holds the rendering of any definition version since the last operator commit, or record the version that the app wrote. Also from N6: log and diff accept --output, and commit(paths=None) adds the whole tree (also an embedded repository as a gitlink). Add an argument allowlist and the 5.4 checks before agent input reaches git.

From the TASK-66.2 fix round (N3): repos/tree.py read_file refuses each file whose mode is not 0600 (reason mode). Today only the protected-file sync calls it. A read of a file that the agent writes (for example agent.toml) needs a variant without the mode check.

Handoff from TASK-66.6 (AC2 history part): agent.toml changes are recorded only in the agent_toml_applied event. Code agents have no epoch yet, and the epoch mechanism cannot pick these changes up later. This task must write each agent.toml change line into the history as an update entry.

From the TASK-66.7 review (S1): the tests of the conversation tools must cover shadow mode. For a code agent in shadow mode, each write tool that the conversation can reach (for example ha.call_service, peer.send, output.set) records a would-be write and does not leave the app. ToolContext.shadow comes from the definition, so the conversation context needs no flag, but a test must prove it.

TASK-66.8.1 is built (wake intake, merge, rate limits, fix-attempt block with the HA repair issue, commit reminders, request-decision intake). TASK-66.8.2 to TASK-66.8.4 remain. The search scope test of AC8 moved to TASK-66.10.

Later (TASK-66.8.1 review N2): agent code that changes its fingerprint after each reload never reaches the fix-attempt limit. The rate limits still hold (12 error turns and 24 turns each day), but the app never raises the repair issue. Add a block for each agent, for example after N error turns with a reload and no fall in the failure count.

From the TASK-66.8.2 review (N4): the conversation tools read only the mode again before each call. The scope, the approval rules and the tool set stay at the turn-start snapshot, as for pipeline invocations. If the operator narrows a scope, turns a tool off or disables the agent during a long turn (approval waits of up to 300 s each, 20 tool calls), the old rules apply until the turn ends. Possible fix: use the current definition for the ToolContext when it is narrower, or stop the turn when the definition changes.

From the TASK-66.8.2 review (N8): wake_text puts the chat text in the prompt with no hagent_data frame. Today no code calls Waker.chat outside the tests. When the chat intake comes, decide the trust level: a chat from the management UI is operator text, and each other source needs a frame.

Handoff from TASK-66.8.3: code.test_invoke must run on TestRunner (code/test_runs.py) as the outer UID <agent ID>/test. TestRunner.run takes the bash code, stdin and extra variables, and counts toward runs_per_turn. The runner has no channel in test mode yet: a test invocation needs one, with the dry-run behaviour of section 16. The code.test_invoke parts of TASK-66.8 AC7 and AC13 close in TASK-66.8.4; TASK-66.8.3 proved them for run_command.

Acceptance audit 2026-12-07 (read-only reviewer, impl2 efb8fb94): 99 app tests + 14 integration tests + 11 shadow tests passed for the criteria. Original criteria 4, 5, 9, 10 and 13 were replaced by later design (TASK-80.2, 82.4, 84, 87, 109, 159, 187) and are restated as #9-#12 in their current form; original #10 (request_decision) removed by TASK-159. #13 drops the search tool, which TASK-66.10 owns. Follow-ups still open became TASK-201..205.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Conversation runtime built through TASK-66.8.1-66.8.4. Each criterion, in its current form after later design changes, has passing tests (audit 2026-12-07). TASK-66.8.5 is obsolete (TASK-159 removed approvals). Open follow-ups moved to separate tasks.
<!-- SECTION:FINAL_SUMMARY:END -->
