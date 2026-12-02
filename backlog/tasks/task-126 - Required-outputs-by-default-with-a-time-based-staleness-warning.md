---
id: TASK-126
title: 'Required outputs by default, with a time-based staleness warning'
status: To Do
assignee: []
created_date: '2026-12-02 08:36'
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
- [ ] #1 Outputs are required by default; required = false opts out; the old list-of-kinds form loads as required with a note
- [ ] #2 agent.toml holds the staleness duration (agent level, default 5 min, per-output override); invalid values keep the last valid version
- [ ] #3 A periodic check raises one coalesced warning per set of stale required outputs, in live and shadow mode, with text that says agents must keep required outputs up to date or mark them optional; it clears when the outputs are written again
- [ ] #4 The per-invocation missing_output check is removed; tests updated; the Outputs tab freshness matches this rule
- [ ] #5 Docs (api.md agent.toml and wake reasons, design-code-first), help text and a changes/ fragment
<!-- AC:END -->
