---
id: TASK-55
title: Agent-to-agent messaging between peer agents
status: To Do
assignee: []
created_date: '2026-11-24 15:50'
labels:
  - feature
  - backend
dependencies: []
priority: high
type: feature
ordinal: 64000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today an agent can send messages only to its own sub-agents (TASK-51.5). Peer agents cannot talk to each other. Two live agents need this now: an occupancy agent estimates who is in which room, and the heating agent needs to know when that estimate changes, and to ask it questions.

Add asynchronous messages between peer agents. A sender posts a short text message to a named peer. The message wakes the receiver as a new invocation with its own source. The receiver can answer with a message back. Nothing blocks: the sender does not wait for an answer in its turn.

Both agents must allow the link in their definitions, so a user controls which agents can talk. Messages must not create loops or unbounded cost. Record the decision in an ADR (docs/decisions), because it extends the agent model of the 2026-11-22 ADR.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent definition can list the peer agents it may send to and the peer agents it accepts messages from; a message is delivered only when both sides allow it, and every refusal returns a clear error code
- [ ] #2 A tool (in a tool group that the definition turns on) sends a text message to a peer; the receiver gets an invocation with a distinct source, the sender identity and the text, and pipeline handlers can match that source
- [ ] #3 Message loops and storms are bounded: a chain depth limit across agents and a rate limit per sender-receiver pair, both with defaults and tests
- [ ] #4 The receiver pays for its own invocation from its own budget; a refused or rate-limited message costs nothing
- [ ] #5 The API (docs/api.md), the design (docs/design.md) and a new ADR describe the feature; the management UI shows sent and received messages in the chat timeline of both agents
- [ ] #6 Tests cover delivery, refusal on each side, loop and rate limits, budget attribution and an out-of-scope test proving a refused message never reaches the receiver
<!-- AC:END -->
