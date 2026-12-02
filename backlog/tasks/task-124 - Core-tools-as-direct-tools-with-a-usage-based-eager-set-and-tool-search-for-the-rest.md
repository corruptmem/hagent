---
id: TASK-124
title: >-
  Core tools as direct tools, with a usage-based eager set and tool search for
  the rest
status: To Do
assignee: []
created_date: '2026-12-02 08:26'
updated_date: '2026-12-02 08:26'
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
- [ ] #1 Each core tool is a direct tool (deferred unless in the eager set) and still callable inside run_code; every call keeps the scope check, metering, shadow mode and audit
- [ ] #2 The eager set is one named list with a comment that it comes from measured usage; all other tools are deferred through ToolSearch; a test checks the first request's tool list holds exactly the eager set plus tool_search
- [ ] #3 tool_search finds each deferred tool by a natural query (test: 'probability yes or no' finds llm__decide; 'current state of an entity' finds ha__get_state)
- [ ] #4 Friendly names for any new tool names in frontend/src/toolNames.ts and the fixture; docs and a changes/ fragment
<!-- AC:END -->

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
<!-- SECTION:NOTES:END -->
