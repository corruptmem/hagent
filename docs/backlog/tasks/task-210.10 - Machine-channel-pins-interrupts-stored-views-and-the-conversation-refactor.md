---
id: TASK-210.10
title: 'Machine channel: pins, interrupts, stored views and the conversation refactor'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 10:24'
updated_date: '2026-12-12 10:36'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.5
parent_task_id: TASK-210
type: feature
ordinal: 283000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up of TASK-210.5. TASK-210.5 delivered chat over AG-UI, agent-started runs (/ui/events), MCP Apps views in a double frame on a sandbox origin per agent, and the Origin check of the management API. This task finishes the operator surface of machine agents (docs/design-machine.md sections 5.7, 9 and 9.1) and moves the conversation delivery behind the harness interface (docs/design.md 6.3). The 208.1 review found that the scheduler, the chat API and the link still reach code-harness internals for the conversation feature.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The channel path /ui/pins works (it gives 501 with TASK-210.10 now). Pins of a machine agent show in the chat and the pins screen, as for the other harnesses
- [x] #2 An AG-UI interrupt (RUN_FINISHED outcome interrupt) shows as a pin. The operator answer resumes the run with RunAgentInput.resume (test)
- [ ] #3 The app stores the HTML of an MCP Apps view with the run record. A view of an old run shows when the mcp port is gone (test)
- [ ] #4 The view policy adds the domains that a view declares (_meta.ui.csp), within a limit (test)
- [x] #5 A chat message to a busy machine (machine_busy) waits and retries with a backoff instead of failing at once (test)
- [x] #6 The scheduler, the chat API and the link reach the conversation feature only through the harness interface. test_harness_reach covers it
- [x] #7 Settings has a 'check again' action for the availability check of a harness
- [x] #8 A machine agent has its own tabs below the Code tab (for example ports and machine state). Today the Code tab of a machine agent opens the definition view, because the machine descriptor has no tabs
- [ ] #9 The remaining items of the TASK-210.5 review are fixed, each with a test where it changes behaviour: (a) machine/origins.py: the head regex /<head[^>]*>/i also matches <header>; use /<head(\s[^>]*)?>/i. (b) machine/config.py origin_host: the comment 'the address guard applies' is wrong (origins.py builds a bare web.Application); fix the comment or bind origin_host to the UI publish address in the docs. (c) machine/ports.py delete_all has no caller: remove it. delete_port (ui.py) removes the row but leaves the Incus proxy device and its socket: remove both. (d) machine/agui.py stream_lines: buffer += chunk with find from the start is quadratic for a 4 MiB line in small chunks; use a bytearray and a scan offset. (e) frontend Entries.tsx (SystemRow) shows 'Agent turn' for path machine. (f) Cancellation of a machine run (RUN_ERROR cancelled, shielded record) has no test: add one with the fake agent. (g) Decide on a CI browser test for scripts/view-isolation (manual check today). (h) Retention for machine_runs of live agents (only deleted agents are pruned now), and the HTML of stored views (AC #3) must fall under the same retention
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. #9a: head regex /<head(\s[^>]*)?>/i in machine/origins.py, with a test.
2. #9c: remove ports.delete_all.
3. #9e: SystemRow meta label for path machine, with a vitest.
4. #6: move MODEL_KEY to a neutral module; replace MACHINE.owns in chat with a feature check; a test that scheduler, chat and link load no harness package.
5. #7: per-kind recheck in DescriptorRegistry, POST api/harnesses/{kind}/check in a thread; a harness with no bound runtime stays unavailable with restart_needed; Settings button for an unavailable harness. Docs and api.md.
6. Checks, screenshots, changes/TASK-210.10.md, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
TASK-210.5 fix round (review S1-S5, B1, B2) left the nits above for this task: the head regex, the origin_host comment, delete_all and the proxy device of a deleted port, the quadratic stream_lines, the SystemRow label, a cancellation test, the CI browser test decision and retention for live machine agents. Done in 210.5: stop() clears origins, a duplicate run ID gives bad_request, the missing idle read timeout is a documented choice, WebRTC and the Pydantic AI version are notes in design 9.1.

2026-12-10: ADR 2026-12-10 (split the machine channel) removes AG-UI. AC #1 (pins), AC #2 (interrupts) and AC #5 (busy retry) move to TASK-210.16 or no longer apply. AC #3/#4 (MCP Apps views) wait for a later decision on the view carrier. AC #9 items on machine/agui.py and the AG-UI run view no longer apply once TASK-210.16 removes that code. AC #6, #7, #8 and the other AC #9 items still apply.

2026-12-12 triage (TASK-210.10 builder). Each criterion against the code of main 39d7f38f.

