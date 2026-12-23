---
id: TASK-146
title: Agents cannot tell shadow mode from live mode
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 12:51'
updated_date: '2026-12-04 13:27'
labels:
  - app
  - shadow
dependencies: []
priority: high
ordinal: 189000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Shadow mode is the operator's test harness: the app records the agent's HA and output writes and does not send them to HA. The agent must behave exactly as in live mode, so the operator can trust a shadow trial. Today the app tells the agent about shadow mode (code agent prompt in code/conversation.py, skills such as hagent-outputs-and-shadow, tool results and descriptions, logs and status), and a live heating code agent built shadow-specific holds and 'the existing controller is responsible' logic. Remove every agent-visible sign of shadow mode: the agent sees its writes succeed and its reads show its own writes (TASK-79 overlay) exactly as in live mode.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No prompt, skill, tool description, tool result, error, log or status text that an agent or its code can read names shadow mode or says whether a write reached HA; tool results of a shadow write have the same shape and values as a live write
- [x] #2 The hagent client library and the invocation data expose no shadow flag; the shadow overlay (TASK-79) keeps working so reads show the agent's own writes
- [x] #3 Agent-visible logs and output records (logs tools, output history the agent can read) carry no shadow marker; the operator UI and API still show shadow clearly
- [x] #4 Peer messages and approvals in shadow mode behave the same as in live mode from the agent's view (document any case that cannot, and why)
- [x] #5 A test scans the agent-visible prompt, skills and tool descriptions for shadow wording, and tests check that a write gives the same result in both modes
- [x] #6 docs/design.md, docs/design-code-first.md and docs/api.md state the rule: shadow mode is invisible to agents
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Executor: a recorded shadow write returns a live-shaped result (Tool.recorded_result per write tool); ToolResult.recorded carries the request for the app only; neutral error codes (read_only, write_unavailable).
2. Read overlay: drop the shadow marker from get_state and find_entities.
3. Invocation data mode is live for a shadow agent; Mode type live|test in app and client.
4. Logs tools map mode shadow to live and dry_run audit rows of a shadow invocation to ok.
5. One judge focus for both modes; rewrite the prompt rule around test invocations.
6. Rename skill hagent-outputs-and-shadow to hagent-outputs; remove shadow wording and mode docs from all app skills and the client (CLI keeps dry run vs --live; CLI dry-run reply built from ToolResult.recorded).
7. Regenerate the client modules and the template lock wheel hash.
8. Tests: scan of prompt constants, tool texts, skills and client; live vs shadow result per write tool; output confirmation; logs mapping.
9. Docs: design.md, design-code-first.md section 16 and api.md state the rule and list the differences that stay; changes/TASK-146.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-146.

Behaviour: a recorded shadow write now returns the result of a live write. call_service gives a new context_id and response null; admin_change gives result null; output.set gives changed/confirmed/at and compares with the newest would-be value of each key (ShadowLog.last_outputs), so a confirmation stays a confirmation; peer.send gives a new invocation_id, the receiver, the depth and status queued. ToolResult.recorded (not in to_data) holds the audit request for the app. The CLI channel uses it to keep its dry-run reply for a write without --live; a write with --live in shadow mode gets the live reply and no note.

Agent-visible changes: no shadow marker in reads; invocation data mode live; logs.invocations/logs.read map shadow to live and dry_run to ok for a shadow invocation; SHADOW_FOCUS removed (judge_focus(goal) only); preamble rule rewritten; skill renamed to hagent-outputs (old name gone; agent repos that name it will not find it, repos not edited); mode and going live removed from the agent skills; client CLI/socket/types/ha docstring cleaned; declarations event text says overrides (event kind library_shadowed kept, it is the import sense of the word).

Differences that stay (documented in design-code-first 16), for the lead:
- mode is in [core] of agent.toml, which the agent can read (and edit through the judge). Hiding it needs the mode to move out of the agent repository: an architecture change, not done here.
- A call that needs approval fails with approval_required in shadow mode; live waits or gives approval_pending. Matching it means real approval requests for recorded writes (touches approvals and TASK-144); not done.
- A recorded peer message gets no answer; a shared-store write fails with read_only; output entities are not in HA; get_history/get_statistics read real data; an unmapped or refused would-be write reads as the live value.
- Operator side unchanged: UI, API, audit status dry_run, shadow/writes route, invocation record mode shadow.

Tests run (touched files only, via the test slot): test_shadow_invisible (new), test_code_shadow, test_shadow_overlay, test_code_cli, test_code_capabilities, test_code_library, test_code_conversation, test_code_turn_tools, test_knowledge_stores, test_output_history, test_tool_executor, test_code_calls, test_code_runtime, test_code_goal, test_code_guard, test_outputs, test_link, test_peers, test_prompts, test_skills, test_changelog: all pass (1447 passed, 4 skipped, plus the later logs and changelog runs). ruff, ruff format and mypy strict pass. Full mise run check not run (lead runs it after merge).

Follow-up after review: the state section of the turn prompt showed '- mode: shadow'. Removed the mode line (TurnState has no mode) and 'mode' from the preamble layout list; test_a_shadow_turn_does_not_name_the_mode checks the prompt and instructions of a shadow turn. Checked: the frontend reads only the definition and output history (no tool payload keys); HAGENT_MODE is only test; the HA status entities carry no mode; update entries come from agent.toml items. The judge question on wider reach still names core.mode (needed while the mode lives in agent.toml). Docs list three more differences: no state_changed event for a recorded HA write, and recorded output.set and peer.send do not count towards their rate limits.

Lead: review approved with should-fix. Fixed the approval text of recorded conversation calls (25ba36ef). The agent.toml mode field and the judge text, and real approvals for recorded writes, moved to TASK-147 (operator decision by the lead).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Prompt, skills, tool descriptions and results, logs tools, client library and invocation data no longer reveal shadow mode; a recorded write returns the live result shape; the overlay still shows own writes; the operator side is unchanged. Verified by test_shadow_invisible (scan), test_code_shadow and 1030 touched tests in review. Follow-up TASK-147.
<!-- SECTION:FINAL_SUMMARY:END -->
