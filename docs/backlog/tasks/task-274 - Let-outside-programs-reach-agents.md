---
id: TASK-274
title: Let outside programs reach agents
status: Done
assignee:
  - '@claude'
created_date: '2026-12-26 03:26'
updated_date: '2026-12-26 16:20'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 441000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Programs outside hagent (Claude Code, scripts, other agents) have no good way in: the HTTP API needs a browser session, and an HA token gives far more than one message. A person gives each program its own access: which agents, and what it can do. The access never has the rights of the operator.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each subtask is done and an independent security review found no open serious fault
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Security review by an independent reviewer: two rounds for the core and two for git. No serious fault was found. All medium faults are fixed, each with a test. Accepted: a push can make the agent wait at most 30 s for a bundle, two slow fetches of approved programs can hold the git places for 15 minutes, and the two limits in design.md 6.1.

Deployed on 2026-12-26: the HA integration at 16:13 UTC, the app at 16:17 UTC (commit d215b161). The app was down for 106 seconds. The link, the migrations and the entities are good after the change. No light and no connected program exists on the live system yet.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Outside programs reach agents through MCP with OAuth, access tokens, hagent-remote and git proposals. One page lists and ends each connection. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
