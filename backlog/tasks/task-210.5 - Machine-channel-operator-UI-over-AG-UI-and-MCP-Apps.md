---
id: TASK-210.5
title: 'Machine channel: operator UI over AG-UI and MCP Apps'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 12:03'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.3
  - TASK-208.3
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 265000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The machine agent writes chat messages, status and progress as AG-UI events, and receives operator messages. The operator chat of a machine agent renders the events and MCP Apps views in a sandboxed frame. Pins and notices keep working.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The operator chats with a machine agent and sees its status and progress live
- [x] #2 An MCP Apps view renders in a sandboxed frame and cannot read the hagent UI (test)
- [x] #3 The surface records the chat for Inspect, as for the other harnesses
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Dependencies: pydantic-ai-slim[ag-ui] (ag-ui-protocol 1.0) for the AG-UI event models; check the ACTIVITY_SNAPSHOT shape of Pydantic AI 2.80 for MCP Apps results.
2. Ports subset: channel /ports for the reserved modes agui and mcp (other modes stay 501 for TASK-210.6). Declarations in a new table; an Incus proxy device bind=host per port into the host directory of the machine, under a strict allowlist rule.
3. AG-UI client and MachineHarness.run: RunAgentInput with forwardedProps.hagent to the agui port, SSE parse and AG-UI 1.0 check, result from CUSTOM hagent.result or the last assistant text, result_schema check (invalid_result), RUN_ERROR, machine_busy after 60 s. Record every event of each run in both directions.
4. Result path 'machine' without a table rewrite: a stand-in path value plus a flag column (ADD COLUMN), mapped in one place.
5. Channel /ui/events and /ui/thread for runs that the agent starts; live change events.
6. Chat and frontend: harness UI registry gets a chat part; the machine folder renders the AG-UI runs; Inspect shows the recorded runs.
7. MCP Apps: per-agent sandbox origin listener with the proxy page (CSP, no allow-same-origin for the view), view requests UI -> app -> mcp port with audit; Origin check on the management API.
8. Integration module: one AG-UI round trip from a real machine on the VM.
9. If time: conversation refactor behind the harness interface, Settings 'check again', pins over /ui/pins. Else record as left.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): no runtime change.

Spec TASK-210.2 (docs/design-machine.md, sections 5.7, 7, 9, 12): AG-UI 1.0 inbound: the app POSTs RunAgentInput to the agent's 'agui' port (forwardedProps.hagent carries source, invocation_id, result_schema); /ui/events for runs the agent starts; pins on /ui/pins; interrupts shown as pins and answered with resume. MCP Apps 2026-01-26 (not A2UI): views only on the sandbox origin (second listener) with CSP sandbox and no allow-same-origin; double-frame proxy; view tools/call forwarded to the 'mcp' port. Management API: refuse foreign Origin, require Origin or X-Hagent-UI on writes. Check how Pydantic AI 2.80 puts MCP Apps results into ACTIVITY_SNAPSHOT.

Moved from TASK-210.3: the result path value 'machine' (needs the invocations.path CHECK table rebuild migration), Feature.CONVERSATION and the conversation refactor, the Settings action 'check again' for the availability check.

Builder result (TASK-210.5, branch machine-ui, commits e04f51cd 7745b5f3 bb0c07e2 74e99a01 and the docs commit):
- Chat over AG-UI: the agent declares agui and mcp ports via channel /ports (bind=host proxy devices under the allowlist). RunAgentInput with forwardedProps.hagent; result from CUSTOM hagent.result or the last assistant text, result_schema check; RUN_ERROR; machine_busy. Every event recorded (machine_runs, machine_run_events; surface package agui_runs). /ui/events and /ui/thread for agent-started runs.
- Path machine without a table rewrite: invocations.machine_path flag (ADD COLUMN) with the stand-in agent_turn; router/store maps it in one place.
- Frontend: the harness registry has a runView part; the chat thread provides it through a context, so no entry checks the kind. The machine folder renders text, tool groups, reasoning, errors, interrupts and MCP Apps views.
- MCP Apps: sandbox origin per agent (machine.origin_port_first..last, 18000-18999, machine_origins), proxy page only with an HMAC token for the agent and UI origin, CSP default-src 'none' + frame-ancestors, inner frame sandbox=allow-scripts only. View requests UI -> /api/agents/<id>/machine/mcp -> mcp port, tool_audit row each. Origin check on the API while the machine harness runs; the UI sends X-Hagent-UI.
- Deviations (docs/design-machine.md 9.1): sandbox port given at the first view, not at create; view HTML read from the mcp port each time, not stored; declared view CSP not applied; Origin check off while the harness does not run (HA app installs).
- Disk-full fix: the port device makes backup.yaml larger; on a full volume Incus can give 'saving config file for the container failed' with no cause. disk_full matches it now.
Evidence: tests/test_machine_chat.py, test_machine_views.py, test_migration_machine_chat.py, test_machine_shell.py; cross-cutting set 518 passed (one json_response finding fixed, then green); frontend check 673 passed; Chrome check of a hostile view (all reads and fetches blocked); VM: test_machine_incus 16/16 three runs in a row, install UI 200 and link connections 1 before and after, no test machines left. Screenshots in the scratchpad shots-210.5.
Left: TASK-210.10 (pins over /ui/pins, interrupts as pins with resume, stored view HTML, declared view CSP, busy retry with backoff, conversation refactor behind the harness interface, Settings 'check again').

Review round: removing a machine agent now closes its sandbox listener, so the next agent can take the free port (commit above; test_a_deleted_agent_frees_its_sandbox_origin fails without the fix). Evidence limits: the committed AC #2 tests check the proxy page text, its headers, the token and the routes. The behaviour in a browser (hostile view blocked) comes from a Chrome script that is not committed (scratchpad shots-210.5/serve.py and check.mjs). The VM run covered only the AG-UI path: the origin listener, the view routes and the Origin check did not run in a real deploy, because the VM does not publish the origin port range. Machine tabs are not built: the Code tab of a machine agent opens the definition view. That item is now in TASK-210.10.

Fix round after review (2026-12-09): merged main (B1 fixed in the merge commit: raw soft delete in test_pipeline_retention). B2: the first run after a machine start retries the connect until the port wait ends, then machine_busy; a header timeout after the connect gives machine_busy without a resend. S1/S2: the Origin check moved to ingress/origin.py (OriginGuard) and runs on each standalone install; Host must be a UI host (loopback, link.host, new option ingress.ui_origins), Origin must match Host with its port; the HA app install passes requests from the Supervisor address (Ingress forwards the HA Origin and Host). S3: 600 runs or 512 MiB per agent per hour on /ui/events (429 rate_limited); the pipeline retention deletes machine runs of deleted agents; stale running runs end at start. S4: machine_runs.items stores the fold at the end; updated events at most 1/s. S5: scripts/view-isolation (manual Chrome check, PASS). Remaining nits: TASK-210.10 AC #9.
<!-- SECTION:NOTES:END -->