- #1 pins: done. TASK-210.16 (ff6d238e) added GET /pins and DELETE /pins/<id> (machine/message_routes.py). MACHINE has Feature.PINS. The channel gives 501 only for /outputs now (LATER_PATHS).
- #2 AG-UI interrupt: obsolete. ADR 2026-12-10 (split the machine channel) removed AG-UI. A question with choices shows as a pin (TASK-210.16 AC #3).
- #3 stored view HTML and #4 view CSP domains: wait for the operator decision on rich views (TASK-210.20, decision D5). Not built.
- #5 busy retry: obsolete. A chat message to a machine agent is an inbox item (chat/component.py _send_machine). It does not fail on machine_busy. A full inbox gives inbox_full 409.
- #6 harness reach: still open. The scheduler uses the ConversationSink hook and imports no harness. The link imports no harness. chat/component.py imports hagent_app.code.message_model (MODEL_KEY) and calls MACHINE.owns, a kind check in the surface. test_harness_reach walks only from harness packages, so it does not see these edges.
- #7 check again: still open. DescriptorRegistry.check runs at start only.
- #8 machine tabs: done. ffee8388 (TASK-210.7) set tabs=("machine",). TASK-231.10 replaced the tabs with machine panels.
- #9a head regex: still open. The view code stays until TASK-210.20 (D5).
- #9b origin_host comment: done. TASK-210.6 added admission() in machine/origins.py: each request passes the address check of the Ingress guard.
- #9c: delete_port removes the row and the proxy device (machine/ui.py). ports.delete_all has no caller: still open.
- #9d quadratic buffer: done. ff6d238e moved stream_lines to machine/sse.py with a bytearray and a scan offset. machine/agui.py is gone.
- #9e SystemRow label: still open. Entries.tsx shows 'Agent turn' for path machine.
- #9f cancel test: the AG-UI run is obsolete. test_machine_chat.py test_an_operator_cancel_ends_a_queued_item covers the cancel of a queued and a leased inbox item.
- #9g CI browser test for scripts/view-isolation: operator decision, tied to TASK-210.20.
- #9h retention: done. Migration 20261210025627 dropped machine_runs. pipeline/retention.py prunes the machine inbox, the messages and the requests. No stored view HTML exists.

2026-12-12 build (branch machine-rest, db2da57c and 16d92c66).

- #9a: the proxy page uses /<head(\s[^>]*)?>/i. test_machine_views.py checks that <header> does not match.
- #9c: removed ports.delete_all (no caller).
- #9e: a chat system row of path machine says 'Answered by the machine' (Entries.tsx, vitest). Since TASK-210.16 the machine chat has its own view (MachineChat), so no machine screen shows this row today. The change only keeps the label right.
- #6: new feature 'inbox' (harness/descriptor.py) on the machine descriptor. chat/component.py asks for it and no longer calls MACHINE.owns. MODEL_KEY moved to chat/queries.py; code/message_model.py imports it. test_harness_reach.py has a new walk from the scheduler, chat and link packages: they load no harness module (only the recorded edge harness.kinds -> machine.check). The walk fails when the old import comes back (checked by hand).
- #7: POST api/harnesses/{kind}/check runs the check of one harness in a thread (DescriptorRegistry.recheck and record). A passing check for a harness with no bound runtime gives restart_needed. Settings shows 'Unavailable', the reason and 'Check again' on the pages of an unavailable agent type (HarnessStatus.tsx). Tests: test_harnesses_api.py, Settings.test.tsx. Docs: api.md, design.md 6.3, design-machine.md 14. Screenshot harness: ?fault=unavailable.
- Not built: pins/component.py still calls MACHINE.owns (outside the #6 scope). Several surface modules still import code or pipeline modules (inspection, tools, knowledge, manage, diagnostics). The 'wake:%' source prefix of code turn rows is a string in the router, link and chat SQL.
- Checks: touched pytest files and the six structure tests (685 tests) pass, ruff, ruff format, strict mypy on the changed files, npm run check (1075 tests). No machine lifecycle code changed, so no Incus test is needed.

2026-12-12: merged (81536778), full check passed at 18136c1a (7852 app, frontend 1075), released to the VM: POST api/harnesses/machine/check gives 200 available; code gives 400 'this harness has no check' (expected: no prerequisite check). #2 and #5 are obsolete (AG-UI removed; chat is an inbox item), #1 and #8 were done by TASK-210.16 and TASK-210.7/231.10, #6 and #7 built here. Open: #3, #4 and #9g wait on the rich-views decision (TASK-210.20); the rest of #9 is done. Follow-up TASK-243 (surface imports of harness modules).
<!-- SECTION:NOTES:END -->
