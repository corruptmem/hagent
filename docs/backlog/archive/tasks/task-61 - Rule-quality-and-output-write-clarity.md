---
id: TASK-61
title: Rule quality and output-write clarity
status: To Do
assignee: []
created_date: '2026-11-26 00:33'
updated_date: '2026-11-26 02:22'
labels:
  - rules
  - turns
  - tools
dependencies: []
ordinal: 70000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the 2026-11-25 live review of the heating and occupancy agents. (a) The ha.call_service description says read access allows only data-only services and the prompt scope line does not say outputs are writable, although the scope check always allows an agent's own outputs: a heating turn concluded 'HA scope is read-only' and did not act. (b) Agreement templates were {{ true }} or compared the rule with itself ({{ output == rule_result }}), so shadow and promotion figures were meaningless, and templates parse prose results. (c) Agents accumulate drafts (heating: 30 rules in a day, 17 drafts) and used up guardrails.max_pipeline_changes_per_day (50). (d) Turn-to-turn intent is lost: only the result text reaches the next turn. User: the pipeline-change limit 'is only really to stop runaway code' and asked for 5000.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 ha.call_service description and the prompt scope line state that the agent's own outputs can always be set with ha.call_service at any HA level; a test asserts the wording and that an output write at level read reaches HA
- [ ] #2 Agreement templates also receive the service calls of the rule (rule_writes) and of the agent turn (agent_writes) in one normalised shape; docs and the hagent-rules skill show an action-based agreement
- [ ] #3 A rule save refuses an agreement template that does not reference agent_result or agent_writes, or that renders a constant, with a clear error
- [ ] #4 rule statistics and self.list flag drafts older than a configurable age that were never backtested; memory.rule_stats shows them
- [ ] #5 guardrails.max_pipeline_changes_per_day accepts up to at least 10000
- [ ] #6 An optional short per-turn note (for example a note field the turn sets via a tool, bounded) is added to that turn's history entry so the next turn sees the agent's intent
- [ ] #7 Docs (design, api, ADR where needed) and tests
- [ ] #8 An active rule that answers without writes, for invocations whose agent turns did write outputs, is flagged in rule statistics and refused at promotion (live case: the occupancy main rule answered every event for 11 hours with no writes)
- [ ] #9 An edit of an active or shadow handler or rule through self.update or a change_pipeline edit without set_state warns the agent in the tool result that the new version is a draft and no longer answers, and a draft review handler that receives no review is flagged (live case: the occupancy review handler stayed in draft after an edit, so every review went to the fallback)
- [ ] #10 A model-call handler's max_tokens is documented and named for what it is (the total-tokens limit of the whole handler run, including every resent context), the tool help and the hagent-review-loop skill say so, and a save warns when max_tokens is far below what max_tool_calls implies (live case: a terra review fork with max_tokens 8000 and 80 tool calls failed at 21k tokens)
<!-- AC:END -->
