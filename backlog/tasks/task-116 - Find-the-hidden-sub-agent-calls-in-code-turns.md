---
id: TASK-116
title: Find the hidden sub-agent calls in code turns
status: To Do
assignee: []
created_date: '2026-12-02 02:16'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 159000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live turn 279 of the Heating Controller (code) agent (2026-12-02 01:01) has 19 provider calls with purpose code_sub_agent on the summary model, in two parallel chains of about 10 requests each (input 3.9k to 12.4k tokens growing, output 15 to 111 tokens, so a tool-using loop), between the second and third main requests (01:01:18 to 01:01:37). The transcript of that turn has no delegate_task or run_workflow step: the second response's visible tool calls are search_files and read_file, and the parts before include a provider compaction marker. The turn footer therefore shows 'Sub-agent: gpt-6-luna' with no step to explain it. Only helper_agent (code/capabilities.py) uses PURPOSE_SUB_AGENT; SubAgents and DynamicWorkflow use it. Find what started the two chains (a hidden or filtered tool call, a capability that delegates without a tool part, or a mislabelled purpose), and make every model call of a turn traceable to a visible step.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The cause is identified with evidence (reproduction with a fake model or the live run's stored history)
- [ ] #2 Every provider call of a turn maps to a visible step in the transcript or trace (a delegation shows its task and answer); a test proves it for sub-agents and workflows
- [ ] #3 If the purpose label was wrong, it is fixed and tested
<!-- AC:END -->
