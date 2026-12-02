---
id: TASK-104
title: >-
  Chat transcript like a coding agent: wake bubbles, grouped steps, friendly
  tool names, model labels
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 00:56'
updated_date: '2026-12-02 01:31'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 147000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02 on the code agent chat: (1) scheduled and other wakes should look like operator messages (a chat bubble), in a different colour per wake kind; (2) the intermediate steps of a turn (thinking, tool calls, background results, compaction markers) should be coalesced between messages into one summary line like coding agents do, for example 'Searched for 1 pattern, ran 1 shell command, edited 2 files', expandable to the steps; the summary is built deterministically in the UI from tool categories and counts (no model), and nothing of it goes into the recorded history; (3) every tool has a friendly name in the UI (no 'git__diff'); (4) it must be clear which model ran: show the turn's model, and mark any step or call that used a different model (refusal fallback, compaction, summary, judge, sub-agent); (5) remove the 'Start a new conversation' button from the UI (the API route stays); (6) remove the long descriptive text blocks from the chat screen.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Wake reasons render as message bubbles with a distinct colour per kind (schedule, error, attention, request decision, agent.toml update, app note), operator messages unchanged
- [x] #2 Steps between two messages collapse into one deterministic summary line with counts per friendly category; expanding shows the steps; the recorded history and API are unchanged
- [x] #3 A single friendly-name map covers every tool the app exposes (tests fail when a tool has no entry)
- [x] #4 The turn shows its model; a step or call on another model shows that model; the API exposes the model per response/call if it does not already
- [x] #5 No 'Start a new conversation' button; no long descriptive paragraphs on the chat screen (short labels and tooltips only)
- [x] #6 Frontend tests for each point; works at phone width (360 px) for the chat screen
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Backend: tool-name fixture frontend/src/test/fixtures/tool-names.json, derived from the code (full rig turn with every flag on, a turn with code mode and tool search off, spill tools, native tools, ALL_TOOLS); a Python test keeps it equal.
2. Backend: model per response part (text, thinking, tool_call) from ModelResponse.model_name; turn model from the same source; side models (purpose, model, calls) from provider_calls. docs/api.md and transcript.ts types.
3. Frontend: src/toolNames.ts (friendly label and category per tool) with a coverage test against the fixture.
4. Frontend: chat/steps.ts groups the steps between texts into one deterministic summary line, expandable; failure count kept visible.
5. Frontend: wake reasons as bubbles with a colour per kind; operator bubbles unchanged.
6. Frontend: remove the new-conversation button and hint, the code chat intro and long notes.
7. Tests, 360 px check, README rules, changes/TASK-104.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented:
- API: transcript parts thinking/text/tool_call carry model (ModelResponse.model_name). Turn model = model of most parts (main_model). Turn models = provider_calls of the turn and its -cache run by purpose and model (turn_models). docs/api.md updated. The summary line is UI-only; the API has no summary field.
- Tool names: frontend/src/toolNames.ts (label + summary group per tool). Fixture frontend/src/test/fixtures/tool-names.json (57 names) comes from app/tests/test_tool_names_fixture.py: two full code turns with every capability on (with and without code mode and tool search, file+shell rig), native tools, and CODE_TOOL_NAMES. Scope: the tools of a code turn, not the pipeline-agent tools (the pipeline chat is not in this task). Unknown tools get a name from their parts, never the raw name.
- Steps: screens/chat/steps.ts splits parts at each model text and builds a deterministic summary line (counts per group, first-seen order), plus failed count, running flag and other models.
- Wake reasons: bubbles with data-wake-kind and a colour per kind (schedule info, error error, attention warning, request decision success, agent.toml accent, app note neutral, reminder/resume/dropped neutral dashed). Operator bubble unchanged. Pending message is now an operator bubble too.
- Removed: new conversation button and refusal hint box, code chat Intro, long notes (now short labels with tooltip). design-code-first.md and README updated.
- Harness seed: real tool names, models, all wake kinds.
Validation: npm run check passes (46 files, 489 tests). Touched Python tests pass (test_tool_names_fixture, test_code_transcript, test_changelog, test_frontend_fixture: 40 passed); ruff and mypy clean on touched files. Harness screenshots of the code chat at 360 and 1440 px, light and dark: no sideways overflow, colours apply in both themes.

Follow-up after review:
- Tool map now covers every tool of the app: the fixture adds ALL_TOOLS (140 names, pipeline tools included). toolName reads dotted pipeline names too (ha.get_state). The pipeline Thread screen is not wired to the map and still shows raw names (out of scope).
- The fixture test collects tools from every request of a turn. A scratch run that called load_capability for both bundled skills showed no new tools after a load.
- Sub-agent, workflow, advisor, smart search, summary compaction and the cache compaction note take the model of their meter purpose from turn.models. They compare with the code_turn model of the meter (stepModel in steps.ts). A different model shows on the step and on the summary line.
Validation: npm run check passes (46 files, 491 tests). Touched Python tests pass (40). Full mise run check not run (lead runs it after merge).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Wake reasons as coloured bubbles; steps between model texts collapse into one deterministic UI-only summary line; friendly names for all 140 tools (tested against a generated list); model per step and per turn in the API and chat; new-conversation button and long notes removed. Open: pipeline-agent chat still shows raw tool names. Full check after merge passed.
<!-- SECTION:FINAL_SUMMARY:END -->
