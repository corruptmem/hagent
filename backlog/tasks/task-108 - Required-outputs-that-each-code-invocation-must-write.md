---
id: TASK-108
title: Required outputs that each code invocation must write
status: To Do
assignee: []
created_date: '2026-12-02 01:02'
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
- [ ] #1 agent.toml output declarations accept required (and an optional source filter); invalid values follow the usual last-valid-version rule
- [ ] #2 Each successful invocation is checked; a missing required write records a fingerprinted failure of a new kind with the output names and invocation IDs, coalesced like other failures, and it reaches the next turn's prompt and wakes the agent by the existing failure rules
- [ ] #3 Dry runs, shadow mode and test invocations are checked the same way, and the test-invoke result reports missing required outputs
- [ ] #4 Docs (api.md agent.toml and pending wake, design-code-first), help text, a changes/ fragment
- [ ] #5 Tests: write present, write missing, explicit unavailable, source filter, coalescing of repeated misses, invalid declaration
<!-- AC:END -->
