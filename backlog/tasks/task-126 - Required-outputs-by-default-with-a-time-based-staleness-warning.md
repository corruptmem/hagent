---
id: TASK-126
title: 'Required outputs by default, with a time-based staleness warning'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 08:36'
updated_date: '2026-12-02 09:31'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 169000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02, replacing the per-invocation check of TASK-108: every declared output is required by default; an output opts out with required = false in agent.toml. A required output is stale when no write or confirmation (an unchanged value sent again) has happened for longer than the staleness duration. The duration is agent-controlled in agent.toml (one agent-level value, default 5 minutes; a per-output override is allowed), and an invalid value follows the last-valid-version rule. When a required output goes stale, the app raises a warning that reaches the model like other code failures and warnings (fingerprinted and coalesced, with the stale keys and how long), and its text says that agents are supposed to keep required outputs up to date (write each value, or confirm an unchanged one, within the staleness duration), or mark an output optional. Enforce immediately for the live agents (no grace period). The per-invocation missing_output check of TASK-108 and its source filter go away (keep the stored failure value readable). The Outputs tab (TASK-125) uses the same rule: a required output is fresh within the duration and stale after it; an optional output shows only its age.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Outputs are required by default; required = false opts out; the old list-of-kinds form loads as required with a note
- [x] #2 agent.toml holds the staleness duration (agent level, default 5 min, per-output override); invalid values keep the last valid version
- [x] #3 A periodic check raises one coalesced warning per set of stale required outputs, in live and shadow mode, with text that says agents must keep required outputs up to date or mark them optional; it clears when the outputs are written again
- [x] #4 The per-invocation missing_output check is removed; tests updated; the Outputs tab freshness matches this rule
- [x] #5 Docs (api.md agent.toml and wake reasons, design-code-first), help text and a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. agent.toml: each output is required by default; required = false opts out; the old list form loads as required with a note. [freshness] stale_after_seconds (default 300) and a per-output stale_after_seconds; a bad value makes the file invalid, so the last valid version stays. Stored form: optional_outputs, stale_after_seconds, output_stale_after (an old stored form loads with all outputs required).
2. outputs/staleness.py: one rule. A required output is stale when its newest write or confirmation in the current mode (else its creation) is older than its duration.
3. Overview (TASK-125 tab): required outputs fresh within the duration, stale after; optional outputs age only. API: required (bool), stale_after_seconds.
4. Waker check_stale_outputs on the schedule timer: one failure per agent and set of stale keys (fingerprint stale_outputs:<keys>, source stale_outputs), text says to write or confirm within the duration or set required = false; no repeat while the set stays the same; clears when none is stale. Live and shadow.
5. Remove the per-invocation missing_output check (runtime, oneoff, contract) and its source filter; records keep the failure value readable.
6. Docs (api.md agent.toml and wake reasons, design-code-first), help text, changes/TASK-126.md, tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: agent_toml.py makes each output required (required = false opts out; the old kinds list loads as true with a note); [freshness] stale_after_seconds (10..604800, default 300) and a per-output stale_after_seconds; a bad value makes the file invalid. Declarations.required_outputs is now key -> seconds; stored form gets optional_outputs, freshness, output_stale_after; an old stored form loads with all outputs required. outputs/staleness.py holds the one rule (newest write in the agent's mode, confirmations count, else creation time). Overview freshness uses it (required: fresh/stale by duration; optional: age only); API required is bool plus stale_after_seconds. Waker.check_stale_outputs runs on the 60 s schedule timer, live and shadow: one error failure per new set (fingerprint stale_outputs:<keys>, source stale_outputs), no repeat for the same set, clears a pending reason when nothing is stale; in-memory state, so a restart warns once more. Removed the per-invocation missing_output check (runtime, oneoff, contract helpers, CodeCalls.written, the test-run missing_outputs/warning fields); records keep the failure value. output.set code text, client modules and the template uv.lock hash regenerated. Tests: test_code_required_outputs.py rewritten; test_output_history time rule and stale_outputs; declarations and turn tool tests updated. npm run check passes; harness screenshots at 360 and 1440 px have no overflow.

Follow-up: a stored form from before TASK-126 is stored again on a reload of the same file (declarations._same_outputs_rule), so required = false takes effect without a file edit; test added. A changed stale set drops the pending reason of the old set (Waker._drop_pending); test added.

Lead follow-up: the reported stale set is stored per agent (table code_stale_outputs, migration 20261202091040), so an app restart adds no second reason and never fails a fix attempt; restart test added. Merged impl2: task files and uv.lock taken from task-125, client modules regenerated (no change) and wheel hash updated with wheel --lock; help.ts entries checked.

Review S1-S3: code_stale_outputs keeps keys, cleared_at and recheck_attempt (migration not yet merged, so edited in place). S1: a cleared set with no new key warns again only after STALE_REWARN_HOLD (1 h); a new key warns at once; a smaller set adds nothing. S2: staleness counts from the latest of the last write, the creation and the last mode change (staleness.mode_since from agent_versions); tab and check share it. S3: when a fix attempt is open on the warning and the set is still stale one duration after adopted_at, the set is reported once per attempt, so _fails_attempt counts it. Tests: flap, new key, smaller set, fix attempt, restart with hold, mode switch both directions.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Outputs are required unless required = false; [freshness] stale_after_seconds (default 300, per-output override); one staleness rule for the tab and a 60 s check that raises one persisted warning per new stale set, with a one-hour hold-off on re-warning a cleared set, staleness counted from the last mode switch, and a recheck that counts a failed fix attempt; the per-invocation missing_output check is removed. Review: approve, S1-S3 fixed. Full check passed. Released in 0.5.24; enforced immediately.
<!-- SECTION:FINAL_SUMMARY:END -->
