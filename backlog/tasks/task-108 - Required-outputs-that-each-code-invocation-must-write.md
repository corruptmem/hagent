---
id: TASK-108
title: Required outputs that each code invocation must write
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 01:02'
updated_date: '2026-12-02 01:49'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 151000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-12-02: a code agent can mark values that its code must output on each invocation. When an invocation ends without writing a required value, the app records a warning that reaches the model like other code errors and warnings. Proposed shape (the builder may refine): in agent.toml, an output declaration takes required = true (optionally a list of invocation sources it applies to, for example schedule only); after each successful invocation the app checks that each required output got a write (a value, or an explicit unavailable state); a miss becomes a failure fingerprint of a new kind (for example missing_output) in the pending wake, coalesced and counted like error and invalid_result, so it wakes the conversation by the same rules. The agent owns the declaration (agent.toml), as with outputs.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 agent.toml output declarations accept required (and an optional source filter); invalid values follow the usual last-valid-version rule
- [x] #2 Each successful invocation is checked; a missing required write records a fingerprinted failure of a new kind with the output names and invocation IDs, coalesced like other failures, and it reaches the next turn's prompt and wakes the agent by the existing failure rules
- [x] #3 Dry runs, shadow mode and test invocations are checked the same way, and the test-invoke result reports missing required outputs
- [x] #4 Docs (api.md agent.toml and pending wake, design-code-first), help text, a changes/ fragment
- [x] #5 Tests: write present, write missing, explicit unavailable, source filter, coalescing of repeated misses, invalid declaration
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. agent.toml: an [outputs.<key>] table takes required = true or a list of invocation kinds (event, schedule, call, peer, input). The app strips it before OutputSpec (the HA spec stays as is) and keeps it in Declarations.required_outputs (stored form too). A bad value makes the file invalid: last-valid rule.
2. CodeCalls collects the keys of each ok output.set call (live, shadow, dry run). A write = a key in result.outputs (None = explicit unavailable) or such a call.
3. Runtime: after each valid result (live and shadow), check the required outputs of the last valid version for the invocation kind. A miss sets failure missing_output, fingerprint missing_output:<keys> and an error text on the record (status stays ok). If the record already has the app-side failure outputs, the miss goes to the wake through _report with the invocation ID.
4. Wake: failure_of maps missing_output to the wake kind error (no new wake kind: a new kind needs ERROR_KINDS, transcript and frontend changes; out of scope). Same coalescing, fix attempts and rate limits as error.
5. Migration (timestamp): rebuild code_invocations so the failure CHECK accepts missing_output.
6. One-off runs (test API, code.test_invoke): entry_of also gives the required outputs of the run tree (else last valid); a run that ends ok reports missing_outputs. No wake entry.
7. Docs (api.md agent.toml, pending wake, test invocation; design-code-first), model help text, frontend help text, changes/TASK-108.md, tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: [outputs.<key>].required in agent.toml (true or a list of event/schedule/call/peer/input). The parser strips it before OutputSpec and keeps it in Declarations.required_outputs (stored form; an old row reads as none). A bad value makes the file invalid (outputs.<key>.required), so the last-valid rule applies.
Check: CodeRuntime._checked runs missing_outputs (contract.py) after each valid result, live and shadow, against the last valid version and the invocation kind. Writes = keys of Result.outputs (None = explicit unavailable) + keys of ok output.set calls (CodeCalls.written; dry run and shadow count).
Wake: a miss keeps status ok and the response; the record gets failure missing_output, fingerprint missing_output:<sorted keys>:<kind>, and an error text. failure_of maps it to the wake kind error, so it merges, counts, rate-limits, wakes and blocks like an exception. Refinement of the proposal: no new wake reason kind. A new kind would need ERROR_KINDS, REASONS, the transcript and the frontend Transcript switch (outside this task's scope); the fingerprint prefix and the record failure name the class instead. When the record already has the app-side failure outputs, the miss goes to the wake through _report with the invocation ID.
Migration 20261202010819_code_missing_output.sql rebuilds code_invocations (same columns and indexes) so the failure CHECK accepts missing_output.
Test runs: entry_of returns RunDeclarations (entry, form, required outputs of the tree file, else the last valid version). The one-off outcome gets missing_outputs and warning; the test API passes them in code; code.test_invoke returns them. No wake entry.
Help: output.set code description (client library regenerated, template uv.lock hash updated), frontend outputsNote, api.md (agent.toml, fingerprints, pending wake, test invocation), design-code-first 12, changes/TASK-108.md.
Tests: tests/test_code_required_outputs.py (parser, stored form, check, runtime + wake coalescing, None, source filter, shadow, outputs+miss, invalid declaration with the real sync, output.set, migration) and a code.test_invoke case in test_code_turn_tools.py. Touched test files pass (946 + library/envs); npm run check passes.

Added test_a_required_output_goes_through_the_real_sync (test_code_declarations.py): a real reload stores required, and an edit of only required takes effect (the store compares the file hash). Note: such an edit adds no change line to the agent_toml_applied event (the lines list item changes only).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
agent.toml outputs take required (true or a list of invocation kinds); each valid invocation is checked (live, shadow, dry run, test invoke); a miss becomes a missing_output failure on the existing error wake path, merged with a count. Migration rebuilds code_invocations (reviewed: all columns, indexes and rows kept). Review should-fix applied: null shows unknown in HA; keep a value by sending it again. Full check passed. Released in 0.5.17.
<!-- SECTION:FINAL_SUMMARY:END -->
