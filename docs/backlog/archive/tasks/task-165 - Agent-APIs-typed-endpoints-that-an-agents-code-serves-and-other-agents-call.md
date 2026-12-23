---
id: TASK-165
title: 'Agent APIs: typed endpoints that an agent''s code serves and other agents call'
status: To Do
assignee: []
created_date: '2026-12-05 23:30'
updated_date: '2026-12-18 22:24'
labels:
  - feature
  - code-agents
dependencies: []
priority: medium
ordinal: 208000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today one agent reaches another only through a peer message (design 7.7, TASK-55). A peer message is free text with no reply channel: it starts an invocation of the receiver, nothing waits for an answer, and the receiver's model usually reads and handles it. Each call costs a model turn, takes seconds to minutes, and gives no structured result.

Goal: an agent can publish an API, a set of named endpoints with typed inputs and outputs (JSON Schema), that its code serves. Other agents call an endpoint like a tool and get the result back in the same call. The agent's handler code answers the call with no model turn. A call goes to the model only when the endpoint says so, or when the code passes it on, as the handler pipeline already does for other sources.

Example: a sensor fusion agent publishes room_conditions(room) -> {temperature, humidity, mrt, confidence, at}. A heating controller agent calls it from its own code or from a model tool call, and gets the value in milliseconds at no model cost.

Points to design (ADR first; consult the existing ADRs on peer messages, code-first agents and the handler pipeline):
- Declaration: the endpoints in the agent repo (for example agent.toml [api] plus a handler function in src/), validated on apply like the other declarations. Versioning and breaking changes.
- Discovery: a caller sees the endpoints it may call, with their schemas, as tools (MCP-like). Consider exposing them through MCP to tools outside hagent as a later step.
- Access: per-endpoint allowlists in the cores of both agents, like peers.send_to and peers.accept_from. The callee's runtime scope check applies to everything its handler does. The caller gets no wider access than the endpoint grants.
- Execution: synchronous request and reply with a timeout. Concurrency with the callee's own turns and invocations (worker pool, queue limits). Call depth and cycle limits. Rate limits per pair.
- Cost: a code-only call costs no model money. A call that falls through to the model runs on a stated budget (the callee's or the caller's): decide which.
- Results: schema validation of input and output, stable error codes, and data framing (the result is data, not instructions, when a model reads it).
- Observability: each call is an invocation record of the callee with source api, linked to the caller. Inspect, Report and the cost views show it.
- Pipeline and sub-agents: whether pipeline agents can serve or call endpoints, and how sub-agents inherit.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An ADR records the design: declaration, discovery, access, execution, cost and failure model.
- [ ] #2 An agent declares endpoints with input and output schemas in its repo, and its code serves them with no model call.
- [ ] #3 Another agent, allowed by both cores, calls an endpoint as a tool from a turn or from its code and gets a validated result synchronously.
- [ ] #4 A call that the allowlists, the scope check, the depth, the rate or the timeout refuses fails with a stable code and costs nothing.
- [ ] #5 Each call is recorded and visible in Inspect and Report for both agents.
- [ ] #6 Tests prove an out-of-scope call never reaches HA or a store, and docs/design.md and docs/api.md describe the feature.
<!-- AC:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:24
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
