---
id: TASK-117
title: Parallel workflow helpers share one request limit and fail
status: To Do
assignee: []
created_date: '2026-12-02 07:34'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 160000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live turn 279 of the Heating Controller (code) agent: run_workflow ran two helper sub-agents in parallel with asyncio.gather; after 19 summary-model requests in 19 s the workflow failed with 'sub-agent helper raised UsageLimitExceeded: The next request would exceed the request_limit of 20'. The two helpers share one usage limit (HELPER_REQUESTS = 20 through DynamicWorkflow sub_agent_usage_limits in code/capabilities.py), so a two-way parallel review fails at about 10 requests each and the whole workflow result is lost.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each helper run in a workflow gets its own request limit (or the workflow limit scales with the number of helpers), with a total cap that stays bounded
- [ ] #2 A helper that hits its limit returns its partial answer and a clear note instead of failing the whole workflow, if the harness allows it
- [ ] #3 Tests with a fake model: two parallel helpers each making 15 requests finish; a runaway helper is still stopped
<!-- AC:END -->
