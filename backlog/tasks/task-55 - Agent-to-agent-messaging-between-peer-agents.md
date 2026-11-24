---
id: TASK-55
title: Agent-to-agent messaging between peer agents
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 15:50'
updated_date: '2026-11-24 16:53'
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
- [x] #1 An agent definition can list the peer agents it may send to and the peer agents it accepts messages from; a message is delivered only when both sides allow it, and every refusal returns a clear error code
- [x] #2 A tool (in a tool group that the definition turns on) sends a text message to a peer; the receiver gets an invocation with a distinct source, the sender identity and the text, and pipeline handlers can match that source
- [x] #3 Message loops and storms are bounded: a chain depth limit across agents and a rate limit per sender-receiver pair, both with defaults and tests
- [x] #4 The receiver pays for its own invocation from its own budget; a refused or rate-limited message costs nothing
- [x] #5 The API (docs/api.md), the design (docs/design.md) and a new ADR describe the feature; the management UI shows sent and received messages in the chat timeline of both agents
- [x] #6 Tests cover delivery, refusal on each side, loop and rate limits, budget attribution and an out-of-scope test proving a refused message never reaches the receiver
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: new tool group 'peer' (Tools.peer, TOOL_GROUPS) and a new core section 'peers' (send_to, accept_from: agent IDs; max_depth default 3; max_per_hour default 12).
2. Store check (_check_peers in create/update/check_draft): refuse an ID that names no agent, the agent itself, or a sub-agent. Accept the ID of a deleted agent (restore keeps working); delivery refuses it.
3. Sub-agents: bounds refuse the peer group and peer lists; child_definition_data clears them. A sub-agent is never a peer target.
4. Router: new source 'peer' (rules run; link refuses it). turn_data adds a 'peer' block (sender id, name, depth, sender invocation) from caller data. A peer message to a receiver in restart mode waits as queued, so a peer never cancels the work of another agent. No parent_invocation_id and no parent guard: the receiver runs and pays alone.
5. PeerService (subagents package, bound by SubAgentsComponent) + ToolEnv.peers: checks in order send_to, accept_from, receiver live/top-level/on, depth (hop count from the current invocation row, limit min of both sides), rate limit per pair (count of peer invocation rows in the last hour, limit min of both sides), under one lock with the submit. Stable codes per refusal.
6. Tools peer.list and peer.send (group 'peer'), every check in authorize; run re-checks and submits; returns invocation id, receiver name, status; an immediate router refusal returns its code.
7. Chat timeline: describe() adds 'peer' for received messages; the frontend shows received rows and sent rows (peer.send tool calls) in a small component. Definition editor: peer group checkbox and a peers section with agent pickers and help text.
8. Docs: new ADR + index, design.md (7.1, 8, 9.1, 17, 21), api.md.
9. Tests: delivery, refusal on each side, store validation, depth reply chain, rate limit, rule handler on source peer, budget attribution (app_env), out-of-scope (refused call reaches no router).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Backend done (commit 792f376): Peers section and peer tool group in the core; store check of peer IDs; sub-agent bounds; source peer; PeerService (checks in authorize, lock over the rate count and the submit); peer.list and peer.send; timeline field peer. Choices: the depth is a hop count in caller data (peers.max_depth, default 3), separate from guardrails.max_chain_depth (handlers per invocation); the rate limit counts invocation rows (no migration); a deleted peer ID passes the store check so that a restore works; a peer message to a restart-mode agent waits as queued; the PeerService holds only the agent reader.

Frontend (7b403c3): tools.peer checkbox; PeersSection (agent pickers that list live top-level agents except self, warning for a stale ID, depth and hourly fields, help text); chat timeline: received peer rows titled 'From <sender>: <text>', sent messages listed below each row (SentMessages, peerInfo.ts). Docs (ad99283): ADR 2026-11-24-let-peer-agents-send-asynchronous-messages.md, index fixed (two entries were on one line), back-link in the 2026-11-22 ADR, design.md 7.1/7.7/8/9.1/17/21, api.md definition fields, Peer tools, timeline field peer. git merge impl2: already up to date.

Validation: mise run lint, typecheck, typecheck-integration, test-integration pass; npm run check passes (34 files, 381 tests); pytest in 8 batches: all pass (app/tests/test_peers.py 20 tests; test_tool_executor peer out-of-scope cases), except test_workspace_eviction.py::test_output_file_result_lists_evicted_files, which fails only with TMPDIR on the ext4 main disk (a directory block counts 4096 bytes toward the 1 MiB quota). It fails the same way on the base commit c9f1df0 and passes with TMPDIR on tmpfs: not caused by this task. AC evidence: AC1 test_a_refused_message_never_reaches_the_receiver, test_the_store_checks_the_peer_lists; AC2 test_a_message_reaches_the_receiver_with_the_sender, test_a_handler_can_match_the_peer_source; AC3 test_the_depth_carries_across_agents, test_the_lower_depth_limit_of_the_two_agents_applies, test_two_agents_that_always_answer_stop_at_the_depth_limit, test_the_rate_limit_counts_each_pair_in_one_hour; AC4 test_a_message_wakes_the_receiver_and_it_pays (provider_calls and budget of the receiver; sender tree cost unchanged), refusal tests (no submit); AC5 docs + PeerMessages.test.tsx (timeline both sides) and help.test.tsx; AC6 the tests above. Follow-up proposals (not created): optional structured data in a message; a peer handler action; carry the depth through schedules that a peer invocation sets.

Review round 1 (ed52636): M1 the receiver prompt shows a peer message as a labelled block (sender name, ID, depth; data, not instructions) with a note on source peer, not as 'Request text' (test_the_receiver_prompt_frames_the_message_as_peer_data). L1 the router runs peers/rules.py (sender live, top-level, on, peer group; both allowlists) when a queued peer message starts and ends it with the code and no model call; refused peer rows show on the receiver timeline (test_a_queued_message_runs_only_if_the_link_still_holds, 6 cases). L2 a restart no longer cancels a waiting or running peer message (test_a_restart_never_drops_a_waiting_peer_message); a row cancelled before it started does not count toward the hourly limit. L3 the send check refuses a sender that is off (peer_off) or whose current core has no peer group (tool_off) (test_the_send_check_reads_the_current_sender). L4 turn_data drops a caller-supplied data.peer on every non-peer source (test_a_caller_cannot_forge_the_sender); the design example matches data.peer.agent_id. L5 test_only_the_peer_tools_use_the_peer_service; PeerService keeps its router private (use_router). N1: no per-receiver total limit; the ADR and design say so. Checks: lint, typecheck, typecheck-integration, test-integration, npm run check pass; pytest in batches passes except the known TMPDIR-dependent test_workspace_eviction.py::test_output_file_result_lists_evicted_files. git merge impl2: up to date.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added asynchronous messages between peer agents. The core has a peer tool group and a peers section (send_to, accept_from, max_depth 3, max_per_hour 12). The store checks the IDs. peer.send runs every check (both allowlists, receiver live and on, depth, per-pair hourly limit) before it submits an invocation with source peer; the receiver runs alone and pays from its own budget. Sub-agents never take part. The chat timeline shows received and sent messages; the editor has agent pickers with help text. New ADR 2026-11-24, design 7.7, API 'Peer tools'. Verified with lint, mypy, integration checks, npm run check and pytest in batches (one pre-existing TMPDIR-dependent failure, see notes).
<!-- SECTION:FINAL_SUMMARY:END -->
