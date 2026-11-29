---
id: TASK-66.19
title: Pydantic AI 2.77 and the full capability set for code turns
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-29 13:38'
updated_date: '2026-11-29 21:47'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Upgrade pydantic-ai-slim 2.77 and pydantic-ai-harness 0.77; fix renames; check green; commit.
2. Fix the compaction of code turns (lead evidence: history at 133k-148k against a 60k target); long-turn test.
3. Add a capabilities section to the definition (core.toml): one bool per capability, all true by default; one builder in code/capabilities.py; a parametrized opt-out test.
4. Add the capabilities in small commits with tests. Models of capabilities go through model_for with an own meter purpose.
5. Code mode: harness CodeMode (Monty), not IPythonCodeMode (not a sandbox: model code would run as the app process with HA admin access). Keep python.run.
6. One shadow test per tool path (code mode, sub-agents, dynamic workflow, background tools, tool search, deferred calls).
7. Docs: design-code-first capability table, api.md, CHANGELOG; front end form and help text.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- Upgrade: the template env lock does not pin pydantic-ai. bubblewrap_sandbox._seccomp is still private in 0.77 (NETWORK_FILTER_BASE64, no public re-export), so the pinned private import stays. The harness Summarize action now prepends its own header: ToolResultLimits returns the reducer text unchanged. Pydantic AI 2.77 sends minimal as low on GPT-5.1 to GPT-5.5 through a custom base URL; tests follow.
- Compaction: reproduced the live warning with a fake model that reports chars/4 usage. The kept tail held ~170k chars of old write_file arguments. Fix: ClearToolResults(clear_tool_inputs=True) and SummarizingCompaction(keep_tokens=target/4). test_code_compaction.py proves 3 long turns stay at the target and fails without the fix.

- Capabilities: definition table capabilities (core.toml [capabilities]), 23 bool flags, all true. code/capabilities.py builds the list (turn_capabilities). Front end: form checkboxes and help text; defaults fixture updated.
- DEVIATION (operator to decide): IPythonCodeMode is not used. It is not a sandbox: the kernel runs model code as the app process (HA admin access, secrets, DB), which breaks the AGENTS.md safety rule; the kernel cannot run in the sandbox either (Jupyter needs Unix sockets, the seccomp filter refuses them). The code mode is the harness CodeMode (Monty), on by default, folding the core hagent tools (ha.*, knowledge.*, llm.*) into run_code. python.run stays: Monty does not run the agent env or the client library. So AC4 holds for the reasoning settings (Thinking) and not for python.run.
- Thinking: for code turns the chat model comes from the factory without the effort; Thinking(effort) sends it; MeteredModel.reasoning_effort/_sent are set so the meter row stays the same. With no effort set, Thinking(True) asks for the provider default (a change: before, nothing was sent).
- SmartSearch covers only the code search part of TASK-66.10 (the tree). The search over invocation records and turns stays open in TASK-66.10. SmartSearch needs a command workspace with rg, so it is offered only with run_command; its rg listing is a sandbox run counted against sandbox.runs_per_turn; each search can make up to 128 judge calls (purpose code_smart_search).
- NativeCompaction: MeteredModel.compact_messages now goes through the meter (it refused before). For a model with supports_compaction_on_demand (OpenAI Responses), CompactAtTarget + NativeCompaction replace TieredCompaction; purpose code_compaction via CompactionPurposeModel. OpenRouter keeps TieredCompaction.
- Memory: harness Memory with TreeMemoryStore (code/memory_store.py) on knowledge/memory/, each op a tree tool call through the gate/executor (audit, scope, quota, UID). Only with file tools. Design 11.3 updated: the TASK-66.18 reasons against Memory no longer hold with this store.
- Model calls: every capability model goes through model_for (summary model) with PurposeModel: code_advisor, code_sub_agent (sub-agents and workflow), code_judge, code_smart_search, code_file_understanding, code_compaction. Advisor native=False so it is metered locally. WebSearch/WebFetch native tools are optional=True (unsupported model: left out, no error; WebFetch is not supported by OpenAI or OpenRouter today).
- Deferred calls: HandleDeferredToolCalls refuses every deferred call; approvals stay in the executor.
- Safety tests (test_code_capabilities.py): shadow HA write recorded, not sent, for code mode, sub-agent, workflow, background tool, searched tool; a deferred call is refused and never reaches HA. Opt-out: parametrized builder test for each flag, core.toml render test, definition opt-out reaching the turn. Memory: test_code_memory.py (audit row, prompt injection, path escape, other tree out of scope, stale version).
- Existing feature tests now use PLAIN_CAPABILITIES (helpers/code.py) so their request shapes stay; the capability tests cover the defaults.
- Observed, not changed: the conversation ToolOutputLimits (Truncate band only) registers the harness read_tool_result and grep_tool_result tools. They read only spills, and the Truncate band makes none, so they return nothing. A follow-up can drop them.

- Review follow-up: test_code_compaction.py now runs the 3 long turns with every capability on (default definition), on the TieredCompaction path and on the provider path (a model with supports_compaction_on_demand). Both stay at the target. The provider path found a gap: the trigger used only the reported usage, which a stream that stops early under-reports; CompactAtTarget now takes the larger of the usage and an estimate of the history, the instructions and the tool definitions. The compaction call has the purpose code_compaction.
- Out-of-scope tests: a live agent's out-of-scope HA call from run_code, delegate_task and run_workflow is denied with out_of_scope, and HA gets no call.
- Smoke turn with the file tools and every capability on (test_code_memory.py): write_memory, smart_search, run_command and run_code are offered; the file write works.
- core.toml of existing trees: the new [capabilities] table reaches them by the existing sync (worker start, git.commit, definition change), which writes and commits the new rendering as operator. No migration needed.
- Thinking with no effort set: Thinking(True) asks for the provider default; the meter records no effort (documented in design 19.1).
<!-- SECTION:NOTES:END -->
