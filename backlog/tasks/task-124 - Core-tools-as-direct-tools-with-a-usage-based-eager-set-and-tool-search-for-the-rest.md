---
id: TASK-124
title: >-
  Core tools as direct tools, with a usage-based eager set and tool search for
  the rest
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 08:26'
updated_date: '2026-12-02 09:06'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 167000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02: every hagent core tool that is now only inside run_code (code mode: ha__get_state, ha__find_entities, ha__get_history, ha__get_statistics, ha__call_service, knowledge__list/read/search/write/delete, llm__ask, llm__decide, output__set) must also be offered as a direct tool, and stay available in run_code for batching. Load only the most used tools eagerly; offer every other tool through tool search (ToolSearch deferral) instead of sending its full definition in every request. Usage of 326 live turns (3197 direct calls; see the lead's tool-usage table in the task notes) sets the eager set: read_file, edit_file, run_command, update_task_statuses, git__status, git__commit, git__diff, update_task_status, search_files, logs__read, read_plan, run_code, write_plan, logs__invocations, smart_search, write_file, logs__errors, list_directory, search_conversation_history, plus the tools that the turn contract needs (goal tools: set_goal, claim_goal_done, wait_for_milestone, report_blocked; load_capability; tool_search) . The logs__ tools move from deferred to eager. Everything else, including the newly direct core tools, is deferred and found with tool search; llm__decide gets a description that makes a search find it for any yes/no, choice or score judgement.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each core tool is a direct tool (deferred unless in the eager set) and still callable inside run_code; every call keeps the scope check, metering, shadow mode and audit
- [x] #2 The eager set is one named list with a comment that it comes from measured usage; all other tools are deferred through ToolSearch; a test checks the first request's tool list holds exactly the eager set plus tool_search
- [x] #3 tool_search finds each deferred tool by a natural query (test: 'probability yes or no' finds llm__decide; 'current state of an entity' finds ha__get_state)
- [x] #4 Friendly names for any new tool names in frontend/src/toolNames.ts and the fixture; docs and a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read the harness CodeMode and the Pydantic AI ToolSearch sources. Result: CodeMode puts each tool either in run_code or on the wire, never both. ToolSearch defers the tools that its selector picks.
2. Add EAGER_TOOLS in code/capabilities.py: one named constant from the measured usage, plus the tools of the turn contract. Change the deferral predicate to 'not in EAGER_TOOLS'. Remove DEFERRED_PREFIXES.
3. Add DirectCodeMode, a CodeMode subclass. Its get_wrapper_toolset wraps a CodeModeToolset over its own FunctionToolset of the core tools, and combines it with the turn toolset. The direct core tools and the run_code functions are the same ModelTool objects, so each call goes through ToolExecutor.execute. The copies are outside the ToolSearch corpus, so run_code has them from the first request.
4. Give llm.decide its own description with the words of a judgement. Regenerate the client library.
5. Tests: the first request holds exactly the eager set; each core tool is direct and in run_code; run_code works before any search; the local keyword search finds llm__decide and ha__get_state; a searched direct call outside the scope never reaches HA or the store. Fix the tests that called deferred tools directly.
6. Docs (design-code-first 19.1), the changes fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
turns 326 direct tool calls 3197
  813 read_file
  593 edit_file
  254 run_command
  152 update_task_statuses
  151 git__status
  130 git__commit
  125 git__diff
  106 update_task_status
   96 search_files
   87 logs__read
   79 read_plan
   75 run_code
   67 write_plan
   66 logs__invocations
   51 smart_search
   45 write_file
   45 logs__errors
   34 list_directory
   32 search_conversation_history
   27 web_search
   27 code__test_invoke
   21 tool_search
   21 run_workflow
   19 delegate_task
   16 add_task
   13 git__log
   10 load_capability
   10 find_files
    8 wait_for_milestone
    6 write_memory
    5 git__restore
    4 remove_path
    3 set_goal
    2 git__show
    1 code__reload
    1 read_memory
    1 python__run
    1 file_info
calls inside run_code:
   26 knowledge__search
   12 ha__get_state
   11 ha__get_history
    9 knowledge__list
    5 ha__find_entities
    4 knowledge__read
    3 output__set

Builder notes (2026-12-02):
- Harness CodeMode cannot keep a tool both in run_code and direct: CodeModeToolset places each tool native, sandboxed or hidden. DirectCodeMode (code/capabilities.py) overrides get_wrapper_toolset: a CodeModeToolset over its own FunctionToolset of the core tools, combined with the turn toolset. The names stay the same in both places (ha__get_state), because the copy toolset only exposes run_code. The direct tool and the run_code function are the same ModelTool, so both go through ConversationTools.run -> ToolExecutor.execute.
- EAGER_TOOLS is one frozenset with the measured-usage comment. _deferred = name not in EAGER_TOOLS. DEFERRED_PREFIXES is gone. report_blocked is in the set for TASK-118; a turn without it is no error. tool_search is a native tool on the test model; the local fallback is search_tools, which ToolSearch never defers.
- Newly deferred: advisor, delegate_task, run_workflow, the memory tools, add_task, remove_task, find_files, file_info, create_directory, remove_path, git__log, code__reload, and the direct core tools. logs__* are now eager.
- llm.decide has its own description (LlmDecide.description). Regenerated client/src/hagent (llm.py, _commands.py) and the template uv.lock hash (python -m hagent_app.code.wheel --lock).
- AC3 test uses the Pydantic AI local keyword search (keywords_search, max_results 10) over the deferred definitions of a real turn. A native provider search (OpenAI, Anthropic) runs its own algorithm on the same text; no offline test covers that.
- Tests changed because tools became deferred: test_code_memory (long turn searches first; memory tools no longer in first request), test_code_compaction (stand-in file tools renamed read_file/write_file, eager names), test_code_instruction_state (advisor found by search). No new tool names, so the frontend map and fixture did not change.
- Ran (touched and related, fake models only): test_code_capabilities, test_code_memory, test_tool_names_fixture, test_pydantic_ai_private, test_code_compaction, test_code_instruction_state, test_code_library, test_code_calls, test_code_cache_compaction, test_code_conversation, test_code_llm, test_code_shadow, test_code_turn_tools, test_inspect, test_tool_executor, test_code_files, test_changelog, test_code_goal, test_code_compaction_steps, test_code_refusal, test_code_transcript, test_code_chat, test_code_turn_cost, test_code_runtime, test_code_cli, test_code_wakes, test_code_required_outputs: all pass. ruff, ruff format, mypy pass. Full check not run.

Review follow-up: the eager-set test also fails on a stale name in EAGER_TOOLS (only report_blocked and tool_search may be absent). The long turn asserts tool returns of search_memory, write_memory, advisor and delegate_task, so a call of an unrevealed tool cannot pass as a retry. New AC3 test on the turn path: a search_tools call returns llm__decide / ha__get_state, and the next request offers it. frontend/src/help.ts: new tool_search help text; npm run check passes (524 tests).
Open for the lead: (1) live behaviour change: advisor, delegate_task, run_workflow, the memory tools, add_task/remove_task, find_files, git__log and the direct core tools now need a search first. (2) Parallel builders (TASK-118, TASK-121, TASK-109): a new tool is deferred unless it is in EAGER_TOOLS. (3) client/src/hagent/* and the uv.lock wheel hash: on a merge conflict, regenerate (python -m hagent_app.code.library, then python -m hagent_app.code.wheel --lock); do not resolve by hand. (4) Not tested offline: the native provider search (OpenAI Responses). The default search_tools description says it cannot find capability-owned tools; a live check should confirm that the model searches for advisor and delegate_task.

Lead follow-up: ToolSearch gets tool_description=TOOL_SEARCH_DESCRIPTION. It names the deferred groups (delegate_task, run_workflow, advisor, memory, HA, knowledge, llm with llm__decide for yes/no, choice and score) and tells the model to search when it needs a tool it does not see. Test: a model with no native tool search gets search_tools with this description. Limit: with strategy None, a provider with a hosted native search (OpenAI Responses) drops the local search_tools and uses its own description, so the text does not reach that request. strategy='keywords' would send it everywhere (client-executed search), at the cost of the provider's own search.

Merged impl2 (debb7eb, clean, includes TASK-118). The client library and the uv.lock wheel hash did not change after regeneration. After the merge: 333 touched tests pass (capabilities, memory, tool-names fixture, pydantic_ai private, compaction, instruction state, library, goal, conversation, transcript, cache compaction, changelog). mypy, ruff and npm run check (525 tests) pass.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Every core tool (ha, knowledge, llm, output) is a direct tool and stays in run_code (DirectCodeMode); EAGER_TOOLS (measured usage: file, plan, git, run_command, run_code, logs, search, goal tools) load eagerly, every other tool through tool search; llm__decide described for yes/no, choice and score judgements; a tool search description names the deferred groups (OpenAI uses its hosted search). Full check 4265 + 525 passed. Released in 0.5.22.
<!-- SECTION:FINAL_SUMMARY:END -->
