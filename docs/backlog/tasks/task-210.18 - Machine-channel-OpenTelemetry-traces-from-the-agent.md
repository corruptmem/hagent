---
id: TASK-210.18
title: 'Machine channel: OpenTelemetry traces from the agent'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 01:39'
updated_date: '2026-12-25 21:06'
labels:
  - machine
  - observability
dependencies:
  - TASK-210.15
parent_task_id: TASK-210
ordinal: 298000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the trace interface of ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md as the spec (TASK-210.15) gives it. An OTLP endpoint on the channel takes traces of the agent (tool calls, sub-agents, background work, model steps with the GenAI conventions). The app stores the spans with limits and retention, shows them in the trace view, and links a span to the message or inbox item that started it. The spans are not trusted: cost, budget, audit and security come from the app records only. Consider replacing the Hagent-Run header grouping of TASK-210.9 AC #3 with the trace context.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The agent sends OTLP traces to the channel; the trace view shows the spans in a tree, linked to the message or inbox item (test)
- [x] #2 Size, rate and retention limits apply; a span past a limit is dropped and counted, never an error for the agent (test)
- [x] #3 No cost, budget or audit value comes from a span (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add opentelemetry-proto, protobuf and googleapis-common-protos. Decode OTLP/HTTP (protobuf and JSON, gzip) in machine/otlp.py, off the event loop, span by span.
2. Migration: traces, spans, message store, references, hourly counts, size counter; trace_id and span_id on provider_calls and tool_audit with partial indexes.
3. machine/traces.py: cuts, content addresses, hourly and daily limits, size limits, retention, garbage collection of model messages. A dropped span adds only to an hourly count.
4. machine/trace_routes.py: POST /otel/v1/traces, /metrics and /logs on the channel. No 429, 502 or 503 on this path. OTel variables in /opt/hagent/env.
5. common/traces.py: the trace context of a channel call goes into each model call and HA call record, and into messages (POST and PATCH).
6. machine/trace_api.py: the turn list (search, type and time filters, pages), one turn, the span tree with app records. Turn cost in the chat from the meter records.
7. Harness setting trace_limits (machine) with its fields on the Retention page.
8. Tests for AC 1 to 3 and for agent isolation; docs/api.md, docs/design-machine.md, changes/TASK-210.18.md, report.
Out of scope: the trace panel (TASK-210.27), the default agent (TASK-210.19), the trace context of harness requests (TASK-210.17 branch), output writes (/outputs answers 501).

Fix round after the review (B1, B2, S1 to S5, N1 to N8):

9. Count nested protobuf fields and JSON values, and limit the depth, before a parse (OTLP body, JSON text of a content attribute, /llm/ body). Limit an OTLP JSON body to 8 MiB.

10. Store each resource and scope once by address. Stop a value conversion at 8 KiB. Add the hourly byte limit mib_per_hour.

11. Build the trace answer from stored JSON text, with byte limits for spans, messages and records.

12. Give the trace paths their own count of open requests. Fix the nits. Add a test with the hostile shape of each finding.

Second fix round after the re-review (S1, S2, N1, N2):

13. Merge main. Limit one model message to 4 MiB before the conversion, keep the canonical JSON as bytes, and convert one message at a time. End the count of the request after a refused text. Accept a UTF-8 byte order mark. Extend TASK-210.31.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: the OTLP/HTTP endpoint on the channel, the span store with one copy of each model message, the limits and the retention (setting machine.trace_limits), the links to inbox items, messages, requests, model calls and HA calls, and the routes for the turn list, one turn and the span tree.

Evidence: app/tests/test_machine_traces.py (41 tests). AC 1: test_the_spans_come_back_as_a_tree_under_the_item. AC 2: test_spans_past_a_limit_are_dropped_and_counted, the retention test and the size limit tests. AC 3: test_no_cost_budget_or_audit_value_comes_from_a_span and test_only_the_trace_modules_read_the_span_tables. The frontend check passes.

Not in this task: the trace panel (TASK-210.27), the default agent (TASK-210.19), and the trace context of output writes (the channel does not serve /outputs yet). Live data from a real agent is still open. Build notes: docs/design-machine.md section 18.6.

Fix round after the review: B1, B2, S1 to S5 and N1 to N8 are fixed. The app counts nested fields and JSON values before a parse, converts and stores each resource and scope once, and stops a value at 8 KiB. The trace answer joins stored JSON text and has byte limits for spans, messages and HA requests. New setting field mib_per_hour (default 256). The trace paths have their own limit of 64 open requests. The same JSON limit applies to /llm/.

The trace route changed for TASK-210.27: resource and scope of a span are addresses of the new map sources, and spans_omitted and request_omitted are new. The migration 20261210110031 changed in place, because no release has it: a database that already ran it from this branch must start again.

Evidence: app/tests/test_machine_traces.py (64 tests) sends each hostile shape of the review. Measured costs: docs/design-machine.md section 18.6. The other JSON paths of the channel are a follow-up task.

Second fix round after the re-review: S1, S2, N1 and N2 are fixed. main is merged (TASK-210.21). A content attribute with a model message above 4 MiB stays a normal attribute, cut at 8 KiB. This limit alone was not enough: 8 messages of 3.9 MiB still raised the memory by 923 MiB. The decoder now keeps the canonical JSON as UTF-8 bytes and converts one message at a time, and the same request raises it by 348 MiB. A content text past 1,000,000 values ends the parse of the later content texts of the request: 16 such texts now need 0.5 s. loads_bounded accepts a UTF-8 byte order mark, on /llm/ and on /otel/. TASK-210.31 has the four new cases.

Evidence: app/tests/test_machine_traces.py (68 tests) and app/tests/test_json_text.py (23 tests). Measured costs: docs/design-machine.md section 18.6.

2026-12-10: merged into main (d89b918f) after review, two fix rounds and a re-review. Full check green. Follow-up: TASK-210.31 (bounded JSON on the other channel paths). Not deployed (needs TASK-210.19); no real OTel exporter has sent a trace yet.

2026-12-25 backlog review at 6339f742. All criteria were checked. test_machine_traces.py passes. The code is in the live revision 78d11480.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The channel takes OTLP traces with limits and retention, and links each span to its item. No cost or audit value comes from a span. test_machine_traces.py proves the three criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
